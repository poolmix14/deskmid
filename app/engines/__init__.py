"""Registro e selecao de motores de download."""
from __future__ import annotations

from .base import DownloadResult, Engine, EngineError, MediaInfo
from .browser_engine import BrowserEngine
from .instagram_engine import InstagramEngine
from .ytdlp_engine import YtDlpEngine

__all__ = [
    "Engine",
    "EngineError",
    "DownloadResult",
    "MediaInfo",
    "YtDlpEngine",
    "BrowserEngine",
    "InstagramEngine",
    "build_chain",
    "describe_engines",
]


def build_chain(url: str, settings) -> list[Engine]:
    """Ordem de tentativa dos motores para a URL informada."""
    chain: list[Engine] = []
    ytdlp = YtDlpEngine(settings)
    if ytdlp.available():
        chain.append(ytdlp)

    instagram = InstagramEngine(settings)
    if instagram.available() and instagram.supports(url):
        chain.append(instagram)

    browser = BrowserEngine(settings)
    if browser.available() and browser.supports(url):
        chain.append(browser)

    return chain


def describe_engines(settings) -> list[dict]:
    ytdlp = YtDlpEngine(settings)
    instagram = InstagramEngine(settings)
    browser = BrowserEngine(settings)
    return [
        {
            "name": ytdlp.name,
            "label": ytdlp.label,
            "available": ytdlp.available(),
            "sites": "YouTube, Instagram, TikTok, Twitter/X, Reddit, Vimeo, SoundCloud e +1000",
        },
        {
            "name": instagram.name,
            "label": instagram.label,
            "available": instagram.available(),
            "sites": "Instagram (posts e reels publicos, sem login)",
        },
        {
            "name": browser.name,
            "label": browser.label,
            "available": browser.available(),
            "sites": "Facebook (reels e videos publicos, sem login)",
        },
    ]