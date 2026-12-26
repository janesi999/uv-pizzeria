# Objednávkový systém – UV Pizzeria (Banská Štiavnica)

Špecifikácia pre vývoj v Claude Code. Programuj **po etapách** (sekcia 9), po každej etape sa zastav, ukáž čo sa dá otestovať a počkaj na potvrdenie.

---

## 1. Cieľ

Nahradiť papierové prijímanie objednávok. Objednávky prichádzajú:
- **telefonicky** – obsluha ich zapíše na iPad pri pulte,
- **v pizzerii** – čašníčky ich zapíšu na ten istý iPad (osobné objednávky aj hostia na mieste),
- **cez web** – zákazník si objedná sám.

Všetky objednávky sa zobrazia na pulte a na tablete v kuchyni.

## 2. Kľúčová požiadavka: odolnosť voči výpadkom

- **Zdroj pravdy je lokálny server v pizzerii** (mini PC) so SQLite databázou.
- iPad aj kuchynský tablet komunikujú s lokálnym serverom cez **lokálnu Wi-Fi**. Prevádzka musí fungovať aj bez internetu.
- **Cloudový server** obsluhuje verejný web a prijíma webové objednávky.
- **Lokálny server sa pripája na cloud** (odchádzajúce spojenie). V pizzerii netreba verejnú IP ani otvárať porty.
- Každá objednávka má **UUID vytvorené pri vzniku**. Cloud ju drží vo fronte (`outbox`) a označí ako doručenú až po potvrdení lokálneho servera. Opakované doručenie nesmie vytvoriť duplikát (idempotencia podľa UUID).
- **Heartbeat:** lokálny server posiela cloudu každých ~15 s stav (živý, vyťaženosť, či sa prijímajú objednávky). Ak sa neozve dlhšie ako **2 minúty** (nastaviteľné), web prestane prijímať objednávky a zobrazí: „Momentálne prijímame objednávky len telefonicky: +421 904 877 087“.
- Menu, ceny, zóny a nastavenia sa spravujú **lokálne** a synchronizujú sa do cloudu.
- Denná automatická záloha SQLite (lokálne na USB disk + kópia mimo pizzerie).

## 3. Technológie

| Časť | Technológia |
|---|---|
| Jazyk | Python 3.12 |
| Backend | FastAPI, jedna kódová báza s režimom `APP_MODE=local` alebo `APP_MODE=cloud` |
| Databáza | SQLite (WAL režim), SQLAlchemy 2.0, migrácie cez Alembic |
| Lokálne rozhrania (pult, kuchyňa, admin) | Jinja2 šablóny + HTMX + WebSocket pre živé aktualizácie, inštalovateľné ako PWA |
| Verejný web | statická stránka (HTML + Tailwind CSS + Alpine.js), aby išla hostovať na GitHub Pages aj neskôr na VPS |
| Testy | pytest |
| Konfigurácia | `.env` súbor, **nikdy necommitovať tajné kľúče** |

Ceny sú vždy **celé čísla v centoch**. Do objednávky sa kopíruje názov a cena položky v čase objednania.

## 4. Rozhrania

Jedna lokálna webová aplikácia, prihlásenie PIN kódom, pohľad podľa roly.

### 4.1 Pult (iPad, rola `pult`)
Používa obsluha aj čašníčky.
- Nová objednávka: typ (rozvoz / osobný odber / na mieste), telefón → **automatické doplnenie mena a poslednej adresy** podľa čísla, výber pízz, prílohy, príplatky, poznámka, platba, čas.
- Pri type „na mieste“ voliteľné číslo stola.
- Zoznam objednávok podľa stavu, zmena stavu jedným ťukom.
- **Pohľad na balenie:** pri upečenej objednávke jasný súpis, čo ide do ktorej krabice (pizza, prílohy, dresingy, poznámka), a súhrn na odovzdanie kuriérovi (adresa, telefón, suma, spôsob platby).
- Upozornenie na nové webové objednávky (zvuk + vizuálne).
- Upozornenie, ak objednávku na čas nikto v kuchyni neschválil do 10 minút.
- **Priradenie rozvozára:** pri objednávke na rozvoz sa ťukne na farebné tlačidlo s menom rozvozára a objednávka sa zapíše k nemu. Dá sa to urobiť hneď pri odchode (upečená → `na_ceste`), ale aj **neskôr**, kedykoľvek počas dňa, aj pri už doručenej objednávke. Priradenie nie je podmienkou pre zmenu stavu. Rozvozára sa dá kedykoľvek zmeniť (oprava omylu). V zozname objednávok je pri nej farba a meno rozvozára, nepriradené rozvozy sú zvýraznené.
- **Webovú objednávku zamietne jedným ťuknutím** (bez potvrdzovacieho okna), kým sa nezačne piecť. **Veľkú webovú objednávku** (viď 4.4) môže schváliť.

### 4.2 Kuchyňa (tablet, rola `pekar`)
- **Veľké písmo**, čitateľné z diaľky, ovládanie veľkými tlačidlami.
- **Dva stĺpce:**
  - **Rozvoz**
  - **Pizzeria** (osobný odber + na mieste)
- Objednávky zoradené podľa času, kedy majú byť hotové. Pri každej: číslo objednávky, pizze, zmeny (prílohy, iný základ, cesto, pol na pol, prekladaná), poznámka.
- Tlačidlá: „Pečie sa“ → „Upečené“.
- Schvaľovanie objednávok na konkrétny čas: **Schváliť / Zamietnuť / Navrhnúť iný čas**.
- **Webovú objednávku zamietne jedným ťuknutím**, kým sa nezačne piecť. Veľkú webovú objednávku (viď 4.4) môže schváliť.
- Zvukové upozornenie pri novej objednávke a pri objednávke čakajúcej na schválenie.

### 4.3a Rozvozár (mobil, rola `rozvozar`)
- Rozvozár sa prihlási PIN-om na svojom mobile a vidí dnešné objednávky na rozvoz, ktoré ešte nie sú priradené nikomu (adresa, telefón, suma, platba, stav) – upečené aj tie, ktoré už odviezol a zabudol si ich zapísať.
- Tlačidlom **„Moja“** si objednávku zapíše na seba (aj dodatočne). Ak je upečená, prejde do `na_ceste`; tlačidlom **„Doručené“** ju ukončí. Omylom zapísanú objednávku si môže sám odznačiť, kým deň nie je uzavretý.
- Vidí svoj priebežný súčet za dnešok (rovnaké členenie ako v prehľade dňa).
- Zapísať objednávku na rozvozára sa dá z pultu aj z jeho mobilu, výsledok je rovnaký.

### 4.3 Admin (rola `admin`)
- Správa pízz, príloh, príplatkov, zón rozvozu (cena dopravy, minimálna objednávka, čas rozvozu).
- Dostupnosť položiek (vypredané → na webe sa nedá objednať).
- Nastavenia odhadu času, otváracie hodiny, vypínač „prijímame web objednávky“.
- Limity webových objednávok: **max. počet pízz** (predvolene 10) a **počet pízz, nad ktorý sa webová objednávka najprv schvaľuje** (predvolene 5).
- **Posledná objednávka** pre každý deň zvlášť (napr. 22:45), vedľa otváracích hodín. Ak nie je vyplnená, platí čas zatvorenia.
- Používatelia a PIN kódy.
- Jednoduchý prehľad dňa (počet objednávok, tržba podľa spôsobu platby).
- Rozvozári: pridanie ako používateľ s rolou `rozvozar`, menom, PIN-om a **farbou** (farba sa zobrazuje na pulte).
- **Vyúčtovanie dňa** (vidí admin aj pult, dá sa vytlačiť):
  - rozdelené na dve časti: **Rozvoz** a **Pizzeria**;
  - **Rozvoz – pre každého rozvozára:** počet objednávok, počet pízz, **hotovosť (suma na odovzdanie)**, karta, stravenky, spolu (vrátane dopravy); riadok **„Nepriradené“** s upozornením, ak niektoré rozvozy ešte nemajú rozvozára (dajú sa priradiť priamo odtiaľ);
  - **Pizzeria** (osobný odber + na mieste spolu, bez farebného rozlíšenia): počet objednávok, počet pízz, hotovosť, karta, stravenky, spolu;
  - zrušené a zamietnuté objednávky sa nezapočítavajú; deň sa počíta podľa otváracích hodín (objednávky po polnoci pri neskorom zatváraní patria k predošlému dňu);
  - výber dátumu, aby sa dali pozrieť aj predošlé dni.

### 4.4 Verejný web (cloud)
- Moderný, mobilom orientovaný dizajn (väčšina zákazníkov objednáva z mobilu), slovenčina.
- Menu načítané z API: číslo, názov, zloženie, gramáž, alergény, cena. Vypredané položky sivé.
- Úprava pizze: prílohy, smotanový základ, cesto (špaldové / bezlepkové), plnené kraje, pol na pol, prekladaná (len kde je povolené).
- Košík, výber zóny, rozvoz alebo osobný odber, **odhadovaný čas**, alebo výber konkrétneho času.
- Platba u kuriéra / pri odbere: **karta, hotovosť, stravenky**.
- Meno, telefón, adresa, poznámka, súhlas so spracovaním osobných údajov.
- Mimo otváracích hodín a pri výpadku lokálneho servera objednávanie vypnuté s vysvetlením.
- **Ochrana proti žartom:**
  - Webová objednávka môže mať najviac **nastaviteľný počet pízz** (predvolene 10, súčet kusov). Nad limit web ukáže „Pri väčšej objednávke nám zavolajte: +421 904 877 087“ a **server ju odmietne aj pri priamom volaní API**.
  - Webová objednávka **nad nastaviteľný počet pízz** (predvolene 5) ide do `caka_na_schvalenie` aj keď je „čo najskôr“. Potvrdí ju pult alebo kuchyňa (napr. po telefonickom overení); odhad času sa počíta od schválenia.
  - Pult aj pekár môžu webovú objednávku **zamietnuť jedným ťuknutím**, kým sa nezačne piecť (`caka_na_schvalenie` alebo `prijata`). Zákazník na webe uvidí „Zamietnutá – zavolajte nám“.
  - Na pult (telefón, objednávky v pizzerii) sa tieto limity nevzťahujú.
- Web prijíma objednávky **do času poslednej objednávky vrátane** (pri 22:45 sa objednávka odoslaná o 22:44 alebo 22:45 ešte prijme, o 22:46 už nie). Rozhoduje čas prijatia na serveri. Objednávka na konkrétny čas musí byť odoslaná do poslednej objednávky, zvolený čas môže byť najneskôr do zatvorenia. Na pult (telefonické objednávky) sa obmedzenie nevzťahuje.

## 5. Menu a pravidlá cien

Kompletné menu je v `menu_seed.json` (31 pízz, prílohy, prémiové prílohy, dresingy, príplatky). Pri etape 1 sa z neho naplní databáza.

Pravidlá:
- Jedna veľkosť pizze.
- **Prílohy** – štandardné, prémiové (2,80 €) a dresingy, každá s vlastnou cenou.
- **UV Pizza (č. 21):** v cene 3 štandardné prílohy podľa výberu. Prémiové prílohy sa doplácajú aj pri UV pizze. Ďalšie prílohy nad 3 sa platia bežne. *(overiť s majiteľom)*
- **Príplatky:** pol na pol +0,50 €, špaldové cesto +2,50 €, bezlepkové +2,50 €, plnené kraje +2,50 €, smotanový základ +0,70 € (len pri pizzách s paradajkovým základom).
- **Pol na pol:** cena = drahšia z dvoch pízz + 0,50 €. *(overiť s majiteľom)*
- **Bruscetta (č. 9):** na vyžiadanie prekladaná, bez príplatku.
- **Odobratie a výmena surovín:** pri pizzi sa dá odobrať ľubovoľná surovina zo zloženia (napr. „bez cibule“) a voliteľne ju nahradiť inou **štandardnou** prílohou. Odobratie aj výmena sú **bez príplatku**, cena pizze sa nemení. Počet výmen nie je obmedzený. Prémiovou prílohou ani dresingom sa nahradiť nedá (tie sa dajú len pridať a zaplatiť). Náhrada sa nezapočítava do 3 príloh v cene pri UV Pizze. V kuchyni a pri balení sa zobrazí ako „bez X“ / „X → Y“.

## 6. Dátový model

```
pizzas            id, number, name, ingredients, weight_g, allergens, price_cents,
                  base (paradajkovy/smotanovy), included_extras, can_fold,
                  available, sort_order, image
extras            id, name, amount, price_cents, category (standard/premium/dressing), available
surcharges        id, code, name, price_cents, available
delivery_zones    id, name, fee_cents, min_order_cents, delivery_minutes, active

customers         id, phone (unikátne), name, last_address, last_zone_id, created_at

orders            id (UUID), daily_number, source (telefon/pizzeria/web),
                  type (rozvoz/osobny_odber/na_mieste), table_number,
                  status, customer_id, name, phone, address, zone_id,
                  payment (karta/hotovost/stravenky), note,
                  requested_time, estimated_time, proposed_time,
                  subtotal_cents, delivery_fee_cents, total_cents,
                  courier_id (rozvozár), created_by, created_at, updated_at

order_items       id, order_id, pizza_id, pizza_name, unit_price_cents, qty, note,
                  half_pizza_id, half_pizza_name   -- pri pol na pol
order_item_mods   id, order_item_id, kind (extra/surcharge), ref_id, name, price_cents,
                  included (bool – zahrnuté v cene, napr. UV pizza)

order_events      id, order_id, from_status, to_status, user_id, at
users             id, name, role (admin/pult/pekar/rozvozar), pin_hash, color, active
settings          key, value
```

Len v cloude: `outbox` (objednávky na doručenie do pizzerie, stav doručenia, počet pokusov), `sms_log`.

## 7. Stavy objednávky

```
caka_na_schvalenie ─┬─> zamietnuta
                    v
                 prijata ─> pecie_sa ─> upecena ─> na_ceste ─> dorucena
                    │
                    └─> zrusena   (možné pred stavom na_ceste)
```
- Objednávky „čo najskôr“ idú rovno do `prijata` – okrem **veľkých webových objednávok** (viď 4.4), tie idú do `caka_na_schvalenie`.
- Objednávky na konkrétny čas idú do `caka_na_schvalenie`.
- Webovú objednávku možno zamietnuť aj zo stavu `prijata` (`prijata` → `zamietnuta`), kým sa nezačne piecť.
- Pri osobnom odbere a na mieste sa `na_ceste` preskočí (`upecena` → `vydana`).
- Každá zmena sa zapíše do `order_events`.

## 8. Odhad času a objednávky na čas

```
odhad = základná_príprava
      + ceil(rozpracované_pizze / kapacita_pece) × čas_pečenia
      + čas_rozvozu_zóny (len pri rozvoze)
      + manuálne_navýšenie
```
Všetky hodnoty sú v nastaveniach. Personál môže pridať manuálne navýšenie (napr. +20 min v piatok večer).

Objednávka na čas:
1. Zákazník môže zvoliť len čas ≥ teraz + odhad a v rámci otváracích hodín.
2. Stav `caka_na_schvalenie`, upozornenie v kuchyni.
3. Pekár schváli, zamietne, alebo navrhne iný čas.
4. Zákazník dostane SMS. Pri návrhu iného času dostane odkaz na potvrdenie.
5. Bez reakcie do 10 min → upozornenie aj na pulte.

## 9. Etapy vývoja

Po každej etape: funkčné testy (pytest), krátky návod ako to vyskúšať, commit.

0. **Základ** – štruktúra projektu, FastAPI, SQLite, Alembic, `.env`, README. *Výsledok: server beží lokálne.*
1. **Menu a admin** – modely, import `menu_seed.json`, správa menu, zón a nastavení. *Výsledok: menu sa dá upravovať v prehliadači.*
2. **Pult** – zadanie objednávky, vyhľadanie zákazníka podľa telefónu, výpočet ceny, zoznam a stavy, pohľad na balenie.
3. **Kuchyňa + živé aktualizácie** – WebSocket, dva stĺpce, veľké písmo, zvuky. *Výsledok: objednávka z pultu sa okamžite objaví v kuchyni.*
4. **Prihlásenie a roly** – PIN, roly, PWA (ikona na ploche iPadu).
5. **Odhad času a objednávky na čas** – algoritmus, schvaľovanie, návrh iného času.
6. **Testovací web na GitHub Pages** – verejný web v demo režime (menu zo statického JSON, košík, výpočet ceny, objednávka sa len zobrazí, neodošle). Viditeľný pás „TESTOVACIA VERZIA – objednávky sa neodosielajú“.
7. **Cloud** – cloudový server, API pre web, `outbox`, synchronizácia menu, heartbeat a automatické pozastavenie. Web prepnúť z demo režimu na skutočné API.
8. **SMS** – potvrdenie objednávky, zamietnutie, návrh iného času, overovací kód pri prvej objednávke z nového čísla.
9. **Nasadenie** – mini PC, automatické spustenie po štarte, zálohy, UPS, skúšobná prevádzka popri papieri.
10. **eKasa** – zatiaľ mimo rozsahu, rieši sa neskôr podľa pokladnice.

## 10. Bezpečnosť a GDPR

- Osobné údaje zákazníkov (meno, telefón, adresa) len na nevyhnutný účel, informácia o spracovaní na webe, možnosť vymazania zákazníka v admine.
- Cloud API: rate limiting, validácia vstupov, ochrana proti spamu (overovací SMS kód).
- Spojenie lokálny server ↔ cloud cez HTTPS s tajným tokenom.
- PIN kódy uložené len ako hash.
- **Uchovávanie osobných údajov** (lokálny server, automaticky raz denne, lehoty nastaviteľné v admine; *lehoty potvrdiť s majiteľom*):
  - **objednávky a sumy** sa uchovávajú natrvalo (vyúčtovanie, štatistiky);
  - pri objednávkach starších ako **12 mesiacov** sa vymaže meno, telefón, adresa a poznámka (anonymizácia; počty, pizze a sumy ostanú);
  - **zákazník**, ktorý neobjednal **24 mesiacov**, sa vymaže celý (pri ďalšej objednávke sa mu už nedoplní adresa);
  - v admine možnosť vymazať konkrétneho zákazníka hneď (na jeho žiadosť) – jeho objednávky sa anonymizujú;
  - cloud drží doručené webové objednávky najviac 48 hodín;
  - lehoty uviesť aj v informácii o spracovaní osobných údajov na webe.
- GitHub repozitár pri bezplatných GitHub Pages musí byť verejný → **žiadne heslá, tokeny ani reálne údaje zákazníkov v repozitári**.

## 10a. Výkon a vyťaženie

- Systém musí zvládnuť **letnú špičku 500 pízz za deň** (cca 200–250 objednávok, v najrušnejšej hodine 60–80 pízz) bez spomalenia pultu, kuchyne a webu.
- Zoznamy na pulte a v kuchyni ukazujú len aktuálne objednávky; ukončené dnes sú zbalené a pri veľkom počte stránkované.
- Odhad času musí pri plnej rúre rásť realisticky (kapacita pece a čas pečenia v nastaveniach).
- Na overenie slúži **záťažový test** (skript, ktorý vygeneruje 500 pízz za deň vrátane špičky a skontroluje rýchlosť pultu, kuchyne, vyúčtovania a webu).

## 11. Otvorené otázky

- [ ] Zóny rozvozu: názvy, cena dopravy, minimálna objednávka, čas rozvozu
- [ ] Pravidlo ceny pri pol na pol (návrh: drahšia + 0,50 €)
- [ ] UV Pizza: platí výklad v sekcii 5?
- [ ] Otváracie hodiny
- [ ] Kapacita pece a priemerný čas pečenia
- [ ] Poskytovateľ SMS brány
- [ ] Doména uvpizzeria.sk – kto ju spravuje
- [ ] eKasa – výrobca a model pokladne
