"""Planning and checking of corrections. Pure Python, testable without Home Assistant.

Vocabulary used here and in guard.py:

- An *issue* is one glitched hourly row, identified by `issue["start"]` (the
  hour) and `issue["id"]`.
- An *adjustment* `{start, amount, unit}` is one call of the recorder's
  `async_adjust_statistics`: it adds `amount` to the sum of every short-term
  row from `start` on and of every hourly row from the start of that hour on.
- A *probe* is a statistics row whose `sum` is read before and after the
  adjustments to tell how many of them the database already holds.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .detect import HOUR, is_glitch, precision_safe

FIVE_MINUTES = 300
# Sums are floats of a few thousand kWh; anything closer than this is equal.
TOLERANCE = 1e-3
STORAGE_VERSION = 2

TABLE_HOUR = "hour"
TABLE_5MIN = "5minute"


def close(a: float | None, b: float | None, tol: float = TOLERANCE) -> bool:
    return a is not None and b is not None and abs(a - b) <= tol


def hour_of(ts: float) -> float:
    """Start of the hour holding ts, as the recorder rounds an adjustment (minute=0)."""
    return float(int(ts) - int(ts) % HOUR)


# ------------------------------------------------------------------ targets


def target_change(issue: Mapping[str, Any]) -> float:
    """The energy the glitched hour should hold once corrected."""
    if issue.get("target_change") is not None:
        return float(issue["target_change"])
    if issue.get("estimate") is not None:
        return float(issue["estimate"])
    # Very old record: only the original change and the adjustment are known.
    return float(issue["change"]) + legacy_adjustment(issue)


def legacy_adjustment(issue: Mapping[str, Any]) -> float:
    """Adjustment of a record that may predate the explicit target.

    Falls back to `estimate - change`, not to `-change`: the hour keeps its
    estimated energy instead of dropping to zero.
    """
    if issue.get("adjustment") is not None:
        return float(issue["adjustment"])
    return float(issue.get("estimate") or 0.0) - float(issue["change"])


def revalidate(
    issue: Mapping[str, Any],
    current_change: float | None,
    hours: float | None,
    max_kwh_per_hour: float,
    current_sum: float | None = None,
) -> dict[str, Any]:
    """Decide what to do with a pending issue given fresh data of its hour.

    Returns `{"action": ..., "amount": ..., "reason": ...}` where action is:
    - "fix": still a glitch; `amount` = target_change - current_change, the
      residual, never the originally stored full adjustment.
    - "done": the hour already holds its target, nothing to send.
    - "not_a_glitch": unchanged, but the real gap to the previous row shows the
      energy was possible (e.g. after an outage).
    - "review": the hour has no known previous row, or its values are too large
      for float64 sums to take a correction exactly; never fixed in bulk.
    - "conflict": the row is gone or something else changed it; do not write.
    """
    target = target_change(issue)
    if current_change is None:
        return {"action": "conflict", "amount": 0.0, "reason": "row missing"}
    if close(current_change, target):
        return {"action": "done", "amount": 0.0, "reason": "already at target"}
    if not is_glitch(current_change, hours, max_kwh_per_hour):
        if close(current_change, float(issue["change"])):
            return {"action": "not_a_glitch", "amount": 0.0, "reason": "possible in the real gap"}
        return {"action": "conflict", "amount": 0.0, "reason": "changed by someone else"}
    amount = round(target - current_change, 6)
    if not precision_safe(current_change, current_sum, target):
        return {"action": "review", "amount": amount, "reason": "precision"}
    if hours is None:
        return {"action": "review", "amount": amount, "reason": "previous row unknown"}
    return {"action": "fix", "amount": amount, "reason": "residual"}


# --------------------------------------------------------- 5-minute placement


def five_minute_deltas(
    rows: Iterable[Mapping[str, Any]], hour_start: float
) -> list[tuple[float, float]] | None:
    """Increments of the twelve 5-minute rows of an hour, or None when incomplete.

    rows: short-term statistics with `start` and `sum`, which must include the
    row just before the hour (its predecessor); without it the first increment
    is unknown (Home Assistant would compute it against zero).
    """
    sums = {float(r["start"]): r.get("sum") for r in rows if r.get("start") is not None}
    points = [hour_start - FIVE_MINUTES + k * FIVE_MINUTES for k in range(13)]
    values = [sums.get(p) for p in points]
    if any(v is None for v in values):
        return None
    return [(points[k], float(values[k]) - float(values[k - 1])) for k in range(1, 13)]  # type: ignore[arg-type]


def place_correction(
    hour_start: float,
    current_change: float,
    target: float,
    rows_5min: Iterable[Mapping[str, Any]],
    max_kwh_per_hour: float,
    unit: str,
) -> dict[str, Any]:
    """Plan where the correction goes and how big it is.

    The recorder moves every short-term sum from the given start on. Given the
    hour start while the jump sits at :40, the 5-minute rows :00–:35 drop
    below their predecessor and the jump at :40 stays: the hour is right, the
    5-minute graph is not. So the correction goes to the 5-minute row of the
    jump when the twelve rows and their predecessor are known, they agree with
    the hourly change and exactly one of them exceeds the 5-minute limit.

    Several jumps in one hour (a meter that glitched more than once) are
    split: each jump row loses its own jump, and the hour keeps the energy of
    its other 5-minute rows as its target, which is measured rather than
    estimated (`five_minute: "split"`).

    The hour start is used only when the 5-minute rows are really not
    available (`five_minute: "unavailable"`). When they are available but do
    not add up to the hourly change, or hold no jump at all, a correction at
    the hour start would hide a damaged 5-minute history behind a right
    hourly number: the plan then has no adjustments and `five_minute` says
    why (`inconsistent`, `no_jump`); the caller must not write.

    Never creates a negative 5-minute increment: when the other 5-minute rows
    already hold more than the hourly target, the target becomes their sum
    (the jump row ends at zero).
    """
    amount = target - current_change
    plan: dict[str, Any] = {
        "target_change": round(target, 6),
        "resolution": TABLE_HOUR,
        "five_minute": "unavailable",
        "adjustments": [{"start": hour_start, "amount": round(amount, 6), "unit": unit}],
    }
    deltas = five_minute_deltas(rows_5min, hour_start)
    if deltas is None:
        return plan
    if not close(sum(d for _, d in deltas), current_change, max(TOLERANCE, abs(current_change) * 1e-9)):
        plan.update(five_minute="inconsistent", adjustments=[])
        return plan
    limit = max_kwh_per_hour * FIVE_MINUTES / HOUR
    jumps = [(start, delta) for start, delta in deltas if delta > limit]
    if not jumps:
        plan.update(five_minute="no_jump", adjustments=[])
        return plan
    if len(jumps) > 1:
        rest = sum(d for _, d in deltas) - sum(d for _, d in jumps)
        plan.update(
            target_change=round(rest, 6),
            resolution=TABLE_5MIN,
            five_minute="split",
            adjustments=[{"start": s, "amount": round(-d, 6), "unit": unit} for s, d in jumps],
        )
        return plan
    jump_start, jump_delta = jumps[0]
    if jump_delta + amount < -TOLERANCE:
        amount = -jump_delta
        plan["target_change"] = round(current_change + amount, 6)
    plan.update(
        resolution=TABLE_5MIN,
        five_minute="placed",
        adjustments=[{"start": jump_start, "amount": round(amount, 6), "unit": unit}],
    )
    return plan


def five_minute_clean(
    rows: Iterable[Mapping[str, Any]], hour_start: float, max_kwh_per_hour: float
) -> bool | None:
    """After a fix: True when no 5-minute increment of the hour is negative or
    above the limit, False when one is, None when the rows are incomplete."""
    deltas = five_minute_deltas(rows, hour_start)
    if deltas is None:
        return None
    limit = max_kwh_per_hour * FIVE_MINUTES / HOUR
    return all(-TOLERANCE <= d <= limit + TOLERANCE for _, d in deltas)


# ------------------------------------------------------------------ probes


def probe_points(adjustments: Sequence[Mapping[str, Any]], with_5min: bool) -> list[tuple[str, float]]:
    """Rows to read to follow the adjustments: the hourly row of each one and,
    when short-term rows exist, the 5-minute row at each start."""
    points: list[tuple[str, float]] = []
    for adj in adjustments:
        for point in ((TABLE_HOUR, hour_of(adj["start"])),) + (
            ((TABLE_5MIN, float(adj["start"])),) if with_5min else ()
        ):
            if point not in points:
                points.append(point)
    return points


def _affects(adj: Mapping[str, Any], table: str, start: float) -> bool:
    boundary = hour_of(adj["start"]) if table == TABLE_HOUR else float(adj["start"])
    return boundary <= start


def expected_sums(
    probes_before: Sequence[Mapping[str, Any]],
    adjustments: Sequence[Mapping[str, Any]],
    applied: int,
) -> list[float]:
    """Sums the probes must show once the first `applied` adjustments are in."""
    return [
        float(p["sum"])
        + sum(float(a["amount"]) for a in adjustments[:applied] if _affects(a, p["table"], float(p["start"])))
        for p in probes_before
    ]


def applied_steps(
    probes_before: Sequence[Mapping[str, Any]],
    adjustments: Sequence[Mapping[str, Any]],
    current: Sequence[float | None],
) -> int | None:
    """How many adjustments the database holds now, judged by the probes.

    None when the probes match no state of the plan, or more than one: then
    something else changed the statistic, or a row is gone, and nothing may
    be written until a person looks at it.
    """
    matches = [
        k
        for k in range(len(adjustments) + 1)
        if all(close(c, e) for c, e in zip(current, expected_sums(probes_before, adjustments, k), strict=True))
    ]
    return matches[0] if len(matches) == 1 else None


def reverse(adjustments: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Adjustments that take back exactly the given ones, at the same starts."""
    return [{**a, "amount": -float(a["amount"])} for a in reversed(adjustments)]


def classify_fix(current_change: float | None, original_change: float, target: float) -> str:
    """Read-only check of a recorded fix: applied, not_applied or unknown."""
    if close(current_change, target):
        return "applied"
    if close(current_change, original_change):
        return "not_applied"
    return "unknown"


def needs_reconstruction(entry: Mapping[str, Any]) -> bool:
    """Whether a recorded fix took off a value too large for float64 sums.

    Adding such a value to the sum lost the small real increments around it,
    and taking it off did not bring them back: the hour may read right while
    the series after it is flat. Only a rebuild from the meter states repairs
    that; once one replaced the entry (`superseded_by`), it is settled.
    """
    if entry.get("superseded_by"):
        return False
    original = entry.get("original_change", entry.get("change"))
    amounts = [a.get("amount") for a in entry.get("adjustments", [])]
    return not precision_safe(original, *amounts)


def undo_refusal(entry: Mapping[str, Any]) -> str | None:
    """Why a recorded fix must not be taken back, or None when it may.

    A fix replaced by a rebuild belongs to sums that no longer exist, and
    putting back a value of 1e20 kWh would destroy the series again. Both are
    refused before anything is sent to the recorder.
    """
    if entry.get("superseded_by"):
        return "superseded"
    if needs_reconstruction(entry):
        return "precision"
    return None


def log_counts(log: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """Counts behind the "fixes made" number: what was verified and what was not."""
    counts = {"verified": 0, "unknown": 0, "not_applied": 0, "legacy": 0,
              "five_minute_spikes": 0, "needs_reconstruction": 0, "superseded": 0}
    for entry in log:
        status = entry.get("status")
        if status in counts:
            counts[status] += 1
        if entry.get("five_minute") == "spike":
            counts["five_minute_spikes"] += 1
        if entry.get("superseded_by"):
            counts["superseded"] += 1
        elif needs_reconstruction(entry):
            counts["needs_reconstruction"] += 1
    return counts


# ----------------------------------------------------------------- storage


def migrate_entry(entry: Mapping[str, Any], unit: str) -> dict[str, Any]:
    """A fix recorded by 0.1/0.2 in the 0.3 form. Classifies only, never writes statistics.

    Those versions sent one adjustment at the hour start and did not check it,
    so the entry becomes `status: legacy` until a read confirms it.
    """
    adjustment = legacy_adjustment(entry)
    original = float(entry["change"])
    return {
        **entry,
        "adjustment": adjustment,
        "original_change": original,
        "target_change": round(original + adjustment, 6),
        "adjustments": entry.get("adjustments")
        or [{"start": float(entry["start"]), "amount": adjustment, "unit": unit}],
        "resolution": entry.get("resolution"),
        "status": entry.get("status", "legacy"),
        "verified_change": entry.get("verified_change"),
        "verified_at": entry.get("verified_at"),
    }


def migrate_storage(old_version: int, data: Mapping[str, Any] | None, unit: str) -> dict[str, Any]:
    """Storage of any older version in the current form."""
    data = dict(data or {})
    if old_version < 2:
        data["log"] = [migrate_entry(e, unit) for e in data.get("log", [])]
        data["pending"] = [
            {**p, "target_change": target_change(p)} for p in data.get("pending", [])
        ]
        data.setdefault("operations", [])
    return data
