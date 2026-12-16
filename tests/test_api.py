from fastapi.testclient import TestClient

from app.engines.base import MediaInfo
from app.main import app, jobs


client = TestClient(app)


class FakeEngine:
    name = "yt-dlp"
    label = "yt-dlp (multiplataforma)"

    def probe(self, url: str) -> MediaInfo:
        return MediaInfo(
            title="Video de teste",
            uploader="Canal de teste",
            extra={"heights": [1080, 720, 480]},
        )

    def download(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("o teste nao deve baixar")


def test_health():
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_engines_endpoint():
    r = client.get("/api/engines")
    assert r.status_code == 200
    data = r.json()
    assert any(e["name"] == "yt-dlp" for e in data["engines"])
    assert "max" in data["modes"]
    assert any(t["label"] == "4K" for t in data["tiers"])


def test_index_served():
    r = client.get("/")
    assert r.status_code == 200
    assert "DESKMID" in r.text
    assert "Analisar" in r.text


def test_reject_non_http_url():
    r = client.post("/api/jobs", json={"url": "file:///etc/passwd"})
    assert r.status_code == 400


def test_reject_short_url():
    r = client.post("/api/jobs", json={"url": "abc"})
    assert r.status_code == 422


def test_create_job_requires_secret_key(monkeypatch):
    monkeypatch.setattr("app.main.executor.submit", lambda *a, **k: None)
    r = client.post("/api/jobs", json={"url": "https://www.youtube.com/watch?v=jNQXAC9IVRw"})
    assert r.status_code == 202
    job_id = r.json()["id"]
    key = r.json()["key"]
    assert r.json()["domain"] == "youtube.com"

    # sem chave (ou com chave errada) nao revela nada
    assert client.get(f"/api/jobs/{job_id}").status_code == 404
    assert client.get(f"/api/jobs/{job_id}?k=errada").status_code == 404

    got = client.get(f"/api/jobs/{job_id}?k={key}")
    assert got.status_code == 200
    assert got.json()["status"] in {"queued", "running"}
    assert "key" not in got.json()

    assert client.delete(f"/api/jobs/{job_id}?k={key}").status_code == 200
    assert client.get(f"/api/jobs/{job_id}?k={key}").status_code == 404


def test_no_public_listing():
    # downloads recentes nao ficam visiveis para ninguem (rota de listagem removida)
    r = client.get("/api/jobs")
    assert r.status_code in {404, 405}
    assert "jobs" not in r.text


def test_purge_removes_job_and_file(monkeypatch):
    monkeypatch.setattr("app.main.executor.submit", lambda *a, **k: None)
    r = client.post("/api/jobs", json={"url": "https://example.com/video.mp4"})
    if r.status_code != 202:
        assert r.status_code in {400, 429}
        return
    job_id, key = r.json()["id"], r.json()["key"]
    assert client.post(f"/api/jobs/{job_id}/purge?k={key}").status_code == 200
    assert client.get(f"/api/jobs/{job_id}?k={key}").status_code == 404


def test_file_not_ready(monkeypatch):
    monkeypatch.setattr("app.main.executor.submit", lambda *a, **k: None)
    r = client.post("/api/jobs", json={"url": "https://example.com/video.mp4"})
    if r.status_code == 202:
        job_id, key = r.json()["id"], r.json()["key"]
        assert client.get(f"/api/jobs/{job_id}/file?k={key}").status_code in {409, 404, 410}
        assert client.get(f"/api/jobs/{job_id}/file").status_code == 404
    else:
        assert r.status_code in {400, 429}


def test_analyze_lists_available_qualities(monkeypatch):
    monkeypatch.setattr("app.main.build_chain", lambda url, settings: [FakeEngine()])
    r = client.post("/api/analyze", json={"url": "https://www.youtube.com/watch?v=jNQXAC9IVRw"})
    assert r.status_code == 200
    data = r.json()
    labels = {q["label"]: q["available"] for q in data["qualities"]}
    assert labels["FULLHD"] is True
    assert labels["HD"] is True
    assert labels["480p"] is True
    assert labels["4K"] is False
    assert labels["2K"] is False
    assert data["audio"]["available"] is True
    assert data["title"] == "Video de teste"


def test_analyze_rejects_bad_url():
    r = client.post("/api/analyze", json={"url": "file:///etc/passwd"})
    assert r.status_code == 400
