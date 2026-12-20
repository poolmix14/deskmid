"""Registro e selecao de motores de download."""
from __future__ import annotations

from .base import DownloadResult, Engine, EngineError, MediaInfo
from .browser_engine import BrowserEngine
from .instagram_engine import InstagramEngine
from .invidious_engine import InvidiousEngine
from .tiktok_engine import TikTokEngine
from .ytdlp_engine import YtDlpEngine

__all__ = [
    "Engine",
    "EngineError",
    "DownloadResult",
    "MediaInfo",
    "YtDlpEngine",
    "BrowserEngine",
    "InstagramEngine",
    "InvidiousEngine",
    "TikTokEngine",
    "build_chain",
    "describe_engines",
]


def build_chain(url: str, settings) -> list[Engine]:
    """Ordem de tentativa dos motores para a URL informada."""
    chain: list[Engine] = []
    ytdlp = YtDlpEngine(settings)
    invidious = InvidiousEngine(settings)
    tiktok = TikTokEngine(settings)
    yt_ok = ytdlp.available()
    inv_ok = invidious.available() and invidious.supports(url)
    # TikTok: a API web exige assinatura (msToken/X-Bogus); em datacenter o
    # yt-dlp leva "status code 10231". Os provedores publicos assinam por nos.
    if tiktok.available() and tiktok.supports(url):
        chain.append(tiktok)
    # YouTube bloqueado no IP do servidor: o espelho Invidious vai primeiro.
    inv_first = inv_ok and YtDlpEngine.youtube_blocked()
    if inv_first:
        chain.append(invidious)
        if yt_ok:
            chain.append(ytdlp)
    else:
        if yt_ok:
            chain.append(ytdlp)
        if inv_ok:
            chain.append(invidious)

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
    invidious = InvidiousEngine(settings)
    tiktok = TikTokEngine(settings)
    return [
        {
            "name": ytdlp.name,
            "label": ytdlp.label,
            "available": ytdlp.available(),
            "sites": "YouTube, Instagram, TikTok, Twitter/X, Reddit, Vimeo, SoundCloud e +1000",
        },
        {
            "name": invidious.name,
            "label": invidious.label,
            "available": invidious.available(),
            "sites": "YouTube (fallback quando o yt-dlp e bloqueado no servidor)",
        },
        {
            "name": tiktok.name,
            "label": tiktok.label,
            "available": tiktok.available(),
            "sites": "TikTok (videos publicos, provedores gratis sem login)",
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
