"""Motor yt-dlp: YouTube, Instagram, TikTok, Twitter/X, Reddit, Vimeo e centenas de outros."""
from __future__ import annotations

import itertools
import re
import shutil
import time
from pathlib import Path
from typing import Any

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
from .errors import friendly_error

PROXY_COUNTER = itertools.count()

# Clientes do YouTube testados em sequencia. IP de datacenter costuma falhar no
# cliente "web" (padrao); alguns clientes moveis ainda respondem sem PO token.
DEFAULT_CLIENTS = ("", "android_vr", "tv_simply", "ios", "web_safari", "mweb")
PROBE_BUDGET_S = 45.0
RETRY_MARKERS = (
    "403",
    "429",
    "too many requests",
    "player response",
    "sign in to confirm",
    "not a bot",
    "unable to extract",
    "failed to extract",
    "no player url available",
    "timed out",
    "connection",
    "temporarily",
)
TERMINAL_MARKERS = (
    "video unavailable",
    "this video is unavailable",
    "private video",
    "removed by the uploader",
    "does not exist",
    "incomplete",
    "unsupported url",
)


def is_youtube_url(url: str) -> bool:
    low = (url or "").lower()
    return "youtube.com" in low or "youtu.be" in low


FORMATS: dict[str, str] = {
    "max": "bv*+ba/b",
    "2160": "bv*[height<=2160]+ba/b[height<=2160]/b",
    "1440": "bv*[height<=1440]+ba/b[height<=1440]/b",
    "1080": "bv*[height<=1080]+ba/b[height<=1080]/b",
    "720": "bv*[height<=720]+ba/b[height<=720]/b",
    "480": "bv*[height<=480]+ba/b[height<=480]/b",
    "audio": "bestaudio/best",
}

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi"}
AUDIO_EXTS = {".mp3", ".m4a", ".opus", ".wav", ".aac"}
IGNORE_SUFFIXES = (".part", ".ytdl", ".temp", ".webp")


class YtDlpEngine(Engine):
    name = "yt-dlp"
    label = "yt-dlp (multiplataforma)"

    # Guardado no processo: o cliente que funcionou vai primeiro nas proximas vezes.
    _good_client: str = ""
    # Quando o YouTube recusa o IP do servidor em todos os clientes, o Invidious
    # assume a frente por alguns minutos (evita ~45s de espera a cada analise).
    _youtube_blocked_until: float = 0.0

    @classmethod
    def youtube_blocked(cls) -> bool:
        return time.time() < cls._youtube_blocked_until

    @classmethod
    def mark_youtube_blocked(cls, seconds: float = 900.0) -> None:
        cls._youtube_blocked_until = time.time() + seconds

    def __init__(self, settings) -> None:
        super().__init__(settings)
        self._yt_dlp = None

    # ---------- proxy / clientes ----------
    def _proxy(self) -> str:
        raw = getattr(self.settings, "proxy_url", "") or ""
        items = [item.strip() for item in re.split(r"[,\s]+", raw) if item.strip()]
        if not items:
            return ""
        if len(items) == 1:
            return items[0]
        return items[next(PROXY_COUNTER) % len(items)]

    def _clients(self) -> list[str]:
        raw = (getattr(self.settings, "ytdlp_clients", "") or "").strip()
        if raw:
            base = [item.strip() for item in raw.split(",") if item.strip()]
        else:
            base = list(DEFAULT_CLIENTS)
        good = YtDlpEngine._good_client
        if good:
            base = [good] + [c for c in base if c != good]
        return base

    @staticmethod
    def _client_args(client: str) -> dict[str, Any]:
        if not client:
            return {}
        return {"extractor_args": {"youtube": {"player_client": [client]}}}

    @staticmethod
    def _retryable(message: str) -> bool:
        low = message.lower()
        if any(marker in low for marker in TERMINAL_MARKERS):
            return False
        return any(marker in low for marker in RETRY_MARKERS)

    def _cookies_file(self) -> str:
        getter = getattr(self.settings, "cookies_path", "")
        if getter:
            return getter
        explicit = getattr(self.settings, "cookies_file", "")
        return explicit if explicit and Path(explicit).is_file() else ""

    def available(self) -> bool:
        if self._yt_dlp is not None:
            return True
        try:
            import yt_dlp  # noqa: F401
        except Exception:
            return False
        self._yt_dlp = yt_dlp
        return True

    def supports(self, url: str) -> bool:
        return url.startswith(("http://", "https://"))

    # ---------- helpers ----------
    def _opts(self, dest: Path, mode: str, progress: ProgressCb | None, log: LogCb | None) -> dict[str, Any]:
        def hook(status: dict[str, Any]) -> None:
            if not progress:
                return
            if status.get("status") == "downloading":
                total = status.get("total_bytes") or status.get("total_bytes_estimate") or 0
                done = status.get("downloaded_bytes") or 0
                pct = (done / total * 100) if total else 0.0
                speed = status.get("speed") or 0
                eta = status.get("eta") or 0
                speed_txt = f"{speed / 1024 / 1024:.1f} MB/s" if speed else ""
                eta_txt = f"{int(eta) // 60:02d}:{int(eta) % 60:02d}" if eta else ""
                progress(min(99.0, pct), speed_txt, eta_txt, "baixando")
            elif status.get("status") == "finished":
                progress(99.0, "", "", "finalizando")

        opts: dict[str, Any] = {
            "format": FORMATS.get(mode, FORMATS["max"]),
            "merge_output_format": "mp4/mkv",
            "outtmpl": str(dest / "%(id)s.%(ext)s"),
            "paths": {"home": str(dest)},
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "retries": 5,
            "fragment_retries": 5,
            "sleep_interval_requests": 1,
            "concurrent_fragment_downloads": 4,
            "http_headers": {"User-Agent": self.settings.user_agent},
            "progress_hooks": [hook],
            "max_filesize": self.settings.max_bytes,
            "windowsfilenames": True,
            "overwrites": True,
        }
        if mode == "audio":
            opts["postprocessors"] = [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}
            ]
        cookie_file = self._cookies_file()
        if cookie_file:
            opts["cookiefile"] = cookie_file
            if log:
                log(f"usando cookies de {cookie_file}")
        proxy_url = self._proxy()
        if proxy_url:
            opts["proxy"] = proxy_url
        opts.update(self._client_args(YtDlpEngine._good_client))
        ffmpeg = ffmpeg_binary()
        if ffmpeg:
            opts["ffmpeg_location"] = ffmpeg
        elif log:
            log("aviso: ffmpeg nao encontrado (merge/convert podem falhar)")
        return opts

    @staticmethod
    def _final_file(dest: Path, mode: str) -> Path:
        candidates = [
            p for p in dest.iterdir()
            if p.is_file() and not p.name.lower().endswith(IGNORE_SUFFIXES)
        ]
        if mode == "audio":
            preferred = [p for p in candidates if p.suffix.lower() in AUDIO_EXTS]
            if preferred:
                candidates = preferred
        else:
            preferred = [p for p in candidates if p.suffix.lower() in VIDEO_EXTS]
            if preferred:
                candidates = preferred
        if not candidates:
            raise EngineError("Download terminou sem gerar arquivo.")
        return max(candidates, key=lambda p: p.stat().st_size)

    @staticmethod
    def _heights(info: dict[str, Any]) -> list[int]:
        """Alturas (em pixels) realmente disponiveis no link."""
        found = {int(f.get("height") or 0) for f in (info.get("formats") or []) if f.get("height")}
        if info.get("height"):
            found.add(int(info["height"]))
        return sorted((h for h in found if h > 0), reverse=True)

    @staticmethod
    def _info_to_media(info: dict[str, Any], url: str, mode: str) -> MediaInfo:
        quality = ""
        if mode == "audio":
            quality = "MP3 192k"
        elif info.get("height"):
            fps = int(info.get("fps") or 0)
            quality = f"{info['height']}p" + (f"{fps}" if fps else "")
        return MediaInfo(
            title=info.get("title") or info.get("id") or "video",
            uploader=info.get("uploader") or info.get("channel") or "",
            duration=float(info.get("duration") or 0),
            thumbnail=info.get("thumbnail") or "",
            ext=info.get("ext") or "",
            filesize=int(info.get("filesize") or info.get("filesize_approx") or 0),
            quality=quality,
            source_url=url,
            extra={
                "id": info.get("id"),
                "webpage_url": info.get("webpage_url"),
                "heights": YtDlpEngine._heights(info),
            },
        )

    # ---------- API ----------
    def _probe_once(self, url: str, client: str, logger: Any = None, extra: str = "") -> dict[str, Any]:
        import yt_dlp

        opts: dict[str, Any] = {
            "quiet": logger is None,
            "no_warnings": logger is None,
            "noplaylist": True,
            "skip_download": True,
            "socket_timeout": 30,
            "http_headers": {"User-Agent": self.settings.user_agent},
        }
        if logger is not None:
            opts["logger"] = logger
            opts["verbose"] = True
        cookie_file = self._cookies_file()
        if cookie_file:
            opts["cookiefile"] = cookie_file
        proxy_url = self._proxy()
        if proxy_url:
            opts["proxy"] = proxy_url
        ea: dict[str, list[str]] = {}
        if client:
            ea["player_client"] = [client]
        for part in (extra or "").split(";"):
            part = part.strip()
            if "=" in part:
                key, _, val = part.partition("=")
                key, val = key.strip(), val.strip()
                if key == "source_address" and val in ("0.0.0.0", "::"):
                    opts["source_address"] = val
                    continue
                ea.setdefault(key, []).extend(v.strip() for v in val.split(",") if v.strip())
        if ea:
            opts["extractor_args"] = {"youtube": ea}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        return info or {}

    def probe(self, url: str) -> MediaInfo:
        if not self.available():
            raise EngineError("yt-dlp nao instalado.")

        errors: list[str] = []
        started = time.monotonic()
        for client in self._clients():
            # so gasta tempo em mais um cliente se o erro anterior for transitorio
            if errors and time.monotonic() - started > PROBE_BUDGET_S:
                break
            try:
                info = self._probe_once(url, client)
            except Exception as exc:
                message = str(exc)
                errors.append(message)
                if not self._retryable(message):
                    raise EngineError(friendly_error(message)) from exc
                continue
            YtDlpEngine._good_client = client
            YtDlpEngine._youtube_blocked_until = 0.0
            return self._info_to_media(info, url, "max")

        if errors and is_youtube_url(url):
            YtDlpEngine.mark_youtube_blocked()
        raise EngineError(friendly_error(errors[-1] if errors else "falha ao analisar o link"))

    def download(
        self,
        url: str,
        dest_dir: Path,
        mode: str = "max",
        progress: ProgressCb | None = None,
        log: LogCb | None = None,
    ) -> DownloadResult:
        if not self.available():
            raise EngineError("yt-dlp nao instalado.")
        import yt_dlp

        dest_dir.mkdir(parents=True, exist_ok=True)

        info = None
        for attempt in range(2):
            try:
                with yt_dlp.YoutubeDL(self._opts(dest_dir, mode, progress, log)) as ydl:
                    info = ydl.extract_info(url, download=True)
                break
            except Exception as exc:
                message = str(exc)
                transient = any(
                    marker in message
                    for marker in ("403", "HTTP Error", "Too Many Requests", "timed out")
                )
                if attempt == 0 and transient:
                    if log:
                        log(f"requisicao recusada pelo host ({message[:80]}); tentando de novo em 3s")
                    time.sleep(3)
                    continue
                if is_youtube_url(url) and self._retryable(message):
                    YtDlpEngine.mark_youtube_blocked()
                raise EngineError(friendly_error(message)) from exc

        if not info:
            raise EngineError("Sem informacoes do video.")
        YtDlpEngine._youtube_blocked_until = 0.0
        duration = float(info.get("duration") or 0)
        if duration and duration > self.settings.max_duration_s:
            raise EngineError(
                f"Video muito longo ({duration / 60:.1f} min), limite e "
                f"{self.settings.max_duration_s / 60:.0f} min."
            )

        final = self._final_file(dest_dir, mode)
        if mode == "audio" and final.suffix.lower() != ".mp3":
            if log:
                log("convertendo para MP3 192k")
            final = to_mp3(final)
        media = self._info_to_media(info, url, mode)
        media.filesize = final.stat().st_size
        media.ext = final.suffix.lstrip(".")
        if progress:
            progress(100.0, "", "", "pronto")
        return DownloadResult(path=final, info=media, engine=self.name, quality=media.quality)