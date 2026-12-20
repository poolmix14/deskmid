import pytest

from app.config import settings
from app.engines import BrowserEngine, InstagramEngine, YtDlpEngine, build_chain, describe_engines
from app.engines.errors import friendly_error


@pytest.fixture(autouse=True)
def _reset_youtube_block():
    YtDlpEngine._youtube_blocked_until = 0.0
    yield
    YtDlpEngine._youtube_blocked_until = 0.0


@pytest.fixture(autouse=True)
def _reset_tiktok_cache():
    from app.engines import tiktok_engine as _tiktok_mod

    _tiktok_mod._CACHE.clear()
    yield
    _tiktok_mod._CACHE.clear()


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
    assert {e["name"] for e in described} == {
        "yt-dlp", "invidious", "tiktok", "browser-instagram", "browser-fdownloader"
    }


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

def test_invidious_video_id():
    from app.engines.invidious_engine import video_id

    assert video_id("https://www.youtube.com/watch?v=jNQXAC9IVRw") == "jNQXAC9IVRw"
    assert video_id("https://youtu.be/dQw4w9WgXcQ?t=1") == "dQw4w9WgXcQ"
    assert video_id("https://www.youtube.com/shorts/abcdefghijk") == "abcdefghijk"
    assert video_id("https://www.youtube.com/live/abcdefghijk") == "abcdefghijk"
    assert video_id("https://www.instagram.com/reel/DhGVIcogp5O/") == ""
    assert video_id("https://www.youtube.com/watch?v=curto") == ""


def test_invidious_escolhe_formatos():
    from app.engines.invidious_engine import pick_audio, pick_video, split_formats

    data = {
        "adaptiveFormats": [
            {"itag": 401, "type": 'video/mp4; codecs="av01.0.12M.08"', "qualityLabel": "2160p", "bitrate": "17400774", "clen": "240334643", "url": "u401"},
            {"itag": 137, "type": 'video/mp4; codecs="avc1.640028"', "qualityLabel": "1080p", "bitrate": "4334157", "clen": "80911999", "url": "u137"},
            {"itag": 136, "type": 'video/mp4; codecs="avc1.4D401F"', "qualityLabel": "720p", "bitrate": "1058310", "clen": "26455880", "url": "u136"},
            {"itag": 247, "type": 'video/webm; codecs="vp9"', "qualityLabel": "720p", "bitrate": "867871", "clen": "17686717", "url": "u247"},
            {"itag": 140, "type": 'audio/mp4; codecs="mp4a.40.2"', "bitrate": "130677", "clen": "3449447", "url": "a140"},
            {"itag": 251, "type": 'audio/webm; codecs="opus"', "bitrate": "136544", "clen": "3433755", "url": "a251"},
        ],
        "formatStreams": [
            {"itag": 18, "type": 'video/mp4; codecs="avc1.42001E, mp4a.40.2"', "qualityLabel": "360p", "url": "m18"}
        ],
    }
    fmts = split_formats(data)
    assert len(fmts["video"]) == 4 and len(fmts["audio"]) == 2 and len(fmts["muxed"]) == 1
    best = pick_video(fmts, "max")
    assert best["video"]["itag"] == 401 and best["audio"]["itag"] == 140
    assert pick_video(fmts, "1080")["video"]["itag"] == 137
    h720 = pick_video(fmts, "720")
    assert h720["video"]["itag"] == 136 and h720["audio"]["itag"] == 140
    low = pick_video(fmts, "480")
    assert "muxed" in low and low["muxed"]["itag"] == 18
    assert pick_audio(fmts)["itag"] == 251
    assert pick_audio({"audio": [], "muxed": fmts["muxed"]})["itag"] == 18


def test_invidious_entra_na_cadeia_do_youtube(monkeypatch):
    import time

    from app.engines import InvidiousEngine

    monkeypatch.setattr(YtDlpEngine, "_youtube_blocked_until", 0.0)
    chain = build_chain("https://www.youtube.com/watch?v=jNQXAC9IVRw", settings)
    assert [e.name for e in chain] == ["yt-dlp", "invidious"]

    monkeypatch.setattr(YtDlpEngine, "_youtube_blocked_until", time.time() + 600)
    chain = build_chain("https://www.youtube.com/watch?v=jNQXAC9IVRw", settings)
    assert [e.name for e in chain] == ["invidious", "yt-dlp"]
    assert isinstance(chain[0], InvidiousEngine)


def test_invidious_nao_entra_para_outros_sites():
    chain = build_chain("https://x.com/user/status/123456", settings)
    assert [e.name for e in chain] == ["yt-dlp"]


def test_tiktok_engine_supports_e_vai_primeiro():
    from app.engines import TikTokEngine

    engine = TikTokEngine(settings)
    assert engine.supports("https://www.tiktok.com/@levantao.dedo.ai/video/7719236983674965300")
    assert engine.supports("https://vm.tiktok.com/ZMabcdef/") is True
    assert engine.supports("https://www.youtube.com/watch?v=abc") is False
    chain = build_chain("https://www.tiktok.com/@levantao.dedo.ai/video/7719236983674965300", settings)
    assert [e.name for e in chain] == ["tiktok", "yt-dlp"]


def test_tiktok_parse_tikwm(monkeypatch):
    import httpx

    from app.engines.tiktok_engine import TikTokEngine

    payload = {
        "code": 0,
        "msg": "success",
        "data": {
            "id": "7719236983674965300",
            "title": "video teste",
            "duration": 86,
            "size": 5893853,
            "hd_size": 5893853,
            "cover": "https://cdn/cover.jpg",
            "play": "https://cdn/play.mp4",
            "hdplay": "https://cdn/hd.mp4",
            "music": "https://cdn/music.mp3",
            "author": {"unique_id": "levantao.dedo.ai", "nickname": "Caoimhin"},
            "images": None,
        },
    }

    class _Resp:
        status_code = 200

        def json(self):
            return payload

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None, **kwargs):
            assert "tikwm" in url
            assert params["hd"] == "1"
            return _Resp()

    from app.engines import tiktok_engine as tiktok_mod

    monkeypatch.setattr(tiktok_mod, "_http_client", lambda *a, **k: _Client())
    engine = TikTokEngine(settings)
    monkeypatch.setattr(engine, "_providers", lambda: ["https://www.tikwm.com"])
    info = engine._resolve("https://www.tiktok.com/@levantao.dedo.ai/video/7719236983674965300")
    assert info["title"] == "video teste"
    assert info["hd_url"] == "https://cdn/hd.mp4"
    assert info["sd_url"] == "https://cdn/play.mp4"
    assert info["heights"] == [1080, 720, 480]
    assert info["uploader"] == "levantao.dedo.ai"

    media = engine.probe("https://www.tiktok.com/@levantao.dedo.ai/video/7719236983674965300")
    assert media.extra["heights"] == [1080, 720, 480]


def test_tiktok_carrossel_de_fotos(tmp_path):
    from app.engines.tiktok_engine import TikTokEngine

    class _Resp:
        status_code = 200

        def json(self):
            return {"code": 0, "data": {"images": ["a", "b"], "title": "x"}}

    class _Client:
        def get(self, url, params=None, **kwargs):
            return _Resp()

    engine = TikTokEngine(settings)
    try:
        engine._tikwm("https://www.tikwm.com", "https://www.tiktok.com/@a/video/1", _Client())
        raise AssertionError("deveria falhar")
    except Exception as exc:  # noqa: BLE001
        assert "carrossel" in str(exc)


def test_tiktok_erro_amigavel():
    assert "TikTok" in friendly_error("You do not have permission to view this post. Log into an account")
    assert "TikTok" in friendly_error("Video not available, status code 10231;")
    assert "carrossel" in friendly_error("Este link e um carrossel de fotos do TikTok, nao um video.")
    limpo = friendly_error("Nao foi possivel ler este video do TikTok agora (www.tikwm.com: HTTP 403)")
    assert limpo.startswith("Não foi possível ler este vídeo do TikTok")
    assert "tikwm" not in limpo


def test_tiktok_relay_jina(monkeypatch):
    import json

    from app.engines import tiktok_engine as tiktok_mod
    from app.engines.tiktok_engine import TikTokEngine

    payload = {
        "code": 0,
        "msg": "success",
        "data": {
            "title": "via relay",
            "duration": 10,
            "play": "https://v19.tiktokcdn-us.com/play.mp4",
            "hdplay": "https://v19.tiktokcdn-us.com/hd.mp4",
            "author": {"unique_id": "u"},
            "images": None,
        },
    }

    class _Resp:
        status_code = 200
        text = "Title: \n\nURL Source: https://www.tikwm.com/\n\nMarkdown Content:\n" + json.dumps(payload)

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None, headers=None, **kwargs):
            assert url.startswith("https://r.jina.ai/https://www.tikwm.com/api/?url=")
            assert headers["x-return-format"] == "text"
            return _Resp()

    monkeypatch.setattr(tiktok_mod, "_http_client", lambda *a, **k: _Client())
    engine = TikTokEngine(settings)
    monkeypatch.setattr(engine, "_providers", lambda: ["https://r.jina.ai"])
    info = engine._resolve("https://www.tiktok.com/@a/video/7719236983674965300")
    assert info["title"] == "via relay"
    assert info["hd_url"] == "https://v19.tiktokcdn-us.com/hd.mp4"
    assert info["provider"] == "https://r.jina.ai"


def test_tiktok_relay_translate_goog(monkeypatch):
    import json

    from app.engines import tiktok_engine as tiktok_mod
    from app.engines.tiktok_engine import TikTokEngine

    payload = {
        "code": 0,
        "msg": "success",
        "data": {
            "title": "via google",
            "duration": 12,
            "play": "https://cdn/p.mp4",
            "hdplay": "https://cdn/h.mp4",
            "author": {"unique_id": "x"},
            "images": None,
        },
    }

    class _Resp:
        status_code = 200
        text = json.dumps(payload)

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None, **kwargs):
            assert url == "https://www-tikwm-com.translate.goog/api/"
            assert params["url"] == "https://www.tiktok.com/@a/video/7719236983674965300"
            assert params["hd"] == "1"
            assert params["_x_tr_tl"] == "en"
            return _Resp()

    monkeypatch.setattr(tiktok_mod, "_http_client", lambda *a, **k: _Client())
    engine = TikTokEngine(settings)
    monkeypatch.setattr(engine, "_providers", lambda: ["https://www-tikwm-com.translate.goog"])
    info = engine._resolve("https://www.tiktok.com/@a/video/7719236983674965300")
    assert info["title"] == "via google"
    assert info["hd_url"] == "https://cdn/h.mp4"
    assert info["provider"] == "https://www-tikwm-com.translate.goog"


def test_tiktok_providers_incluem_relay():
    from app.engines.tiktok_engine import TikTokEngine

    engine = TikTokEngine(settings)
    provs = engine._providers()
    assert provs[0] == "https://www.tikwm.com"
    assert "https://www-tikwm-com.translate.goog" in provs
    assert "https://tikwm-com.translate.goog" in provs
    assert "https://r.jina.ai" in provs


def test_tiktok_cache_resolve(monkeypatch):
    import json

    from app.engines import tiktok_engine as tiktok_mod
    from app.engines.tiktok_engine import TikTokEngine

    payload = {
        "code": 0,
        "data": {
            "title": "cache",
            "duration": 5,
            "play": "https://cdn/p.mp4",
            "hdplay": "https://cdn/h.mp4",
            "author": {"unique_id": "x"},
            "images": None,
        },
    }
    calls = {"n": 0}

    class _Resp:
        status_code = 200
        text = json.dumps(payload)

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None, **kwargs):
            calls["n"] += 1
            return _Resp()

    monkeypatch.setattr(tiktok_mod, "_http_client", lambda *a, **k: _Client())
    engine = TikTokEngine(settings)
    monkeypatch.setattr(engine, "_providers", lambda: ["https://www-tikwm-com.translate.goog"])
    url = "https://www.tiktok.com/@cache/video/7719236983674965399"
    engine.probe(url)
    engine.probe(url)
    assert calls["n"] == 1


def test_extract_json_de_texto_com_prefixo():
    from app.engines.tiktok_engine import _extract_json

    assert _extract_json('{"code": 0}') == {"code": 0}
    assert _extract_json('Title: x\nMarkdown Content:\n{"code":0,"data":{}}') == {"code": 0, "data": {}}
    assert _extract_json("") is None
    assert _extract_json("sem json aqui") is None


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

