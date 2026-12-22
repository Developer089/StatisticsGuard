# Statistics Guard

[English](README.md) · **Česky**

[![SolarML pilot](https://img.shields.io/badge/SolarML-pilotn%C3%AD%20program-F7B500.svg)](https://solarml.cz/pilot?utm_source=github&utm_medium=readme&utm_campaign=statisticsguard)

Integrace pro Home Assistant, která v dlouhodobých statistikách energie hledá a opravuje chyby měřičů.

> **Stav:** v0.4.0. Přidává přestavbu řad se zničenými součty včetně peněžních statistik, s náhledem před zápisem; změny viz [CHANGELOG](CHANGELOG.md).

## Problém

Když měřič energie krátce nahlásí nulu, nebo vypadne a vrátí se, vezme Home Assistant návrat na skutečný stav jako nově vyrobenou nebo spotřebovanou energii. Jedna hodina pak obsahuje celý stav počítadla a panel Energie ukazuje za ten den, měsíc i rok tisíce kWh.

## Co dělá

- Prochází hodinové statistiky senzorů z panelu Energie (nebo senzorů, které vybereš).
- Označí každou hodinu, ve které je víc energie, než instalace za daný čas fyzicky dokáže dodat. Mez je výkon v kW (nastav ji podle hlavního jističe, například 25; výchozí je 100). Po výpadku senzoru nese první hodina všechno naměřené mezitím, proto se jí mez počítá za každou hodinu výpadku a za chybu se nepovažuje. Mezera se měří ke skutečnému předchozímu řádku, i když je daleko. Když předchozí řádek dohledat nejde, hodina se jen nahlásí ke kontrole a automaticky se neopraví. Stejně se zachází s hodnotami příliš velkými pro přesný součet v plovoucí čárce (nad 10¹² kWh) a se skokem, který pozdější pokles zase vrátí.
- Označenou hodinu neopraví na nulu, ale na odhad: medián stejné hodiny ze tří dnů před a po. FVE s chybou v noci dostane zhruba nulu, elektroměr domu svůj obvyklý odběr. Samotná oprava je stejná operace jako *Nástroje pro vývojáře → Statistiky → Upravit součet*.
- Před opravou hodinu znovu přečte: když už má odhad, nic nezapíše; když ji mezitím změnil někdo jiný, nechá ji být; jinak pošle jen zbývající rozdíl.
- Když jsou pětiminutová data té hodiny úplná, umístí opravu přesně na pětiminutový řádek se skokem, takže v detailním grafu nevznikne záporný schod. Hodina s několika skoky dostane opravu u každého skoku a ponechá si energii ostatních pětiminutových řádků. Začátek hodiny se použije jen tehdy, když pětiminutová data opravdu chybí; když existují, ale hodinu nevysvětlují, nezapíše se nic.
- Opravu počítá za provedenou až po zpětném přečtení z databáze. Když ji recorder do 30 sekund neukáže, zůstane *neověřená* a sama se znovu neposílá. Každá oprava se uloží před odesláním, takže ji restart nemůže provést dvakrát.
- Vede historii oprav, takže každou jde vrátit: vrácení obrátí přesně zaznamenané korekce v jejich vlastních časech. Opravu, která odečetla hodnotu příliš velkou pro přesný součet, nebo opravu nahrazenou přestavbou řady vrátit nejde.
- Hledá řady, jejichž součet přestal sledovat měřič: součet klesl bez resetu měřiče, součet stojí, i když měřič počítá, nebo je součet po obřím skoku tak velký, že se malé přírůstky ztrácejí. Kontroluje i peněžní statistiky, které panel Energie k těmto měřičům používá (náklady nebo kompenzace), a hlásí hodiny, které žádná cena nevysvětlí. Mez v kW se na peníze nikdy nepoužívá.
- Na požádání takovou řadu přestaví (viz níže).

## Přestavba poškozené řady

Když měřič na pár sekund nahlásí třeba 10²⁰ kWh, kumulativní součet je tak velký, že se do něj malé skutečné přírůstky přestanou ukládat. Pozdější odečet chyby nechá součet na nule, i když měřič dál počítá, a panel Energie ukazuje záporné nebo prázdné měsíce. Úpravou součtu se ta energie vrátit nedá; zůstala ve stavech měřiče.

Přestavba vezme *kotvu*, poslední hodinu před poškozením, jejíž součet ještě sedí, a každé další hodině nastaví `součet kotvy + stav − stav kotvy`, pokud stavy monotónně rostou (mezery zůstanou mezerami). Spolu s ní se přestaví peněžní statistika: v rámci jednoho cyklu resetu z jejích vlastních stavů a v hodině, kde cyklus začal znovu (chybnou hodnotou), jako čistá energie té hodiny krát medián ceny běžných hodin do tří dnů okolo. Záporné ceny jsou v pořádku.

Je to ruční krok ve dvou fázích:

1. Stiskni **Přestavět poškozenou řadu** (nebo zavolej `statistics_guard.rebuild`, volitelně se `statistic_id` a `anchor`). Nic se nezapíše: oznámení a senzor `Poškozené řady` ukážou náhled: kotvu, počet řádků, měsíční součty před a po, peněžní řádky a naceněné hodiny.
2. Když náhled sedí, zavolej `statistics_guard.rebuild` s `preview_id` z náhledu, mezi 8. a 50. minutou hodiny a dřív, než se spočítá další hodina. Starší náhled se odmítne.

Po potvrzení se nejdřív uloží původní řádky do `.storage/statistics_guard.<záznam>.rebuild_<id>` a operace se zapíše do deníku. Pak se upraví pětiminutové řádky běžící hodiny, protože další hodinový řádek navazuje na poslední pětiminutový součet (součet 10²⁰ se dvěma kroky převede přesně na 0 a pak na cíl). Potom se zapíšou hodinové řádky jako absolutní hodnoty, takže opakovaná přestavba nic dalšího nezmění. Nakonec se zpětně přečte každý hodinový součet i poslední pětiminutový součet. Pětiminutové řádky dřívějších hodin se nepřepisují.

## Dva režimy

| Režim | Chování |
|---|---|
| **Ručně** (výchozí) | Chyby se ohlásí v oznámení a čekají, dokud nestiskneš **Opravit nalezené chyby**. |
| **Automaticky** | Chyby nalezené pravidelnou kontrolou posledních dnů se opraví hned, nejvýš 3 za kontrolu a žádná označená ke kontrole. Nálezy z kontroly celé historie dál čekají na tlačítko. |

## Entity

- `Chyby k opravě`: počet čekajících, seznam je v atributech
- `Provedené opravy`: počet zaznamenaných oprav (pro dohledání), v atributech je seznam a počty `verified`, `unknown`, `five_minute_spikes`, `needs_reconstruction` a `superseded`
- `Poškozené řady`: počet řad, které potřebují přestavbu; v atributech jsou poškozené úseky, čekající náhled a poslední přestavby
- `Zkontrolovat celou historii`, `Zobrazit nalezené chyby`, `Opravit nalezené chyby`, `Vrátit poslední opravu`, `Přestavět poškozenou řadu`: tlačítka

### Kde chyby jsou

Tlačítko **Zobrazit nalezené chyby** vypíše čekající chyby do oznámení: měřič, hodina, chybná energie a odhad, kterým se nahradí.

Pro trvalý přehled na nástěnce přidej kartu Markdown (ID entity najdeš na stránce integrace):

```yaml
type: markdown
title: Chyby ve statistikách
content: "{{ state_attr('sensor.statistics_guard_chyby_k_oprave', 'report') }}"
```

Atribut `report` má i senzor `Provedené opravy`. U každé opravy ukazuje původní přírůstek (zůstává kvůli dohledatelnosti, nejde o aktuální hodnotu), cílový přírůstek, přírůstek přečtený po opravě a kdy a v jakém rozlišení byla ověřena (hodinově; pětiminutová data v pořádku, ke kontrole, nebo nedostupná). Oprava mění jen součty: zaznamenaný `state` měřiče zůstává, takže velký `state` neznamená neprovedenou opravu. Opravy z verze 0.2 a starší se po aktualizaci jednou ověří čtením; nic se pro ně nezapisuje.

Služby `statistics_guard.scan`, `fix`, `undo` a `ignore` dělají totéž pro automatizace; `fix`, `undo` a `ignore` přijímají jedno `issue_id`. `statistics_guard.rebuild` vytvoří náhled, nebo ho s jeho `preview_id` zapíše.

## Chytřejší řízení se SolarML (pilotní program)

SolarML je doplněk pro Home Assistant, který podle předpovědi výroby FVE, spotřeby domácnosti a cen elektřiny plánuje a řídí baterii, střídač, wallbox a ohřev vody. Spotřebu se učí z vlastních měření výkonu, ne ze součtů energie, které opravuje Statistics Guard, takže jedno druhé nepotřebuje: Statistics Guard drží v pořádku historii v panelu Energie, SolarML plánuje hodiny dopředu. Integrace zůstává plně použitelná i bez SolarML.

Hledáme pilotní testery s fotovoltaikou a Home Assistantem. **[Přihlásit se do pilotu →](https://solarml.cz/pilot?utm_source=github&utm_medium=readme&utm_campaign=statisticsguard)**

## Instalace

1. HACS → **⋮** → **Vlastní repozitáře** → přidej tento repozitář, typ **Integrace**.
2. Stáhni **Statistics Guard** a restartuj Home Assistant.
3. Nastavení → Zařízení a služby → **Přidat integraci** → Statistics Guard.

## Omezení

- Kontrolují se jen statistiky energie (kWh, Wh, MWh …).
- Energie opravené hodiny je odhad, ne měření. Přestavba vychází ze stavů měřiče, které jsou lepším podkladem než zničené součty, ale nejsou nezávislým měřením.
- Přestavěné peníze v hodinách s novým cyklem resetu používají cenu okolních hodin, ne původní tarif.
- Oprava mění zaznamenanou historii. Začni v ručním režimu a nálezy si projdi.
