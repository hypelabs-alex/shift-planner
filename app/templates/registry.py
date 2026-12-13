"""Template registry: one entry per kind of planning problem.

A template plugs in its own data shape (schema), solver, example and text export. The server and page are shared.
To add a template: make a folder next to `shifts/` with schema.py, model.py and example.json, register it below,
and add a result view for it in the page.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from pydantic import BaseModel

from .shifts import model as shifts_model
from .shifts.schema import Problem as ShiftsProblem

HERE = Path(__file__).parent


@dataclass(frozen=True)
class Template:
    id: str
    title: str
    one_liner: str
    schema: type[BaseModel]
    solve: Callable[..., dict]
    format_text: Callable[[BaseModel, dict], str]
    example_file: Path

    def example(self) -> dict:
        return json.loads(self.example_file.read_text(encoding="utf-8"))

    def summary(self) -> dict:
        return {"id": self.id, "title": self.title, "one_liner": self.one_liner}


TEMPLATES: dict[str, Template] = {
    t.id: t
    for t in [
        Template(
            id="shifts",
            title="Shift schedule",
            one_liner="Who works which shift this week, fairly, within everyone's limits.",
            schema=ShiftsProblem,
            solve=shifts_model.solve,
            format_text=shifts_model.format_text,
            example_file=HERE / "shifts" / "example.json",
        ),
    ]
}
