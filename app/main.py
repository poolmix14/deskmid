"""API do Video Downloader Web (FastAPI)."""
from __future__ import annotations

import shutil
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
from .engines import EngineError, build_chain, describe_engines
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


class JobRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)
    mode: str = Field(default="max", max_length=16)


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


def _cleanup_loop() -> None:
    while True:
        time.sleep(60)
        try:
            jobs.cleanup()
        except Exception:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.data_path.mkdir(parents=True, exist_ok=True)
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
            last_error = str(exc)
            on_log(f"{engine.name} falhou: {exc}")
            continue
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            on_log(f"{engine.name} erro inesperado: {exc}")
            continue

        final_name = f"{job_id}_{safe_filename(result.path.stem)}.mp4"
        if result.path.suffix.lower() == ".mp3":
            final_name = f"{job_id}_{safe_filename(result.path.stem)}.mp3"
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


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "version": settings.version, "data_dir": str(settings.data_path)}


@app.get("/api/engines")
def engines() -> dict[str, Any]:
    return {"engines": describe_engines(settings), "modes": MODES}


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
    job = jobs.create(url, mode)
    executor.submit(_run_job, job.id, url, mode)
    return {"id": job.id, "status": job.status, "url": url, "mode": mode, "domain": domain_of(url)}


@app.get("/api/jobs")
def list_jobs() -> dict[str, Any]:
    return {"jobs": [job.to_dict() for job in jobs.list()[:50]]}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job nao encontrado.")
    return job.to_dict()


@app.get("/api/jobs/{job_id}/file")
def get_file(job_id: str) -> FileResponse:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job nao encontrado.")
    if job.status != "done" or not job.filepath:
        raise HTTPException(status_code=409, detail="Arquivo ainda nao pronto.")
    path = Path(job.filepath)
    if not path.is_file():
        raise HTTPException(status_code=410, detail="Arquivo expirado ou removido.")
    return FileResponse(
        path,
        media_type="video/mp4" if path.suffix.lower() != ".mp3" else "audio/mpeg",
        filename=job.filename or path.name,
    )


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str) -> dict[str, Any]:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job nao encontrado.")
    if job.filepath:
        Path(job.filepath).unlink(missing_ok=True)
    jobs.update(job_id, filepath="", filename="")
    return {"ok": True}


@app.exception_handler(InvalidUrl)
def invalid_url_handler(request: Request, exc: InvalidUrl) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")