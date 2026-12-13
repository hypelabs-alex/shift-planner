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


def test_head_requests_work():
    # Link checkers and uptime monitors often send HEAD; it must not return 405.
    assert client.head("/").status_code == 200
    assert client.head("/healthz").status_code == 200
