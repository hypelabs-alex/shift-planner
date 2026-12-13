"""Shift scheduling problem: the data shape the page, the LLM and the solver share.

Conventions:
- Times are 24-hour "HH:MM". A shift whose end is not after its start runs past midnight (22:00-02:00 is 4 hours).
- A shift belongs to the day it starts on; "unavailable_days" refers to that start day.
- The week does not wrap: Sunday night does not limit Monday morning.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field, field_validator, model_validator

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def to_minutes(hhmm: str) -> int:
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)


class Shift(BaseModel):
    id: str = Field(min_length=1, max_length=60)
    day: str
    start: str
    end: str
    needed: int = Field(ge=0, le=50)
    role: str | None = None

    @field_validator("start", "end")
    @classmethod
    def _check_time(cls, value: str) -> str:
        if not _TIME.match(value):
            raise ValueError("time must be HH:MM in 24-hour format, e.g. 08:00 or 22:30")
        return value

    def duration_minutes(self) -> int:
        start, end = to_minutes(self.start), to_minutes(self.end)
        return end - start if end > start else end + 1440 - start


class Person(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    max_shifts_per_week: int = Field(default=5, ge=0, le=21)
    min_shifts_per_week: int = Field(default=0, ge=0, le=21)
    unavailable_days: list[str] = Field(default_factory=list)
    unavailable_shifts: list[str] = Field(default_factory=list)
    preferred_shifts: list[str] = Field(default_factory=list)
    roles: list[str] = Field(default_factory=list)


class Rules(BaseModel):
    max_shifts_per_day: int = Field(default=1, ge=1, le=5)
    min_rest_hours: float = Field(default=10, ge=0, le=48)
    balance_hours: bool = True


class Problem(BaseModel):
    days: list[str] = Field(default_factory=lambda: list(DAYS), min_length=1, max_length=14)
    shifts: list[Shift] = Field(max_length=200)
    people: list[Person] = Field(max_length=100)
    rules: Rules = Field(default_factory=Rules)

    @model_validator(mode="after")
    def _check_references(self) -> "Problem":
        errors: list[str] = []
        if len(set(self.days)) != len(self.days):
            errors.append("days must not repeat")

        ids = [s.id for s in self.shifts]
        repeated_ids = sorted({i for i in ids if ids.count(i) > 1})
        if repeated_ids:
            errors.append(f"shift ids must be unique, repeated: {repeated_ids}")
        for shift in self.shifts:
            if shift.day not in self.days:
                errors.append(f"shift '{shift.id}' is on '{shift.day}', which is not one of the days")

        names = [p.name for p in self.people]
        repeated_names = sorted({n for n in names if names.count(n) > 1})
        if repeated_names:
            errors.append(f"names must be unique, repeated: {repeated_names}")

        known = set(ids)
        for person in self.people:
            for day in person.unavailable_days:
                if day not in self.days:
                    errors.append(f"{person.name}: unavailable day '{day}' is not one of the days")
            for sid in person.unavailable_shifts + person.preferred_shifts:
                if sid not in known:
                    errors.append(f"{person.name}: shift '{sid}' does not exist")
            if person.min_shifts_per_week > person.max_shifts_per_week:
                errors.append(f"{person.name}: minimum shifts is more than maximum shifts")

        if errors:
            raise ValueError("; ".join(errors))
        return self
