# UV Pizzeria – objednávkový systém

Objednávkový systém pre UV Pizzeria (Banská Štiavnica). Špecifikácia: [SPEC.md](SPEC.md).

Jedna kódová báza (FastAPI + SQLite), ktorá beží v dvoch režimoch:
- `APP_MODE=local` – server v pizzerii (pult, kuchyňa, admin),
- `APP_MODE=cloud` – verejné API pre web.

## Inštalácia (prvýkrát)

Potrebný je **Python 3.12**.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env        # a uprav SECRET_KEY
alembic upgrade head        # vytvorí databázu data/uv_pizzeria.db
python -m app.seed          # naplní menu z menu_seed.json
```

Potom spusti server (nižšie) a otvor http://localhost:8000/prihlasenie – pri prvom spustení
vytvoríš účet **admina** (meno + PIN). Ďalších používateľov pridáš v Admin → Používatelia.

**`SECRET_KEY` v `.env` musí byť náhodný reťazec** – podpisuje prihlásenia. Vygeneruješ ho:
`python -c "import secrets; print(secrets.token_urlsafe(32))"`. Jeho zmena odhlási všetky zariadenia.

`python -m app.seed` je bezpečné spustiť opakovane – doplní len chýbajúce položky a
zmeny urobené v admine nechá tak. `python -m app.seed --overwrite` vráti položky na hodnoty zo súboru.

## Spustenie

```bash
source .venv/bin/activate
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

- http://localhost:8000 – úvodná stránka so stavom servera
- http://localhost:8000/prihlasenie – prihlásenie (meno + PIN)
- http://localhost:8000/pult – pult: objednávky, nová objednávka, balenie
- http://localhost:8000/kuchyna – kuchyňa: tabuľa Rozvoz / Pizzeria, Pečie sa → Upečené
- http://localhost:8000/admin – správa menu, zón a nastavení
- http://localhost:8000/api/menu – menu v JSON
- http://localhost:8000/health – stav v JSON (režim, WAL, verzia DB)
- http://localhost:8000/docs – API dokumentácia

Z iPadu v tej istej Wi-Fi: `http://<IP-počítača>:8000`.

Pult a kuchyňa sa aktualizujú okamžite cez WebSocket (`/ws`). Pri výpadku spojenia sa
obnovujú každých 30 s a samy sa znova pripoja. Server musí bežať ako **jeden proces**
(nepoužívať `--workers`), inak by sa zmeny nedostali ku všetkým tabletom.
Zvuk na tablete treba po otvorení stránky raz zapnúť ťuknutím na „Zapnúť zvuk“ (obmedzenie iPadu/prehliadača).

## Odhad času a objednávky na čas

```
odhad = základná príprava + ceil((pizze v kuchyni + pizze objednávky) / kapacita pece) × čas pečenia
      + manuálne navýšenie + čas rozvozu zóny (len rozvoz)
```
- Hodnoty sú v Admin → Nastavenia. **Navýšenie** (+10/+20/+30…) sa dá prepnúť rovno na pulte aj v kuchyni.
- Kuchyňa radí objednávky podľa „hotové do“ (pri rozvoze o čas rozvozu skôr) a ukazuje meškanie.
- Objednávka na čas: kuchyňa ju **schváli, zamietne alebo navrhne iný čas**. Pri návrhu pult zavolá
  zákazníkovi a zapíše „súhlasí / nesúhlasí“ (pri webe to v Etape 8 nahradí SMS).
- Ak kuchyňa objednávku na čas neschváli do 10 min (nastaviteľné), pult ukáže upozornenie so zvukom.
- Pult pri zadávaní ukáže odhad a upozorní na čas, ktorý sa nedá stihnúť alebo je mimo otváracích hodín.

## Verejný web – testovacia verzia (Etapa 6)

Priečinok `web/` je statická stránka (HTML + Tailwind + Alpine.js) – menu, úprava pizze, košík,
výpočet ceny a odhad času. V **demo režime** sa objednávka neodošle, len sa zobrazí
(žltý pruh „TESTOVACIA VERZIA“). Prepínač je v `web/js/config.js`.

```bash
python -m app.export_web               # aktualizuje web/menu.json z databázy (po zmenách v admine)
python -m http.server -d web 8080      # náhľad na http://localhost:8080
```

- Pravidlá cien a času sú v JS kópiou z Pythonu (`web/js/pricing.js`, `timing.js`).
  `tests/test_web.py` ich cez Node porovnáva s Pythonom – pri zmene pravidiel uprav obe miesta.
- Nasadenie: repozitár na GitHube → Settings → Pages → Source: **GitHub Actions**. Workflow
  `.github/workflows/pages.yml` nasadí `web/` pri každom pushnutí zmeny na `main`.
  `menu.json` je verejný – obsahuje len menu, zóny, telefón a otváracie hodiny.

## Cloud a webové objednávky (Etapa 7) – lokálny test

Jedna kódová báza, dva režimy: **lokálny server** v pizzerii (`APP_MODE=local`) a **cloud** (`APP_MODE=cloud`).
Na jednom počítači sa dá vyskúšať všetko naraz:

```bash
source .venv/bin/activate
python tools/dev.py
```

| Čo | Adresa |
|---|---|
| Pult / kuchyňa / admin | http://localhost:8000 |
| Web pre zákazníka (ostrý režim) | http://localhost:8080 |
| Cloud API | http://localhost:9000/api/stav |

Ako to funguje:
- Pizzeria sa na cloud pripája **sama** (odchádzajúce spojenie, netreba verejnú IP). Jedna požiadavka
  `/sync/poll` je zároveň heartbeat, potvrdenie doručenia a zmeny stavov; cloud na ňu odpovie hneď,
  keď má novú objednávku (inak po ~15 s).
- Menu, zóny a nastavenia sa do cloudu posielajú automaticky pri zmene (rovnaké tabuľky, rovnaký výpočet ceny).
- Objednávka z webu čaká v cloude (`outbox`), kým ju pizzeria nepotvrdí. Opakované doručenie nevytvorí
  duplikát (rovnaké UUID). Po 48 h sa doručené objednávky z cloudu zmažú (osobné údaje).
- Web neprijíma objednávky, keď: pizzeria sa neozvala > 2 min, web objednávky sú vypnuté, je zatvorené
  alebo je po **poslednej objednávke** (Admin → Nastavenia, pri každom dni; prijíma sa do tej minúty vrátane,
  rozhoduje čas na serveri; prázdne = čas zatvorenia). Vtedy ukáže, že objednávky sú len telefonicky.
  Na pult sa to nevzťahuje.
- Zákazník po odoslaní vidí stav (prijatá #12, pečie sa…); zmena stavu sa do cloudu dostane do ~15 s.
- Na pulte je stav spojenia: **Web: online / bez spojenia / vypnutý**.
- `SYNC_TOKEN` (spoločné tajomstvo) si `tools/dev.py` vygeneruje sám. Na ostrom nasadení (Etapa 9)
  bude v `.env` na oboch stranách a spojenie pôjde cez HTTPS.
- Web na `localhost` alebo IP v domácej sieti beží v ostrom režime proti cloudu na porte 9000
  (`?api=…` tam nastaví iný cloud, `?demo` vynúti demo).
- **Verejný web (GitHub Pages) je vždy v demo režime**, kým sa v `web/js/config.js` nevyplní `CLOUD_API`
  (Etapa 9). Parameter `?api=` sa na verejnej adrese ignoruje, aby podvrhnutý odkaz nemohol posielať
  údaje zákazníkov na cudzí server. Poistku kontroluje test aj krok v nasadení (`pages.yml`).

## Rozvozári a vyúčtovanie dňa

- **Rozvozár** = používateľ s rolou *Rozvozár* a farbou (Admin → Používatelia). Prihlási sa PIN-om na mobile
  a dostane sa na `/rozvoz`: nepriradené dnešné rozvozy, „Moja“ (aj dodatočne), „Doručené“, „Nie je moja“
  (oprava omylu v aktuálnom dni) a svoj súčet (hotovosť na odovzdanie, karta, stravenky).
- **Pult:** pri každom rozvoze farebné tlačidlá rozvozárov – ťuk priradí, ťuk na vybraného ho odoberie.
  Dá sa kedykoľvek, aj po doručení. Rozvozy bez rozvozára (upečené / na ceste / doručené) sú zvýraznené.
- **Vyúčtovanie** (`/vyuctovanie`, pult aj admin): výber dátumu, tlač; Rozvoz po rozvozároch + „Nepriradené“
  (dajú sa priradiť priamo tam), Pizzeria (osobný odber + na mieste), všetko podľa spôsobu platby.
  Zrušené a zamietnuté sa nepočítajú.
- **Pracovný deň:** pri zatváraní po polnoci patria objednávky do hodiny po zatvorení k predošlému dňu
  (vyúčtovanie, zoznam na pulte, číslovanie objednávok).

## Osobné údaje (SPEC 10)

- Lokálny server raz denne automaticky **anonymizuje objednávky staršie ako 12 mesiacov** (meno, telefón,
  adresa, poznámka; sumy a počty ostanú) a **vymaže zákazníkov, ktorí 24 mesiacov neobjednali**.
  Lehoty sú v Admin → Nastavenia → Osobné údaje (*potvrdiť s majiteľom*).
- **Admin → Zákazníci:** vyhľadanie, **Vymazať zákazníka** (na jeho žiadosť – jeho objednávky sa anonymizujú)
  a **Spustiť čistenie teraz**.
- Cloud maže doručené webové objednávky po 48 h. Lehoty sú uvedené aj v informácii o spracovaní údajov na webe.

## Záťažový test (SPEC 10a)

```bash
python tools/zataz.py              # 90 dní histórie + dnešok 500 pízz (špička 80/h), ~30 s
python tools/zataz.py --dni 400    # s ročnou históriou
```

Pracuje len s dočasnými databázami. Spustí skutočný lokálny server aj cloud, zmeria pult, kuchyňu,
rozvozára, vyúčtovanie, admin a cloud – jednotlivo aj v špičke (6 zariadení naraz) – a porovná s limitmi.
**Pustite ho aj na mini PC v pizzerii**, ten môže byť pomalší ako vývojový počítač.

## Prihlásenie a roly

| Rola | Vidí |
|---|---|
| Admin | všetko (pult, kuchyňa, admin, používatelia) |
| Pult | pult – objednávky, nová objednávka, balenie, vyúčtovanie |
| Pekár | kuchyňa |
| Rozvozár | svoje rozvozy na mobile (`/rozvoz`) |

- PIN má 4–8 číslic, ukladá sa len ako hash. Po 5 zlých pokusoch sa účet na 5 minút zamkne.
- Prihlásenie platí 30 dní a pri používaní sa predlžuje (kuchynský tablet sa počas smeny neodhlási).
- Zmena PIN-u alebo deaktivácia používateľa ho odhlási zo všetkých zariadení.
- Musí zostať aspoň jeden aktívny admin.

## Ikona na ploche iPadu (PWA)

V Safari otvor `http://<IP-počítača>:8000/start` → tlačidlo Zdieľať → **Pridať na plochu**.
Aplikácia sa potom otvára na celú obrazovku bez lišty prehliadača a pošle každého na jeho obrazovku.
Na ploche sa treba prihlásiť zvlášť (iOS má pre ňu vlastné cookies).
Ikony sa generujú skriptom `python tools/make_icons.py`.

## Testy

```bash
pytest
```

## Migrácie databázy

```bash
alembic revision --autogenerate -m "popis zmeny"   # po zmene modelov v app/models/
alembic upgrade head
```

## Štruktúra

```
app/
  config.py      nastavenia z .env
  db.py          SQLAlchemy engine (SQLite vo WAL režime), session
  main.py        FastAPI aplikácia
  money.py       ceny (centy <-> „8,50 €“)
  seed.py        import menu_seed.json
  models/        databázové modely
  routers/       admin, pult, kuchyna (HTML), api (JSON), live (WebSocket)
  services/      nastavenia, výpočet ceny (pricing.py), objednávky a stavy (orders.py),
                 živé aktualizácie (live.py), odhad času (timing.py), cloud (cloud.py), synchronizácia (sync.py)
  schemas.py     vstupné dáta objednávky
  static/        CSS, htmx (lokálne – funguje bez internetu)
  templates/     Jinja2 šablóny
alembic/         migrácie
tests/           pytest
data/            SQLite databáza (necommituje sa)
```

## Bezpečnosť

Súbor `.env` ani databáza sa **nikdy necommitujú** (sú v `.gitignore`). Repozitár môže byť verejný.

## Pravidlá cien

Všetky pravidlá sú v `app/services/pricing.py` (jediné miesto) a pokryté testami v `tests/test_pult.py`.
Formulár na pulte cenu nepočíta sám – pýta sa servera (`/pult/api/cena`).
