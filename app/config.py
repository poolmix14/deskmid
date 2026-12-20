"""Configuracoes do app via variaveis de ambiente."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "sim"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("APP_NAME", "DESKMID")
    version: str = "1.0.0"

    data_dir: str = os.getenv("DATA_DIR", "./data")
    max_duration_s: int = _int("MAX_DURATION_S", 3 * 60 * 60)
    max_file_mb: int = _int("MAX_FILE_MB", 2048)
    job_ttl_min: int = _int("JOB_TTL_MIN", 30)
    max_concurrent: int = _int("MAX_CONCURRENT", 2)
    rate_limit_per_min: int = _int("RATE_LIMIT_PER_MIN", 10)

    allow_origins: str = os.getenv("ALLOW_ORIGINS", "*")
    allow_private_ips: bool = _bool("ALLOW_PRIVATE_IPS", False)

    enable_browser_engine: bool = _bool("ENABLE_BROWSER_ENGINE", True)
    chromium_path: str = os.getenv("CHROMIUM_PATH", "")
    fdownloader_url: str = os.getenv("FDOWNLOADER_URL", "https://fdownloader.net/pt")
    fdownloader_wait_ms: int = _int("FDOWNLOADER_WAIT_MS", 90_000)

    cookies_file: str = os.getenv("COOKIES_FILE", "")
    cookies_text: str = os.getenv("COOKIES_TEXT", "")
    proxy_url: str = os.getenv("PROXY_URL", "")
    ytdlp_clients: str = os.getenv("YTDLP_CLIENTS", "")
    invidious_urls: str = os.getenv("INVIDIOUS_URLS", "")
    tiktok_providers: str = os.getenv("TIKTOK_PROVIDERS", "")
    debug_token: str = os.getenv("DEBUG_TOKEN", "deskmid-diag-2026")

    user_agent: str = os.getenv(
        "USER_AGENT",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36",
    )

    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir).resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def cookies_path(self) -> str:
        """Arquivo de cookies efetivo (env COOKIES_FILE ou o gravado em /data)."""
        explicit = (self.cookies_file or "").strip()
        if explicit and Path(explicit).is_file():
            return explicit
        fallback = Path(self.data_dir) / "cookies.txt"
        return str(fallback) if fallback.is_file() else ""

    @property
    def max_bytes(self) -> int:
        return self.max_file_mb * 1024 * 1024

    @property
    def origins(self) -> list[str]:
        raw = self.allow_origins.strip()
        if raw in {"", "*"}:
            return ["*"]
        return [o.strip() for o in raw.split(",") if o.strip()]


settings = Settings()