"""API do DESKMID (FastAPI).

Fluxo: POST /api/analyze -> POST /api/jobs -> GET /api/jobs/{id} -> GET /api/jobs/{id}/file.

Privacidade:
- nao existe listagem de downloads (GET /api/jobs foi removido);
- cada job exige uma chave secreta para ser consultado/baixado;
- o cliente apaga o job (e o arquivo) ao sair da pagina.
"""
from __future__ import annotations

import hmac
import secrets
import shutil
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import settings
from .engines import EngineError, InstagramEngine, InvidiousEngine, TikTokEngine, build_chain, describe_engines
from .engines.errors import friendly_error
from .jobs import JobStore
from .security import InvalidUrl, domain_of, safe_filename, validate_url

STATIC_DIR = Path(__file__).parent / "static"

jobs = JobStore(ttl_seconds=settings.job_ttl_min * 60)
executor = ThreadPoolExecutor(max_workers=max(1, settings.max_concurrent))
_rate_hits: dict[str, list[float]] = {}
_rate_lock = threading.Lock()

MODES = {
    "max": "Qualidade maxima (o que o site oferecer)",
    "2160": "Ate 4K (2160p)",
    "1440": "Ate 1440p",
    "1080": "Ate 1080p",
    "720": "Ate 720p",
    "480": "Ate 480p",
    "audio": "Somente audio (MP3 192k)",
}

# Faixas de qualidade exibidas na interface (o que existe e o que fica apagado).
QUALITY_TIERS: list[dict[str, Any]] = [
    {"key": "2160", "label": "4K", "height": 2160},
    {"key": "1440", "label": "2K", "height": 1440},
    {"key": "1080", "label": "FULLHD", "height": 1080},
    {"key": "720", "label": "HD", "height": 720},
    {"key": "480", "label": "480p", "height": 480},
]

AUDIO_QUALITY: dict[str, Any] = {
    "key": "audio",
    "label": "SOMENTE AUDIO",
    "available": True,
}


class JobRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)
    mode: str = Field(default="max", max_length=16)


class AnalyzeRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)


def _rate_ok(ip: str) -> bool:
    now = time.time()
    with _rate_lock:
        hits = [t for t in _rate_hits.get(ip, []) if now - t < 60]
        if len(hits) >= settings.rate_limit_per_min:
            _rate_hits[ip] = hits
            return False
        hits.append(now)
        _rate_hits[ip] = hits
        return True


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "desconhecido"


_POT_SCRIPT = Path("/opt/bgutil/server/build/main.js")
_pot_lock = threading.Lock()
_pot_proc: subprocess.Popen | None = None


def _start_pot_server() -> None:
    """Sobe o servidor bgutil (PO token do YouTube) se ele nao estiver rodando."""
    global _pot_proc
    if _pot_ready() or not _POT_SCRIPT.is_file():
        return
    with _pot_lock:
        if _pot_ready():
            return
        if _pot_proc is not None and _pot_proc.poll() is None:
            return
        try:
            _pot_proc = subprocess.Popen(
                ["node", str(_POT_SCRIPT), "--port", "4416"],
                cwd=str(_POT_SCRIPT.parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            _pot_proc = None


def _cleanup_loop() -> None:
    ticks = 0
    while True:
        time.sleep(20)
        ticks += 1
        try:
            if not _pot_ready():
                _start_pot_server()
        except Exception:
            pass
        if ticks % 3 == 0:
            try:
                jobs.cleanup()
            except Exception:
                pass


def _materialize_cookies() -> None:
    """Grava COOKIES_TEXT em /data/cookies.txt (o disco do Render Free e efemero)."""
    text = (settings.cookies_text or "").strip()
    if not text:
        return
    if "\n" not in text and "\\n" in text:
        text = text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t")
    target = settings.data_path / "cookies.txt"
    try:
        target.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    except Exception:
        pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.data_path.mkdir(parents=True, exist_ok=True)
    _materialize_cookies()
    _start_pot_server()
    threading.Thread(target=_cleanup_loop, daemon=True).start()
    yield
    executor.shutdown(wait=False, cancel_futures=True)


app = FastAPI(
    title=settings.app_name,
    version=settings.version,
    description="Download de video com multiplos motores e fallback automatico.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)


def _run_job(job_id: str, url: str, mode: str) -> None:
    job = jobs.get(job_id)
    if not job:
        return

    def on_progress(pct: float, speed: str, eta: str, phase: str) -> None:
        jobs.update(job_id, progress=round(max(0.0, min(100.0, pct)), 1), speed=speed, eta=eta, phase=phase)

    def on_log(line: str) -> None:
        current = jobs.get(job_id)
        if current:
            current.add_log(line)

    work_dir = settings.data_path / "work" / job_id
    files_dir = settings.data_path / "files"
    files_dir.mkdir(parents=True, exist_ok=True)

    chain = build_chain(url, settings)
    if not chain:
        jobs.update(job_id, status="error", error="Nenhum motor de download disponivel neste servidor.")
        return

    last_error = "Falha desconhecida."
    for engine in chain:
        jobs.update(job_id, status="running", phase=f"tentando {engine.label}", engine=engine.name)
        on_log(f"motor {engine.name}: {engine.label}")
        try:
            result = engine.download(url, work_dir, mode, on_progress, on_log)
        except EngineError as exc:
            last_error = friendly_error(str(exc))
            on_log(f"{engine.name} falhou: {exc}")
            continue
        except Exception as exc:  # noqa: BLE001
            last_error = friendly_error(str(exc))
            on_log(f"{engine.name} erro inesperado: {exc}")
            continue

        # O cliente pode ter cancelado (saiu da pagina) durante o download.
        if not jobs.get(job_id):
            result.path.unlink(missing_ok=True)
            shutil.rmtree(work_dir, ignore_errors=True)
            return

        suffix = result.path.suffix.lower()
        if suffix not in {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".mp3"}:
            suffix = ".mp4"
        final_name = f"{job_id}_{safe_filename(result.path.stem)}{suffix}"
        final_path = files_dir / final_name
        shutil.move(str(result.path), final_path)
        shutil.rmtree(work_dir, ignore_errors=True)

        jobs.update(
            job_id,
            status="done",
            progress=100.0,
            phase="pronto",
            title=result.info.title or "video",
            uploader=result.info.uploader,
            duration=result.info.duration,
            thumbnail=result.info.thumbnail,
            filename=final_path.name,
            filepath=str(final_path),
            filesize=final_path.stat().st_size,
            quality=result.quality or result.info.quality,
            engine=engine.name,
        )
        on_log(f"concluido com {engine.name}: {final_path.name}")
        return

    shutil.rmtree(work_dir, ignore_errors=True)
    jobs.update(job_id, status="error", error=last_error, phase="falhou")


def _quality_list(heights: list[int]) -> list[dict[str, Any]]:
    top = max(heights) if heights else 0
    out: list[dict[str, Any]] = []
    for tier in QUALITY_TIERS:
        out.append(
            {
                "key": tier["key"],
                "label": tier["label"],
                "height": tier["height"],
                "available": bool(top >= tier["height"]),
            }
        )
    return out


def _job_or_404(job_id: str, key: str | None) -> Any:
    job = jobs.get(job_id)
    if not job or not key or not hmac.compare_digest(job.key, key):
        raise HTTPException(status_code=404, detail="Job nao encontrado.")
    return job


def _key_of(request: Request, k: str | None) -> str:
    return k or request.headers.get("x-deskmid-key") or ""


def _rss_mb() -> int:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) // 1024
    except Exception:
        pass
    return 0


def _pot_ready() -> bool:
    """True quando o servidor bgutil (PO token do YouTube) esta de pe."""
    try:
        with socket.create_connection(("127.0.0.1", 4416), timeout=0.3):
            return True
    except OSError:
        return False


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "version": settings.version,
        "data_dir": str(settings.data_path),
        "deno": bool(shutil.which("deno")),
        "cookies": bool(settings.cookies_path),
        "debug": bool(settings.debug_token),
        "pot": _pot_ready(),
        "invidious": InvidiousEngine(settings)._instances(),
        "rss_mb": _rss_mb(),
    }


class _CapLogger:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def debug(self, msg: str) -> None:
        self.lines.append(str(msg))

    def info(self, msg: str) -> None:
        self.lines.append(str(msg))

    def warning(self, msg: str) -> None:
        self.lines.append("WARN " + str(msg))

    def error(self, msg: str) -> None:
        self.lines.append("ERR " + str(msg))


@app.get("/api/debug/yt")
def debug_yt(request: Request, url: str, client: str = "", verbose: int = 0, extra: str = "") -> dict[str, Any]:
    """Diagnostico (uso interno): testa um unico player_client do YouTube."""
    if not settings.debug_token or request.headers.get("x-debug") != settings.debug_token:
        raise HTTPException(status_code=404, detail="Not Found")
    if not _rate_ok("debug:" + _client_ip(request)):
        raise HTTPException(status_code=429, detail="Limite de requisicoes por minuto.")
    from .engines.ytdlp_engine import YtDlpEngine

    try:
        safe = validate_url(url=url, allow_private_ips=settings.allow_private_ips)
    except InvalidUrl as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    engine = YtDlpEngine(settings)
    logger = _CapLogger() if verbose else None
    started = time.time()
    try:
        info = engine._probe_once(safe, client, logger, extra)
    except Exception as exc:  # noqa: BLE001
        out: dict[str, Any] = {
            "ok": False,
            "client": client or "default",
            "seconds": round(time.time() - started, 1),
            "error": str(exc)[:600],
            "retryable": YtDlpEngine._retryable(str(exc)),
        }
        if logger is not None:
            out["logs"] = logger.lines[-40:]
        return out
    result: dict[str, Any] = {
        "ok": True,
        "client": client or "default",
        "seconds": round(time.time() - started, 1),
        "title": info.get("title"),
        "heights": YtDlpEngine._heights(info),
        "formats": len(info.get("formats") or []),
    }
    if logger is not None:
        result["logs"] = logger.lines[-40:]
    return result


@app.get("/api/debug/pot")
def debug_pot(request: Request, mint: int = 0, binding: str = "") -> dict[str, Any]:
    """Diagnostico (uso interno): estado do servidor bgutil e teste de geracao de PO token."""
    if not settings.debug_token or request.headers.get("x-debug") != settings.debug_token:
        raise HTTPException(status_code=404, detail="Not Found")
    if not _rate_ok("debug:" + _client_ip(request)):
        raise HTTPException(status_code=429, detail="Limite de requisicoes por minuto.")
    import httpx

    out: dict[str, Any] = {"port": _pot_ready(), "script": _POT_SCRIPT.is_file()}
    try:
        r = httpx.get("http://127.0.0.1:4416/ping", timeout=5)
        out["ping"] = r.json() if r.status_code == 200 else {"status": r.status_code, "text": r.text[:200]}
    except Exception as exc:  # noqa: BLE001
        out["ping_error"] = str(exc)[:200]
    if mint:
        started = time.time()
        try:
            r = httpx.post(
                "http://127.0.0.1:4416/get_pot",
                json={"content_binding": binding or "jNQXAC9IVRw"},
                timeout=45,
            )
            out["mint_seconds"] = round(time.time() - started, 1)
            if r.status_code == 200:
                j = r.json()
                tok = str(j.get("poToken") or "")
                out["mint"] = {
                    "ok": bool(tok),
                    "len": len(tok),
                    "expiresAt": j.get("expiresAt"),
                    "contentBinding": j.get("contentBinding"),
                }
            else:
                out["mint"] = {"ok": False, "status": r.status_code, "text": r.text[:400]}
        except Exception as exc:  # noqa: BLE001
            out["mint"] = {"ok": False, "error": str(exc)[:300]}
    return out


@app.get("/api/debug/inv")
def debug_inv(request: Request, url: str) -> dict[str, Any]:
    """Diagnostico (uso interno): testa a analise do YouTube pelo espelho Invidious."""
    if not settings.debug_token or request.headers.get("x-debug") != settings.debug_token:
        raise HTTPException(status_code=404, detail="Not Found")
    if not _rate_ok("debug:" + _client_ip(request)):
        raise HTTPException(status_code=429, detail="Limite de requisicoes por minuto.")
    try:
        safe = validate_url(url=url, allow_private_ips=settings.allow_private_ips)
    except InvalidUrl as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    engine = InvidiousEngine(settings)
    started = time.time()
    try:
        media = engine.probe(safe)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "seconds": round(time.time() - started, 1), "error": str(exc)[:400]}
    return {
        "ok": True,
        "seconds": round(time.time() - started, 1),
        "title": media.title,
        "duration": media.duration,
        "heights": media.extra.get("heights"),
        "instance": media.extra.get("instance"),
        "thumbnail": media.thumbnail[:120],
    }


@app.get("/api/debug/inv-detail")
def debug_inv_detail(request: Request, url: str) -> dict[str, Any]:
    """Diagnostico detalhado: testa cada instancia Invidious individualmente."""
    if not settings.debug_token or request.headers.get("x-debug") != settings.debug_token:
        raise HTTPException(status_code=404, detail="Not Found")
    if not _rate_ok("debug:" + _client_ip(request)):
        raise HTTPException(status_code=429, detail="Limite de requisicoes por minuto.")
    try:
        safe = validate_url(url=url, allow_private_ips=settings.allow_private_ips)
    except InvalidUrl as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    import httpx
    from app.engines.invidious_engine import video_id, InvidiousEngine

    vid = video_id(safe)
    if not vid:
        raise HTTPException(status_code=400, detail="ID do YouTube invalido")

    engine = InvidiousEngine(settings)
    instances = engine._instances()
    headers = engine._headers()
    results = []

    for base in instances:
        started = time.time()
        try:
            resp = httpx.get(
                f"{base}/api/v1/videos/{vid}",
                params={"local": "true"},
                headers=headers,
                timeout=httpx.Timeout(20.0, connect=8.0),
                follow_redirects=True,
            )
            elapsed = round(time.time() - started, 2)
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    if isinstance(data, dict) and data.get("title"):
                        results.append({
                            "instance": base,
                            "ok": True,
                            "seconds": elapsed,
                            "title": data.get("title"),
                            "duration": data.get("lengthSeconds"),
                            "adaptive": len(data.get("adaptiveFormats") or []),
                            "muxed": len(data.get("formatStreams") or []),
                        })
                    else:
                        results.append({
                            "instance": base,
                            "ok": False,
                            "seconds": elapsed,
                            "error": f"resposta invalida: {str(data)[:120]}",
                        })
                except Exception as exc:
                    results.append({
                        "instance": base,
                        "ok": False,
                        "seconds": elapsed,
                        "error": f"JSON invalido: {str(exc)[:80]}",
                    })
            else:
                results.append({
                    "instance": base,
                    "ok": False,
                    "seconds": elapsed,
                    "error": f"HTTP {resp.status_code}",
                    "body": resp.text[:200],
                })
        except Exception as exc:
            elapsed = round(time.time() - started, 2)
            results.append({
                "instance": base,
                "ok": False,
                "seconds": elapsed,
                "error": str(exc)[:200],
            })

    ok_count = sum(1 for r in results if r.get("ok"))
    return {
        "video_id": vid,
        "total_instances": len(instances),
        "ok_count": ok_count,
        "results": results,
    }


@app.get("/api/debug/tt")
def debug_tt(request: Request, url: str, cdn: int = 1, providers: str = "") -> dict[str, Any]:
    """Diagnostico: testa cada provedor publico do TikTok a partir deste servidor."""
    if not settings.debug_token or request.headers.get("x-debug") != settings.debug_token:
        raise HTTPException(status_code=404, detail="Not Found")
    if not _rate_ok("debug:" + _client_ip(request)):
        raise HTTPException(status_code=429, detail="Limite de requisicoes por minuto.")
    try:
        safe = validate_url(url=url, allow_private_ips=settings.allow_private_ips)
    except InvalidUrl as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    import httpx
    from urllib.parse import urlparse

    from app.engines.tiktok_engine import _http_client

    engine = TikTokEngine(settings)
    results: list[dict[str, Any]] = []
    bases = [p.strip().rstrip("/") for p in providers.split(",") if p.strip()] or engine._providers()
    cdn_headers = {
        "User-Agent": settings.user_agent,
        "Accept": "*/*",
        "Referer": "https://www.tiktok.com/",
        "Range": "bytes=0-1023",
    }
    with _http_client(engine._headers()) as client:
        for base in bases:
            started = time.time()
            item: dict[str, Any] = {"provider": base}
            try:
                info = engine._call(base, safe, client)
            except Exception as exc:  # noqa: BLE001
                item.update(ok=False, seconds=round(time.time() - started, 2), error=str(exc)[:220])
                results.append(item)
                continue
            item.update(
                ok=True,
                seconds=round(time.time() - started, 2),
                title=str(info.get("title") or "")[:80],
                heights=info.get("heights"),
                hd=bool(info.get("hd_url")),
                sd=bool(info.get("sd_url")),
                duration=info.get("duration"),
            )
            if cdn and info.get("hd_url"):
                try:
                    with httpx.Client(
                        timeout=httpx.Timeout(30.0, connect=10.0), follow_redirects=True
                    ) as hc:
                        head = hc.get(info["hd_url"], headers=cdn_headers)
                    item["cdn_status"] = head.status_code
                    item["cdn_bytes"] = len(head.content)
                except Exception as exc:  # noqa: BLE001
                    item["cdn_error"] = str(exc)[:160]
                try:
                    head2 = client.get(info["hd_url"], headers=cdn_headers)
                    item["cdn_curl_status"] = head2.status_code
                    item["cdn_curl_bytes"] = len(head2.content)
                except Exception as exc:  # noqa: BLE001
                    item["cdn_curl_error"] = str(exc)[:160]
            results.append(item)
    return {
        "url_host": urlparse(safe).netloc,
        "results": results,
    }


@app.get("/api/engines")
def engines() -> dict[str, Any]:
    return {"engines": describe_engines(settings), "modes": MODES, "tiers": QUALITY_TIERS}


@app.post("/api/analyze")
def analyze(payload: AnalyzeRequest, request: Request) -> dict[str, Any]:
    """Descobre as qualidades disponiveis do link (sem baixar o video)."""
    ip = _client_ip(request)
    if not _rate_ok(ip):
        raise HTTPException(status_code=429, detail="Limite de requisicoes por minuto. Tente em instantes.")

    try:
        url = validate_url(url=payload.url, allow_private_ips=settings.allow_private_ips)
    except InvalidUrl as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Link do Instagram com codigo invalido/incompleto: falha na hora, sem tentar os motores.
    instagram = InstagramEngine(settings)
    if instagram.supports(url):
        try:
            instagram._shortcode(url)
        except EngineError as exc:
            raise HTTPException(status_code=400, detail=friendly_error(str(exc))) from exc

    chain = build_chain(url, settings)
    if not chain:
        raise HTTPException(status_code=503, detail="Nenhum motor de download disponivel neste servidor.")

    errors: list[str] = []
    for engine in chain:
        try:
            media = engine.probe(url)
        except EngineError as exc:
            errors.append(friendly_error(str(exc)))
            continue
        except Exception as exc:  # noqa: BLE001
            errors.append(friendly_error(str(exc)))
            continue

        heights = [int(h) for h in (media.extra.get("heights") or [])]
        qualities = _quality_list(heights)
        if not any(q["available"] for q in qualities):
            qualities = [dict(q, available=False) for q in qualities]
        return {
            "ok": True,
            "title": media.title or "video",
            "uploader": media.uploader,
            "duration": media.duration,
            "thumbnail": media.thumbnail,
            "engine": engine.name,
            "engine_label": engine.label,
            "max_height": max(heights) if heights else 0,
            "qualities": qualities,
            "audio": dict(AUDIO_QUALITY),
            "domain": domain_of(url),
        }

    detail = "Não foi possível analisar este link."
    if errors:
        unicos: list[str] = []
        for item in errors:
            if item not in unicos:
                unicos.append(item)
        # mensagens de validacao do link tem prioridade sobre as genericas
        especificas = [
            u for u in unicos
            if any(k in u.lower() for k in ("incompleto", "inválido", "invalido", "copie o link"))
        ]
        detail = " ".join((especificas or unicos)[:2])
    raise HTTPException(status_code=400, detail=detail)


@app.post("/api/jobs", status_code=202)
def create_job(payload: JobRequest, request: Request) -> dict[str, Any]:
    ip = _client_ip(request)
    if not _rate_ok(ip):
        raise HTTPException(status_code=429, detail="Limite de requisicoes por minuto. Tente em instantes.")

    try:
        url = validate_url(url=payload.url, allow_private_ips=settings.allow_private_ips)
    except InvalidUrl as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    mode = payload.mode if payload.mode in MODES else "max"
    key = secrets.token_urlsafe(18)
    job = jobs.create(url, mode, key=key)
    executor.submit(_run_job, job.id, url, mode)
    return {
        "id": job.id,
        "key": key,
        "status": job.status,
        "url": url,
        "mode": mode,
        "domain": domain_of(url),
    }


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, request: Request, k: str | None = None) -> dict[str, Any]:
    job = _job_or_404(job_id, _key_of(request, k))
    return job.to_dict()


@app.get("/api/jobs/{job_id}/file")
def get_file(job_id: str, request: Request, k: str | None = None) -> FileResponse:
    job = _job_or_404(job_id, _key_of(request, k))
    if job.status != "done" or not job.filepath:
        raise HTTPException(status_code=409, detail="Arquivo ainda nao pronto.")
    path = Path(job.filepath)
    if not path.is_file():
        raise HTTPException(status_code=410, detail="Arquivo expirado ou removido.")
    media_types = {
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".mkv": "video/x-matroska",
        ".mov": "video/quicktime",
        ".m4v": "video/x-m4v",
        ".mp3": "audio/mpeg",
    }
    return FileResponse(
        path,
        media_type=media_types.get(path.suffix.lower(), "application/octet-stream"),
        filename=job.filename or path.name,
    )


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str, request: Request, k: str | None = None) -> dict[str, Any]:
    _job_or_404(job_id, _key_of(request, k))
    jobs.remove(job_id)
    return {"ok": True}


@app.post("/api/jobs/{job_id}/purge")
def purge_job(job_id: str, request: Request, k: str | None = None) -> dict[str, Any]:
    """Chamado pelo navegador ao sair da pagina: apaga o arquivo imediatamente."""
    _job_or_404(job_id, _key_of(request, k))
    jobs.remove(job_id)
    return {"ok": True}


@app.exception_handler(InvalidUrl)
def invalid_url_handler(request: Request, exc: InvalidUrl) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
