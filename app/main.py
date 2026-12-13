"""Web server: serves the single page and (later) the extract/solve API."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="Shift planner", docs_url=None, redoc_url=None)


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")


@app.api_route("/healthz", methods=["GET", "HEAD"], include_in_schema=False)
def healthz() -> dict:
    return {"ok": True}
