# Změny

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
