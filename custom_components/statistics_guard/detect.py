"""Glitch detection. Pure Python on purpose, so it can be tested without Home Assistant."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from statistics import median
from typing import Any

DAY = 86400
HOUR = 3600
# How many days before and after the glitch are used for the estimate.
NEIGHBOUR_DAYS = 3
# A float64 sum keeps about 15-16 significant digits. Above this magnitude a
# kWh sum can no longer hold a correction to 0.001 kWh exactly: adding and
# subtracting a glitch of 1e20 kWh leaves an error of thousands of kWh. Such
# rows are reported for review and never corrected by an adjustment.
PRECISION_LIMIT = 1e12
# A drop that takes a jump back within this time makes the pair a step that
# cancels itself in the sum; correcting only the jump would break the sum.
PAIR_WINDOW = 2 * DAY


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


def hours_between(previous_start: float | None, start: float) -> float | None:
    """Hours covered by a row: the real gap to the previous row, at least one.

    None when the previous row is not known. The caller must not assume one
    hour then: after an outage the first row back legitimately holds the
    energy of the whole outage.
    """
    if previous_start is None:
        return None
    return max(1.0, (start - previous_start) / HOUR)


def is_glitch(change: float | None, hours: float | None, max_kwh_per_hour: float) -> bool:
    """Whether a row holds more energy than is physically possible in its time.

    With an unknown gap (hours is None) the shortest possible gap, one hour, is
    used for the test, so a row can still be reported, but see `find_glitches`:
    such a finding is marked for review and never fixed automatically.
    """
    if change is None:
        return False
    return change > max_kwh_per_hour * (hours if hours is not None else 1.0)


def find_glitches(
    statistic_id: str,
    rows: Iterable[Mapping[str, Any]],
    max_kwh_per_hour: float,
    skip_ids: set[str] | frozenset[str] = frozenset(),
    *,
    previous_start: float | None = None,
    candidates_from: float | None = None,
) -> list[dict[str, Any]]:
    """Return the hourly rows that hold more energy than the installation can deliver.

    A meter that briefly reports zero (or goes unavailable and comes back) makes
    Home Assistant treat the return to the real reading as newly produced or
    consumed energy, so one hour receives the whole lifetime reading. No real
    load reaches that, which is what the limit tests: `max_kwh_per_hour` is the
    highest power of the installation (for a house, its main breaker) times one
    hour.

    Each result carries `estimate` (= `target_change`), the energy the hour most
    likely had, and `adjustment`, what has to be added to the sum to get there.

    rows: hourly statistics with `start` (epoch seconds), `change` and `state` in kWh.
        `change` of the first row must be relative to the real previous row, as
        Home Assistant's `statistics_during_period` computes it.
    skip_ids: rows already fixed or ignored by the user.
    previous_start: start of the last hourly row before the first of `rows`, or
        None when there is no such row (or it could not be found). A first row
        without a known predecessor gets `hours_covered: None` and
        `needs_review: True`.
    candidates_from: rows that start earlier are context only (for the gap and
        the estimate), they are never reported.
    """
    rows = sorted((r for r in rows if r.get("start") is not None), key=lambda r: r["start"])
    changes = {int(r["start"]): float(r["change"]) for r in rows if r.get("change") is not None}
    found: list[dict[str, Any]] = []
    previous = previous_start
    for row in rows:
        change = row.get("change")
        start = float(row["start"])
        # What matters is whether the energy was physically possible in the time
        # it covers. After an outage there are no rows, and the first row back
        # holds everything measured meanwhile, so it may hold up to the limit
        # for every hour since the previous row.
        hours = hours_between(previous, start)
        previous = start
        if candidates_from is not None and start < candidates_from:
            continue
        if not is_glitch(change, hours, max_kwh_per_hour):
            continue
        assert change is not None
        iid = issue_id(statistic_id, start)
        if iid in skip_ids:
            continue
        estimate = round(estimate_hour(changes, int(start), max_kwh_per_hour), 3)
        finding: dict[str, Any] = {
            "id": iid,
            "statistic_id": statistic_id,
            "start": start,
            "change": round(float(change), 3),
            "estimate": estimate,
            "target_change": estimate,
            "adjustment": round(estimate - float(change), 3),
            "hours_covered": round(hours, 2) if hours is not None else None,
            "state": row.get("state"),
        }
        reasons = []
        if hours is None:
            reasons.append("previous_row_unknown")
        if not precision_safe(change, row.get("sum"), row.get("state")):
            reasons.append("precision")
        if _taken_back(rows, start, float(change)):
            reasons.append("paired_drop")
        if reasons:
            finding["needs_review"] = True
            finding["review_reasons"] = reasons
        found.append(finding)
    return found


def precision_safe(*values: Any) -> bool:
    """Whether float64 sums of these magnitudes still resolve 0.001 kWh."""
    return all(v is None or abs(float(v)) < PRECISION_LIMIT for v in values)


def _taken_back(rows: list[Mapping[str, Any]], start: float, change: float) -> bool:
    """Whether a later row soon after drops by most of this jump again.

    A meter that jumps up and comes back without a reset Home Assistant
    recognises (state_class total, or a sum someone already adjusted) shows a
    +X hour followed by a -X hour. Removing only the +X would shift the
    whole following history down by X.
    """
    for row in rows:
        later = row.get("change")
        if later is None or not start < float(row["start"]) <= start + PAIR_WINDOW:
            continue
        if float(later) < 0 and abs(float(later) + change) <= 0.1 * change:
            return True
    return False
