import pytest

from app.config import settings
from app.engines import BrowserEngine, YtDlpEngine, build_chain, describe_engines


def test_ytdlp_available():
    assert YtDlpEngine(settings).available() is True


def test_browser_supports_facebook():
    engine = BrowserEngine(settings)
    assert engine.supports("https://www.facebook.com/watch?v=123") is True
    assert engine.supports("https://www.tiktok.com/@a/video/1") is False


def test_chain_starts_with_ytdlp():
    chain = build_chain("https://www.youtube.com/watch?v=abc", settings)
    assert chain and chain[0].name == "yt-dlp"


def test_describe_engines():
    described = describe_engines(settings)
    assert {e["name"] for e in described} == {"yt-dlp", "browser-fdownloader"}

def test_to_mp3_creates_mp3(tmp_path):
    import subprocess

    from app.engines.base import ffmpeg_binary, to_mp3

    ffmpeg = ffmpeg_binary()
    if not ffmpeg:
        pytest.skip("ffmpeg nao encontrado")

    import wave

    src = tmp_path / "som.wav"
    with wave.open(str(src), "w") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(8000)
        fh.writeframes(b"\x00\x00" * 800)

    out = to_mp3(src)
    assert out.suffix == ".mp3"
    assert out.is_file()
    assert out.stat().st_size > 0

