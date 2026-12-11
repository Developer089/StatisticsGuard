"""Rebuild of a statistics series whose sums were destroyed. Pure Python, no Home Assistant.

Why this exists: a meter that reports 1e20 kWh for a few seconds pushes the
cumulative `sum` so high that float64 can no longer hold its small real
increments (the spacing of floats near 1e20 is 32 768). Taking the glitch off
again leaves a sum of zero that stays flat while the meter keeps counting.
Subtracting cannot bring the lost energy back; the meter `state` kept it.

So a destroyed series is rebuilt from an *anchor*, the last hour before the
damage whose sum is still right:

    clean_sum(t) = sum_anchor + state(t) - state_anchor

for every later hour whose states rise monotonically. Rows are written back
as absolute values (an import updates existing hours), so running the same
rebuild twice changes nothing the second time.

Money statistics that follow the energy (`state_class: total` with a
`last_reset`, such as the compensation for exported energy) are rebuilt from
their own state deltas within one reset cycle; an hour in which the cycle
was restarted (by a bogus value) gets the clean energy of that hour times the
local price, the median of `money/energy` over the normal hours around it.

Vocabulary: rows are hourly statistics with `start` (epoch seconds), `state`,
`sum` and optionally `last_reset` (epoch seconds or None).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from statistics import median
from typing import Any

from .detect import DAY, HOUR, PRECISION_LIMIT

# Meter readings are usually given to 0.01; a sum whose float spacing is larger
# than this can no longer hold them.
RESOLUTION = 0.01
# Two values closer than this are taken as equal when classifying a series.
DIAG_TOLERANCE = 0.005
# Home Assistant takes a total_increasing state below 90 % of the previous one
# as a meter reset (sensor/recorder.py).
RESET_RATIO = 0.9
# Money: only hours with at least this much clean energy give a price.
MIN_PRICED_ENERGY = 0.05
# Money: the price of a restarted hour comes from normal hours this close.
PRICE_WINDOW = 3 * DAY
# Money: no real hour earns or costs more than this (in the statistic's
# currency); an hour above it is a bogus value and stops the rebuild.
MAX_MONEY_PER_HOUR = 1000.0
# Never write within this many minutes of an hour boundary: the recorder
# compiles the hour then, and a plan made before would be stale after.
SAFE_MINUTES = (8, 50)

KIND_PRECISION = "precision"
KIND_SUM_DROP = "sum_drop"
KIND_FLAT_SUM = "flat_sum"
KIND_NON_FINITE = "non_finite"
KIND_MONEY = "money_implausible"


class RebuildError(ValueError):
    """The series cannot be rebuilt safely; `reason` says why, for people."""

    def __init__(self, reason: str, start: float | None = None) -> None:
        super().__init__(reason if start is None else f"{reason} at {int(start)}")
        self.reason = reason
        self.start = start


def _finite(*values: Any) -> bool:
    return all(v is not None and math.isfinite(float(v)) for v in values)


def sum_lost_precision(value: float | None, resolution: float = RESOLUTION) -> bool:
    """Whether a float64 sum this large can no longer hold `resolution`."""
    if value is None:
        return False
    if not math.isfinite(value):
        return True
    return abs(value) >= PRECISION_LIMIT or math.ulp(value) > resolution


# --------------------------------------------------------------- diagnosis


def diagnose_series(
    rows: Iterable[Mapping[str, Any]],
    *,
    resolution: float = RESOLUTION,
    tolerance: float = DIAG_TOLERANCE,
    skip_starts: Iterable[float] = (),
) -> dict[str, Any]:
    """Find hours where the sum no longer follows a meter that did not reset.

    Kinds:
    - `precision`: the sum is so large that float64 cannot hold `resolution`.
    - `sum_drop`: the sum fell without a meter reset (and not by what the
      state fell, which a meter may do by a digit).
    - `flat_sum`: the meter rose but the sum stayed where it was.
    - `non_finite`: NaN or infinity.

    Positive jumps are not this function's business (`find_glitches` handles
    them). `skip_starts` are hours a fix already set on purpose: their sum
    follows an estimate, not the state, and must not count as damage.

    Returns `{"damaged": bool, "first_damage": start|None, "counts": {...},
    "ranges": [{"kind", "start", "end", "hours"}]}`.
    """
    skip = {float(s) for s in skip_starts}
    ordered = sorted((r for r in rows if r.get("start") is not None), key=lambda r: float(r["start"]))
    hits: list[tuple[float, str]] = []
    previous: Mapping[str, Any] | None = None
    for row in ordered:
        start = float(row["start"])
        state, total = row.get("state"), row.get("sum")
        kind = None
        present = [v for v in (state, total) if v is not None]
        if present and not _finite(*present):
            kind = KIND_NON_FINITE
        elif sum_lost_precision(total, resolution):
            kind = KIND_PRECISION
        elif (
            previous is not None
            and state is not None
            and total is not None
            and _finite(state, total, previous.get("state"), previous.get("sum"))
        ):
            prev_state, prev_sum = float(previous["state"]), float(previous["sum"])
            d_state = float(state) - prev_state
            d_sum = float(total) - prev_sum
            reset = row.get("last_reset") != previous.get("last_reset") or float(state) < RESET_RATIO * prev_state
            if not reset and start not in skip:
                if d_sum < -tolerance and abs(d_sum - d_state) > tolerance:
                    kind = KIND_SUM_DROP
                elif d_state > tolerance and abs(d_sum) <= tolerance:
                    kind = KIND_FLAT_SUM
        if kind is not None:
            hits.append((start, kind))
        previous = row

    ranges: list[dict[str, Any]] = []
    for start, kind in hits:
        last = ranges[-1] if ranges else None
        if last and last["kind"] == kind and start - last["end"] <= DAY:
            last["end"] = start
            last["hours"] += 1
        else:
            ranges.append({"kind": kind, "start": start, "end": start, "hours": 1})
    counts: dict[str, int] = {}
    for _, kind in hits:
        counts[kind] = counts.get(kind, 0) + 1
    return {
        "damaged": bool(hits),
        "first_damage": hits[0][0] if hits else None,
        "counts": counts,
        "ranges": ranges,
    }


def diagnose_money(
    rows: Iterable[Mapping[str, Any]], max_per_hour: float = MAX_MONEY_PER_HOUR
) -> dict[str, Any]:
    """Money hours whose change no real price explains (the energy limit does not apply).

    Negative changes are fine: prices can be negative.
    """
    hits = []
    for row in sorted((r for r in rows if r.get("start") is not None), key=lambda r: float(r["start"])):
        change = row.get("change")
        if change is None:
            continue
        if not _finite(change) or abs(float(change)) > max_per_hour:
            hits.append(float(row["start"]))
    return {
        "damaged": bool(hits),
        "first_damage": hits[0] if hits else None,
        "counts": {KIND_MONEY: len(hits)} if hits else {},
        "ranges": [{"kind": KIND_MONEY, "start": hits[0], "end": hits[-1], "hours": len(hits)}] if hits else [],
    }


def find_anchor(
    rows: Sequence[Mapping[str, Any]],
    first_damage: float | None,
    *,
    resolution: float = RESOLUTION,
) -> Mapping[str, Any]:
    """The last row before `first_damage` whose state and sum can be trusted."""
    if first_damage is None:
        raise RebuildError("no_damage")
    for row in sorted(rows, key=lambda r: float(r["start"]), reverse=True):
        if float(row["start"]) >= first_damage:
            continue
        if _finite(row.get("state"), row.get("sum")) and not sum_lost_precision(row.get("sum"), resolution):
            return row
    raise RebuildError("no_anchor")


def anchor_row(rows: Sequence[Mapping[str, Any]], start: float) -> Mapping[str, Any]:
    """The row at an anchor chosen by a person; it must exist and be usable."""
    row = next((r for r in rows if float(r["start"]) == float(start)), None)
    if row is None:
        raise RebuildError("anchor_missing", start)
    if not _finite(row.get("state"), row.get("sum")) or sum_lost_precision(row.get("sum")):
        raise RebuildError("anchor_unusable", start)
    return row


# ----------------------------------------------------------------- energy


def rebuild_energy(
    rows: Sequence[Mapping[str, Any]],
    anchor: Mapping[str, Any],
    *,
    max_per_hour: float | None = None,
    decimals: int = 3,
) -> list[dict[str, Any]]:
    """Absolute rows after the anchor: same state, sum = sum_anchor + state - state_anchor.

    Missing hours stay missing (a gap is not zero consumption: the first row
    after it holds the energy of the whole gap). Refuses, instead of guessing,
    when a state falls (a glitch in the hourly state or a real meter reset),
    is not finite, or rises faster than `max_per_hour` allows over the gap.
    The values are rounded to `decimals`, the precision the meter reports.
    """
    a_start, a_state, a_sum = float(anchor["start"]), float(anchor["state"]), float(anchor["sum"])
    out: list[dict[str, Any]] = []
    prev_start, prev_state = a_start, a_state
    # Strictly monotone: a falling state is either a glitch in the hourly
    # state or a real meter reset, and neither may be rebuilt by guessing.
    tolerance = 1e-9
    for row in sorted((r for r in rows if float(r["start"]) > a_start), key=lambda r: float(r["start"])):
        start, state = float(row["start"]), row.get("state")
        if state is None or not _finite(state):
            raise RebuildError("state_missing", start)
        state = float(state)
        if state < prev_state - tolerance:
            raise RebuildError("state_falls", start)
        if max_per_hour is not None:
            hours = max(1.0, (start - prev_start) / HOUR)
            if state - prev_state > max_per_hour * hours + tolerance:
                raise RebuildError("state_jumps", start)
        out.append(
            {
                "start": start,
                "state": state,
                "sum": round(a_sum + round(state - a_state, decimals), decimals),
                "last_reset": row.get("last_reset"),
            }
        )
        prev_start, prev_state = start, state
    if not out:
        raise RebuildError("nothing_after_anchor")
    return out


def changes(rows: Sequence[Mapping[str, Any]], base_sum: float) -> dict[float, float]:
    """Hourly change of absolute rows, the first one against `base_sum`."""
    result: dict[float, float] = {}
    previous = base_sum
    for row in rows:
        result[float(row["start"])] = float(row["sum"]) - previous
        previous = float(row["sum"])
    return result


# ------------------------------------------------------------------ money


def rebuild_money(
    rows: Sequence[Mapping[str, Any]],
    anchor: Mapping[str, Any],
    energy_change: Mapping[float, float],
    *,
    max_per_hour: float = MAX_MONEY_PER_HOUR,
    price_window: float = PRICE_WINDOW,
    decimals: int = 4,
) -> dict[str, Any]:
    """Absolute money rows after the anchor and the hours that had to be priced.

    rows: hourly money statistics with `start`, `state`, `sum`, `last_reset`.
    energy_change: start -> clean energy of that hour (from `rebuild_energy`).

    Within one reset cycle the hour earns `state - previous state` (the money
    sensor counts up from its last reset, so its states are right even where
    the sum was destroyed). In an hour where `last_reset` changed, the state is
    the start of a new cycle (often a bogus value), so the hour gets its clean
    energy times the median price of the normal hours within `price_window`.
    Prices may be negative. Raises when a priced hour has no normal hour to
    take a price from, or when any hour's money exceeds `max_per_hour`.
    """
    a_start = float(anchor["start"])
    ordered = sorted((r for r in rows if float(r["start"]) > a_start), key=lambda r: float(r["start"]))
    if not ordered:
        raise RebuildError("nothing_after_anchor")
    deltas: list[float | None] = []
    ratios: list[tuple[float, float]] = []
    previous = anchor
    for row in ordered:
        start = float(row["start"])
        if not _finite(row.get("state")):
            raise RebuildError("state_missing", start)
        if row.get("last_reset") == previous.get("last_reset"):
            delta = float(row["state"]) - float(previous["state"])
            energy = energy_change.get(start, 0.0)
            if energy > MIN_PRICED_ENERGY and abs(delta) <= max_per_hour:
                ratios.append((start, delta / energy))
            deltas.append(delta)
        else:
            deltas.append(None)
        previous = row

    out: list[dict[str, Any]] = []
    priced: list[dict[str, Any]] = []
    total = float(anchor["sum"])
    for row, delta in zip(ordered, deltas, strict=True):
        start = float(row["start"])
        if delta is None:
            near = [q for ts, q in ratios if abs(ts - start) < price_window]
            if not near:
                raise RebuildError("no_price", start)
            price = float(median(near))
            energy = energy_change.get(start, 0.0)
            delta = energy * price
            priced.append({"start": start, "energy": energy, "price": round(price, 6),
                           "amount": round(delta, decimals), "bogus_state": row.get("state")})
        if abs(delta) > max_per_hour:
            raise RebuildError("money_implausible", start)
        total += delta
        out.append(
            {"start": start, "state": float(row["state"]), "sum": round(total, decimals),
             "last_reset": row.get("last_reset")}
        )
    return {"rows": out, "priced": priced, "prices": len(ratios)}


def recent_price(
    ratios_rows: Sequence[Mapping[str, Any]], energy_change: Mapping[float, float]
) -> float | None:
    """Median price of the last day of rebuilt money rows (used for the running hour)."""
    if not ratios_rows:
        return None
    last = float(ratios_rows[-1]["start"])
    pairs = []
    previous = None
    for row in ratios_rows:
        if previous is not None and row.get("last_reset") == previous.get("last_reset"):
            energy = energy_change.get(float(row["start"]), 0.0)
            if energy > MIN_PRICED_ENERGY and float(row["start"]) > last - DAY:
                pairs.append((float(row["sum"]) - float(previous["sum"])) / energy)
        previous = row
    return float(median(pairs)) if pairs else None


# ------------------------------------------------------------- short term


def short_term_steps(current: float, target: float, resolution: float = RESOLUTION) -> list[float]:
    """Adjustments that take a 5-minute sum from `current` to exactly `target`.

    One step is enough while `target - current` is exact. When the current
    sum is so large that its float spacing exceeds the resolution (1e20 has a
    spacing of 32 768), `current + (target - current)` would miss the target
    by thousands, so it is done in two steps: `-current` gives exactly zero,
    then `+target`.
    """
    if not _finite(current, target):
        raise RebuildError("short_term_not_finite")
    if current == target:
        return []
    if sum_lost_precision(current, resolution):
        return [s for s in (-current, target) if s != 0.0]
    return [round(target - current, 6)]


def apply_steps(current: float, steps: Iterable[float]) -> list[float]:
    """The sum after each step, as the recorder computes it (float additions)."""
    values = []
    for step in steps:
        current = current + step
        values.append(current)
    return values


def safe_moment(now_ts: float, window: tuple[int, int] = SAFE_MINUTES) -> bool:
    """Whether `now` is far enough from an hour boundary to write."""
    minute = int(now_ts % HOUR) // 60
    return window[0] <= minute <= window[1]


def stale_reason(last_planned_start: float | None, now_ts: float) -> str | None:
    """Why a plan must not be written now, or None.

    The plan must end with the last complete hour; any newer hour was compiled
    from the damaged short-term sums and would be missing from the plan.
    """
    if not safe_moment(now_ts):
        return "near_hour_boundary"
    last_complete = float(int(now_ts) - int(now_ts) % HOUR - HOUR)
    if last_planned_start is None or float(last_planned_start) != last_complete:
        return "stale"
    return None


# ---------------------------------------------------------------- preview


def monthly(
    rows: Sequence[Mapping[str, Any]], base_sum: float, month_of: Callable[[float], str]
) -> dict[str, float]:
    """Change per month (by the local month of each row's start)."""
    result: dict[str, float] = {}
    previous = base_sum
    for row in rows:
        value = row.get("sum")
        if value is None:
            continue
        month = month_of(float(row["start"]))
        result[month] = result.get(month, 0.0) + float(value) - previous
        previous = float(value)
    return result


def month_table(
    before: Mapping[str, float], after: Mapping[str, float], digits: int = 2
) -> list[dict[str, Any]]:
    """Months side by side; huge values stay in scientific notation."""

    def show(value: float | None) -> float | str | None:
        if value is None:
            return None
        return f"{value:.6g}" if abs(value) >= 1e9 else round(value, digits)

    return [{"month": m, "before": show(before.get(m)), "after": show(after.get(m))}
            for m in sorted(set(before) | set(after))]


def rows_match(
    planned: Sequence[Mapping[str, Any]], current: Sequence[Mapping[str, Any]], key: str, tol: float
) -> bool:
    """Whether every planned row is in `current` with the same `key` (within `tol`)."""
    by_start = {float(r["start"]): r.get(key) for r in current}
    for row in planned:
        value = by_start.get(float(row["start"]))
        if value is None or row.get(key) is None or abs(float(value) - float(row[key])) > tol:
            return False
    return True
