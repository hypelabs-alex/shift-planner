"""Web server: the single page plus a small API shared by all templates.

GET  /                              the page
GET  /fonts/...                      self-hosted font files (no third-party font requests)
GET  /healthz                       health check (Render)
GET  /api/templates                 list of templates
GET  /api/templates/{id}/example    a ready-made example (plain-words text + problem)
POST /api/solve/{id}                solve a problem; streams Server-Sent Events:
                                    "solution" (each better schedule, throttled), then "done" (or "error")
GET  /api/changelog                 versions for the page's "What's new" box

Keep-awake: on Render (RENDER_EXTERNAL_URL is set) the app requests its own /healthz through its public address
every 10 minutes, so the free plan does not put it to sleep (it sleeps after 15 idle minutes, and the first visitor
then waits about a minute). It stops by itself after KEEP_AWAKE_UNTIL (a date); KEEP_AWAKE=0 turns it off.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
import urllib.request
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from app.templates.registry import TEMPLATES, Template

ROOT = Path(__file__).parent.parent
STATIC_DIR = Path(__file__).parent / "static"
SOLVE_TIME_LIMIT_S = float(os.getenv("SOLVE_TIME_LIMIT_SECONDS", "10"))
UPDATE_EVERY_S = 0.15  # at most ~7 streamed updates a second, plus any update that fills more slots
MAX_PARALLEL_SOLVES = int(os.getenv("MAX_PARALLEL_SOLVES", "2"))
KEEP_AWAKE_EVERY_S = 600
KEEP_AWAKE_UNTIL = date.fromisoformat(os.getenv("KEEP_AWAKE_UNTIL", "2026-12-21"))


def keep_awake_url() -> str | None:
    """The address to ping, or None when keep-awake should not run (not on Render, switched off, or past its date)."""
    base = os.getenv("RENDER_EXTERNAL_URL", "").strip()
    if not base or os.getenv("KEEP_AWAKE", "1") == "0" or date.today() > KEEP_AWAKE_UNTIL:
        return None
    return base.rstrip("/") + "/healthz"


def _keep_awake_loop(url: str, stop: threading.Event) -> None:
    while not stop.wait(KEEP_AWAKE_EVERY_S) and date.today() <= KEEP_AWAKE_UNTIL:
        try:
            urllib.request.urlopen(url, timeout=30).read()
        except Exception:
            pass  # a missed ping only means the next visitor might wait; never crash the app


@asynccontextmanager
async def lifespan(_app: FastAPI):
    stop = threading.Event()
    url = keep_awake_url()
    if url:
        threading.Thread(target=_keep_awake_loop, args=(url, stop), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="Shift planner", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
# Fonts are served from our own server so visitors' browsers never contact a font service.
app.mount("/fonts", StaticFiles(directory=STATIC_DIR / "fonts"), name="fonts")
_solve_slots = asyncio.Semaphore(MAX_PARALLEL_SOLVES)


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")


@app.api_route("/healthz", methods=["GET", "HEAD"], include_in_schema=False)
def healthz() -> dict:
    return {"ok": True}


def _template(template_id: str) -> Template:
    if template_id not in TEMPLATES:
        raise HTTPException(status_code=404, detail="Unknown template")
    return TEMPLATES[template_id]


@app.get("/api/templates")
def list_templates() -> list[dict]:
    return [t.summary() for t in TEMPLATES.values()]


@app.get("/api/templates/{template_id}/example")
def template_example(template_id: str) -> dict:
    return _template(template_id).example()


def _readable_errors(exc: ValidationError) -> list[str]:
    messages = []
    for err in exc.errors():
        msg = re.sub(r"^Value error, ", "", err["msg"])
        where = ".".join(str(part) for part in err["loc"])
        messages.append(f"{where}: {msg}" if where else msg)
    return messages


def _event(kind: str, payload: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(payload)}\n\n"


@app.post("/api/solve/{template_id}")
async def solve(template_id: str, request: Request):
    template = _template(template_id)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"errors": ["The request is not valid JSON."]}, status_code=400)
    try:
        problem = template.schema.model_validate(body)
    except ValidationError as exc:
        return JSONResponse({"errors": _readable_errors(exc)}, status_code=422)
    if _solve_slots.locked():
        return JSONResponse({"errors": ["The planner is busy. Please try again in a few seconds."]}, status_code=503)

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    stop = threading.Event()
    last_sent = {"at": 0.0, "filled": -1}

    def on_solution(result: dict) -> None:  # runs in the solver thread
        now = time.perf_counter()
        filled = result["summary"]["slots_filled"]
        if filled > last_sent["filled"] or now - last_sent["at"] >= UPDATE_EVERY_S:
            last_sent.update(at=now, filled=filled)
            loop.call_soon_threadsafe(queue.put_nowait, ("solution", result))

    def run() -> None:
        try:
            final = template.solve(problem, time_limit_s=SOLVE_TIME_LIMIT_S, on_solution=on_solution, stop=stop)
            final["text"] = template.format_text(problem, final)
            loop.call_soon_threadsafe(queue.put_nowait, ("done", final))
        except Exception:  # never leave the page waiting
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"errors": ["The planner failed unexpectedly."]}))

    async def events():
        async with _solve_slots:
            threading.Thread(target=run, daemon=True).start()
            try:
                while True:
                    kind, payload = await queue.get()
                    yield _event(kind, payload)
                    if kind in ("done", "error"):
                        break
            finally:
                stop.set()

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/changelog")
def changelog() -> list[dict]:
    """Versions from CHANGELOG.md, newest first: [{version, date, items}]."""
    entries: list[dict] = []
    for line in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").splitlines():
        head = re.match(r"^## (\S+) \((\d{4}-\d{2}-\d{2})\)", line)
        if head:
            entries.append({"version": head.group(1), "date": head.group(2), "items": []})
        elif line.startswith("- ") and entries:
            entries[-1]["items"].append(line[2:].strip())
    return entries
