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


def test_outside_user_counter_in_head():
    html = client.get("/").text
    tag = '<script defer src="https://app.merryshipmas.com/u.js" data-project="shift-planner-5d4a71"></script>'
    assert tag in html
    assert html.index(tag) < html.index("</head>")


def test_font_is_self_hosted():
    response = client.get("/fonts/nunito-latin-wght-normal.woff2")
    assert response.status_code == 200
    assert response.content[:4] == b"wOF2"
    page = client.get("/").text
    assert "/fonts/nunito-latin-wght-normal.woff2" in page
    assert "fonts.googleapis" not in page and "fonts.gstatic" not in page


def test_page_never_injects_html():
    # User text (names, roles) must always go in as text, never as markup.
    page = client.get("/").text
    for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert risky not in page, risky


def test_keep_awake_only_on_render_and_until_its_date(monkeypatch):
    from app import main

    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    assert main.keep_awake_url() is None  # local runs and tests never ping
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://example.onrender.com/")
    monkeypatch.setattr(main, "KEEP_AWAKE_UNTIL", main.date(2999, 1, 1))
    assert main.keep_awake_url() == "https://example.onrender.com/healthz"
    monkeypatch.setenv("KEEP_AWAKE", "0")
    assert main.keep_awake_url() is None
    monkeypatch.delenv("KEEP_AWAKE")
    monkeypatch.setattr(main, "KEEP_AWAKE_UNTIL", main.date(2000, 1, 1))
    assert main.keep_awake_url() is None  # switches itself off after the date
