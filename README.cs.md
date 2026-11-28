# Statistics Guard

[English](README.md) · **Česky**

Integrace pro Home Assistant, která v dlouhodobých statistikách energie hledá a opravuje chyby měřičů.

> **Stav:** první návrh (v0.1.0), v Home Assistantu zatím nespuštěný.

## Problém

Když měřič energie krátce nahlásí nulu, nebo vypadne a vrátí se, vezme Home Assistant návrat na skutečný stav jako nově vyrobenou nebo spotřebovanou energii. Jedna hodina pak obsahuje celý stav počítadla a panel Energie ukazuje za ten den, měsíc i rok tisíce kWh.

## Co dělá

- Prochází hodinové statistiky senzorů z panelu Energie (nebo senzorů, které vybereš).
- Označí každou hodinu, ve které je víc energie, než instalace za daný čas fyzicky dokáže dodat. Mez je výkon v kW (nastav ji podle hlavního jističe, například 25; výchozí je 100). Po výpadku senzoru nese první hodina všechno naměřené mezitím, proto se jí mez počítá za každou hodinu výpadku a za chybu se nepovažuje.
- Označenou hodinu neopraví na nulu, ale na odhad: medián stejné hodiny ze tří dnů před a po. FVE s chybou v noci dostane zhruba nulu, elektroměr domu svůj obvyklý odběr. Samotná oprava je stejná operace jako *Nástroje pro vývojáře → Statistiky → Upravit součet*.
- Vede historii oprav, takže každou jde vrátit.

## Dva režimy

| Režim | Chování |
|---|---|
| **Ručně** (výchozí) | Chyby se ohlásí v oznámení a čekají, dokud nestiskneš **Opravit nalezené chyby**. |
| **Automaticky** | Chyby nalezené pravidelnou kontrolou posledních dnů se opraví hned. Nálezy z kontroly celé historie dál čekají na tlačítko. |

## Entity

- `Chyby k opravě`: počet čekajících, seznam je v atributech
- `Provedené opravy`: počet oprav, seznam je v atributech
- `Zkontrolovat celou historii`, `Zobrazit nalezené chyby`, `Opravit nalezené chyby`, `Vrátit poslední opravu`: tlačítka

### Kde chyby jsou

Tlačítko **Zobrazit nalezené chyby** vypíše čekající chyby do oznámení: měřič, hodina, chybná energie a odhad, kterým se nahradí.

Pro trvalý přehled na nástěnce přidej kartu Markdown (ID entity najdeš na stránce integrace):

```yaml
type: markdown
title: Chyby ve statistikách
content: "{{ state_attr('sensor.statistics_guard_chyby_k_oprave', 'report') }}"
```

Stejný atribut `report` má i senzor `Provedené opravy`.

Služby `statistics_guard.scan`, `fix`, `undo` a `ignore` dělají totéž pro automatizace; `fix`, `undo` a `ignore` přijímají jedno `issue_id`.

## Instalace

1. HACS → **⋮** → **Vlastní repozitáře** → přidej tento repozitář, typ **Integrace**.
2. Stáhni **Statistics Guard** a restartuj Home Assistant.
3. Nastavení → Zařízení a služby → **Přidat integraci** → Statistics Guard.

## Omezení

- Kontrolují se jen statistiky energie (kWh, Wh, MWh …).
- Energie opravené hodiny je odhad, ne měření.
- Oprava mění zaznamenanou historii. Začni v ručním režimu a nálezy si projdi.
