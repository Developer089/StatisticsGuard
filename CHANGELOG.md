# Změny

## 0.4.0

Vydání vychází z kontroly [docs/reviews/02-friend-ha.md](docs/reviews/02-friend-ha.md): po obřích chybných hodnotách měřiče (až 10²⁰ kWh) zůstaly řady, které běžná oprava neumí spravit, a s nimi i peněžní statistika v panelu Energie. Nic z toho se neděje samo: přestavba je ruční krok s náhledem.

### Přestavba poškozené řady

- Nové tlačítko **Přestavět poškozenou řadu** a služba `statistics_guard.rebuild` (`statistic_id`, volitelně `anchor`). Bez `preview_id` jen spočítají a ukážou náhled; nic nezapíšou.
- Náhled ukáže kotvu (poslední hodinu, jejíž součet ještě sedí), počet řádků k přepsání, měsíční součty před a po a u peněžní řady i počet řádků a hodiny, které bylo nutné nacenit. Je v oznámení i v atributu `rebuild_preview` senzoru *Poškozené řady*.
- Zapisuje se až druhým voláním služby s `preview_id` toho náhledu, mezi 8. a 50. minutou hodiny a jen dokud náhled končí poslední dokončenou hodinou. Když se mezitím změnila kotva nebo stavy, zápis se odmítne.
- Hodnoty se počítají ze stavů měřiče: `součet kotvy + stav − stav kotvy`. Stavy musí od kotvy monotónně růst a nesmí skočit víc, než dovolí mez výkonu; jinak se přestavba odmítne. Mezery v datech zůstanou mezerami.
- Před zápisem se původní řádky uloží do `.storage/statistics_guard.<záznam>.rebuild_<id>` a operace do deníku přestaveb. Nejdřív se upraví pětiminutové řádky běžící hodiny (další hodina navazuje na poslední pětiminutový součet). Obří součet se převede dvěma kroky: nejdřív přesně na 0, potom na cíl, jinak by plovoucí čárka minula o tisíce kWh. Potom se zapíšou hodinové řádky jako absolutní hodnoty, takže opakované spuštění nic dalšího nezmění. Nakonec se vše zpětně přečte.
- Opravy uvnitř přestavěného úseku se v historii označí jako *nahrazené přestavbou* a nejdou vrátit.

### Peněžní statistiky

- Integrace najde peněžní statistiky, které panel Energie používá k hlídaným měřičům (náklady, kompenzace za přetoky), a hlásí hodiny, které žádná cena nevysvětlí. Mez v kW se na peníze nepoužívá a záporné ceny jsou v pořádku.
- Přestavba energie přestaví i její peněžní řadu: v rámci stejného resetu podle rozdílu stavů, v hodině s novým resetem (chybná hodnota po restartu) jako čistá energie × medián ceny běžných hodin do 3 dnů okolo. Hodina s nesmyslnou částkou přestavbu peněz zastaví; energie se pak přestaví sama.

### Lepší diagnostika

- Nový senzor **Poškozené řady**: součet klesl bez resetu měřiče, součet stojí, i když měřič počítá, součet je tak velký, že ztrácí přesnost, a peněžní hodiny mimo rozumné meze.
- Senzor *Provedené opravy* má navíc počty `verified`, `unknown`, `five_minute_spikes`, `needs_reconstruction` a `superseded`. Samotný počet záznamů dál neznamená „vše ověřeno“.
- Opravu, která odečetla obří hodnotu, přehled označí: hodina sedí, ale řada po ní ztratila přesnost a potřebuje přestavbu.

### Bezpečnější oprava a vrácení

- Hodina s několika skoky už nedostane opravu na začátek hodiny: každý skok se odečte ve svém pětiminutovém řádku a hodina si ponechá energii ostatních řádků.
- Když pětiminutová data existují, ale hodinu nevysvětlují, nezapíše se nic a chyba čeká na rozhodnutí. Začátek hodiny se použije jen tam, kde pětiminutová data opravdu chybí.
- Vrácení opravy s obří hodnotou nebo opravy nahrazené přestavbou se odmítne dřív, než se cokoli pošle do recorderu.

### Omezení

- Pětiminutové řádky starších hodin se nepřepisují; do pár dnů je Home Assistant stejně smaže.
- Přestavba nebyla zkoušena na živé instanci; ověřené jsou výpočty testy s čísly z kontroly 02.

## 0.3.0

Vydání opravuje nedostatky z kontroly [docs/reviews/01-fix-not-applied.md](docs/reviews/01-fix-not-applied.md). Opravy, které už byly provedeny, se po aktualizaci **znovu neposílají**.

### Oprava se počítá až po ověření

- Dřív integrace opravu jen odeslala do fronty recorderu a hned ji zapsala jako provedenou. Teď po odeslání čte statistiku zpět a opravu uloží do historie až tehdy, když databáze ukazuje očekávaný stav.
- Když recorder opravu do 30 sekund neukáže, zůstane jako *neověřená*. Znovu se sama neposílá. Při další kontrole se jen přečte: když se mezitím zapsala, dokončí se; když se do hodiny neobjeví, zahodí se a chyba čeká na nové rozhodnutí; jiný stav zastaví další změny té statistiky, dokud ho nezkontroluješ.
- Každá oprava se uloží *před* odesláním (které hodnoty se mění, o kolik a jaké součty mají být před a po). Restart nebo pád proto nemůže stejnou opravu provést dvakrát.
- Kontrola, oprava a vrácení se navzájem nepřekrývají.

### Oprava i v pětiminutovém grafu

- Dřív se oprava dávala na začátek hodiny. Když chybný skok nastal například ve 20:40, v pětiminutovém grafu vznikl záporný schod ve 20:00 a špička ve 20:40 zůstala.
- Teď se oprava umístí přesně na pětiminutový řádek se skokem, pokud jsou pětiminutová data hodiny úplná (včetně řádku těsně před ní) a skok je jen jeden. Jinak zůstává na začátku hodiny.
- Historie ukládá skutečné časy a velikosti korekcí a vrácení obrátí přesně je.

### Správná délka výpadku

- Dřív pravidelná kontrola posledních dnů u prvního řádku okna předpokládala jednu hodinu od předchozího záznamu. Energie nabraná během delšího výpadku tak mohla vypadat jako chyba (u nabíječky EVCC bylo 42,171 kWh po 90 hodinách výpadku chybně opraveno).
- Teď se dohledá skutečný předchozí řádek, i když je daleko. Když dohledat nejde, nález se jen nahlásí ke kontrole a automaticky se neopraví.

### Kontrola před opravou

- Čekající nález se před opravou znovu přečte. Když už hodina má cílovou hodnotu, nic se nezapíše. Když ji mezitím změnil někdo jiný, nechá se být. Jinak se pošle jen zbývající rozdíl, ne původní uložená částka.

### Ochrana před obřími a opakovanými skoky

- Hodnoty nad 10¹² kWh se neopravují: součet v plovoucí čárce by po přičtení a odečtení takové chyby nebyl přesný. Takové nálezy se jen nahlásí ke kontrole.
- Skok, který do dvou dnů vrátí pokles o podobnou hodnotu, se jen nahlásí ke kontrole. Oprava samotného skoku by posunula celou další historii.
- Automatický režim opraví nejvýš 3 nové chyby za jednu kontrolu. Víc nálezů najednou ukazuje na problém senzoru a čeká na tlačítko.

### Přehled oprav

- Senzor *Provedené opravy* a jeho tabulka `report` ukazují původní přírůstek (jen pro dohledání), cílový přírůstek, přírůstek přečtený po opravě a kdy a jak jemně byla oprava ověřena. Původní chybná hodnota se už nevydává za aktuální.
- Nový atribut `unresolved_operations` ukazuje opravy, které čekají na ověření nebo na kontrolu.
- Služba `ignore` s `issue_id` uzavře i nevyřešenou opravu té chyby.

### Aktualizace z 0.2

- Historie se převede do nového formátu jen čtením a zařazením. Při převodu se do statistik nic nezapisuje.
- Staré opravy se po startu jednou ověří čtením hodinových statistik a v přehledu se označí jako ověřené, neprovedené nebo nejasné.
