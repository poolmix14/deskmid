import pytest

from app.config import settings
from app.engines import BrowserEngine, InstagramEngine, YtDlpEngine, build_chain, describe_engines
from app.engines.errors import friendly_error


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
    assert {e["name"] for e in described} == {"yt-dlp", "browser-instagram", "browser-fdownloader"}


def test_instagram_engine_supports_instagram():
    engine = InstagramEngine(settings)
    assert engine.supports("https://www.instagram.com/p/Dg745GERLp5/") is True
    assert engine.supports("https://www.youtube.com/watch?v=abc") is False


def test_chain_for_instagram_has_browser_fallback():
    chain = build_chain("https://www.instagram.com/p/Dg745GERLp5/", settings)
    assert [e.name for e in chain][:2] == ["yt-dlp", "browser-instagram"]


def test_instagram_shortcode_invalido():
    engine = InstagramEngine(settings)
    with pytest.raises(Exception) as exc:
        engine._shortcode("https://www.instagram.com/p/DhBCX2sUVX/")
    assert "11" in str(exc.value)


def test_instagram_share_link_e_resolvido(monkeypatch):
    engine = InstagramEngine(settings)
    chamadas = []
    monkeypatch.setattr(
        InstagramEngine, "_resolve_code", lambda self, url: chamadas.append(url) or "DhGVIcogp5O"
    )
    assert engine._shortcode("https://www.instagram.com/share/BAxyz123") == "DhGVIcogp5O"
    assert chamadas and chamadas[0].endswith("/share/BAxyz123")
    chamadas.clear()
    with pytest.raises(Exception):
        engine._shortcode("https://www.instagram.com/missionaria.geovanne/")
    assert chamadas == []


def test_no_player_url_eh_erro_transitorio():
    msg = "ERROR: [youtube] jNQXAC9IVRw: No player URL available; please report this issue"
    assert YtDlpEngine._retryable(msg) is True
    assert YtDlpEngine._retryable("ERROR: [youtube] x: Video unavailable") is False


def test_erros_amigaveis_em_portugues():
    erro = friendly_error(
        "ERROR: [Instagram] DhBCX2sUVX: Instagram sent an empty media response. "
        "Check if this post is accessible in your browser without being logged-in."
    )
    assert "Instagram" in erro
    assert "empty media response" not in erro
    assert "Check if" not in erro

    assert "foto" in friendly_error("ERROR: [Instagram] X: There is no video in this post")
    assert "privado" in friendly_error("ERROR: [Instagram] X: This post is private")
    assert "YouTube" in friendly_error("ERROR: Failed to extract any player response")
    assert "403" in friendly_error("HTTP Error 403: Forbidden")
    assert "404" in friendly_error("HTTP Error 404: Not Found")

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

