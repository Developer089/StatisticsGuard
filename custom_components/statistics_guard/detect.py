"""Glitch detection. Pure Python on purpose, so it can be tested without Home Assistant."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from statistics import median
from typing import Any

DAY = 86400
HOUR = 3600
# How many days before and after the glitch are used for the estimate.
NEIGHBOUR_DAYS = 3


def issue_id(statistic_id: str, start: float) -> str:
    """Stable id of one statistics row."""
    return f"{statistic_id}|{int(start)}"


def estimate_hour(changes: Mapping[int, float], start: int, max_kwh_per_hour: float) -> float:
    """Estimate the real energy of a glitched hour.

    Uses the median of the same hour of day on the surrounding days, because
    energy follows a daily pattern: a solar meter that glitches at night gets
    about zero, a house meter gets its usual load for that time of day. Falls
    back to the mean of the two adjacent hours, then to zero.

    changes: start (epoch seconds) -> change in kWh for every known hour.
    """

    def valid(ts: int) -> float | None:
        value = changes.get(ts)
        return value if value is not None and 0 <= value <= max_kwh_per_hour else None

    same_hour = [
        v
        for k in range(1, NEIGHBOUR_DAYS + 1)
        for v in (valid(start - k * DAY), valid(start + k * DAY))
        if v is not None
    ]
    if same_hour:
        return float(median(same_hour))
    adjacent = [v for v in (valid(start - HOUR), valid(start + HOUR)) if v is not None]
    return sum(adjacent) / len(adjacent) if adjacent else 0.0


def find_glitches(
    statistic_id: str,
    rows: Iterable[Mapping[str, Any]],
    max_kwh_per_hour: float,
    skip_ids: set[str] | frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Return the hourly rows that hold more energy than the installation can deliver.

    A meter that briefly reports zero (or goes unavailable and comes back) makes
    Home Assistant treat the return to the real reading as newly produced or
    consumed energy, so one hour receives the whole lifetime reading. No real
    load reaches that, which is what the limit tests: `max_kwh_per_hour` is the
    highest power of the installation (for a house, its main breaker) times one
    hour.

    Each result carries `estimate`, the energy the hour most likely had, and
    `adjustment`, what has to be added to the sum to get there (negative).

    rows: hourly statistics with `start` (epoch seconds), `change` and `state` in kWh.
    skip_ids: rows already fixed or ignored by the user.
    """
    rows = sorted((r for r in rows if r.get("start") is not None), key=lambda r: r["start"])
    changes = {int(r["start"]): float(r["change"]) for r in rows if r.get("change") is not None}
    found: list[dict[str, Any]] = []
    previous_start: float | None = None
    for row in rows:
        change = row.get("change")
        start = row["start"]
        # What matters is whether the energy was physically possible in the time
        # it covers. After an outage there are no rows, and the first row back
        # holds everything measured meanwhile, so it may hold up to the limit
        # for every hour since the previous row.
        hours = max(1.0, (start - previous_start) / HOUR) if previous_start is not None else 1.0
        previous_start = start
        if change is None or change <= max_kwh_per_hour * hours:
            continue
        iid = issue_id(statistic_id, start)
        if iid in skip_ids:
            continue
        estimate = round(estimate_hour(changes, int(start), max_kwh_per_hour), 3)
        found.append(
            {
                "id": iid,
                "statistic_id": statistic_id,
                "start": float(start),
                "change": round(float(change), 3),
                "estimate": estimate,
                "adjustment": round(estimate - float(change), 3),
                "hours_covered": round(hours, 2),
                "state": row.get("state"),
            }
        )
    return found
