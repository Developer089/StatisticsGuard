# Review statistik kamarádova HA: GoodWe a 345 oprav

Kontrola **11. 12. 2026**, hlavní snapshot statistik **14:38 UTC / 15:38 Europe/Prague**, následně doplněna surová historie a statistika peněžní kompenzace. Cílem je **kamarádův HA s GoodWe**, nikoli instance s Growattem z [review 01](01-fix-not-applied.md). První report zůstává beze změny.

**Aktualizace během review:** koordinátor nasadil **0.3.0**, commit/tag **`1be304c` / `v0.3.0`**, s restartem v **15:47 CET**. Níže uvedené příčiny původní dávky se vztahují k **0.2.0**; návrhy dalších změn a postup obnovy už vycházejí z přečteného kódu **0.3.0**. Původní historie je doložena zálohou `/config/statistics_guard_store_v020.bak`, která se obsahově přesně shoduje s kopií v1 načtenou na začátku review.

**Do statistik ani konfigurace HA nebylo zapisováno.** Nebyla spuštěna služba fix/undo, adjust/import/clear, restart ani změna GoodWe či automatizací. Přihlašovací údaje byly použity pouze pro povolené krátkodobé přihlášení; tokeny nebyly vypsány ani uloženy a přihlášení bylo po čtení odvoláno. Dlouhodobý přístupový token nebyl vytvářen. Tento commit obsahuje pouze review a návrh, nikoli implementaci nebo provedenou opravu.

## Závěr

**Odečty se provedly, ale samy nestačí napravit tuto databázi.** Z 345 cílových hodin odpovídá 344 uloženému odhadu s tolerancí 0,001 kWh; zbývající hodina exportu má místo nuly −0,06 kWh. Současně však zůstává několik závažných problémů:

1. **Export ztratil číselnou přesnost před opravou.** Doložené chybné stavy `3,68738266804912 × 10¹⁶` a `1,51106675216578 × 10²⁰ kWh` zvedly kumulativní `sum` tak vysoko, že se běžné přírůstky přestaly ukládat. Rozestup sousedních hodnot `float64` je u těchto čísel **8 kWh** a **32 768 kWh**, nikoli přibližně 16 384 u druhé konkrétní hodnoty. Odečtení velkého čísla již ztracené setiny kWh nevrátí. Informace je ztracená ze `sum`, nikoli nutně ze zachovaných `state`.
2. **Pětiminutové statistiky zůstaly plné špiček.** Guard aplikoval korekce od začátku hodiny, zatímco skutečné výstřely nastaly uvnitř ní. Vznikly obří záporné schody na začátku hodin a původní kladné špičky zůstaly. Hodinový součet se přesto může rovnat správnému odhadu.
3. **Export má starší poškozené úseky a záporné agregace.** Už 7. listopadu `sum` spadl z 2 889,95 na nulu při rostoucím `state`. Listopad nyní vrací **−2 866,57 kWh**, prosinec průběžně **−0,74 kWh**. Tyto starší propady nejsou důsledkem dnešních dvou korekcí exportu, které začínají až 2. prosince. Přesný mechanismus starších zásahů/poškození z dostupných podkladů nelze určit.
4. **Peněžní výnos z přetoků zůstal katastrofálně chybný.** Panel Energie podle živého `energy/info` skutečně používá `sensor.meter_total_energy_export_compensation`: listopad obsahuje **3,751610561393744 × 10³² CZK**, prosinec průběžně **1,0024445677261646 × 10²⁴ CZK**. Guard jej neřeší, protože vybírá pouze energetické statistiky; korekce kWh nepřepočítá historické peněžní statistiky.
5. **Počet „provedeno“ ani nula čekajících chyb neprokazují zdravou historii.** Původní 0.2.0 zápis neověřovala. Nová 0.3.0 již ověřuje cílové hodiny a hlásí pětiminutové zbytky, ale sama zničené úseky nepřestaví; záporné diskontinuity, plochý `sum` při rostoucím `state` a peněžní řady stále nejsou automaticky opravené. Senzor počtu má i v 0.3.0 hodnotu `len(log)`, tedy počet záznamů, ne počet bezvadných řad.

**Nedoporučuji opakovat 345 oprav ani provádět hromadné undo.** Pro export je vhodná kontrolovaná rekonstrukce z ověřených stavů, pro krátkodobá data rekonstrukce uvnitř hodin a pro peněžní statistiku samostatné rozhodnutí podle dostupnosti historických cen.

## Rozsah a ověřené prostředí

- HA **2026.11.2**, časová zóna **Europe/Prague**. Dávku provedl Statistics Guard **0.2.0**, během review nahrazený **0.3.0**; konfigurační záznam `01M9JQH4ZACAJ6BQXK8D5QFGK6`, režim `manual`, limit **25 kW**, interval kontroly 1 hodina, výběr entit z Energie.
- Jde o **vlastní GoodWe Inverter 0.9.9.30**, balíček `goodwe==0.4.10`; nejde jen o vestavěnou integraci stejného jména. Byly přečteny manifesty, do integrace se nezasahovalo.
- Historie `/config/.storage/statistics_guard.01M9JQH4ZACAJ6BQXK8D5QFGK6`: **345 položek log**, prázdné `pending` a `ignored`, dokončený plný sken. Log potvrzuje nalezení **15:18:59 místního času**, odeslání oprav **15:19:32 / 14:19:32 UTC**. Opravované hodiny sahají od **13. 10. 2025 15:00 UTC** do **11. 12. 2026 13:00 UTC**.
- Čtení přes WebSocket: konfigurace, relevantní stavy, metadata, předvolby Energie, `energy/info`, `recorder/statistics_during_period` pro `hour`, `day`, `month`, `5minute`; navíc `history/history_during_period` pro konkrétní výstřely. Přes SSH pouze čtení historie, manifestů, konfigurace Guardu a logů.
- Všech šest energetických řad má `source: recorder`, uloženou i zobrazovanou jednotku **kWh**, `state_class: total_increasing`, načtené statistické `last_reset: null`. Nejde o záměnu Wh/kWh, znaménka korekce nebo UTC a místní hodiny. WebSocket timestampy byly převedeny z milisekund na sekundy při párování s historií Guardu.
- Načtena celá dostupná hodinová historie od **30. 6. 2025**, export **12 233 hodin**, ostatní řady po **12 282 hodinách**. Krátkodobá data po **3 016 řádcích** pro každé ID, od **1. 12. 2026 04:15 místního času**. Nejstarší bod krátkodobého `change` nemá předchůdce a nesmí být zaměněn za nový výstřel.
- Lokální kontrola **3 130 denních a 114 měsíčních řádků** potvrdila shodu se součty hodinových `change`. Je to kontrola konzistence agregací, **nikoli důkaz správnosti vstupních hodnot**: záporný export se do měsíce promítá konzistentně.

## Které opravy byly skutečně aplikovány

| `statistic_id` | Oprav v historii | Cílové hodiny odpovídající odhadu do 0,001 kWh | Největší rozdíl od odhadu |
|---|---:|---:|---:|
| `sensor.total_pv_generation` | 5 | 5 | 0,000000084 kWh |
| `sensor.total_load` | 137 | 137 | 0,000001002 kWh |
| `sensor.total_battery_charge` | 128 | 128 | 0,000000745 kWh |
| `sensor.total_battery_discharge` | 71 | 71 | 0,000000030 kWh |
| `sensor.meter_total_energy_export` | 2 | 1 | **0,060 kWh** |
| `sensor.meter_total_energy_import` | 2 | 2 | <0,000000001 kWh |

Následující hodnoty „před“ jsou uložené `change` v historii Guardu; hodnoty „po“ jsou nově přečtené statistiky. Neexistuje zde nezávislý snapshot celé databáze před dnešními opravami. Chybné surové stavy exportu a baterií jsou však samostatně doložené historií entit.

| Statistika | Opravovaná hodina Europe/Prague | `change` před [kWh] | Odhad [kWh] | `change` po [kWh] |
|---|---|---:|---:|---:|
| PV | 15. 10. 2026 18:00 +02:00 | 327 155 712,0 | 0 | ≈0 |
| PV | 16. 10. 2026 13:00 +02:00 | 3 570 154,1 | 1,95 | 1,950000084 |
| Load | 2. 10. 2026 09:00 +02:00 | 415 255 811,4 | 0,5 | 0,500000393 |
| Load | 25. 11. 2026 12:00 +01:00 | 327 294 772,0 | 0,3 | 0,300000167 |
| Battery charge | 11. 12. 2026 04:00 +01:00 | 8 548 915,2 | 0 | ≈0 |
| Battery discharge | 11. 12. 2026 04:00 +01:00 | 7 862 323,2 | 0 | ≈0 |
| Battery discharge | 11. 12. 2026 14:00 +01:00 | 1 834 163,2 | 0,1 | 0,099999997 |
| Import | 31. 12. 2025 12:00 +01:00 | 42,9 | 0 | ≈0 |
| Import | 6. 1. 2026 17:00 +01:00 | 45,23 | 0 | ≈0 |
| Export | 2. 12. 2026 18:00 +01:00 | 3,68738266804912 × 10¹⁶ | 0 | **−0,0600000000013** |
| Export | 8. 12. 2026 20:00 +01:00 | 1,51106675216578 × 10²⁰ | 0 | 0 |

Mikroskopické zbytky u milionových korekcí jsou numerické chyby, nikoli návrat původních milionových hodin. Naproti tomu přesná nula druhé opravy exportu je zavádějící: mezi opravovanými hodinami i po nich byly z `sum` ztraceny skutečné malé přírůstky.

## Prokázaná příčina: krátké chybné stavy a ztráta přesnosti

### Surová historie potvrzuje vadné vstupy

Všechny časy v této tabulce jsou místní CET, hodnoty kWh. První stav z dotazu může být stav přenesený na jeho počátek; dva skutečné přechody mají timestampy z recorderu.

| Entita a datum | Normální stav před | Chybný stav a čas | Návrat a čas |
|---|---:|---|---|
| Export, 2. 12. | 10 574,28 | **3,68738266804912 × 10¹⁶**, 18:22:24,695 | 10 574,28 v 18:22:32,631 |
| Export, 8. 12. | 10 574,61 | **1,51106675216578 × 10²⁰**, 20:52:53,880 | 10 574,61 v 20:53:01,703 |
| Battery discharge, 11. 12. | 4 259,1 | **4 194 713,6**, 04:28:04,712 | 4 259,1 v 04:28:12,791 |
| Battery discharge, 11. 12. | 4 259,1 | **1 833 804,8**, 04:37:24,928 | 4 259,1 v 04:37:32,731 |
| Load, 11. 12. | 16 385,6 | **902 707,2**, 04:28:04,712 | 16 385,6 v 04:28:12,790 |
| PV, 11. 12. | 23 161,1 | **25,6**, 04:28:04,705 | 23 161,1 v 04:28:12,784 |

To dokládá oba vzory: krátký výstřel nahoru a návrat, i krátký pád počítadla dolů a návrat. Chybná data prošla z měření do stavů HA ještě před opravami. Současný výskyt v několika entitách a chyby komunikace jsou podkladem pro samostatné šetření zdroje, ale tento audit neurčuje konkrétní chybu registru, firmware nebo knihovny GoodWe a nic na nich nemění.

### HA reset rozpoznává, jen neumí poznat, že jde o vadné měření

V [HA 2026.11.2 `sensor/recorder.py`](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/sensor/recorder.py#L524) je návrat z extrémní hodnoty na běžnou hodnotu poklesem pod 90 % předchozího stavu, tedy resetem pro `total_increasing`. Výpočet `sum` při resetu zachovává už přičtenou energii a navazuje novým cyklem; fyzický reset nemá smazat historickou spotřebu.

Proto **nejde o obecně chybějící rozpoznání druhého kroku**. Pro sekvenci běžný stav `C → B → C`, kde `B` je obří chyba, se může připsat přibližně celé `B`; návrat na `C` není záporná korekce o `B`. V hodinovém `state` je na konci už zase běžné číslo, přesto je `sum` zvýšený. Při dalším chybném čtení se situace zopakuje. Hodnota `last_reset: null` u `total_increasing` takový reset nevylučuje.

### Odečet neobnoví malé přírůstky

[Statistické schéma HA](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/recorder/db_schema.py#L627) ukládá `state` a `sum` jako plovoucí čísla; na této instanci logy potvrzují SQLite. Lokálně ověřená aritmetika Python `float`:

| Hodnota `x` | `math.ulp(x)` | `x + 0.01 == x` | `(x + 0.06) - x` |
|---|---:|---|---:|
| 3,68738266804912 × 10¹⁶ | 8 | ano | 0 |
| 1,51106675216578 × 10²⁰ | 32 768 | ano | 0 |

Konkrétní důkaz po opravě první exportní hodiny: **2. 12. 17:00 CET** `sum = 0,0600000000013`, `state = 10 574,28`; **18:00 CET** `sum = 0`, `state = 10 574,28`, `change = −0,06`. Malý původní součet se při přičtení obřího čísla ztratil a odečet jej nevytvořil zpět.

Po této události je například **3. 12. 06:00 CET** `state = 10 574,28` a **07:00** `state = 10 574,29`, ale oba `sum = 0`, druhý `change = 0`. Od první prosincové špičky bylo v hodinových datech nalezeno **43 následných nárůstů `state`**, jimž odpovídá nulový `change`; z toho **14 po špičce 8. prosince**. Poslední dokončená hodina snapshotu má `state = 10 574,90`, ale stále `sum = 0`.

Změna jednotky nebo přesnější výpočet samotného následného odečtu to neopraví: informace už není v uložených součtech. Rekonstrukce musí použít jiný zachovaný důkaz, zde především validované stavy počítadla.

## Co zůstalo špatně v hodinách, dnech a měsících

### Export potřebuje opravit celý poškozený úsek

| Místní okamžik / období | Zjištěný stav | Důsledek |
|---|---|---|
| 7. 11. 10:00 → 11:00 CET | `state` 10 548,61 → 10 549,40; `sum` 2 889,95 → 0 | Hodinový `change = −2 889,95` místo přírůstku odpovídajícího +0,79 kWh na počítadle |
| 7. 11., celý den | Denní `change = −2 887,56` | Rozdíl zachovaných stavů dává **+7,83 kWh** |
| Listopad | Měsíční `change = −2 866,57` | Rozdíl krajních stavů 10 574,19 − 10 525,97 dává **+48,22 kWh** |
| 1. 12. 14:00 → 15:00 CET | `state` zůstává 10 574,22; `sum` 0,77 → 0 | Další hodinový propad **−0,77 kWh**, mimo seznam oprav Guardu |
| 1. 12., celý den | Denní `change = −0,74` | Rozdíl stavů dává **+0,03 kWh** |
| 2.–11. 12., dostupné dny | Denní `change = 0` | Stavy ukazují postupné nárůsty, např. 3. 12. +0,05; 10. 12. +0,08; 11. 12. průběžně +0,19 kWh |
| Prosinec do snapshotu | Měsíční `change = −0,74` | Rozdíl stavů 10 574,90 − 10 574,19 dává **+0,71 kWh** |

Hodnoty odvozené ze stavů jsou **kandidát na rekonstrukci**, ne nezávislé měření elektroměrem. Od kotvy před 7. listopadem jsou však dostupné hodinové stavy monotónní, bez obřích koncových stavů, což z nich dělá použitelnější zdroj než zničené součty. Přesnou příčinu starších propadů `sum` nelze z tohoto snapshotu odlišit mezi dřívějším přepisem, zásahem či jinou poruchou. Nová historie Guardu je neobsahuje a dnešní korekce v těchto časech nic neměnily.

### Ostatní dlouhodobé řady již nemají milionové hodiny

| Řada | Listopad `change` [kWh] | Prosinec průběžně [kWh] |
|---|---:|---:|
| PV | 194,300014 | 29,900006 |
| Load | 340,700018 | 98,199929 |
| Battery charge | 100,949943 | 33,700007 |
| Battery discharge | 127,899935 | 34,349998 |
| Import | 217,310000 | 81,610000 |
| Export | **−2 866,570000** | **−0,740000** |

To dokládá odstranění hlavních energetických špiček, ale nepotvrzuje fyzickou přesnost všech 345 odhadů. U čisté chyby měření lze často lépe zachovat skutečný rozdíl validních stavů než nahrazovat celou hodinu mediánem. Například několik menších oprav přesně odstranilo rozdíl mezi skutečně zaznamenanými koncovými stavy: import **42,9 a 45,23 kWh**, PV **30,7 kWh** a load **50,3 / 46,8 / 55,3 kWh**. Nad limit 25 kW byly správně označeny podle současného pravidla, ale bez staré podrobné historie nelze potvrdit, zda šlo o nesmyslný skok, opožděné doplnění hodnot nebo skutečné překročení zvoleného limitu. Nesmějí se automaticky vracet jen proto, že rozdíl stavů existuje.

Zbylé kladné hodinové hodnoty nad 25 kWh u PV/load/export leží po mezerách v datech. Například PV **160,4 kWh** dne 11. 9. 2025 pokrývá **136 hodin**; další odstupy jsou 11–92 hodin. Není správné je znovu označit za hodinové závady. V exportu je také drobný pokles **−0,01 kWh** z 27. 6. 2026, který je potřeba odlišit od katastrofálních propadů.

## Pětiminutové zbytky: oprava na nesprávném místě uvnitř hodiny

[`adjust_statistics()` v HA 2026.11.2](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/recorder/statistics.py#L3041) posouvá krátkodobou tabulku od přesně zadaného času a hodinovou od stejného času s minutou nastavenou na nulu. Guard předává hodinový začátek. Zápis mění pouze `sum`, nikoli `state`; `change` je rozdíl sousedních součtů.

| Řada | Záporný pětiminutový přírůstek vytvořený opravou | Pozdější kladný přírůstek, který zůstal |
|---|---|---|
| Export | 2. 12. 18:00 CET: **−3,68738266804912 × 10¹⁶ kWh** | 18:20: **+3,68738266804912 × 10¹⁶ kWh** |
| Export | 8. 12. 20:00 CET: **−1,51106675216578 × 10²⁰ kWh** | 20:50: **+1,51106675216578 × 10²⁰ kWh** |
| PV | 11. 12. 04:00 CET: **−23 161,1 kWh** | 04:25: **+23 161,1 kWh** |
| Battery discharge | 11. 12. 04:00 CET: **−7 862 323,2 kWh** | 04:25: **+4 194 713,6 kWh**, v hodině jsou další chybné přírůstky |
| Battery charge | 11. 12. 04:00 CET: **−8 548 915,2 kWh** | V hodině více kladných výstřelů, např. 04:35 **+4 194 739,2 kWh** |

Po vynechání prvního retenčního bodu mají dostupné pětiminutové řady: PV **2 záporné a 2 kladné změny nad 25 kWh**, load/charge/discharge každá **7 záporných a 9 kladných nad 25 kWh**, export **3 záporné a 2 kladné nad 25 kWh**. Třetí záporný export je starší −0,77 kWh, ne nový obří odečet. Import takové pětiminutové závady nemá.

U složené hodiny nelze přesunout celý hodinový odečet na jeden vybraný výstřel a prohlásit ji za opravenou. Je potřeba rozdělit korekci podle jednotlivých chybných intervalů nebo přestavět posloupnost z validovaných stavů. U exportu navíc samotný přesun hranice nevyřeší již ztracené malé přírůstky.

## Peněžní statistika a panel Energie

Živé `energy/get_prefs` používá přesně všech šest prověřovaných kWh statistik: PV, baterii, import/export a `total_load` jako přímý zdroj spotřeby domu. Živé `energy/info` navíc vrací mapování:

```text
sensor.meter_total_energy_export
  -> sensor.meter_total_energy_export_compensation
```

Kompenzace má jednotku **CZK**, `state_class: total`, statistické `source: recorder`, `unit_class: null`. Aktuální stav entity je **0,0 CZK** po posledním resetu při startu; to nemaže historický `sum` přibližně **3,75161057141819 × 10³² CZK**.

| Období kompenzace | Aktuální statistický `change` |
|---|---:|
| 7. 11. 2026 11:00 CET | 1,95807461364258 × 10²³ CZK |
| 11. 11. 2026 15:00 CET | 3,75161055943567 × 10³² CZK |
| Listopad 2026 | **3,751610561393744 × 10³² CZK** |
| 1. 12. 2026 15:00 CET | 1,0014001649581788 × 10²⁴ CZK |
| 2. 12. 2026 18:00 CET | 2,8823037615171174 × 10¹⁷ CZK |
| 8. 12. 2026 20:00 CET | 1,0441145376095758 × 10²¹ CZK |
| Prosinec do doplňujícího snapshotu | **1,0024445677261646 × 10²⁴ CZK** |

Tady je přímo doložený další důvod, proč panel Energie může nadále obsahovat obří čísla, i když většina opravovaných hodin v kWh už vypadá správně. Guard tuto peněžní řadu nevybírá a pouhá úprava kWh v recorderu nespustí zpětný výpočet cen. **Rozšířit stejné pravidlo 25 kW na CZK by bylo chybné.** Peněžní oprava vyžaduje energii a skutečnou cenu platnou v odpovídajícím čase; záporná cena sama o sobě není chyba.

[Manifest HA 2026.11.2](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/frontend/manifest.json) připíná frontend **20261028.6**. Jeho [výběr nákladových statistik](https://github.com/home-assistant/frontend/blob/20261028.6/src/data/energy.ts#L562) používá `cost_sensors` a [načítání energetických dat](https://github.com/home-assistant/frontend/blob/20261028.6/src/data/energy.ts#L755) žádá `change`. Standardní energetické periody jsou hodina/den/měsíc, jemné výkonové grafy mají jiné rozlišení. Tvrzení o špatných podkladech Energie je tedy ověřené; přesný vzhled konkrétního otevřeného grafu a případné ořezávání záporných hodnot frontendem nebyly vizuálně kontrolovány.

## Logy, fronta recorderu a případný pozdější přepis

Přečtený výstup `ha core logs -n 100000` zde obsahuje historii od září až do 11. prosince a **pokrývá samotnou dnešní opravu**. Obsahuje přesně **345 hlášení `Corrected`**, žádnou nalezenou chybu `adjust_statistics`, `AdjustStatisticsTask` nebo „Unexpected exception when updating statistics“. Na den opravy nebyl v tomto výřezu nalezen log chyby recorderu. Obsahuje také **2 709 hlášení `ILLEGAL DATA ADDRESS`**, varování o nekonzistentních/negativních stavech exportu a historickou chybu **database or disk is full** ze září. Zářijová chyba není důkazem selhání dnešní dávky.

Zápis „Corrected“ v [Guardu 0.2.0](https://github.com/Developer089/StatisticsGuard/blob/v0.2.0/custom_components/statistics_guard/guard.py) vzniká hned po zařazení do fronty. [Recorder callback](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/recorder/core.py#L597), [úloha](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/recorder/tasks.py#L225) a následné databázové zpracování neposkytují Guardu přímé potvrzení úspěchu. Důkaz zápisu proto tvoří nové čtení 345 hodin a krátkodobých schodů, nikoli hlášení v logu; 0.3.0 už doplňuje čtecí verifikaci.

Běžná kompilace statistik navazuje na poslední krátkodobý `sum` a hotové intervaly znovu bezdůvodně nevytváří. Hodinový součet vychází z posledního pětiminutového součtu hodiny. Restart Guardu pouze načte uloženou historii; nemá mechanismus automatického undo. Nejsou důkazy, že by po dnešní dávce někdo všech 345 korekcí vrátil nebo že je HA přepsal původními hodnotami. **Nové vadné odečty ze senzoru ovšem mohou vytvořit další chyby v nových intervalech.** Žádné takové riziko nelze odstranit úpravou minulých statistik; oprava zdroje měření je samostatný úkol mimo tento zásah.

## Stav po nasazení 0.3.0 během review

Přečteny `guard.py`, `detect.py`, nový `plan.py`, `sensor.py`, konstanty a služby přímo z tagu **v0.3.0**, commit **1be304c**. Verze již má `asyncio.Lock`, záznam operací před odesláním, kontrolní body, ověření zápisu, dohledání předchůdce mimo okno, omezení automatické dávky a klasifikaci staré historie bez přehrání korekcí. `precision_safe()` blokuje nové korekce hodnot od **1e12**; explicitní fix tuto přesnostní blokaci neobchází. `place_correction()` umí přesunout **jeden jednoznačný** výstřel do jeho pětiminutového řádku, jinak ale stále může použít začátek hodiny.

Po startu přečteno úložiště verze **2**: všech **345** položek zachováno, **344 `verified`**, **1 `unknown`**, pětiminutový stav **25 `spike`** a **320 `unavailable`**, `pending: []`, `operations: []`. U prvního exportu je `unknown`, `verified_change = −0,06`; u druhého `verified`, `verified_change = 0`, ale oba mají `five_minute: spike`. Ověření těchto dvou položek proběhlo **14:49:16 UTC / 15:49:16 CET**. To přesně souhlasí s nezávislým čtením před nasazením a potvrzuje, že migrace sama rozbitou historii neopravila.

`verified` v této verzi znamená shodu cílové **hodiny**, nikoli zdravý celý úsek, cenu nebo pětiminutový průběh. Legacy reconcile kontroluje položku při stavu `legacy`; už ověřené položky neaudituje při každém skenu znovu. To je důležité po budoucí rekonstrukci.

## Navržené změny

Níže jsou **doplňky ke skutečnému kódu v0.3.0**, ne opakovaný požadavek implementovat už hotové zamykání a verifikaci. V tomto review nebyly implementovány.

1. **`detect.py::precision_safe`, `plan.py::classify_fix`, `guard.py::_reconcile_locked` — rozpoznat historickou ztrátu přesnosti i po odečtu.** Existující limit `1e12` chrání nové korekce, ale po odečtu je `sum` malý/nulový a legacy reconcile hodnotí jen cílový `change`. Přihlédnout k uloženému původnímu extrému a ověřit následné `sum` proti validním `state`; přidat stav „vyžaduje rekonstrukci“. Doplnit kontrolu konečnosti a diagnostiku `math.ulp` vůči rozlišení měření, nikoli pouze další velký práh. **Ověření:** oba exportní původní extrémy, nulové přírůstky při růstu `state`; druhá exportní hodina nesmí znamenat „celý úsek zdravý“ jen kvůli nulovému `change`.

2. **`detect.py::find_glitches` — samostatná diagnostika záporných diskontinuit a plochého součtu.** Nová detekce `paired_drop` chrání kladný skok následovaný odpovídajícím poklesem, ale nenahrazuje hledání samostatného záporného propadu nebo ztracené energie. Pro nové kategorie vytvářet diagnostiku a plán, nikoli slepě opačnou korekci. **Ověření:** export 7. 11. `state +0,79 / sum −2 889,95`, 1. 12. `state 0 / sum −0,77`, 3. 12. `state +0,01 / sum 0`; drobný pokles −0,01 odlišit tolerancí a kontextem.

3. **`plan.py::place_correction`, `guard.py::_fix_one` — nepoužívat hodinový fallback jako vyřešení složené hodiny.** Kód již správně umisťuje jeden lokalizovaný skok, ale při `no_single_jump` či `inconsistent` vrátí plán od začátku hodiny. U dostupných a prokazatelně poškozených jemných dat místo toho vyžadovat rozdělený plán nebo rekonstrukci. Zachovat možnost čistě hodinové opravy tam, kde krátkodobá data skutečně nejsou, s jasným omezením verifikace. **Ověření:** vícenásobné bateriové výstřely 11. 12.; nový zásah nesmí vytvořit záporný pětiminutový schod, i když hodinový cíl sedí.

4. **`guard.py::async_undo`, `guard.py::_prepare` — rozšířit přesnostní ochranu na undo a kompenzace legacy záznamů.** Současný undo ověří cílový hodinový `change` a obrátí uložené `adjustments`; nevolá přesnostní blokaci použitou při fixu. Legacy export 8. 12. má hodinovou nulu a proto splňuje podmínku `applied`, přesto vrácení `+1.51106675216578e20` není bezpečný způsob obnovy. Před jakýmkoli zápisem kontrolovat částky, současné i očekávané součty, původní extrém a revizi dat; rekonstrukční případy nelze automaticky undo/redo. **Ověření:** explicitní undo druhého exportu musí skončit bez volání recorderu; běžné přesné undo malého ověřeného zásahu má dál fungovat. Toto je zjištění z kódu, na živém HA nebylo undo zkoušeno.

5. **`guard.py`, `plan.py` / nový opravný modul — náhled a idempotentní přepis absolutních součtů.** Navázat na existující journal operací, přidat typ rekonstrukce s kotvami, cílovými řádky, hashem snapshotu, zachovanými mezerami, změnou agregací a návazností obou tabulek. Před zápisem předložit konkrétní plán; neskrývat jej pod běžné „opravit vše“. Opakování stejného schváleného plánu nesmí znovu odečítat historii. **Ověření:** exportní náhled z tohoto snapshotu dává listopad 48,22 a prosinec 0,71 kWh; náhled nevolá zápis, přerušení a opakování nezmění součty podruhé.

6. **`guard.py` / validační část rekonstrukce — odlišit validovaný stav od mediánového odhadu.** Tam, kde je kontinuita počítadla doložená, použít skutečné koncové stavy a odstranit doložené vadné přechody před výpočtem. Nesčítat prostě všechny kladné rozdíly surové historie, protože by se tím špičky obnovily. Uchovat původní odhad a výslovně schválenou změnu cíle. **Ověření:** `C → obří B → C`, `C → 25,6 → C`, několik výstřelů a skutečný reset; nejisté staré hodiny neposuzovat automaticky jako opravené měření.

7. **`sensor.py::FixedSensor`, `guard.py::describe_fix` a historie — počty a revize po rekonstrukci.** Zachovat auditní počet záznamů, ale přidat oddělené počty ověřených hodin, `unknown`, jemných špiček a případů rekonstrukce; současné `native_value = len(log)` samo neznamená „ověřeno“. Rekonstrukce musí označit původní zásahy jako nahrazené konkrétní revizí, aby je pozdější undo nebo legacy kontrola neinterpretovaly proti jiným datům. Umožnit nové čtecí ověření po cílené změně, bez přehrání korekcí. **Ověření:** aktuální 344/1 a 25 pětiminutových špiček jsou viditelné; rekonstruovaný export neumožní starý extrémní undo.

8. **`guard.py`, `sensor.py`, překlady/README — diagnostika navazujících peněžních statistik.** Přes `energy/info` zjistit související náklady/výnosy a upozornit na samostatně poškozenou řadu. Neaplikovat na měnu energetický limit a automaticky neměnit výnosy podle odhadnutých cen. **Ověření:** kompenzace `3.751610561393744e32 CZK` se zobrazí jako samostatný problém; záporné ceny zůstávají přípustné.

9. **`tests/test_detect.py`, `tests/test_plan.py` a recorder integrační testy — doplnit scénáře tohoto HA.** Navázat na už existující testy 0.3.0. Přidat ochranu legacy undo, více výstřelů v hodině, přesnostně zničený úsek po odečtu, import obou tabulek, přerušení rekonstrukce, následnou kompilaci a peněžní `total` s resety. **Ověření:** cílená sada na testovací HA 2026.11.2 a porovnání agregací; nepoužívat produkční HA jako zapisovací testovací prostředí.

## Oprava statistik kamaráda

Toto je **návrh budoucího postupu po výslovném schválení konkrétního plánu**, nikoli instrukce ke spuštění nyní. Hromadné znovupoužití historie 345 odečtů je nevhodné; ztrátu přesnosti nelze vrátit pomocí undo/redo.

**Výchozí stav je již nasazená 0.3.0 a úložiště v2.** Záloha v1 slouží pouze k auditu původních částek; nevracet ji do živého úložiště. Startovní reconcile už proběhl a nic neodečetl znovu. Veřejné služby 0.3.0 jsou `scan`, `fix`, `undo`, `ignore`; žádná služba pro import, přestavbu řady nebo automatické vyčištění starých pětiminutových párů v tagu není. Obnova níže proto vyžaduje samostatný schválený opravný plán/nástroj; není hotová samotným upgradem ani stiskem tlačítka. Zejména nepoužívat legacy undo exportu jako náhradu rekonstrukce.

1. **Zajistit zálohu a nový čtecí snapshot.** Uchovat obě statistické tabulky dotčených ID, metadata, Guard historii a dosud dostupné surové stavy. Záloha musí umožnit vrácení konkrétních hodnot, ne jen opakování opačných float odečtů. Znovu určit poslední uzavřenou hodinu a konec krátkodobé řady, ověřit, že proti náhledu neproběhly cizí korekce nebo další vadná měření. Samostatně vyřešit zdroj dalších chybných vstupů; tento report žádný zásah do GoodWe neautorizuje.

2. **Oddělit už vyhovující dlouhodobé řady od exportu.** PV/load/baterie/import nevracet hromadně. Jejich cílové hodiny již splňují původní odhady, chybí hlavně oprava pětiminutového průběhu a případné věcné přehodnocení jednotlivých menších nálezů. Nejprve schválit, zda zachovat jejich původní odhady, nebo je nahradit ověřeným měřením; nedělat takovou změnu skrytě při „opravě zápisu“.

3. **Pro export vytvořit absolutní cílové součty od kotvy před prvním doloženým poškozením.** Kandidát z dnešních dat: řádek **7. 11. 2026 09:00 UTC / 10:00 CET**, `state_anchor = 10 548,61`, `sum_anchor ≈ 2 889,95`. Od následující hodiny použít pouze při potvrzení kontinuity počítadla:

   ```text
   clean_sum(t) = sum_anchor + validated_state(t) - state_anchor
   ```

   Pro dostupných **771 následných hodinových řádků** je stav monotónní; lokální výpočet posledního součtu dává **2 916,24 kWh** místo dnešní nuly. Listopadní přírůstek by byl **48,22**, prosincový k času snapshotu **0,71 kWh**. Počítat z desetinných hodnot s vědomým rozlišením 0,01 kWh a převést do `float` až pro zápis. Původní přesný anchor uchovat v auditu; zaokrouhlení v reportu není náhradou snapshotu.

4. **Validovat každou část rekonstruovaného exportu.** Kontrolovat konečné hodnoty, jednotku, fyzicky možné rozdíly, případný skutečný reset a mezery. Nevyplňovat chybějící hodiny smyšlenou nulovou spotřebou; rozdíl při návratu může patřit celému výpadku. Pro dostupné krátkodobé řádky lze použít stejnou kotvu a validované pětiminutové `state`, které se v tomto snapshotu pohybují mezi 10 574,19 a 10 574,90. Obří surové osmivteřinové hodnoty jsou doloženě vadné a nesmějí být vstupem rekonstrukce. Kde se koncový stav nedá obhájit, použít externí měření/zálohu nebo označit neznámý úsek.

5. **Preferovat cílený přepis absolutních součtů před mazáním.** V HA 2026.11.2 `recorder/import_statistics` přijímá interní entity se `source: recorder`, jednotkou kWh, `unit_class: energy`, `mean_type: 0`, `has_sum: true` a timezone-aware začátky celých hodin. Import existující dvojici ID/čas **aktualizuje**, není nutné ji nejdřív smazat. Odeslat zkontrolované `state`, `sum` a odpovídající resetová metadata; chybějící volitelné hodnoty se nesmějí neúmyslně vynulovat. Samotná WS odpověď není důkaz dokončeného databázového zápisu.

6. **Současně řešit krátkodobou tabulku a napojení další kompilace.** Veřejný WS import je **pouze hodinový**; neposílat mu pětiminutové timestampy. Interní recorder metoda `async_import_statistics(metadata, stats, StatisticsShortTerm)` umožňuje cílit krátkodobou tabulku, ale vyžaduje otestovaný, úzce vymezený opravný kód s vlastní validací. Nejde o připravenou uživatelskou službu. Pokud se obnoví jen hodinové `sum`, nová statistika může navázat na stále špatný krátkodobý konec. Opravný plán musí aktualizovat obě tabulky v řízeném pořadí/frontě, kontrolovat nově vzniklé řádky a návaznou kotvu; při změně dat po snapshotu se zastavit a plán znovu sestavit. Pro atomický přepis obou tabulek je nutná samostatně otestovaná recorder úloha/transakce, nikoli tvrzení, že dvě WS volání tvoří jednu transakci.

7. **`recorder/clear_statistics` použít jen jako výslovně schválenou alternativu, nikoli první pokus.** Ve zdroji této verze existuje i omezení `start_time` + `end_time`; maže překrývající se řádky **v obou tabulkách**, včetně částečně překrytých hodin. Samotné smazání intervalů nevrátí malé přírůstky a neopraví návazné součty. Bez časového omezení maže metadata a navázanou historii celého ID. Varianta „vymazat a začít znovu“ znamená ztrátu historie, ne její opravu. Před jakýmkoli clear musí být připraven a ověřen obnovovací dataset, plán hranic i následného importu; nikdy nemazat všech šest řad kvůli jedné poškozené exportní řadě.

8. **Pětiminutové artefakty ostatních energií řešit po jednotlivých hodinách.** U jednoduchého PV páru lze naplánovat zrušení staré korekce od hodinové hranice a její nové umístění do skutečného chybného intervalu; každý krok musí mít uložené očekávané hodnoty a kontrolu proti dvojímu provedení. Pro složené bateriové/load hodiny použít více lokalizovaných korekcí nebo import validované posloupnosti. Finální pětiminutový součet musí přesně navazovat na schválený hodinový cíl. Pokud už krátkodobé řádky odrotovaly, kvůli nim znovu neměnit správnou dlouhodobou řadu. Předchozí historie nesmí nadále umožňovat `undo` proti už přestavěným součtům bez znalosti nové revize. Běžné `fix` v 0.3.0 pracuje s `pending`, nikoli s těmito hotovými legacy záznamy; běžné `undo` navíc položku odstraní a ignoruje, proto je pro přesun potřeba samostatná zaznamenaná operace.

9. **Kompenzaci CZK řešit samostatným plánem.** Nejprve ověřit dostupnost skutečných cen exportu a validované energie ve stejných intervalech. Historické finanční `state`/`sum` jsou také poškozené a pouhé rozdíly cenového `state` kvůli resetům nepostačují. Lze-li výnos doloženě přepočítat, importovat rekonstruovanou peněžní řadu se správnou jednotkou a resetovou návazností; nejde o stejný vzorec jako pro monotónní elektroměr. Pokud ceny nebo rozlišení chybí, přesný původní výnos nelze slíbit: nabídnout přiznanou mezeru či schválený nový začátek, nikoli vymyšlené částky. Měsíční průměr ceny není automaticky správnou cenou konkrétních přetoků. Energetické a cenové opravy musí být v auditu oddělené.

10. **Ověřit výsledek čtením a uložit stav dokončení.** Očekávané body exportu jsou níže; reálné aktuální konce aktualizovat proti čerstvému snapshotu. Zkontrolovat všechny změněné řádky, záporné/kladné artefakty, denní a měsíční agregace, zachované `state`, jednotky a následující přirozeně dokončený pětiminutový i hodinový interval. Opakované spuštění stejného plánu nesmí nic znovu odečíst. Teprve poté načíst panel Energie znovu a porovnat energetické i cenové části; nepoužívat samotný nový stav počítadla Guardu jako validaci.

| Kontrolní bod kandidátní rekonstrukce exportu | Dnes | Cíl odvozený z validovaných stavů |
|---|---:|---:|
| Hodina 7. 11. 11:00 CET, `change` | −2 889,95 kWh | +0,79 kWh |
| Den 7. 11., `change` | −2 887,56 kWh | +7,83 kWh |
| Listopad, `change` | −2 866,57 kWh | +48,22 kWh |
| Den 1. 12., `change` | −0,74 kWh | +0,03 kWh |
| Prosinec do hlavního snapshotu, `change` | −0,74 kWh | +0,71 kWh |
| Poslední hodinový `sum` hlavního snapshotu | 0 kWh | 2 916,24 kWh |

### Ověřené možnosti API pro plán opravy

| Zdroj HA 2026.11.2 | Co musí implementace respektovat |
|---|---|
| [`recorder/websocket_api.py`, import](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/recorder/websocket_api.py#L614) | Interní ID `sensor.…` směřuje do `async_import_statistics`; metadata musí mít `source: recorder`. WS import nemá parametr pro krátkodobou tabulku. |
| [`statistics.py`, validace importu](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/recorder/statistics.py#L2777) | Veřejná cesta přijímá začátky celých hodin s časovou zónou a zařazuje import do `Statistics`. |
| [`statistics.py`, upsert](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/recorder/statistics.py#L2910) | Existující časové body se aktualizují, nové vloží; přesná jednotka a metadata jsou součástí plánu. |
| [`core.py`, interní import](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/recorder/core.py#L676) | Umí přijmout cílovou tabulku; využití pro `StatisticsShortTerm` je návrh implementace pod kontrolou recorderu, ne zde provedený zásah. |
| [`websocket_api.py`, clear](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/recorder/websocket_api.py#L393) a [`statistics.py`, clear range](https://github.com/home-assistant/core/blob/2026.11.2/homeassistant/components/recorder/statistics.py#L983) | Omezený clear maže překryv v obou tabulkách; neomezený clear maže metadata. WS implementace čeká na callback s timeoutem, i když její docstring obsahuje starší formulaci o okamžitém návratu. |

## Zbývající nejistoty

Zápis dnešní dávky, float ztráta exportních přírůstků, pětiminutové artefakty, špatné exportní agregace a poškozená kompenzace jsou doložené živými daty. Lokálně prošlo párování všech 345 oprav, kontroly denních/měsíčních agregací a aritmetická simulace kandidátní rekonstrukce exportu. Nad čistými funkcemi z tagu 0.3.0 byla také potvrzena klasifikace exportu `applied`/`unknown` a reprodukován `no_single_jump` s hodinovým fallbackem pro rekonstruovaný předopravový průběh nabíjení baterie 11. 12. 04:00 CET. Statistická nula při rostoucím `state` není jen domněnka z grafu.

Není potvrzená přesná příčina starších propadů exportního součtu, fyzická správnost všech původních odhadů, dostupnost všech historických cen ani konkrétní chyba v GoodWe komunikaci. Návrh rekonstrukce z `state` vyžaduje kontrolu kontinuity a schválení plánu před zápisem. **Nic z navržené obnovy nebylo na HA provedeno.**
