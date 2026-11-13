"""Výpočet ceny objednávky. Jediné miesto s pravidlami cien (SPEC 5).

Pravidlá:
- cena pizze = cena z menu; pri pol na pol drahšia z dvoch + príplatok `pol_na_pol`
- prílohy a príplatky sa pripočítavajú ku každému kusu
- `included_extras` (UV Pizza: 3): toľko štandardných príloh je v cene; zadarmo sú
  tie najdrahšie zo zvolených. Prémiové prílohy a dresingy sa platia vždy.  (overiť s majiteľom)
- smotanový základ len pri pizzi s paradajkovým základom (pri pol na pol stačí jedna polovica)
- špaldové a bezlepkové cesto sa vylučujú
- prekladaná len pri pizzách s `can_fold`, bez príplatku, nie pri pol na pol
"""
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app.models import DeliveryZone, Extra, Pizza, Surcharge
from app.schemas import ItemIn

HALF_CODE = "pol_na_pol"
CREAM_CODE = "smotanovy_zaklad"
DOUGH_CODES = ("spalda", "bezlepkove")


class PricingError(ValueError):
    pass


@dataclass
class PricedMod:
    kind: str  # extra | surcharge
    ref_id: int
    code: str
    name: str
    price_cents: int
    included: bool = False


@dataclass
class PricedItem:
    pizza: Pizza
    half: Pizza | None
    qty: int
    base_cents: int
    mods: list[PricedMod]
    folded: bool
    note: str

    @property
    def unit_total_cents(self) -> int:
        return self.base_cents + sum(m.price_cents for m in self.mods if not m.included)

    @property
    def line_total_cents(self) -> int:
        return self.unit_total_cents * self.qty

    @property
    def title(self) -> str:
        if self.half:
            return f"½ {self.pizza.name} + ½ {self.half.name}"
        return self.pizza.name


@dataclass
class PricedOrder:
    items: list[PricedItem]
    zone: DeliveryZone | None
    subtotal_cents: int
    delivery_fee_cents: int
    warnings: list[str] = field(default_factory=list)

    @property
    def total_cents(self) -> int:
        return self.subtotal_cents + self.delivery_fee_cents


class Catalog:
    """Načíta menu raz pre celú objednávku."""

    def __init__(self, db: Session):
        self.pizzas = {p.id: p for p in db.query(Pizza).all()}
        self.extras = {e.id: e for e in db.query(Extra).all()}
        self.surcharges = {s.code: s for s in db.query(Surcharge).all()}
        self.zones = {z.id: z for z in db.query(DeliveryZone).all()}

    def pizza(self, pid: int) -> Pizza:
        p = self.pizzas.get(pid)
        if p is None:
            raise PricingError("Neznáma pizza")
        if not p.available:
            raise PricingError(f"Pizza {p.number}. {p.name} je vypredaná")
        return p

    def surcharge(self, code: str) -> Surcharge:
        s = self.surcharges.get(code)
        if s is None:
            raise PricingError(f"Neznámy príplatok: {code}")
        if not s.available:
            raise PricingError(f"{s.name} momentálne nie je dostupné")
        return s


def _smod(s: Surcharge) -> PricedMod:
    return PricedMod("surcharge", s.id, s.code, s.name, s.price_cents)


def price_item(cat: Catalog, item: ItemIn) -> PricedItem:
    pizza = cat.pizza(item.pizza_id)
    half = None
    mods: list[PricedMod] = []

    if item.half_pizza_id is not None:
        half = cat.pizza(item.half_pizza_id)
        if half.id == pizza.id:
            raise PricingError("Pol na pol musí byť z dvoch rôznych pízz")
        mods.append(_smod(cat.surcharge(HALF_CODE)))
    halves = [pizza] + ([half] if half else [])
    base = max(p.price_cents for p in halves)

    codes = list(dict.fromkeys(item.surcharge_codes))  # bez duplikátov, zachová poradie
    if HALF_CODE in codes:
        raise PricingError("Pol na pol sa nastavuje výberom druhej pizze")
    if all(c in codes for c in DOUGH_CODES):
        raise PricingError("Nedá sa zvoliť špaldové aj bezlepkové cesto naraz")
    if CREAM_CODE in codes and not any(p.base == "paradajkovy" for p in halves):
        raise PricingError("Smotanový základ sa dá zvoliť len pri pizzi s paradajkovým základom")
    for code in codes:
        mods.append(_smod(cat.surcharge(code)))

    if item.folded:
        if half or not pizza.can_fold:
            raise PricingError(f"{pizza.name} sa nedá pripraviť prekladaná")

    extras: list[Extra] = []
    for eid in item.extra_ids:
        e = cat.extras.get(eid)
        if e is None:
            raise PricingError("Neznáma príloha")
        if not e.available:
            raise PricingError(f"Príloha {e.name} je vypredaná")
        extras.append(e)

    free_slots = max(p.included_extras for p in halves)
    free_ids: list[int] = []  # indexy v `extras`, ktoré sú v cene
    if free_slots:
        standard = sorted((i for i, e in enumerate(extras) if e.category == "standard"),
                          key=lambda i: -extras[i].price_cents)
        free_ids = standard[:free_slots]
    for i, e in enumerate(extras):
        mods.append(PricedMod("extra", e.id, e.category, e.name, e.price_cents, included=i in free_ids))

    return PricedItem(pizza, half, item.qty, base, mods, item.folded, item.note.strip())


def price_order(db: Session, items: list[ItemIn], order_type: str, zone_id: int | None) -> PricedOrder:
    cat = Catalog(db)
    priced = [price_item(cat, it) for it in items]
    subtotal = sum(p.line_total_cents for p in priced)
    zone = None
    fee = 0
    warnings: list[str] = []
    if order_type == "rozvoz" and zone_id is not None:
        zone = cat.zones.get(zone_id)
        if zone is None or not zone.active:
            raise PricingError("Neznáma alebo neaktívna zóna rozvozu")
        fee = zone.fee_cents
        if priced and subtotal < zone.min_order_cents:
            from app.money import format_eur
            warnings.append(f"Minimálna objednávka pre zónu {zone.name} je {format_eur(zone.min_order_cents)}")
    return PricedOrder(priced, zone, subtotal, fee, warnings)
