"""API tests: templates, example, streamed solve, readable errors, changelog."""

import json

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def parse_events(body: str) -> list[tuple[str, dict]]:
    events = []
    for chunk in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in chunk.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


def test_templates_and_example():
    assert client.get("/api/templates").json()[0]["id"] == "shifts"
    example = client.get("/api/templates/shifts/example").json()
    assert "cafe" in example["text"] and len(example["problem"]["shifts"]) == 16
    assert client.get("/api/templates/nope/example").status_code == 404


def test_solve_streams_improvements_then_final_schedule():
    problem = client.get("/api/templates/shifts/example").json()["problem"]
    r = client.post("/api/solve/shifts", json=problem)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = parse_events(r.text)
    kinds = [k for k, _ in events]
    assert kinds[-1] == "done" and kinds.count("done") == 1
    assert "solution" in kinds
    assert len(events) < 40, "updates must be throttled"
    final = events[-1][1]
    assert final["status"] == "optimal"
    assert final["summary"]["slots_filled"] == 27
    assert "Unfilled:" in final["text"]


def test_invalid_problem_gives_readable_errors():
    bad = {"shifts": [{"id": "s", "day": "Fri", "start": "9am", "end": "17:00", "needed": 1}], "people": []}
    r = client.post("/api/solve/shifts", json=bad)
    assert r.status_code == 422
    errors = r.json()["errors"]
    assert any("HH:MM" in e for e in errors)
    assert client.post("/api/solve/shifts", content=b"not json").status_code == 400


def test_changelog_lists_versions_newest_first():
    entries = client.get("/api/changelog").json()
    assert entries[0]["version"] == "v0.3.1"
    assert all(e["items"] for e in entries)
