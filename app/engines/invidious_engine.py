"""Motor Invidious: fallback publico do YouTube quando o yt-dlp e bloqueado no servidor.

O yt-dlp fala direto com a API do YouTube; em IP de datacenter (Render) o YouTube
responde 403/429 e o yt-dlp nao consegue extrair nada. Este motor usa uma instancia
publica do Invidious como ponte: a API devolve os formatos (ate 4K) e as URLs ja
apontam para a propria instancia (local=true), entao o download tambem sai por ela.
"""
from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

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
from .errors import friendly_error

# Instancias publicas com API habilitada (sobrescreve com INVIDIOUS_URLS=url1,url2).
DEFAULT_INSTANCES = (
    "https://yt.chocolatemoo53.com",
    "https://yewtu.be",
    "https://invidious.snopyta.org",
    "https://invidious.privacy.com.de",
    "https://invidious.lunar.icu",
    "https://invidious.fdn.fr",
    "https://invidious.projectsegfau.lt",
    "https://invidious.tiekoetter.com",
    "https://invidious.kavin.rocks",
    "https://invidious.perennialte.ch",
)

MODE_HEIGHTS = {"2160": 2160, "1440": 1440, "1080": 1080, "720": 720, "480": 480}
ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def video_id(url: str) -> str:
    """Extrai o ID de 11 caracteres de um link do YouTube (watch, shorts, youtu.be...)."""
    try:
        parsed = urlparse(url or "")
    except Exception:
        return ""
    host = (parsed.netloc or "").lower()
    if host.endswith("youtu.be"):
        vid = parsed.path.strip("/").split("/")[0]
        return vid if ID_RE.fullmatch(vid or "") else ""
    if "youtube" not in host:
        return ""
    path = parsed.path or ""
    if path in ("/watch", "/watch/"):
        vid = (parse_qs(parsed.query).get("v") or [""])[0]
    else:
        parts = [p for p in path.split("/") if p]
        vid = parts[1] if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live", "v"} else ""
    return vid if ID_RE.fullmatch(vid or "") else ""


def _num(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _height_of(fmt: dict[str, Any]) -> int:
    label = str(fmt.get("qualityLabel") or fmt.get("resolution") or "")
    m = re.search(r"(\d{3,4})p", label)
    if m:
        return int(m.group(1))
    m = re.search(r"x(\d{3,4})", label)
    return int(m.group(1)) if m else 0


def split_formats(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Separa os formatos do Invidious em video-only, audio-only e muxed (com audio)."""
    video: list[dict[str, Any]] = []
    audio: list[dict[str, Any]] = []
    muxed: list[dict[str, Any]] = []
    for fmt in data.get("adaptiveFormats") or []:
        if not isinstance(fmt, dict) or not fmt.get("url"):
            continue
        mime = str(fmt.get("type") or "")
        if mime.startswith("video/"):
            height = _height_of(fmt)
            if height:
                video.append(dict(fmt, height=height))
        elif mime.startswith("audio/"):
            audio.append(dict(fmt))
    for fmt in data.get("formatStreams") or []:
        if not isinstance(fmt, dict) or not fmt.get("url"):
            continue
        if str(fmt.get("type") or "").startswith("video/"):
            muxed.append(dict(fmt, height=_height_of(fmt)))
    return {"video": video, "audio": audio, "muxed": muxed}


def _video_rank(fmt: dict[str, Any]) -> tuple[int, int, int]:
    """Prefere mp4/H.264 (toca em qualquer aparelho), depois mp4/AV1, depois webm."""
    mime = str(fmt.get("type") or "")
    codec = mime.split("codecs=")[-1].strip('"') if "codecs=" in mime else ""
    if mime.startswith("video/mp4") and codec.startswith("avc1"):
        kind = 5
    elif mime.startswith("video/mp4") and codec.startswith("av01"):
        kind = 4
    elif mime.startswith("video/mp4"):
        kind = 3
    elif "vp9" in codec or "vp09" in codec:
        kind = 2
    else:
        kind = 1
    return (kind, _num(fmt.get("bitrate")), -_num(fmt.get("clen")))


def pick_video(formats: dict[str, list[dict[str, Any]]], mode: str) -> dict[str, dict[str, Any]]:
    """Escolhe o video (maior altura permitida) e o audio compativel.

    Devolve {"video": fmt, "audio": fmt} ou {"muxed": fmt} quando nao ha DASH.
    """
    limit = MODE_HEIGHTS.get(mode, 0)
    videos = [f for f in formats.get("video") or [] if not limit or _height_of(f) <= limit]
    muxed = [f for f in formats.get("muxed") or [] if not limit or _height_of(f) <= limit]

    if not videos:
        if muxed:
            return {"muxed": max(muxed, key=lambda f: (_height_of(f), _video_rank(f)))}
        raise EngineError("Nenhum formato de video disponivel nesse link.")

    top = max(_height_of(f) for f in videos)
    video = max((f for f in videos if _height_of(f) == top), key=_video_rank)
    want_mp4 = str(video.get("type") or "").startswith("video/mp4")

    audios = formats.get("audio") or []
    if not audios:
        if muxed:
            return {"muxed": max(muxed, key=lambda f: (_height_of(f), _video_rank(f)))}
        raise EngineError("Sem faixa de audio disponivel nesse link.")

    def audio_rank(fmt: dict[str, Any]) -> tuple[int, int]:
        is_mp4a = str(fmt.get("type") or "").startswith("audio/mp4")
        return (1 if is_mp4a == want_mp4 else 0, _num(fmt.get("bitrate")))

    audio = max(audios, key=audio_rank)
    return {"video": video, "audio": audio}


def pick_audio(formats: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Melhor faixa de audio-only (ou o muxed de maior altura como ultimo recurso)."""
    audios = formats.get("audio") or []
    if audios:
        def rank(fmt: dict[str, Any]) -> tuple[int, int]:
            is_mp4a = str(fmt.get("type") or "").startswith("audio/mp4")
            return (_num(fmt.get("bitrate")), 1 if is_mp4a else 0)

        return max(audios, key=rank)
    muxed = formats.get("muxed") or []
    if muxed:
        return max(muxed, key=lambda f: (_height_of(f), _num(f.get("bitrate"))))
    raise EngineError("Sem faixa de audio disponivel nesse link.")


def _ext_of(fmt: dict[str, Any]) -> str:
    mime = str(fmt.get("type") or "")
    if mime.startswith("audio/mp4"):
        return "m4a"
    if mime.startswith("audio/webm"):
        return "webm"
    if mime.startswith("video/mp4"):
        return "mp4"
    if mime.startswith("video/webm"):
        return "webm"
    return "bin"


class InvidiousEngine(Engine):
    name = "invidious"
    label = "Invidious (espelho publico do YouTube)"

    def available(self) -> bool:
        return True

    def _instances(self) -> list[str]:
        raw = (getattr(self.settings, "invidious_urls", "") or "").strip()
        items = [u.strip().rstrip("/") for u in raw.split(",") if u.strip()]
        return items or list(DEFAULT_INSTANCES)

    def supports(self, url: str) -> bool:
        return bool(video_id(url))

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.settings.user_agent,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        }

    def _api(self, vid: str) -> tuple[dict[str, Any], str]:
        """Metadados do video via Invidious, com URLs de download ja proxiadas (local=true)."""
        last_net = ""
        last_api = ""
        for base in self._instances():
            try:
                resp = httpx.get(
                    f"{base}/api/v1/videos/{vid}",
                    params={"local": "true"},
                    headers=self._headers(),
                    timeout=httpx.Timeout(25.0, connect=10.0),
                    follow_redirects=True,
                )
            except Exception as exc:  # noqa: BLE001
                last_net = f"{base}: {str(exc)[:120]}"
                continue
            if resp.status_code != 200:
                last_net = f"{base}: HTTP {resp.status_code}"
                continue
            try:
                data = resp.json()
            except Exception:  # noqa: BLE001
                last_net = f"{base}: resposta invalida"
                continue
            if not isinstance(data, dict) or not data.get("title"):
                last_api = str((data or {}).get("error") if isinstance(data, dict) else "") or "resposta vazia"
                continue
            return data, base
        if last_api:
            raise EngineError(friendly_error(last_api))
        raise EngineError(
            "O espelho publico do YouTube (Invidious) nao respondeu agora. Tente de novo em instantes."
        )

    @staticmethod
    def _thumbnail(data: dict[str, Any], vid: str) -> str:
        thumbs = [
            t for t in (data.get("videoThumbnails") or [])
            if isinstance(t, dict) and t.get("url")
        ]
        if thumbs:
            return str(max(thumbs, key=lambda t: _num(t.get("width"))).get("url"))
        return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"

    @staticmethod
    def _heights(formats: dict[str, list[dict[str, Any]]]) -> list[int]:
        found = {_height_of(f) for f in (formats.get("video") or [])}
        found |= {_height_of(f) for f in (formats.get("muxed") or [])}
        return sorted((h for h in found if h > 0), reverse=True)

    def _meta(self, data: dict[str, Any], vid: str, url: str) -> dict[str, Any]:
        return {
            "title": str(data.get("title") or vid),
            "uploader": str(data.get("author") or ""),
            "duration": float(data.get("lengthSeconds") or 0),
            "thumbnail": self._thumbnail(data, vid),
            "source_url": url,
        }

    def probe(self, url: str) -> MediaInfo:
        vid = video_id(url)
        if not vid:
            raise EngineError("Link do YouTube invalido.")
        data, base = self._api(vid)
        formats = split_formats(data)
        heights = self._heights(formats)
        if not heights and data.get("liveNow"):
            raise EngineError("Transmissoes ao vivo nao sao suportadas.")
        return MediaInfo(
            **self._meta(data, vid, url),
            ext="mp4",
            quality=f"{heights[0]}p" if heights else "",
            extra={"id": vid, "heights": heights, "instance": base},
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
        headers = self._headers()
        timeout = httpx.Timeout(30.0, connect=10.0, read=180.0)
        try:
            with httpx.stream(
                "GET", stream_url, headers=headers, timeout=timeout, follow_redirects=True
            ) as resp:
                if resp.status_code != 200:
                    raise EngineError(f"HTTP {resp.status_code}")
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
    def _merge(video: Path, audio: Path, dest: Path, faststart: bool) -> None:
        ffmpeg = ffmpeg_binary()
        if not ffmpeg:
            raise EngineError("ffmpeg nao encontrado: nao foi possivel juntar video e audio.")
        cmd = [
            ffmpeg, "-y", "-loglevel", "error",
            "-i", str(video), "-i", str(audio),
            "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
        ]
        if faststart:
            cmd += ["-movflags", "+faststart"]
        cmd.append(str(dest))
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True)
        except Exception as exc:  # noqa: BLE001
            raise EngineError(f"falha ao juntar video e audio: {str(exc)[:120]}") from exc
        if proc.returncode != 0 or not dest.is_file() or dest.stat().st_size == 0:
            detail = (proc.stderr or "").strip()[-160:] or "ffmpeg"
            raise EngineError("falha ao juntar video e audio: " + detail)

    def download(
        self,
        url: str,
        dest_dir: Path,
        mode: str = "max",
        progress: ProgressCb | None = None,
        log: LogCb | None = None,
    ) -> DownloadResult:
        vid = video_id(url)
        if not vid:
            raise EngineError("Link do YouTube invalido.")
        dest_dir.mkdir(parents=True, exist_ok=True)
        data, base = self._api(vid)
        if log:
            log(f"invidious: metadados via {base}")
        duration = float(data.get("lengthSeconds") or 0)
        if duration and duration > self.settings.max_duration_s:
            raise EngineError(
                f"Video muito longo ({duration / 60:.1f} min), limite e "
                f"{self.settings.max_duration_s / 60:.0f} min."
            )
        formats = split_formats(data)
        meta = self._meta(data, vid, url)

        if mode == "audio":
            audio = pick_audio(formats)
            if str(audio.get("type") or "").startswith("video/"):
                # muxed: baixa o arquivo inteiro e extrai so o audio
                raw = dest_dir / f"{vid}.{_ext_of(audio)}"
            else:
                raw = dest_dir / f"{vid}.{_ext_of(audio)}"
            self._fetch(
                audio["url"], raw, 0.0, 88.0, progress, "baixando audio",
                expected=_num(audio.get("clen")) or _num(audio.get("size")),
            )
            if progress:
                progress(94.0, "", "", "convertendo para MP3")
            if log:
                log("convertendo para MP3 192k")
            final = to_mp3(raw)
            media = MediaInfo(**meta, ext="mp3", quality="MP3 192k", filesize=final.stat().st_size)
            if progress:
                progress(100.0, "", "", "pronto")
            return DownloadResult(path=final, info=media, engine=self.name, quality="MP3 192k")

        picked = pick_video(formats, mode)
        if "muxed" in picked:
            fmt = picked["muxed"]
            final = dest_dir / f"{vid}.{_ext_of(fmt)}"
            self._fetch(
                fmt["url"], final, 0.0, 99.0, progress, "baixando",
                expected=_num(fmt.get("clen")) or _num(fmt.get("size")),
            )
            quality = f"{_height_of(fmt)}p" if _height_of(fmt) else ""
        else:
            vfmt, afmt = picked["video"], picked["audio"]
            vext, aext = _ext_of(vfmt), _ext_of(afmt)
            vpath = dest_dir / f"{vid}.video.{vext}"
            apath = dest_dir / f"{vid}.audio.{aext}"
            self._fetch(
                vfmt["url"], vpath, 0.0, 80.0, progress, "baixando video",
                expected=_num(vfmt.get("clen")) or _num(vfmt.get("size")),
            )
            self._fetch(
                afmt["url"], apath, 80.0, 93.0, progress, "baixando audio",
                expected=_num(afmt.get("clen")) or _num(afmt.get("size")),
            )
            if progress:
                progress(95.0, "", "", "finalizando")
            if vext == "mp4" and aext == "m4a":
                out_ext = "mp4"
            elif vext == "webm" and aext == "webm":
                out_ext = "webm"
            else:
                out_ext = "mkv"
            final = dest_dir / f"{vid}.{out_ext}"
            self._merge(vpath, apath, final, faststart=(out_ext == "mp4"))
            quality = f"{_height_of(vfmt)}p"

        media = MediaInfo(
            **meta,
            ext=final.suffix.lstrip("."),
            quality=quality,
            filesize=final.stat().st_size,
        )
        if progress:
            progress(100.0, "", "", "pronto")
        return DownloadResult(path=final, info=media, engine=self.name, quality=quality)
