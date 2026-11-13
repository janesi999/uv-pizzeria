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

`python -m app.seed` je bezpečné spustiť opakovane – doplní len chýbajúce položky a
zmeny urobené v admine nechá tak. `python -m app.seed --overwrite` vráti položky na hodnoty zo súboru.

## Spustenie

```bash
source .venv/bin/activate
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

- http://localhost:8000 – úvodná stránka so stavom servera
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
                 živé aktualizácie (live.py)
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
