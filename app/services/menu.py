"""Menu ako dáta pre web – rovnaký tvar pre /api/menu aj pre statický export (web/menu.json)."""
from sqlalchemy.orm import Session

from app.models import DeliveryZone, Extra, Pizza, Surcharge
from app.models.menu import ALLERGENS
from app.services.pricing import ingredient_list

# nastavenia, ktoré smie vidieť verejnosť (web) – nič iné z tabuľky settings sa nezverejní
PUBLIC_SETTINGS = ("telefon", "otvaracie_hodiny", "zakladna_priprava_min", "kapacita_pece",
                   "cas_pecenia_min", "manualne_navysenie_min", "web_max_pizz", "web_schvalenie_nad_pizz",
                   "anonymizacia_mesiacov", "vymazanie_zakaznikov_mesiacov")  # lehoty sú v informácii o spracovaní


def menu_payload(db: Session) -> dict:
    pizzas = db.query(Pizza).order_by(Pizza.sort_order, Pizza.number).all()
    extras = db.query(Extra).order_by(Extra.category, Extra.name).all()
    return {
        "pizzas": [{
            "id": p.id, "number": p.number, "name": p.name, "ingredients": p.ingredients,
            "ingredient_list": ingredient_list(p.ingredients),  # čo sa dá odobrať / vymeniť
            "weight_g": p.weight_g, "allergens": p.allergen_list, "price_cents": p.price_cents,
            "base": p.base, "included_extras": p.included_extras, "can_fold": p.can_fold,
            "available": p.available, "image": p.image,
        } for p in pizzas],
        "extras": [{
            "id": e.id, "name": e.name, "amount": e.amount, "price_cents": e.price_cents,
            "category": e.category, "available": e.available,
        } for e in extras],
        "surcharges": [{
            "id": s.id, "code": s.code, "name": s.name, "price_cents": s.price_cents,
            "available": s.available,
        } for s in db.query(Surcharge).order_by(Surcharge.id).all()],
        "delivery_zones": [{
            "id": z.id, "name": z.name, "fee_cents": z.fee_cents,
            "min_order_cents": z.min_order_cents, "delivery_minutes": z.delivery_minutes,
            "active": z.active,
        } for z in db.query(DeliveryZone).filter_by(active=True).order_by(DeliveryZone.name).all()],
        "allergens": {str(k): v for k, v in ALLERGENS.items()},
    }
