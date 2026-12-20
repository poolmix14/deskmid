"""Motor TikTok: provedores publicos de extracao (sem login, sem chave).

O yt-dlp depende da API web do TikTok, que exige requisicoes assinadas (msToken,
X-Bogus). Em IP de datacenter (Render) o TikTok responde "You do not have
permission to view this post" e o download falha. Este motor usa APIs publicas
que fazem a assinatura do lado deles e devolvem URLs diretas do CDN:

  tikwm.com  -> /api/?url=<link>&hd=1     (play, hdplay, music)
  *.translate.goog -> proxy do Google Tradutor: o Google busca o tikwm de
                outro IP e devolve o JSON (funciona de IP de datacenter)
  r.jina.ai  -> relay gratuito do tikwm quando o Cloudflare bloqueia o IP
                do servidor (o Jina busca o tikwm de outro IP)
  tiklydown  -> /api/download?url=<link>  (video.noWatermark, music)
  douyin.wtf -> /api/hybrid/video_data    (video_data.nwm_video_url_HQ)

A qualidade exata (altura real) e medida com ffprobe depois do download.
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from .base import (
    DownloadResult,
    Engine,
    EngineError,
    LogCb,
    MediaInfo,
    ProgressCb,
    ffmpeg_binary,
    to_mp3,
)

TIKTOK_HOSTS = ("tiktok.com", "douyin.com", "iesdouyin.com")

# Provedores na ordem de tentativa (sobrescreve com TIKTOK_PROVIDERS=url1,url2).
DEFAULT_PROVIDERS = (
    "https://www.tikwm.com",
    "https://www-tikwm-com.translate.goog",
    "https://tikwm-com.translate.goog",
    "https://r.jina.ai",
    "https://api.tiklydown.eu.org",
    "https://api.douyin.wtf",
)

# Cache curto do resolve: analisar e depois baixar repetem a mesma URL, e o
# relay translate.goog demora ~6 s e tem limite de requisicoes por IP.
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_S = 180.0
_CACHE_LOCK = threading.Lock()

MODE_ORDER = ("max", "2160", "1440", "1080", "720", "480", "audio")


class _CurlClient:
    """Cliente httpx-like usando curl_cffi (TLS/HTTP2 de Chrome real).

    O Cloudflare (tikwm/tiklydown) costuma devolver 403 para clientes Python
    com TLS de OpenSSL puro quando a requisicao vem de IP de datacenter.
    """

    def __init__(self, headers: dict[str, str], timeout: float = 40.0) -> None:
        from curl_cffi import requests as creq  # import tardio: opcional

        self._creq = creq
        self._headers = dict(headers)
        self._timeout = timeout

    def __enter__(self) -> "_CurlClient":
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def get(self, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None, **kwargs: Any):
        merged = dict(self._headers)
        if headers:
            merged.update(headers)
        return self._creq.get(
            url,
            params=params,
            headers=merged,
            impersonate="chrome",
            timeout=self._timeout,
            allow_redirects=True,
        )


def _http_client(headers: dict[str, str]):
    """curl_cffi quando instalado (passa pelo Cloudflare), senao httpx."""
    try:
        import curl_cffi  # noqa: F401

        return _CurlClient(headers)
    except Exception:  # noqa: BLE001
        timeout = httpx.Timeout(30.0, connect=10.0, read=45.0)
        return httpx.Client(headers=headers, timeout=timeout, follow_redirects=True)


def is_tiktok(url: str) -> bool:
    try:
        host = (urlparse(url or "").netloc or "").lower()
    except Exception:
        return False
    return any(host == h or host.endswith("." + h) for h in TIKTOK_HOSTS)


def _num(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _text(value: Any, limit: int = 300) -> str:
    return str(value or "")[:limit]


def _abs_url(base: str, value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.startswith("//"):
        return "https:" + raw
    if raw.startswith("/"):
        return base.rstrip("/") + raw
    return raw


def _extract_json(raw: str) -> dict[str, Any] | None:
    """Extrai um objeto JSON de uma resposta (o relay Jina prefixa titulo/URL)."""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except Exception:  # noqa: BLE001
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start : end + 1])
            if isinstance(data, dict):
                return data
        except Exception:  # noqa: BLE001
            return None
    return None


def _height_from_url(url: str) -> int:
    """Alguns provedores trazem a altura no proprio nome/URL do arquivo."""
    m = re.search(r"(?:^|[/_.-])(\d{3,4})p(?:[/_.-]|$)", url or "")
    return int(m.group(1)) if m else 0


class TikTokEngine(Engine):
    name = "tiktok"
    label = "TikTok (provedores publicos)"

    def available(self) -> bool:
        return True

    def supports(self, url: str) -> bool:
        return is_tiktok(url)

    def _providers(self) -> list[str]:
        raw = (getattr(self.settings, "tiktok_providers", "") or "").strip()
        items = [u.strip().rstrip("/") for u in raw.split(",") if u.strip()]
        return items or list(DEFAULT_PROVIDERS)

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.settings.user_agent,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        }

    # ------------------------------------------------------------------ providers
    def _parse_tikwm(self, data: Any, base: str) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise EngineError("resposta invalida")
        if _num(data.get("code")) != 0:
            raise EngineError(_text(data.get("msg") or "falha no provedor", 160))
        info = data.get("data") or {}
        if not isinstance(info, dict):
            raise EngineError("resposta invalida")
        images = info.get("images") or []
        if images:
            raise EngineError(
                "Este link e um carrossel de fotos do TikTok, nao um video. "
                "Copie o link de um video."
            )
        hd = _abs_url(base, info.get("hdplay"))
        sd = _abs_url(base, info.get("play"))
        if not hd and not sd:
            raise EngineError("o provedor nao devolveu o arquivo do video")
        author = info.get("author") or {}
        if isinstance(author, dict):
            uploader = _text(author.get("unique_id") or author.get("nickname"), 80)
        else:
            uploader = _text(author, 80)
        heights = [1080, 720, 480] if hd else [720, 480]
        return {
            "title": _text(info.get("title"), 200),
            "uploader": uploader,
            "duration": float(_num(info.get("duration"))),
            "thumbnail": _abs_url(base, info.get("cover") or info.get("origin_cover")),
            "hd_url": hd,
            "sd_url": sd or hd,
            "music_url": _abs_url(base, info.get("music")),
            "hd_size": _num(info.get("hd_size")),
            "sd_size": _num(info.get("size")),
            "heights": heights,
            "provider": base,
        }

    def _tikwm(self, base: str, url: str, client: httpx.Client) -> dict[str, Any]:
        resp = client.get(f"{base}/api/", params={"url": url, "hd": "1"})
        if resp.status_code != 200:
            raise EngineError(f"HTTP {resp.status_code}")
        return self._parse_tikwm(resp.json(), base)

    def _tikwm_via_gt(self, base: str, url: str, client: httpx.Client) -> dict[str, Any]:
        """tikwm via proxy do Google Tradutor (translate.goog).

        O Google busca o tikwm de outro IP e devolve o JSON inteiro; e o
        caminho que funciona a partir do IP de datacenter do Render, onde o
        Cloudflare do tikwm responde 403.
        """
        params = {
            "url": url,
            "hd": "1",
            "_x_tr_sl": "auto",
            "_x_tr_tl": "en",
            "_x_tr_hl": "en",
        }
        resp = client.get(f"{base}/api/", params=params)
        if resp.status_code == 429:
            time.sleep(1.5)
            resp = client.get(f"{base}/api/", params=params)
        if resp.status_code != 200:
            raise EngineError(f"HTTP {resp.status_code}")
        data = _extract_json(resp.text)
        if data is None:
            raise EngineError("resposta invalida do relay: " + _text(resp.text, 100).replace("\n", " "))
        info = self._parse_tikwm(data, "https://www.tikwm.com")
        info["provider"] = base
        return info

    def _tikwm_via_jina(self, base: str, url: str, client: httpx.Client) -> dict[str, Any]:
        """tikwm passando pelo Jina Reader (o Cloudflare do tikwm bloqueia IP de datacenter)."""
        target = "https://www.tikwm.com/api/?url=" + quote(url, safe="") + "&hd=1"
        resp = client.get(
            base.rstrip("/") + "/" + target,
            headers={"x-return-format": "text", "Accept": "text/plain"},
        )
        if resp.status_code != 200:
            raise EngineError(f"HTTP {resp.status_code}")
        data = _extract_json(resp.text)
        if data is not None and "code" not in data and isinstance(data.get("content"), str):
            data = _extract_json(data["content"])
        if data is None:
            raise EngineError("resposta invalida do relay: " + _text(resp.text, 100).replace("\n", " "))
        info = self._parse_tikwm(data, "https://www.tikwm.com")
        info["provider"] = base
        return info

    def _tiklydown(self, base: str, url: str, client: httpx.Client) -> dict[str, Any]:
        resp = client.get(f"{base}/api/download", params={"url": url})
        if resp.status_code != 200:
            raise EngineError(f"HTTP {resp.status_code}")
        data = resp.json()
        if not isinstance(data, dict):
            raise EngineError("resposta invalida")
        video = data.get("video") or {}
        if not isinstance(video, dict):
            video = {}
        hd = _abs_url(base, video.get("noWatermark") or video.get("noWatermarkHD") or video.get("play"))
        sd = _abs_url(base, video.get("watermark") or "")
        music = data.get("music") or {}
        music_url = _abs_url(base, music.get("play") if isinstance(music, dict) else "")
        if not hd:
            raise EngineError("o provedor nao devolveu o arquivo do video")
        author = data.get("author") or {}
        uploader = _text(author.get("unique_id") if isinstance(author, dict) else "", 80)
        height = _height_from_url(hd)
        heights = [1080, 720, 480] if (not height or height >= 1080) else sorted(
            {height, 720 if height >= 720 else height, 480}, reverse=True
        )
        raw_dur = data.get("duration")
        dur = _num(raw_dur.get("seconds") if isinstance(raw_dur, dict) else raw_dur)
        return {
            "title": _text(data.get("title"), 200),
            "uploader": uploader,
            "duration": float(dur),
            "thumbnail": _abs_url(base, video.get("cover") or video.get("dynamicCover")),
            "hd_url": hd,
            "sd_url": sd or hd,
            "music_url": music_url,
            "hd_size": 0,
            "sd_size": 0,
            "heights": heights,
            "provider": base,
        }

    def _douyin_wtf(self, base: str, url: str, client: httpx.Client) -> dict[str, Any]:
        resp = client.get(
            f"{base}/api/hybrid/video_data",
            params={"url": url, "minimal": "true"},
        )
        if resp.status_code != 200:
            raise EngineError(f"HTTP {resp.status_code}")
        payload = resp.json()
        if not isinstance(payload, dict):
            raise EngineError("resposta invalida")
        if _num(payload.get("code")) not in (200, 0):
            raise EngineError(_text(payload.get("message") or payload.get("msg") or "falha", 160))
        info = payload.get("data") or {}
        if not isinstance(info, dict):
            raise EngineError("resposta invalida")
        video = info.get("video_data") or {}
        if not isinstance(video, dict):
            video = {}
        hd = _abs_url(base, video.get("nwm_video_url_HQ") or video.get("nwm_video_url"))
        sd = _abs_url(base, video.get("wm_video_url") or video.get("nwm_video_url"))
        mus = info.get("music") if isinstance(info.get("music"), dict) else {}
        music_url = _abs_url(base, video.get("music") or mus.get("play_url") or "")
        if not hd and not sd:
            raise EngineError("o provedor nao devolveu o arquivo do video")
        author = info.get("author") or {}
        uploader = _text(author.get("unique_id") if isinstance(author, dict) else "", 80)
        height = _height_from_url(hd or sd)
        heights = [1080, 720, 480] if (not height or height >= 1080) else sorted(
            {height, 720 if height >= 720 else height, 480}, reverse=True
        )
        return {
            "title": _text(info.get("desc") or info.get("title"), 200),
            "uploader": uploader,
            "duration": float(_num(video.get("duration") or info.get("duration"))),
            "thumbnail": _abs_url(base, (info.get("cover_data") or {}).get("cover") if isinstance(info.get("cover_data"), dict) else ""),
            "hd_url": hd or sd,
            "sd_url": sd or hd,
            "music_url": music_url,
            "hd_size": 0,
            "sd_size": 0,
            "heights": heights,
            "provider": base,
        }

    def _call(self, base: str, url: str, client: httpx.Client) -> dict[str, Any]:
        host = (urlparse(base).netloc or "").lower()
        if "translate.goog" in host:
            return self._tikwm_via_gt(base, url, client)
        if "jina.ai" in host:
            return self._tikwm_via_jina(base, url, client)
        if "tikwm" in host:
            return self._tikwm(base, url, client)
        if "tiklydown" in host:
            return self._tiklydown(base, url, client)
        if "douyin.wtf" in host:
            return self._douyin_wtf(base, url, client)
        # provedor desconhecido: tenta o formato do tikwm
        return self._tikwm(base, url, client)

    def _resolve(self, url: str, log: LogCb | None = None) -> dict[str, Any]:
        """Metadados + URLs diretas, tentando cada provedor na ordem."""
        if not is_tiktok(url):
            raise EngineError("Link do TikTok invalido.")
        with _CACHE_LOCK:
            hit = _CACHE.get(url)
        if hit and time.time() - hit[0] < _CACHE_TTL_S:
            cached = dict(hit[1])
            if log:
                log(f"tiktok: metadados em cache ({urlparse(cached.get('provider') or '').netloc})")
            return cached
        errors: list[str] = []
        with _http_client(self._headers()) as client:
            for base in self._providers():
                started = time.time()
                try:
                    info = self._call(base, url, client)
                except EngineError as exc:
                    errors.append(f"{urlparse(base).netloc}: {exc}")
                    continue
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{urlparse(base).netloc}: {str(exc)[:120]}")
                    continue
                if log:
                    log(f"tiktok: metadados via {urlparse(base).netloc} em {time.time() - started:.1f}s")
                with _CACHE_LOCK:
                    _CACHE[url] = (time.time(), dict(info))
                return info
        detail = "; ".join(errors[:3]) or "sem provedor"
        raise EngineError("Nao foi possivel ler este video do TikTok agora (" + detail + ").")

    # ------------------------------------------------------------------ API do Engine
    def probe(self, url: str) -> MediaInfo:
        info = self._resolve(url)
        heights = [int(h) for h in (info.get("heights") or [])]
        return MediaInfo(
            title=info.get("title") or "TikTok",
            uploader=info.get("uploader") or "",
            duration=float(info.get("duration") or 0),
            thumbnail=info.get("thumbnail") or "",
            ext="mp4",
            quality=f"{max(heights)}p" if heights else "",
            source_url=url,
            extra={
                "heights": heights,
                "provider": info.get("provider"),
                "video_id": _video_id(url),
            },
        )

    def _fetch(
        self,
        stream_url: str,
        dest: Path,
        pct_from: float,
        pct_to: float,
        progress: ProgressCb | None,
        phase: str,
        expected: int = 0,
    ) -> None:
        headers = {
            "User-Agent": self.settings.user_agent,
            "Accept": "*/*",
            "Referer": "https://www.tiktok.com/",
        }
        timeout = httpx.Timeout(30.0, connect=10.0, read=180.0)
        try:
            with httpx.stream(
                "GET", stream_url, headers=headers, timeout=timeout, follow_redirects=True
            ) as resp:
                if resp.status_code not in (200, 206):
                    raise EngineError(f"CDN respondeu HTTP {resp.status_code}")
                total = _num(resp.headers.get("content-length")) or expected
                done = 0
                started = time.time()
                with open(dest, "wb") as fh:
                    for chunk in resp.iter_bytes(256 * 1024):
                        fh.write(chunk)
                        done += len(chunk)
                        if progress and total:
                            elapsed = max(time.time() - started, 0.01)
                            pct = pct_from + (pct_to - pct_from) * min(1.0, done / total)
                            speed = f"{done / elapsed / 1048576:.1f} MB/s"
                            progress(min(99.0, pct), speed, "", phase)
        except EngineError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise EngineError(f"falha no download ({str(exc)[:120]}).") from exc
        if not dest.is_file() or dest.stat().st_size == 0:
            raise EngineError("Download terminou sem dados.")

    @staticmethod
    def _probe_dims(path: Path) -> tuple[int, int]:
        """Largura x altura reais do video baixado (ffprobe); (0, 0) se falhar."""
        ffmpeg = ffmpeg_binary()
        if not ffmpeg:
            return 0, 0
        ffprobe = str(Path(ffmpeg).with_name("ffprobe" + (".exe" if ffmpeg.lower().endswith(".exe") else "")))
        try:
            proc = subprocess.run(
                [ffprobe, "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height", "-of", "json", str(path)],
                capture_output=True, text=True, timeout=45,
            )
            if proc.returncode == 0:
                data = json.loads(proc.stdout or "{}")
                streams = data.get("streams") or []
                if streams:
                    return _num(streams[0].get("width")), _num(streams[0].get("height"))
        except Exception:  # noqa: BLE001
            return 0, 0
        return 0, 0

    def download(
        self,
        url: str,
        dest_dir: Path,
        mode: str = "max",
        progress: ProgressCb | None = None,
        log: LogCb | None = None,
    ) -> DownloadResult:
        if mode not in MODE_ORDER:
            mode = "max"
        dest_dir.mkdir(parents=True, exist_ok=True)
        info = self._resolve(url, log=log)
        vid = _video_id(url) or str(int(time.time()))
        meta = dict(
            title=info.get("title") or "TikTok",
            uploader=info.get("uploader") or "",
            duration=float(info.get("duration") or 0),
            thumbnail=info.get("thumbnail") or "",
            source_url=url,
        )
        duration = float(info.get("duration") or 0)
        if duration and duration > self.settings.max_duration_s:
            raise EngineError(
                f"Video muito longo ({duration / 60:.1f} min), limite e "
                f"{self.settings.max_duration_s / 60:.0f} min."
            )

        hd_url = info.get("hd_url") or ""
        sd_url = info.get("sd_url") or hd_url
        want_hd = mode in ("max", "2160", "1440", "1080")
        if mode == "audio":
            stream_url = sd_url or hd_url
            expected = _num(info.get("sd_size"))
        else:
            stream_url = hd_url if (want_hd and hd_url) else sd_url
            expected = _num(info.get("hd_size") if stream_url == hd_url else info.get("sd_size"))
        if not stream_url:
            raise EngineError("O provedor nao devolveu link de download.")

        if mode == "audio":
            raw = dest_dir / f"{vid}.mp4"
            self._fetch(stream_url, raw, 0.0, 88.0, progress, "baixando audio", expected)
            if progress:
                progress(94.0, "", "", "convertendo para MP3")
            if log:
                log("convertendo para MP3 192k")
            final = to_mp3(raw)
            media = MediaInfo(**meta, ext="mp3", quality="MP3 192k", filesize=final.stat().st_size)
            if progress:
                progress(100.0, "", "", "pronto")
            return DownloadResult(path=final, info=media, engine=self.name, quality="MP3 192k")

        final = dest_dir / f"{vid}.mp4"
        self._fetch(stream_url, final, 0.0, 96.0, progress, "baixando", expected)
        if progress:
            progress(98.0, "", "", "finalizando")
        width, height = self._probe_dims(final)
        quality = f"{width}x{height}" if (width and height) else ""
        media = MediaInfo(
            **meta,
            ext="mp4",
            quality=quality,
            filesize=final.stat().st_size,
        )
        if progress:
            progress(100.0, "", "", "pronto")
        return DownloadResult(path=final, info=media, engine=self.name, quality=quality)


def _video_id(url: str) -> str:
    m = re.search(r"/video/(\d{6,25})", url or "")
    return m.group(1) if m else ""
