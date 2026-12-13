from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_index_serves_page():
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "fair weekly schedule" in r.text


def test_healthz():
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"ok": True}
