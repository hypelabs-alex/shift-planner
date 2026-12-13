"""Solver tests. `check_rules` re-checks every hard rule independently of the solver."""

import json
import time
from pathlib import Path

import pytest

from app.templates.shifts.model import format_text, shift_window, solve
from app.templates.shifts.schema import Problem

EXAMPLE = Path(__file__).parent.parent / "app" / "templates" / "shifts" / "example.json"


def load_example() -> Problem:
    return Problem.model_validate(json.loads(EXAMPLE.read_text(encoding="utf-8"))["problem"])


def check_rules(problem: Problem, result: dict) -> None:
    by_id = {s.id: s for s in problem.shifts}
    people = {p.name: p for p in problem.people}
    worked: dict[str, list[str]] = {p.name: [] for p in problem.people}
    for sid, names in result["assignments"].items():
        shift = by_id[sid]
        assert len(names) <= shift.needed, f"{sid} overstaffed"
        assert len(set(names)) == len(names), f"{sid} lists someone twice"
        for name in names:
            p = people[name]
            assert shift.day not in p.unavailable_days, f"{name} works {sid} on an unavailable day"
            assert sid not in p.unavailable_shifts, f"{name} works unavailable shift {sid}"
            assert not shift.role or shift.role in p.roles, f"{name} lacks role for {sid}"
            worked[name].append(sid)
    rest = problem.rules.min_rest_hours * 60
    for name, sids in worked.items():
        p = people[name]
        assert len(sids) <= p.max_shifts_per_week, f"{name} over weekly maximum"
        for day in problem.days:
            assert sum(by_id[s].day == day for s in sids) <= problem.rules.max_shifts_per_day, f"{name} {day}"
        windows = sorted(shift_window(problem, by_id[s]) for s in sids)
        for (_, end), (start, _) in zip(windows, windows[1:]):
            assert start - end >= rest, f"{name} has less than the minimum rest"
    s = result["summary"]
    assert s["slots_filled"] + sum(g["missing"] for g in result["gaps"]) == s["slots_needed"]


def test_example_solves_fast_and_follows_rules():
    problem = load_example()
    first_found = []
    started = time.perf_counter()
    result = solve(problem, time_limit_s=10, on_solution=lambda r: first_found.append(time.perf_counter() - started))
    assert result["status"] in ("optimal", "best_found")
    assert result["elapsed_ms"] < 11_000
    assert first_found and first_found[0] < 3, "first schedule should appear within 3 s"
    check_rules(problem, result)
    # 30 slots but only 28 shifts of capacity in total: at least 2 gaps, each with a reason.
    assert result["summary"]["slots_filled"] <= 28
    assert result["gaps"] and all(g["reason"] for g in result["gaps"])
    print("\n" + format_text(problem, result))


def _tiny(shifts, people, **rules):
    return Problem.model_validate({"days": ["Fri", "Sat", "Sun"], "shifts": shifts, "people": people,
                                   "rules": rules})


def test_overnight_shift_blocks_next_morning_by_rest_rule():
    problem = _tiny(
        [{"id": "late", "day": "Fri", "start": "22:00", "end": "02:00", "needed": 1},
         {"id": "morning", "day": "Sat", "start": "08:00", "end": "14:00", "needed": 1}],
        [{"name": "A"}], min_rest_hours=10)
    result = solve(problem, time_limit_s=5)
    check_rules(problem, result)
    assert result["summary"]["slots_filled"] == 1  # 02:00 to 08:00 is only 6 hours of rest


def test_impossible_demand_returns_partial_schedule_with_reason():
    problem = _tiny([{"id": "s", "day": "Fri", "start": "09:00", "end": "17:00", "needed": 3}], [{"name": "A"}])
    result = solve(problem, time_limit_s=5)
    assert result["assignments"]["s"] == ["A"]
    assert result["gaps"][0]["missing"] == 2
    assert result["gaps"][0]["reason"] == "needs 3, only 1 person is available"


def test_role_is_required():
    problem = _tiny([{"id": "s", "day": "Fri", "start": "09:00", "end": "17:00", "needed": 1, "role": "keyholder"}],
                    [{"name": "A"}, {"name": "B", "roles": ["keyholder"]}])
    result = solve(problem, time_limit_s=5)
    assert result["assignments"]["s"] == ["B"]


def test_preference_is_honoured_when_free():
    problem = _tiny([{"id": "a", "day": "Fri", "start": "09:00", "end": "17:00", "needed": 1},
                     {"id": "b", "day": "Sat", "start": "09:00", "end": "17:00", "needed": 1}],
                    [{"name": "A", "max_shifts_per_week": 1, "preferred_shifts": ["b"]}])
    result = solve(problem, time_limit_s=5)
    assert result["assignments"] == {"a": [], "b": ["A"]}


def test_hours_are_balanced():
    shifts = [{"id": f"s{i}", "day": d, "start": "09:00", "end": "17:00", "needed": 1}
              for i, d in enumerate(["Fri", "Sat", "Sun"])]
    shifts.append({"id": "s3", "day": "Sun", "start": "18:00", "end": "22:00", "needed": 1})
    problem = _tiny(shifts, [{"name": "A"}, {"name": "B"}], max_shifts_per_day=2, min_rest_hours=0)
    result = solve(problem, time_limit_s=5)
    check_rules(problem, result)
    hours = sorted(p["hours"] for p in result["people"])
    assert hours == [12, 16]  # 28 hours total in blocks of 8,8,8,4: the fairest split is 12 / 16


def test_person_with_no_possible_shifts_does_not_break_the_solver():
    problem = _tiny([{"id": "s", "day": "Fri", "start": "09:00", "end": "17:00", "needed": 1}],
                    [{"name": "A", "unavailable_days": ["Fri"]}, {"name": "B", "max_shifts_per_week": 0}])
    result = solve(problem, time_limit_s=5)
    # A is off on Friday; B could work Friday but has a weekly maximum of 0.
    assert result["gaps"][0]["reason"].startswith("1 person is available, but already at their limits")


def test_invalid_input_is_rejected_with_a_clear_message():
    with pytest.raises(ValueError, match="does not exist"):
        _tiny([{"id": "s", "day": "Fri", "start": "09:00", "end": "17:00", "needed": 1}],
              [{"name": "A", "preferred_shifts": ["nope"]}])
    with pytest.raises(ValueError, match="HH:MM"):
        _tiny([{"id": "s", "day": "Fri", "start": "9am", "end": "17:00", "needed": 1}], [{"name": "A"}])
