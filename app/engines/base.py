"""Contrato dos motores de download."""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ProgressCb = Callable[[float, str, str, str], None]  # pct, speed, eta, phase
LogCb = Callable[[str], None]


class EngineError(RuntimeError):
    """Falha do motor (vai para o proximo motor da cadeia)."""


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