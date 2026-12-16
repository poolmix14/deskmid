from fastapi.testclient import TestClient

from app.main import app, jobs


client = TestClient(app)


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


def test_index_served():
    r = client.get("/")
    assert r.status_code == 200
    assert "Video Downloader" in r.text


def test_reject_non_http_url():
    r = client.post("/api/jobs", json={"url": "file:///etc/passwd"})
    assert r.status_code == 400


def test_reject_short_url():
    r = client.post("/api/jobs", json={"url": "abc"})
    assert r.status_code == 422


def test_create_job_without_download(monkeypatch):
    # evita download real no teste
    monkeypatch.setattr("app.main.executor.submit", lambda *a, **k: None)
    r = client.post("/api/jobs", json={"url": "https://www.youtube.com/watch?v=jNQXAC9IVRw"})
    assert r.status_code == 202
    job_id = r.json()["id"]
    assert r.json()["domain"] == "youtube.com"

    got = client.get(f"/api/jobs/{job_id}")
    assert got.status_code == 200
    assert got.json()["status"] in {"queued", "running"}

    assert client.delete(f"/api/jobs/{job_id}").status_code == 200


def test_file_not_ready(monkeypatch):
    monkeypatch.setattr("app.main.executor.submit", lambda *a, **k: None)
    monkey = client.post("/api/jobs", json={"url": "https://example.com/video.mp4"})
    # pode passar pelo rate limit; tolerar 429
    if monkey.status_code == 202:
        job_id = monkey.json()["id"]
        assert client.get(f"/api/jobs/{job_id}/file").status_code in {409, 404, 410}
    else:
        assert monkey.status_code in {400, 429}