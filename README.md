# Shift planner

Describe your team and shifts in plain words, get a fair weekly schedule in seconds.

Built for the Merry Shipmas hackathon (December 2026).

## Run locally

```bash
python -m venv .venv
.venv/Scripts/activate        # Windows; on macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
pytest
```

## Changelog

See [CHANGELOG.md](CHANGELOG.md).
