# Kontrola údajných neprovedených oprav statistik

Kontrola: **11. 12. 2026**, živá data načtena od **14:24 UTC**. Home Assistant **2026.12.1**, časová zóna **Europe/Prague**, Statistics Guard **0.2.0**, kontrolovaný commit **8096b5c**. Jde o review a návrh pro programátora: **na HA nebylo nic změněno, nebyla spuštěna oprava, undo, služba, restart ani změna konfigurace**. Kód integrace se v tomto review nemění.

## Výsledek a příčina

**Všech devět uložených oprav je v hodinových dlouhodobých statistikách aplikováno.** Aktuální `change` odpovídá uloženému odhadu a rozdílu dvou sousedních `sum`. Správné jsou také příslušné denní a měsíční agregace. Hypotéza „recorder požadavky vůbec nezapsal“ ani chyba znaménka, jednotky nebo posunu hodin se na těchto datech nepotvrdila. **Devět korekcí se nesmí znovu plošně aplikovat.**

Zjištěny byly jiné konkrétní problémy:

1. **Oprava celé hodiny nezajistí správné pětiminutové přírůstky.** U FVE 8. 12. zůstala v 20:40 místního času špička **+10 943,3 kWh**, proti níž oprava vytvořila v 20:00 **−10 943,3 kWh**. Hodinový výsledek je nula, pětiminutový graf zůstává poškozený. Příčina: `async_fix()` předává začátek hodiny místo začátku pětiminutového intervalu s chybným skokem.
2. **EVCC byl opraven na základě nesprávné délky intervalu.** Mezi předchozím záznamem a „chybnou hodinou“ je **90 hodin**, v historii ale stojí `hours_covered: 1`. Odečtených **42,171 kWh** může představovat skutečné nabíjení za výpadek. Detektor bez předchozího řádku na začátku omezeného časového okna předpokládá jednu hodinu; tuto chybu jsem reprodukoval nad živými daty lokálně. Přesný okamžik původního skenu historie neukládá, proto nelze zpětně dokázat jeho konkrétní okno.
3. **„Provedená oprava“ dnes znamená odeslání do fronty, nikoli ověřený zápis.** Historie se ukládá bez kontroly výsledku a další skeny její ID vynechávají. Je to skutečná chyba spolehlivosti, ale nevysvětluje aktuální stav těchto devíti hodin: jejich zápis se podařil.
4. **Historický report dál ukazuje původní chybnou energii.** `FixedSensor` používá stejné `describe()` a `report()` jako čekající nálezy. Velká čísla v atributu `fixes.bogus_energy`, v tabulce historie nebo ve statistice `state` nejsou důkazem neprovedené korekce.

**Nelze zatím určit příčinu uživatelem popsaného velkého čísla v konkrétním dlouhodobém grafu Energie.** Stejná data přes nové API dotazy problém neukazují a běžný energetický přehled používá hodinové či vyšší agregace. Nález pětiminutových špiček proto není důkazem chyby měsíčního přehledu. K rozlišení zbývá přesný název grafu, `statistic_id`, období a zobrazená hodnota; případnou chybu karty/cache není správné vydávat za ověřenou příčinu.

## Metoda a hranice důkazů

- Přečteno projektové `CLAUDE.md` z hlavního checkoutu; v review worktree není verzované. Přečtena nasazená `guard.py` přes SSH: obsah odpovídá review commitu, rozdíl místní kopie tvořil pouze BOM vzniklý při uložení.
- Přes HA WebSocket pouze čtení: `get_config`, `get_states`, `energy/get_prefs`, `recorder/list_statistic_ids` a `recorder/statistics_during_period`. Všech pět dotčených statistik má `source: recorder`, `has_sum: true`, `unit_class: energy`, uloženou i zobrazovanou jednotku **kWh**.
- Pro každou opravu načteno okolí hodiny, `5minute`, `day`, `month`, typy `change`, `sum`, `state`, `last_reset`, explicitně `units: {"energy": "kWh"}`. Navíc načteny hodinové, denní a měsíční statistiky všech pěti ID od 1. 1. 2026 do času kontroly.
- **Devět kontrol** `current_change ≈ estimate` a `current_sum − previous_sum ≈ estimate` prošlo. **1 343 denních a 48 měsíčních řádků** souhlasí se součtem dostupných hodinových přírůstků daného období, tolerance `1e-6 kWh`. Nejde o potvrzení úplnosti měření v obdobích s výpadky.
- Hodnota **před opravou** níže pochází z uložené historie integrace. Hodnota **po opravě** je nově přečtená databázová statistika. Nebyl k dispozici nezávislý snapshot databáze před listopadovým zásahem; jeho absolutní `sum` zde nevydávám za změřenou hodnotu.
- WebSocket vrací `start`/`end` v **milisekundách**, interní Python API a uložená historie používají **sekundy**. Při porovnání bylo provedeno dělení 1 000. To není chyba nynější integrace, která volá interní Python API.
- Přístupový token byl čten jen z přiděleného lokálního souboru. Do repozitáře nepatří token, konfigurace připojení k databázi, celé stavy HA ani celé provozní logy. S databází nebylo navázáno přímé spojení.

Příklad skutečně použitého čtecího dotazu:

```json
{
  "id": 1,
  "type": "recorder/statistics_during_period",
  "start_time": "2026-12-08T18:00:00+00:00",
  "end_time": "2026-12-08T21:00:00+00:00",
  "statistic_ids": ["sensor.growatt_mod_pv_energy_total"],
  "period": "5minute",
  "types": ["change", "sum", "state", "last_reset"],
  "units": {"energy": "kWh"}
}
```

## Historie a všech devět hodin

Zdroj historie: `/config/.storage/statistics_guard.01M8GS565C17ZF965QM8NM8CE9`, formát `version: 1`, `minor_version: 1`. Obsah: `pending: []`, devět položek `log`, `ignored: []`, `full_scan_done: true`. Živý senzor provedených oprav má hodnotu **9**, čekající nálezy **0**, režim **manual**.

**Upřesnění zadání:** prvních sedm položek má `fixed_at` **2026-11-28T10:04:59.011…+00:00**; poslední dvě mají **2026-12-08T21:58:55.274…+00:00**. Nejde o devět oprav provedených současně 28. listopadu.

Zkratky používané v tabulkách:

| Zkratka | `statistic_id` |
|---|---|
| PV | `sensor.growatt_mod_pv_energy_total` |
| Charge | `sensor.growatt_mod_battery_charge_total` |
| Discharge | `sensor.growatt_mod_battery_discharge_total` |
| 2NP | `sensor.sdm630_2np_2npsmartmeter_import_total` |
| EVCC | `sensor.evcc_pres_cestu_charge_total_import` |

Všechny energetické hodnoty jsou **kWh**. Čísla jsou pro čitelnost zaokrouhlena; záporná nula kolem `−1,8e-12` je numerická odchylka, nikoli záporná spotřeba.

| # | Statistika | Hodina Europe/Prague | Hodina UTC / uložené `start` | `change` před, z historie | Uložený `adjustment` | Odhad | Aktuální `change` |
|---|---|---|---|---:|---:|---:|---:|
| 1 | Discharge | 2026-08-15 16:00 +02:00 | 14:00 / 1786802400 | 87,400 | −87,050 | 0,350 | 0,350 |
| 2 | Charge | 2026-06-03 23:00 +02:00 | 21:00 / 1780520400 | 25,700 | −25,700 | 0 | ≈0 |
| 3 | Charge | 2026-08-15 16:00 +02:00 | 14:00 / 1786802400 | 83,700 | −83,500 | 0,200 | 0,200 |
| 4 | PV | 2026-08-20 04:00 +02:00 | 02:00 / 1787191200 | 8 654,000 | −8 654,000 | 0 | 0 |
| 5 | PV | 2026-08-22 05:00 +02:00 | 03:00 / 1787367600 | 8 727,500 | −8 727,500 | 0 | 0 |
| 6 | PV | 2026-11-24 23:00 +01:00 | 22:00 / 1795557600 | 10 893,100 | −10 893,100 | 0 | ≈0 |
| 7 | 2NP | 2026-02-02 23:00 +01:00 | 22:00 / 1770069600 | 4 672,610 | −4 672,195 | 0,415 | 0,415 |
| 8 | EVCC | 2026-12-02 15:00 +01:00 | 14:00 / 1796220000 | 42,171 | −42,171 | 0 | ≈0 |
| 9 | PV | 2026-12-08 20:00 +01:00 | 19:00 / 1796756400 | 10 943,300 | −10 943,300 | 0 | ≈0 |

Součty přímo z nových dotazů dokazují opravu v očekávaném intervalu:

| # | `sum` předchozího dostupného řádku | `sum` opravované hodiny | Aktuální `state` opravované hodiny |
|---|---:|---:|---:|
| 1 | 4 279,400 | 4 279,750 | 7 697,100 |
| 2 | 3 348,900 | 3 348,900 | 6 488,400 |
| 3 | 4 234,700 | 4 234,900 | 7 457,900 |
| 4 | 9 045,300 | 9 045,300 | 8 654,000 |
| 5 | 9 118,800 | 9 118,800 | 8 727,500 |
| 6 | 11 284,400 | 11 284,400 | 10 893,100 |
| 7 | 2 034,810 | 2 035,225 | 2 191,050 |
| 8 | 3 354,547 | 3 354,547 | 9 849,964 |
| 9 | 11 334,600 | 11 334,600 | 10 943,300 |

Předchozí řádek je u #8 vzdálen 90 hodin, u ostatních jednu hodinu. V okolních hodinách se nevyskytuje přesunutá kladná/záporná chyba stejné velikosti. V aktuálně dostupných hodinových datech roku 2026 těchto pěti statistik nebyl žádný kladný přírůstek nad 25 kWh; EVCC má jiný, starší záporný skok `−3 508,167 kWh` dne 5. 8. 04:00 UTC po 357hodinové mezeře, mimo devět posuzovaných oprav.

`state` je historický stav fyzického počítadla, který úprava součtu nemění. Ani absolutní `sum` se po opravě nemá rovnat nule: jde o kumulativní statistiku, nikoli o energii dané hodiny.

## Denní a měsíční výsledky

| Statistika | Den Europe/Prague | Aktuální denní `change` | Měsíc | Aktuální měsíční `change` |
|---|---|---:|---|---:|
| Discharge | 2026-08-15 | 17,750 | 2026-08 | 227,550 |
| Charge | 2026-06-03 | 1,700 | 2026-06 | 396,400 |
| Charge | 2026-08-15 | 9,000 | 2026-08 | 201,400 |
| PV | 2026-08-20 | 40,900 | 2026-08 | 1 164,800 |
| PV | 2026-08-22 | 23,900 | 2026-08 | 1 164,800 |
| PV | 2026-11-24 | ≈0 | 2026-11 | 251,300 |
| 2NP | 2026-02-02 | 20,195 | 2026-02 | 137,885 |
| EVCC | 2026-12-02 | 46,504 | 2026-12, průběžně | 415,743 |
| PV | 2026-12-08 | 0,100 | 2026-12, průběžně | 32,800 |

Únorová 2NP statistika neobsahuje celý měsíc; její malé číslo není důkaz úplného měření. Prosincová čísla platí jen do okamžiku dotazu. Srpnová výroba PV **1,1648 MWh** ani listopadová **0,2513 MWh** původní obří špičky neobsahují.

## Pětiminutová chyba: přesný důkaz a mechanismus

U oprav #1–#7 vrací dotaz kolem původní hodiny prázdný výsledek `5minute`. Staré krátkodobé řádky již nejsou dostupné; dnešní čtení nedokáže určit jejich tehdejší rozložení v hodině. Dostupná data PV kolem #9:

| Čas 8. 12. Europe/Prague | UTC | `state` | `sum` | `change` |
|---|---|---:|---:|---:|
| 19:55 | 18:55 | 10 943,300 | 11 334,600 | 0 |
| 20:00 | 19:00 | 10 943,300 | 391,300 | −10 943,300 |
| 20:05–20:35 | 19:05–19:35 | 10 943,300 | 391,300 | 0 v každém řádku |
| 20:40 | 19:40 | 10 943,300 | 11 334,600 | +10 943,300 |
| 20:45–20:55 | 19:45–19:55 | 10 943,300 | 11 334,600 | 0 v každém řádku |

API posune každý krátkodobý `sum` od předaného okamžiku. Guard předal **19:00 UTC**, původní nárůst však leží až v **19:40 UTC**. Proto se před nárůstem vytvoří záporný schod; na původním kladném skoku jsou oba sousední součty posunuty stejně, takže jeho rozdíl zůstává. Poslední součet hodiny je přitom správný a dlouhodobá statistika také.

**Lokální aritmetická simulace nad vrácenými řádky:** kompenzace `+10 943,3` od 19:00 a korekce `−10 943,3` od 19:40 odstraní oba pětiminutové schody; poslední součet zůstane beze změny. Tato simulace nebyla odeslána HA.

Další odlišný jev: první dostupný pětiminutový řádek EVCC 2. 12. **15:40 místního času** má `sum = change = 3 354,547 kWh`, protože pro tuto statistiku již není dostupný předchozí krátkodobý řádek. HA při absenci předchůdce odvozuje `change` vůči nule. Stejný jev se objevil na levém okraji dostupných krátkodobých dat PV a baterií. **To není nezapsaná korekce ani důvod odečíst celý tento součet.** Hodinová historie má předchůdce a tento začátek krátkodobé řady správně nepovažuje za novou energii.

## EVCC: ztracený předchůdce na hranici skenu

Před opravovaným řádkem EVCC jsou poslední dlouhodobá data:

- **28. 11. 2026 20:00 UTC**: `state = 9 807,793`, `sum = 3 354,547`.
- **2. 12. 2026 14:00 UTC**: `state = 9 849,964`, současný `sum = 3 354,547`, původní zaznamenaný `change = 42,171`.

Rozdíl stavů je přesně **42,171 kWh** za **90 hodin**, průměrně **0,4686 kW**. Z těchto dat nelze tvrdit, že bylo fyzicky nemožné energii spotřebovat. Historie přesto uložila `hours_covered = 1`.

`guard.py:155` běžně čte poslední tři dny; `detect.py:79` pro první vrácený řádek použije jednu hodinu. HA sice dokáže vrátit `change` vůči předchůdci mimo požadované okno, ale detektor nezná jeho čas. Tím může legitimní energii nahromaděnou za delší výpadek vyhodnotit jako hodinovou chybu.

Při lokálním přepočtu byl jediný opravený `change` EVCC nahrazen původní hodnotou z historie. `find_glitches(..., 25)` nad celou posloupností tento řádek **neoznačil**; nad oknem bez předchozího řádku ho označil s **`hours_covered = 1`**. Závada je tedy reprodukovaná, nikoli pouze odhadnutá. Zda 42,171 kWh skutečně odpovídá nabíjení, je před případným vrácením nutné potvrdit z evidence EVCC nebo s uživatelem.

## Skutečné API Home Assistantu a obnova hodnot

Kontrolovány stažené zdroje tagu **2026.12.1**, ne API podle paměti. Funkce `async_adjust_statistics` a `adjust_statistics` byly porovnány také s tagem **2026.11.3**: jejich těla jsou shodná. To nepřisuzuje verzi 2026.11.3 listopadovému zásahu s absolutní jistotou, pouze ověřuje relevantní předchozí vydání.

| Zdroj | Ověřené chování |
|---|---|
| [recorder/core.py, `async_adjust_statistics`](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/recorder/core.py#L596) | Synchronní callback se čtyřmi argumenty `(statistic_id, start_time, sum_adjustment, adjustment_unit)`, návrat `None`; pouze vloží `AdjustStatisticsTask` do fronty. Název `async_` zde neznamená coroutine ani dokončený zápis. |
| [recorder/statistics.py, `adjust_statistics`](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/recorder/statistics.py#L3050) | Převádí jednotku a v transakci upravuje obě tabulky. Krátkodobou od zadaného času, hodinovou od času s minutou nastavenou na nulu. Chybějící metadata vedou k návratu bez změny. |
| [recorder/statistics.py, `_adjust_sum_statistics`](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/recorder/statistics.py#L873) | SQL filtr je `start_ts >= hranice`, změna `sum = sum + adjustment`. Nemění `state` ani `last_reset`. Není vyžadována existence řádku přesně na hranici. |
| [recorder/tasks.py, `AdjustStatisticsTask`](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/recorder/tasks.py#L225) a [recorder/util.py, retry wrapper](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/recorder/util.py#L870) | Obnovitelná databázová chyba může úlohu znovu zařadit. Trvalý `OperationalError` se loguje a vrací se dokončení bez úspěchové informace pro Guard. Další SQL chyby řeší recorder. |
| [recorder/core.py, zpracování úloh](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/recorder/core.py#L951) a [čekání na commit](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/recorder/core.py#L1375) | Chyby úlohy se synchronně nevrátí volajícímu Guardu. `async_block_till_done()` pomáhá synchronizovat frontu, ale není potvrzením úspěchu konkrétní korekce; rozhoduje následné čtení. |
| [recorder/statistics.py, `_augment_result_with_change`](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/recorder/statistics.py#L2072) | `change` se počítá z rozdílů `sum`, při chybějícím předchůdci od nuly. Denní/měsíční redukce vychází z hodinové tabulky, nejde o další nezávislý uložený součet, který by Guard zapomněl opravit. |
| [recorder/websocket_api.py](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/recorder/websocket_api.py#L218) | Převádí interní sekundové timestampy výsledku na milisekundy pro WebSocket. |

Pozor při novém návrhu: hodinová hranice se implementuje přes `start_time.replace(minute=0)`, nikoli úplným zaokrouhlením sekund a mikrosekund. Používat přesný začátek dostupného pětiminutového řádku, se sekundami a mikrosekundami nula. Současných devět timestampů tuto podmínku splňuje.

Běžná kompilace neobnovuje staré chyby: [kontrola již zpracovaného intervalu](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/recorder/statistics.py#L771) chrání existující běhy a [hodinová kompilace](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/recorder/statistics.py#L565) bere poslední krátkodobý součet. [Sensor recorder](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/sensor/recorder.py#L771) navazuje na uložený `sum`; nový reset může vytvořit **novou** chybu v novém čase. Všechny dotčené entity mají `total_increasing` a načtené řádky `last_reset: null`; chybějící `last_reset` nevylučuje reset detekovaný poklesem stavu.

Restart/reload Guardu načítá historii a znovu ji neaplikuje. `async_undo()` by původní skok naopak vrátil a přidal ID do `ignored`; aktuální historie má všech devět položek a prázdné `ignored`. Nejsou důkazy, že zde působil undo, import, obnova databáze nebo přepis statistik jinou integrací. Běžné odstranění a nové přidání samotného Guardu také nemá kód obnovující staré součty. Ruční import či obnova DB by je přepsat mohly, jejich výskyt ale kontrola neprokázala.

### Co skutečně používá panel Energie

[Manifest HA 2026.12.1](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/components/frontend/manifest.json) připíná frontend **20261125.5**. V jeho [energetickém datovém zdroji](https://github.com/home-assistant/frontend/blob/20261125.5/src/data/energy.ts#L937) je pro energii `types: ["change"]`; [volba periody](https://github.com/home-assistant/frontend/blob/20261125.5/src/data/energy.ts#L2680) standardně používá `hour`, `day` nebo `month`. Jemná perioda `5minute` v této cestě slouží výkonovým `mean`. [Solární graf](https://github.com/home-assistant/frontend/blob/20261125.5/src/panels/lovelace/cards/energy/energy-solar-graph-data.ts#L202) pracuje s `change`, nikoli s `state`.

Živé `energy/get_prefs` odkazuje na stejné PV a bateriové statistiky i 2NP/EVCC mezi zařízeními. Nejde tedy o zjištěný překlep jejich ID. Dashboard současně obsahuje i jiné zdroje; toto review necertifikuje všechny jeho senzory ani vlastní kartu UltimatePower. Pětiminutový problém může vysvětlovat detailní graf statistiky, ne ověřeně standardní měsíční energetický přehled.

### Provozní logy

Přečteno `ha core logs -n 100000`. Vrácený výřez pokrýval **10. 12. 2026 22:00:06 až 11. 12. 2026 15:24:06 místního času**. V něm nebyla nalezena chyba `statistics_guard`, úpravy statistik ani recorderu; je přítomné běžné upozornění loaderu na vlastní integraci. Tento výřez **nepokrývá** 28. 11. 10:04 UTC ani 8. 12. 21:58 UTC, takže nepřítomnost chyby v něm nic nedokazuje o těchto zásazích.

V `/config` není aktuální `home-assistant.log`; `home-assistant.log.1` a `.old` mají datum listopad **2025**, `.fault` je prázdný. Požadované historické logy se těmito dostupnými čteními nepodařilo získat; mohly být odrotované. Nebylo prokázáno, že neexistují v jiné archivaci. Závěr o aplikovaných opravách stojí na statistikách, nikoli na odhadu z logů.

## Navržené změny

Následující změny jsou zadání pro programátora; v tomto commitu nejsou implementované.

1. **`guard.py:266`, `guard.py:296` — ověřovat výsledek fix i undo.** Před zápisem načíst čerstvý cílový řádek, skutečného předchůdce a kontrolní následující řádky; ověřit ID, jednotku, uzavřenou hodinu a očekávanou výchozí hodnotu. Pokud je `change` už roven odhadu, neodesílat další zápis. Po zařazení počkat s timeoutem na recorder a opakovaně číst výsledek, dokud není ověřený nebo stav vyžaduje kontrolu. Až potom aktualizovat počítadlo „provedeno“, vyřadit nález a logovat úspěch. Pouhý `await` na `async_adjust_statistics()` není oprava — funkce vrací `None`. **Ověření:** úspěšný zápis, chybějící metadata, chyba DB, opožděná fronta a timeout; neúspěch nesmí vytvořit falešně ověřenou opravu. Timeout nesmí automaticky znovu odeslat potenciálně stále běžící úlohu.

2. **`guard.py` — serializace a trvalý záznam rozpracované operace.** Sdílený `asyncio.Lock` pro fix/undo/reconcile a koordinace se skenem. Před odesláním uložit jednoznačné ID operace, jednotku, cílové hranice, částky a kontrolní hodnoty `sum` před/po; oddělit stavy připraveno/odesláno/ověřeno/nejasné. Po pádu porovnat databázi se snapshotem, nikoli automaticky přehrávat zápis. Nejasný nebo cizí zásah zastaví další změny. **Ověření:** dvojí souběžný fix, fix proti undo, pád mezi uložením záměru a odesláním, pád po commitu DB před uložením výsledku. Druhý pokus nesmí energii znovu odečíst. Lock nechrání proti cizím integracím; nesoulad snapshotu vyžaduje novou kontrolu.

3. **`guard.py:266` — rozlišit hodinu nálezu a skutečné začátky korekcí.** Zachovat `issue.start` jako identitu hodiny, ale ukládat například `adjustments: [{start, amount, unit}]`. Je-li dostupná úplná pětiminutová posloupnost včetně předchůdce a jednoznačný chybný skok, umístit korekci na jeho řádek. Součet změn musí dát cílový hodinový odhad; ověřit také každý jemný interval, aby nevznikla nová záporná špička. Více skoků nebo neúplná data nesmí vést k odhadu naslepo; označit omezený rozsah ověření nebo vyžádat ruční plán. Pro staré hodiny bez krátkodobých řádků ponechat opravu dlouhodobé statistiky. **Ověření:** PV #9 — korekce v 19:40 UTC odstraní špičku, hodinové/denní/měsíční hodnoty odpovídají cíli; testovat více skoků, chybějící předchůdce, UTC/DST a jiné energetické jednotky. Undo musí obracet všechny skutečně provedené položky na jejich původních hranicích, nikoli jen začátek hodiny.

4. **`guard.py:155` a `detect.py:71–80` — dodat skutečného předchůdce i před začátkem okna.** Před prvním kandidátem dohledat poslední dostupný hodinový řádek pomocí čtecího dotazu; při rozšiřování okna nedoplňovat jen jednu hodinu, protože výpadek může trvat dny. Oddělit rozsah načtený pro kontext/odhad od rozsahu kandidátů. Pokud předchůdce nelze zjistit, nepředpokládat jednu hodinu a kandidáta neopravovat automaticky. **Ověření:** EVCC `1795896000 → 1796220000`, původních `42.171 kWh`; při limitu 25 kW má být odstup 90 h a žádný nález. Výsledky plného a omezeného skenu musí na stejných kandidátech souhlasit. Tím se současně chrání první řádek po retenční hranici.

5. **`guard.py` — před opravou znovu validovat čekající nález.** Nález mohl čekat několik dnů nebo být mezitím opraven jiným nástrojem. Původní uložené `adjustment` není oprávnění znovu odečíst tutéž částku. Použít čerstvý stav, známý kontext a přesnou uloženou jednotku; pokud nelze rozlišit už aplikovanou korekci od jiné změny, označit konflikt. Při doloženě částečném zásahu je zbytková korekce `target_change − current_change`, ne původní plná částka. Záložní výpočet při chybějícím `adjustment` musí respektovat odhad (`estimate − change`), ne vždy `−change`. **Ověření:** stale pending po cizí opravě, částečná korekce, legacy záznam bez adjustment a opakované spuštění bez změny DB.

6. **`guard.py` / úložiště — migrovat historii bez přehrání korekcí.** Rozšířit schéma o verifikaci, původní i naměřené přírůstky, skutečné korekční hranice, čas ověření a případné kroky kompenzace. Legacy `start` představuje původní hranici volání; neměnit ji zpětně bez provedeného a ověřeného přesunu. Při načtení existujících devíti položek pouze číst a klasifikovat. **Ověření:** migrace formátu 1 nesmí vyvolat žádné `async_adjust_statistics`; opravy s purge krátkodobých dat zůstanou ověřené pouze na dostupném rozlišení.

7. **`sensor.py:49`, `guard.py:208–243`, překlady a README — odlišit historii od aktuální chyby.** U historie zobrazit „Původní přírůstek“, „Cílový přírůstek“, „Ověřený přírůstek“, datum a rozsah ověření. Ponechat původní chybu pro audit, ale nevydávat ji za aktuální čtení. Nové ověření může explicitně říct „hodinové ověřeno; pětiminutové vyžaduje kontrolu“. Vysvětlit, že `state` a fyzické počítadlo se nemění. **Ověření:** report PV #9 jasně ukáže původních 10 943,3, aktuální hodinovou nulu a zbývající pětiminutový problém; uživatel nemusí odvozovat význam čísel z kódu.

8. **Testy detektoru a recorder adaptéru — přidat cílené regresní scénáře.** Použít fixture čísel z tohoto review a testovací databázi HA 2026.12.1. Testovat přesný SQL dopad do obou tabulek, návaznost další kompilace, všechna místa přerušení dvoukrokové kompenzace a opakované spuštění. Denní/měsíční čtení musí souhlasit se součtem hodin, `state` zůstává beze změny. Nejde o testování na produkčním HA. **Ověření:** cílená sada projde před návrhem nasazení; kontrola jen počtu položek `log` nestačí.

## Oprava již provedených 9 hodin

**Výchozí rozhodnutí: žádné plošné undo/redo.** Aktuální dlouhodobé přírůstky jsou už upravené. Níže je plán budoucího zásahu po samostatném schválení zápisu, nikoli operace provedená tímto review.

1. **Připravit čerstvý plán pouze čtením.** Záloha relevantních statistik a historie, jednoznačná identifikace těchto devíti ID, nová kontrola hodin/5 minut/agregací. U každé položky klasifikovat: už správně aplikováno / neaplikováno / částečné / nejasné. Srovnávat reálné `sum` a `change` s předchůdcem, nepoužívat absolutní `state` jako požadovanou spotřebu. Zajistit, aby souběžný fix/undo nemohl běžet nad stejným plánem.

2. **Položky #1–#7 ponechat beze změny.** Výsledek odpovídá uloženému odhadu. Pro staré chybějící pětiminutové řádky nic nevytvářet a nic nespekulativně nepřepočítávat. U #2 je původních 25,7 kWh jen těsně nad limitem 25 kWh a fyzickou správnost odhadu nula tato kontrola nepotvrzuje; případné věcné přehodnocení je samostatné rozhodnutí, ne oprava údajně selhaného zápisu.

3. **Položku #8 (EVCC) předložit k věcnému potvrzení.** Prokázaných 90 hodin znamená, že detekce jedné hodiny nebyla oprávněná. Pokud se potvrdí skutečné nabíjení, vrátit právě aplikovaných **42,171 kWh** jednou od původní hranice **2026-12-02T14:00:00Z** a tuto falešnou detekci označit jako vrácenou/ignorovanou; znovu ji „neopravovat“. Očekávaný hodinový `change` je **42,171**, den 2. 12. by při stejných datech byl **88,675**, prosinec k času původního snapshotu **457,914 kWh**. Budoucí měsíční hodnotu porovnávat s čerstvou výchozí hodnotou plus 42,171, nikoli s již zastaralým prosincovým snapshotem. Není-li skutečný průběh potvrzen, neměnit DB automaticky.

4. **Položku #9 (PV) případně opravit přesunem hranice, nikoli druhým odečtem.** Platí pouze při čerstvém potvrzení stejného pětiminutového vzoru a dostupnosti řádků. Původní korekce je **−10 943,3 od 19:00 UTC**; cílová korekce je **−10 943,3 od 19:40 UTC**. Potřebná kompenzace je **+10 943,3 od 19:00 UTC**, následovaná **−10 943,3 od 19:40 UTC**. HA zaokrouhlí obě hodinové hranice na 19:00, takže jejich čistý dopad do dlouhodobé tabulky je **nula**. Krátkodobé součty 19:00–19:35 se zvýší na **11 334,6**, od 19:40 dál zůstanou stejné. Historický `state` se nemění. Volání jsou dvě samostatné transakce; mezi nimi by byla hodinová chyba dočasně vrácená, proto je nutný záznam kroků a obnova po pádu.

5. **Zabránit dvojímu provedení každého kompenzačního kroku.** Před prvním zápisem trvale uložit plán včetně očekávaných checkpointů. Pro PV #9 jsou zaokrouhlené kontrolní součty:

   | Stav plánu | 5min `sum` v 19:00 | 5min `sum` v 19:40 | Hodinový `sum` v 19:00 |
   |---|---:|---:|---:|
   | Původní ověřený stav | 391,3 | 11 334,6 | 11 334,6 |
   | Po kompenzaci `+10 943,3` | 11 334,6 | 22 277,9 | 22 277,9 |
   | Po korekci v 19:40 | 11 334,6 | 11 334,6 | 11 334,6 |

   Při pokračování nejprve číst tyto body a kontrolního předchůdce, porovnat s přesnými uloženými čísly a tolerancí, teprve potom určit následující krok. Pokud je hotovo, neposílat nic. Jestliže se prokáže první krok, provést jen druhý. Jiný stav, chybějící řádky nebo nejasná běžící úloha znamenají zastavení a kontrolu. Samotné ID v historii ani timeout nedokazují, zda recorder provedl zápis. Po dokončení uložit pro budoucí undo skutečnou hranici **19:40 UTC**, původní postup zachovat v auditu.

6. **Nespouštět současné `statistics_guard.undo` jako součást přesunu #9.** Dnešní služba odstraní položku z historie a přidá ji do `ignored`; není bezpečným nástrojem pro řízenou migraci hranice. Implementovat a otestovat samostatnou kompenzační operaci se záznamem obou kroků. Stejně ani případné vrácení EVCC nesmí být hlášeno jako hotové před následným ověřením.

7. **Závěrečné ověření z čerstvých dotazů.** U #9 musí zmizet oba pětiminutové schody, hodinový přírůstek zůstat nula, den 8. 12. zůstat 0,1 kWh a následné dlouhodobé součty zůstat proti výchozímu snapshotu stejné. U případně vráceného EVCC ověřit přesný přírůstek o 42,171. Ověřit další dokončený pětiminutový/hodinový interval a po běžném pozdějším restartu opět číst historii i statistiky; restart kvůli této kontrole nevyžadovat. Potom nově načíst konkrétní uživatelský graf a porovnat jeho období a `statistic_id` s API.

8. **Když mezitím krátkodobá data odrotují, přesun #9 neprovádět.** Dlouhodobá oprava je již správná. Starou kladnou špičku bez dostupného důkazu nelze bezpečně lokalizovat a kompenzace by nepřinesla ověřitelný přínos. Nikdy nedopočítávat „chybějící“ korekci z velkého celoživotního `state` nebo prvního krátkodobého `change` bez předchůdce.

## Co bylo ověřeno a co zbývá

Ověřeno živým čtením: aplikace devíti korekcí do hodin, jednotky, UTC/místní čas, denní/měsíční návaznost, konkrétní pětiminutový artefakt, 90hodinová mezera EVCC a aktuální historie. Ověřeno lokálně: reprodukce chyby detektoru na hranici okna, aritmetika přesunu PV korekce a shoda relevantních funkcí recorderu mezi tagy 2026.11.3/2026.12.1.

Zbývá implementovat a otestovat navržené změny, identifikovat konkrétní uživatelský graf a věcně ověřit nabíjení EVCC před případným vrácením jeho korekce. Produkční zápis ani oprava Growatt integrace nejsou součástí tohoto review.
