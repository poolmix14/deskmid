"""Contrato dos motores de download."""
from __future__ import annotations

import abc
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ProgressCb = Callable[[float, str, str, str], None]  # pct, speed, eta, phase
LogCb = Callable[[str], None]


class EngineError(RuntimeError):
    """Falha do motor (vai para o proximo motor da cadeia)."""


_FFMPEG_CACHE: str = ""


def _ffmpeg_candidates() -> list[str]:
    """Todos os ffmpeg encontrados na maquina (PATH, WinGet, pacotes)."""
    found: list[str] = []
    which = shutil.which("ffmpeg")
    if which:
        found.append(which)

    local = os.path.expandvars(r"%LOCALAPPDATA%")
    links = os.path.join(local, r"Microsoft\WinGet\Links\ffmpeg.exe")
    if os.path.isfile(links):
        found.append(links)

    packages = os.path.join(local, r"Microsoft\WinGet\Packages")
    if os.path.isdir(packages):
        for name in os.listdir(packages):
            if "ffmpeg" not in name.lower():
                continue
            root = os.path.join(packages, name)
            for dirpath, _dirs, files in os.walk(root):
                if "ffmpeg.exe" in files:
                    found.append(os.path.join(dirpath, "ffmpeg.exe"))
    return found


def _has_mp3_encoder(ffmpeg: str) -> bool:
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=25
        )
    except Exception:
        return False
    return "libmp3lame" in ((proc.stdout or "") + (proc.stderr or ""))


def ffmpeg_binary() -> str:
    """ffmpeg que tenha encoder MP3 (o do PATH pode ser build minimal)."""
    global _FFMPEG_CACHE
    if _FFMPEG_CACHE:
        return _FFMPEG_CACHE
    candidates = _ffmpeg_candidates()
    for candidate in candidates:
        if _has_mp3_encoder(candidate):
            _FFMPEG_CACHE = candidate
            return _FFMPEG_CACHE
    _FFMPEG_CACHE = candidates[0] if candidates else ""
    return _FFMPEG_CACHE


def to_mp3(src: Path) -> Path:
    """Garante um MP3 192k a partir de um arquivo de audio ou video."""
    ffmpeg = ffmpeg_binary()
    if not ffmpeg:
        raise EngineError("ffmpeg nao encontrado: nao foi possivel gerar o MP3.")
    dst = src.with_suffix(".mp3")
    last_error = ""
    for codec in ("libmp3lame", "libshine"):
        cmd = [
            ffmpeg, "-y", "-loglevel", "error", "-i", str(src),
            "-vn", "-acodec", codec, "-b:a", "192k", str(dst),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True)
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            continue
        if proc.returncode == 0 and dst.is_file() and dst.stat().st_size > 0:
            return dst
        last_error = (proc.stderr or "").strip()[-200:]
    raise EngineError("falha ao converter para MP3: " + last_error)


@dataclass
class MediaInfo:
    title: str = ""
    uploader: str = ""
    duration: float = 0.0
    thumbnail: str = ""
    ext: str = ""
    filesize: int = 0
    quality: str = ""
    source_url: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class DownloadResult:
    path: Path
    info: MediaInfo
    engine: str
    quality: str = ""


class Engine(abc.ABC):
    name: str = "engine"
    label: str = "Motor"

    def __init__(self, settings) -> None:
        self.settings = settings

    @abc.abstractmethod
    def available(self) -> bool:
        """O motor pode ser usado neste ambiente?"""

    def supports(self, url: str) -> bool:
        """O motor consegue tratar essa URL?"""
        return True

    def probe(self, url: str) -> MediaInfo:
        """Metadados do video (opcional)."""
        return MediaInfo(source_url=url)

    @abc.abstractmethod
    def download(
        self,
        url: str,
        dest_dir: Path,
        mode: str = "max",
        progress: ProgressCb | None = None,
        log: LogCb | None = None,
    ) -> DownloadResult:
        """Baixa o video e devolve o caminho final."""