# Statistics Guard

**English** · [Česky](README.cs.md)

A Home Assistant integration that finds and corrects meter glitches in the long-term energy statistics.

> **Status:** v0.3.0. Corrections are now read back and verified; see [CHANGELOG](CHANGELOG.md) (Czech).

## The problem

When an energy meter briefly reports zero, or goes unavailable and comes back, Home Assistant treats the return to the real reading as newly produced or consumed energy. One hour then holds the whole lifetime reading of the meter, and the Energy dashboard shows thousands of kWh for that day, month and year.

## What it does

- Scans the hourly statistics of the sensors used by the Energy dashboard (or the sensors you choose).
- Flags every hour that holds more energy than your installation could physically deliver in the time it covers. The limit is a power in kW (set it to your main breaker, for example 25; the default is 100). After a sensor outage the first hour back holds everything measured meanwhile, so it is allowed the limit for every hour of the outage and is not treated as a glitch. The gap is measured to the real previous row, however far back it is. When no previous row can be found, the hour is only reported for review and never corrected automatically. The same holds for values too large for exact floating-point sums (above 10¹² kWh) and for a jump that a later drop takes back.
- Corrects a flagged hour to an estimate instead of zero: the median of the same hour of day on the three days before and after. A solar meter that glitched at night gets about zero, a house meter its usual load. The correction itself is the same operation as *Developer tools → Statistics → Adjust sum*.
- Before correcting, reads the hour again: if it already holds the estimate nothing is written, if someone changed it the glitch is left alone, otherwise only the remaining difference is sent.
- Places the correction at the 5-minute row where the jump happened when the 5-minute data of that hour are complete, so the detailed graph has no negative step; otherwise at the start of the hour.
- Counts a fix as made only after reading it back from the database. A correction the recorder has not shown within 30 seconds stays *unverified* and is never sent again automatically. Every correction is stored before it is sent, so a restart cannot apply it twice.
- Keeps a history of its fixes, so each one can be undone: undo takes back exactly the recorded corrections at their own times.

## Two modes

| Mode | Behaviour |
|---|---|
| **Manual** (default) | Glitches are reported in a notification and wait until you press **Fix found glitches**. |
| **Automatic** | Glitches found by the regular scan of the last days are corrected right away, at most 3 per scan and none marked for review. Findings from a whole-history scan still wait for the button. |

## Entities

- `Glitches to fix`: number waiting, with the list in its attributes
- `Fixes made`: number of corrections, with the list in its attributes
- `Scan whole history`, `Show found glitches`, `Fix found glitches`, `Undo last fix`: buttons

### Where the glitches are

The **Show found glitches** button lists the waiting glitches in a notification: meter, hour, bogus energy and the estimate that replaces it.

For a permanent overview on a dashboard, add a Markdown card (find the entity ID on the integration page):

```yaml
type: markdown
title: Statistics glitches
content: "{{ state_attr('sensor.statistics_guard_glitches_to_fix', 'report') }}"
```

The `Fixes made` sensor has a `report` attribute too. For each fix it shows the original increase (kept for audit, not the current value), the target increase, the increase read back after the fix, and when and how finely it was verified (hourly; 5-minute clean, needing a check, or unavailable). A correction changes only the sums: the recorded `state` of the meter stays as it was, so a large `state` is not a sign of a missing fix. Fixes made by version 0.2 or older are checked once by reading after the upgrade; nothing is written for them.

Services `statistics_guard.scan`, `fix`, `undo` and `ignore` do the same for automations; `fix`, `undo` and `ignore` accept one `issue_id`.

## Installation

1. HACS → **⋮** → **Custom repositories** → add this repository, type **Integration**.
2. Download **Statistics Guard** and restart Home Assistant.
3. Settings → Devices & services → **Add integration** → Statistics Guard.

## Limits

- Only energy statistics (kWh, Wh, MWh …) are checked.
- The energy of a corrected hour is an estimate, not a measurement.
- A correction changes recorded history. Start in manual mode and review what is found.
