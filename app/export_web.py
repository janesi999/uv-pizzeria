"""Export dát pre statický web (Etapa 6 – demo na GitHub Pages).

    python -m app.export_web            # z databázy (aj so zmenami z adminu)
    python -m app.export_web --out x.json

Zapíše web/menu.json: menu, zóny, telefón, otváracie hodiny a parametre odhadu času.
Neobsahuje žiadne osobné údaje ani tajomstvá – súbor je verejný.
"""
import argparse
import json
from pathlib import Path

from sqlalchemy.orm import Session

from app.services import settings as settings_svc
from app.services.menu import menu_payload
from app.timeutil import now_local

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "web" / "menu.json"

# nastavenia, ktoré web potrebuje – nič iné z tabuľky settings sa nezverejní
PUBLIC_SETTINGS = ("telefon", "otvaracie_hodiny", "zakladna_priprava_min", "kapacita_pece",
                   "cas_pecenia_min", "manualne_navysenie_min")


def build(db: Session) -> dict:
    data = menu_payload(db)
    all_settings = settings_svc.get_all(db)
    data["settings"] = {k: all_settings[k] for k in PUBLIC_SETTINGS}
    data["generated_at"] = now_local().isoformat(timespec="minutes")
    return data


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()
    from app.db import SessionLocal
    with SessionLocal() as db:
        data = build(db)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"✔ {args.out}: {len(data['pizzas'])} pízz, {len(data['extras'])} príloh, "
          f"{len(data['delivery_zones'])} zón")
    if not data["delivery_zones"]:
        print("! Žiadna aktívna zóna rozvozu – na webe pôjde len osobný odber.")


if __name__ == "__main__":
    main()
