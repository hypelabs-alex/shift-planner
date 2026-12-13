"""Shift scheduling solver (OR-Tools CP-SAT).

Never reports "infeasible": coverage is soft, so the result is always the best schedule found plus a list of
unfilled shifts, each with a reason. Every improved schedule is passed to `on_solution` as soon as it is found,
so the page can show a first answer quickly and update it.

Objective, in priority order (weights keep each level far above the next):
1. fill as many needed slots as possible;
2. give people at least their minimum shifts;
3. keep hours fair (smallest gap between the most and least loaded person);
4. honour preferred shifts.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Callable

from ortools.sat.python import cp_model

from .schema import Problem, Shift, Person, to_minutes

W_SHORT = 100_000_000  # per unfilled slot
W_UNDER = 100_000  # per shift below someone's minimum
W_PREF = 30  # one preferred shift is worth 30 minutes of hours spread

Result = dict
OnSolution = Callable[[Result], None]


def is_eligible(person: Person, shift: Shift) -> bool:
    """Hard availability: day, specific shift, and required role."""
    if shift.day in person.unavailable_days or shift.id in person.unavailable_shifts:
        return False
    if shift.role and shift.role not in person.roles:
        return False
    return True


def shift_window(problem: Problem, shift: Shift) -> tuple[int, int]:
    """Start and end in minutes from the start of the week."""
    start = problem.days.index(shift.day) * 1440 + to_minutes(shift.start)
    return start, start + shift.duration_minutes()


def gap_reason(problem: Problem, shift: Shift) -> str:
    eligible = sum(is_eligible(p, shift) for p in problem.people)
    role = f" with the role '{shift.role}'" if shift.role else ""
    if eligible == 0:
        return f"nobody{role} is available"
    who = "person is" if eligible == 1 else "people are"
    if eligible < shift.needed:
        return f"needs {shift.needed}, only {eligible} {who} available{role}"
    return (
        f"{eligible} {who} available{role}, but already at their limits "
        "(shifts per week, shifts per day or rest time)"
    )


def _build_result(problem: Problem, assigned: dict[str, list[str]], *, status: str, elapsed_s: float,
                  solution_index: int) -> Result:
    gaps = []
    for s in problem.shifts:
        filled = len(assigned[s.id])
        if filled < s.needed:
            gaps.append({"shift": s.id, "day": s.day, "start": s.start, "end": s.end, "needed": s.needed,
                         "filled": filled, "missing": s.needed - filled, "reason": gap_reason(problem, s)})

    by_id = {s.id: s for s in problem.shifts}
    people = []
    for p in problem.people:
        mine = [sid for sid, names in assigned.items() if p.name in names]
        minutes = sum(by_id[sid].duration_minutes() for sid in mine)
        people.append({
            "name": p.name,
            "shifts": len(mine),
            "hours": round(minutes / 60, 2),
            "preferred_met": sum(sid in p.preferred_shifts for sid in mine),
            "below_minimum": len(mine) < p.min_shifts_per_week,
        })

    active = [x["hours"] for x, p in zip(people, problem.people) if p.max_shifts_per_week > 0]
    needed = sum(s.needed for s in problem.shifts)
    filled = sum(min(len(assigned[s.id]), s.needed) for s in problem.shifts)
    return {
        "status": status,
        "elapsed_ms": int(elapsed_s * 1000),
        "solution_index": solution_index,
        "assignments": assigned,
        "gaps": gaps,
        "people": people,
        "summary": {
            "slots_needed": needed,
            "slots_filled": filled,
            "hours_spread": round(max(active) - min(active), 2) if active else 0.0,
        },
    }


class _Collector(cp_model.CpSolverSolutionCallback):
    def __init__(self, extract: Callable[[Callable[[cp_model.IntVar], int]], dict[str, list[str]]],
                 problem: Problem, started: float, on_solution: OnSolution | None, stop: threading.Event | None):
        super().__init__()
        self._extract, self._problem, self._started, self._on_solution = extract, problem, started, on_solution
        self._stop = stop
        self.count = 0

    def on_solution_callback(self) -> None:
        self.count += 1
        if self._stop is not None and self._stop.is_set():  # visitor left: keep the best so far and finish
            self.stop_search()
            return
        if self._on_solution is None:
            return
        assigned = self._extract(self.value)
        result = _build_result(self._problem, assigned, status="improving",
                               elapsed_s=time.perf_counter() - self._started, solution_index=self.count)
        self._on_solution(result)


def solve(problem: Problem, *, time_limit_s: float = 10.0, on_solution: OnSolution | None = None,
          workers: int | None = None, stop: threading.Event | None = None) -> Result:
    started = time.perf_counter()
    m = cp_model.CpModel()
    rest = int(round(problem.rules.min_rest_hours * 60))

    # x[(person index, shift id)] = 1 if that person works that shift (only for eligible pairs).
    x: dict[tuple[int, str], cp_model.IntVar] = {}
    for pi, p in enumerate(problem.people):
        for s in problem.shifts:
            if is_eligible(p, s):
                x[pi, s.id] = m.new_bool_var(f"x_{pi}_{s.id}")

    # Coverage (soft): assigned + short == needed, so never more than needed and always solvable.
    short = {}
    for s in problem.shifts:
        short[s.id] = m.new_int_var(0, s.needed, f"short_{s.id}")
        m.add(sum(x[pi, s.id] for pi in range(len(problem.people)) if (pi, s.id) in x) + short[s.id] == s.needed)

    under = []
    loads = []
    pref_terms = []
    for pi, p in enumerate(problem.people):
        mine = [(s, x[pi, s.id]) for s in problem.shifts if (pi, s.id) in x]
        count = sum(v for _, v in mine)
        m.add(count <= p.max_shifts_per_week)

        for day in problem.days:
            m.add(sum(v for s, v in mine if s.day == day) <= problem.rules.max_shifts_per_day)

        # Rest: each worked shift blocks [start, end + rest); no two blocks may overlap.
        blocks = []
        for s, v in mine:
            start, end = shift_window(problem, s)
            blocks.append(m.new_optional_fixed_size_interval_var(start, end - start + rest, v, f"b_{pi}_{s.id}"))
        if len(blocks) > 1:
            m.add_no_overlap(blocks)

        if p.min_shifts_per_week > 0:
            u = m.new_int_var(0, p.min_shifts_per_week, f"under_{pi}")
            m.add(u >= p.min_shifts_per_week - count)
            under.append(u)

        if p.max_shifts_per_week > 0:
            load = m.new_int_var(0, 14 * 1440, f"load_{pi}")
            m.add(load == sum(s.duration_minutes() * v for s, v in mine))
            loads.append(load)

        pref_terms += [v for s, v in mine if s.id in p.preferred_shifts]

    spread = 0
    if problem.rules.balance_hours and len(loads) > 1:
        hi = m.new_int_var(0, 14 * 1440, "max_load")
        lo = m.new_int_var(0, 14 * 1440, "min_load")
        m.add_max_equality(hi, loads)
        m.add_min_equality(lo, loads)
        spread = hi - lo

    m.minimize(W_SHORT * sum(short.values()) + W_UNDER * sum(under) + spread - W_PREF * sum(pref_terms))

    def extract(value_of: Callable[[cp_model.IntVar], int]) -> dict[str, list[str]]:
        assigned: dict[str, list[str]] = {s.id: [] for s in problem.shifts}
        for (pi, sid), var in x.items():
            if value_of(var):
                assigned[sid].append(problem.people[pi].name)
        return assigned

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_s
    solver.parameters.num_workers = workers or int(os.getenv("SOLVER_WORKERS", "2"))
    collector = _Collector(extract, problem, started, on_solution, stop)
    status = solver.solve(m, collector)

    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        assigned = extract(solver.value)
        label = "optimal" if status == cp_model.OPTIMAL else "best_found"
    else:  # no schedule found in time (should not happen: all-empty is always valid)
        assigned = {s.id: [] for s in problem.shifts}
        label = "no_solution_in_time"
    return _build_result(problem, assigned, status=label, elapsed_s=time.perf_counter() - started,
                         solution_index=collector.count)


def format_text(problem: Problem, result: Result) -> str:
    """Plain-text schedule (also the future "copy as text" export)."""
    lines = []
    for day in problem.days:
        day_shifts = sorted((s for s in problem.shifts if s.day == day), key=lambda s: to_minutes(s.start))
        for s in day_shifts:
            names = ", ".join(result["assignments"][s.id]) or "-"
            missing = s.needed - len(result["assignments"][s.id])
            flag = f"   <- {missing} missing" if missing > 0 else ""
            lines.append(f"{day}  {s.start}-{s.end}  {names}{flag}")
    lines.append("")
    for p in result["people"]:
        lines.append(f"{p['name']}: {p['shifts']} shifts, {p['hours']:g} h")
    if result["gaps"]:
        lines.append("")
        lines.append("Unfilled:")
        for g in result["gaps"]:
            lines.append(f"  {g['day']} {g['start']}-{g['end']}: {g['missing']} missing ({g['reason']})")
    return "\n".join(lines)
