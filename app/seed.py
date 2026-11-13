"""Import menu z menu_seed.json do databázy.

    python -m app.seed               # doplní chýbajúce položky, existujúce nemení
    python -m app.seed --overwrite   # prepíše aj existujúce položky hodnotami zo súboru

Položky sa párujú: pizze podľa čísla, prílohy podľa názvu, príplatky podľa kódu,
zóny podľa názvu. Nič sa nemaže.
"""
import argparse
import json
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from app.models import DeliveryZone, Extra, Pizza, Surcharge
from app.services import settings as settings_svc

DEFAULT_SEED = Path(__file__).resolve().parent.parent / "menu_seed.json"


@dataclass
class SeedResult:
    created: dict[str, int] = field(default_factory=dict)
    updated: dict[str, int] = field(default_factory=dict)

    def __str__(self) -> str:
        parts = [f"{k}: +{self.created.get(k, 0)} nových, {self.updated.get(k, 0)} aktualizovaných"
                 for k in ("pizze", "prílohy", "príplatky", "zóny")]
        return "\n".join(parts)


def _upsert(db, model, lookup: dict, values: dict, overwrite: bool, label: str, res: SeedResult):
    obj = db.query(model).filter_by(**lookup).one_or_none()
    if obj is None:
        db.add(model(**lookup, **values))
        res.created[label] = res.created.get(label, 0) + 1
    elif overwrite:
        for k, v in values.items():
            setattr(obj, k, v)
        res.updated[label] = res.updated.get(label, 0) + 1


def import_menu(db: Session, data: dict, overwrite: bool = False) -> SeedResult:
    res = SeedResult()
    for i, p in enumerate(data.get("pizzas", [])):
        _upsert(db, Pizza, {"number": p["number"]}, {
            "name": p["name"],
            "ingredients": p.get("ingredients") or "",
            "weight_g": p.get("weight_g"),
            "allergens": ",".join(str(a) for a in (p.get("allergens") or [])),
            "price_cents": p["price_cents"],
            "base": p.get("base", "paradajkovy"),
            "included_extras": p.get("included_extras") or 0,
            "can_fold": "prekladana_na_vyziadanie" in (p.get("options") or []),
            "sort_order": p.get("sort_order", p["number"]),
        }, overwrite, "pizze", res)
    for e in data.get("extras", []):
        _upsert(db, Extra, {"name": e["name"]}, {
            "amount": e.get("amount") or "",
            "price_cents": e["price_cents"],
            "category": e.get("category", "standard"),
        }, overwrite, "prílohy", res)
    for s in data.get("surcharges", []):
        _upsert(db, Surcharge, {"code": s["code"]}, {
            "name": s["name"], "price_cents": s["price_cents"],
        }, overwrite, "príplatky", res)
    for z in data.get("delivery_zones", []):
        _upsert(db, DeliveryZone, {"name": z["name"]}, {
            "fee_cents": z.get("fee_cents", 0),
            "min_order_cents": z.get("min_order_cents", 0),
            "delivery_minutes": z.get("delivery_minutes", 30),
        }, overwrite, "zóny", res)
    settings_svc.ensure_defaults(db)
    db.commit()
    return res


def main() -> None:
    from app.db import SessionLocal

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", type=Path, default=DEFAULT_SEED)
    ap.add_argument("--overwrite", action="store_true", help="prepísať existujúce položky")
    args = ap.parse_args()

    data = json.loads(args.file.read_text(encoding="utf-8"))
    with SessionLocal() as db:
        print(import_menu(db, data, overwrite=args.overwrite))


if __name__ == "__main__":
    main()
