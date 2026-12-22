# Statistics Guard

**English** · [Česky](README.cs.md)

[![SolarML pilot](https://img.shields.io/badge/SolarML-join%20the%20pilot-F7B500.svg)](https://solarml.cz/en/pilot?utm_source=github&utm_medium=readme&utm_campaign=statisticsguard)

A Home Assistant integration that finds and corrects meter glitches in the long-term energy statistics.

> **Status:** v0.4.0. Adds a previewed rebuild of series whose sums were destroyed, including their money statistics; see [CHANGELOG](CHANGELOG.md) (Czech).

## The problem

When an energy meter briefly reports zero, or goes unavailable and comes back, Home Assistant treats the return to the real reading as newly produced or consumed energy. One hour then holds the whole lifetime reading of the meter, and the Energy dashboard shows thousands of kWh for that day, month and year.

## What it does

- Scans the hourly statistics of the sensors used by the Energy dashboard (or the sensors you choose).
- Flags every hour that holds more energy than your installation could physically deliver in the time it covers. The limit is a power in kW (set it to your main breaker, for example 25; the default is 100). After a sensor outage the first hour back holds everything measured meanwhile, so it is allowed the limit for every hour of the outage and is not treated as a glitch. The gap is measured to the real previous row, however far back it is. When no previous row can be found, the hour is only reported for review and never corrected automatically. The same holds for values too large for exact floating-point sums (above 10¹² kWh) and for a jump that a later drop takes back.
- Corrects a flagged hour to an estimate instead of zero: the median of the same hour of day on the three days before and after. A solar meter that glitched at night gets about zero, a house meter its usual load. The correction itself is the same operation as *Developer tools → Statistics → Adjust sum*.
- Before correcting, reads the hour again: if it already holds the estimate nothing is written, if someone changed it the glitch is left alone, otherwise only the remaining difference is sent.
- Places the correction at the 5-minute row where the jump happened when the 5-minute data of that hour are complete, so the detailed graph has no negative step. An hour with several jumps gets one correction per jump and keeps the energy of its other 5-minute rows. The start of the hour is used only when the 5-minute data are really missing; when they exist but do not explain the hour, nothing is written.
- Counts a fix as made only after reading it back from the database. A correction the recorder has not shown within 30 seconds stays *unverified* and is never sent again automatically. Every correction is stored before it is sent, so a restart cannot apply it twice.
- Keeps a history of its fixes, so each one can be undone: undo takes back exactly the recorded corrections at their own times. A fix that took off a value too large for exact sums, or one replaced by a rebuild, is never undone.
- Finds series whose sums no longer follow the meter: a sum that fell without a meter reset, a sum that stays flat while the meter counts, and sums so large (after a giant glitch) that small increments are lost. It also checks the money statistics the Energy dashboard uses for those meters (cost or compensation) for hours no price explains; the kW limit is never applied to money.
- Rebuilds such a series on request (see below).

## Rebuilding a damaged series

When a meter reports, say, 10²⁰ kWh for a few seconds, the cumulative sum becomes so large that its small real increments are lost. Subtracting the glitch later leaves a sum that stays at zero while the meter keeps counting, and the Energy dashboard shows negative or empty months. Adjusting sums cannot bring that energy back; the meter readings kept it.

The rebuild takes an *anchor*, the last hour before the damage whose sum is still right, and sets every later hour to `anchor sum + reading − anchor reading`, as long as the readings rise monotonically (gaps stay gaps). Its money statistic is rebuilt alongside: within one reset cycle from its own readings, and in an hour where the cycle restarted (a bogus value) from the clean energy of that hour times the median price of the normal hours within three days. Negative prices are fine.

It is a manual, two-step action:

1. Press **Rebuild damaged series** (or call `statistics_guard.rebuild`, optionally with `statistic_id` and `anchor`). Nothing is written: a notification and the `Damaged series` sensor show the preview: anchor, number of rows, monthly totals before and after, the money rows and the priced hours.
2. If it looks right, call `statistics_guard.rebuild` with the `preview_id` from the preview, between minute 8 and 50 of the hour, before the next hour is compiled. A preview older than that is refused.

On confirmation the original rows are saved to `.storage/statistics_guard.<entry>.rebuild_<id>` first and the operation goes into the journal. The 5-minute rows of the running hour are adjusted first, because the next hourly row continues from the last 5-minute sum (a sum of 10²⁰ is taken to exactly 0 and then to the target in two steps); then the hourly rows are written as absolute values, so a repeated rebuild changes nothing. Finally every hourly sum and the last 5-minute sum are read back. The 5-minute rows of earlier hours are not rewritten.

## Two modes

| Mode | Behaviour |
|---|---|
| **Manual** (default) | Glitches are reported in a notification and wait until you press **Fix found glitches**. |
| **Automatic** | Glitches found by the regular scan of the last days are corrected right away, at most 3 per scan and none marked for review. Findings from a whole-history scan still wait for the button. |

## Entities

- `Glitches to fix`: number waiting, with the list in its attributes
- `Fixes made`: number of recorded corrections (for audit), with the list and the counts `verified`, `unknown`, `five_minute_spikes`, `needs_reconstruction` and `superseded` in its attributes
- `Damaged series`: number of series that need a rebuild; the attributes hold the damaged ranges, the waiting preview and the last rebuilds
- `Scan whole history`, `Show found glitches`, `Fix found glitches`, `Undo last fix`, `Rebuild damaged series`: buttons

### Where the glitches are

The **Show found glitches** button lists the waiting glitches in a notification: meter, hour, bogus energy and the estimate that replaces it.

For a permanent overview on a dashboard, add a Markdown card (find the entity ID on the integration page):

```yaml
type: markdown
title: Statistics glitches
content: "{{ state_attr('sensor.statistics_guard_glitches_to_fix', 'report') }}"
```

The `Fixes made` sensor has a `report` attribute too. For each fix it shows the original increase (kept for audit, not the current value), the target increase, the increase read back after the fix, and when and how finely it was verified (hourly; 5-minute clean, needing a check, or unavailable). A correction changes only the sums: the recorded `state` of the meter stays as it was, so a large `state` is not a sign of a missing fix. Fixes made by version 0.2 or older are checked once by reading after the upgrade; nothing is written for them.

Services `statistics_guard.scan`, `fix`, `undo` and `ignore` do the same for automations; `fix`, `undo` and `ignore` accept one `issue_id`. `statistics_guard.rebuild` makes a preview, or writes one when given its `preview_id`.

## Smarter control with SolarML (pilot program)

SolarML is an add-on for Home Assistant that plans and controls your battery, inverter, EV charger and water heating from the PV forecast, your household consumption and electricity prices. It learns your consumption from its own power measurements, not from the energy sums that Statistics Guard corrects, so neither needs the other: Statistics Guard keeps the history in the Energy dashboard right, SolarML plans the hours ahead. This integration stays fully usable without SolarML.

We're looking for pilot testers with solar PV and Home Assistant. **[Join the pilot →](https://solarml.cz/en/pilot?utm_source=github&utm_medium=readme&utm_campaign=statisticsguard)**

## Installation

1. HACS → **⋮** → **Custom repositories** → add this repository, type **Integration**.
2. Download **Statistics Guard** and restart Home Assistant.
3. Settings → Devices & services → **Add integration** → Statistics Guard.

## Limits

- Only energy statistics (kWh, Wh, MWh …) are checked.
- The energy of a corrected hour is an estimate, not a measurement. A rebuild uses the meter readings, which are better evidence than the destroyed sums, but not an independent measurement.
- Rebuilt money uses the prices of nearby hours where a reset cycle restarted; it is not the original tariff.
- A correction changes recorded history. Start in manual mode and review what is found.
