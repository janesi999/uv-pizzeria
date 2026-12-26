"""Admin: správa pízz, príloh, príplatkov, zón rozvozu a nastavení.

Pizze, prílohy, príplatky a zóny majú rovnaký tvar (zoznam, formulár, zmazanie,
prepínač dostupnosti), preto ich obsluhuje jedna sada generických route podľa
konfigurácie v ENTITIES. Prístup len pre rolu admin.
"""
from dataclasses import dataclass, field
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import Base, get_db
from app.models import DeliveryZone, Extra, Pizza, Surcharge
from app.models.menu import ALLERGENS, BASES, EXTRA_CATEGORIES
from app.money import format_eur_input, parse_eur
from app.services import settings as settings_svc
from app.templating import templates
from app.web_auth import require

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require("admin"))])


# ---------- definícia polí formulárov ----------

@dataclass
class Field:
    name: str
    label: str
    kind: str = "text"  # text | textarea | int | money | select | bool | allergens
    required: bool = True
    choices: list[tuple[str, str]] = field(default_factory=list)
    help: str = ""


@dataclass
class Entity:
    slug: str
    model: type[Base]
    title: str          # množné číslo do nadpisu
    singular: str       # „pizzu“, „prílohu“ …
    fields: list[Field]
    order_by: Callable
    toggle_attr: str = "available"
    unique_msg: str = "Položka s rovnakým názvom už existuje."


ENTITIES: dict[str, Entity] = {
    "pizze": Entity(
        "pizze", Pizza, "Pizze", "pizzu",
        [
            Field("number", "Číslo", "int"),
            Field("name", "Názov"),
            Field("ingredients", "Zloženie", "textarea", required=False),
            Field("weight_g", "Gramáž (g)", "int", required=False),
            Field("allergens", "Alergény", "allergens", required=False),
            Field("price_cents", "Cena (€)", "money"),
            Field("base", "Základ", "select", choices=[(b, b.replace("paradajkovy", "paradajkový")
                                                            .replace("smotanovy", "smotanový")) for b in BASES]),
            Field("included_extras", "Príloh v cene", "int", required=False,
                  help="Napr. UV Pizza má v cene 3 štandardné prílohy."),
            Field("can_fold", "Dá sa prekladaná", "bool"),
            Field("sort_order", "Poradie", "int", required=False),
            Field("available", "Dostupná", "bool"),
        ],
        lambda m: (m.sort_order, m.number),
        unique_msg="Pizza s týmto číslom už existuje.",
    ),
    "prilohy": Entity(
        "prilohy", Extra, "Prílohy", "prílohu",
        [
            Field("name", "Názov"),
            Field("amount", "Množstvo", required=False, help="Napr. 40g, 1ks"),
            Field("price_cents", "Cena (€)", "money"),
            Field("category", "Kategória", "select",
                  choices=list(zip(EXTRA_CATEGORIES, ["štandardná", "prémiová", "dresing"]))),
            Field("available", "Dostupná", "bool"),
        ],
        lambda m: (m.category, m.name),
        unique_msg="Príloha s týmto názvom už existuje.",
    ),
    "priplatky": Entity(
        "priplatky", Surcharge, "Príplatky", "príplatok",
        [
            Field("code", "Kód", help="Interný identifikátor, napr. spalda. Používa ho program – nemeň."),
            Field("name", "Názov"),
            Field("price_cents", "Cena (€)", "money"),
            Field("available", "Dostupný", "bool"),
        ],
        lambda m: (m.id,),
        unique_msg="Príplatok s týmto kódom už existuje.",
    ),
    "zony": Entity(
        "zony", DeliveryZone, "Zóny rozvozu", "zónu",
        [
            Field("name", "Názov"),
            Field("fee_cents", "Cena dopravy (€)", "money"),
            Field("min_order_cents", "Minimálna objednávka (€)", "money"),
            Field("delivery_minutes", "Čas rozvozu (min)", "int"),
            Field("active", "Aktívna", "bool"),
        ],
        lambda m: (m.name,),
        toggle_attr="active",
        unique_msg="Zóna s týmto názvom už existuje.",
    ),
}

NAV = [(e.slug, e.title) for e in ENTITIES.values()] + [("pouzivatelia", "Používatelia"), ("zakaznici", "Zákazníci"), ("nastavenia", "Nastavenia"),
                                                     ("../vyuctovanie", "Vyúčtovanie"), ("../pult", "→ Pult"), ("../kuchyna", "→ Kuchyňa")]


def get_entity(slug: str) -> Entity:
    if slug not in ENTITIES:
        raise HTTPException(404)
    return ENTITIES[slug]


def obj_to_form(ent: Entity, obj: Any | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in ent.fields:
        v = getattr(obj, f.name) if obj is not None else None
        if f.kind == "money":
            out[f.name] = format_eur_input(v)
        elif f.kind == "bool":
            out[f.name] = True if obj is None and f.name in ("available", "active") else bool(v)
        elif f.kind == "allergens":
            out[f.name] = obj.allergen_list if obj is not None else []
        else:
            out[f.name] = "" if v is None else v
    return out


def parse_entity_form(ent: Entity, form) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    """Vráti (hodnoty pre model, hodnoty pre znovuzobrazenie formulára, chyby)."""
    values: dict[str, Any] = {}
    shown: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for f in ent.fields:
        if f.kind == "bool":
            values[f.name] = shown[f.name] = form.get(f.name) in ("1", "on")
            continue
        if f.kind == "allergens":
            nums = sorted({int(a) for a in form.getlist(f.name) if a.isdigit() and int(a) in ALLERGENS})
            shown[f.name] = nums
            values[f.name] = ",".join(map(str, nums))
            continue
        raw = (form.get(f.name) or "").strip()
        shown[f.name] = raw
        if not raw:
            if f.required:
                errors[f.name] = "Povinné pole"
            elif f.kind == "int":
                values[f.name] = None if f.name == "weight_g" else 0
            else:
                values[f.name] = ""
            continue
        try:
            if f.kind == "int":
                v = int(raw)
                if v < 0:
                    raise ValueError
                values[f.name] = v
            elif f.kind == "money":
                values[f.name] = parse_eur(raw)
            elif f.kind == "select":
                if raw not in {c for c, _ in f.choices}:
                    raise ValueError
                values[f.name] = raw
            else:
                values[f.name] = raw
        except ValueError:
            errors[f.name] = {"int": "Zadaj nezáporné celé číslo",
                              "money": "Zadaj cenu, napr. 8,50"}.get(f.kind, "Neplatná hodnota")
    return values, shown, errors


# ---------- route ----------

@router.get("", include_in_schema=False)
def admin_home():
    return RedirectResponse("/admin/pizze", status_code=303)


@router.get("/nastavenia", response_class=HTMLResponse)
def settings_page(request: Request, db: Session = Depends(get_db), ok: int = 0):
    return templates.TemplateResponse(request, "admin/settings.html", {
        "nav": NAV, "active": "nastavenia", "defs": settings_svc.DEFINITIONS,
        "values": settings_svc.get_all(db), "days": settings_svc.DAYS, "errors": {}, "saved": bool(ok),
    })


@router.post("/nastavenia", response_class=HTMLResponse)
async def settings_save(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    values, errors = settings_svc.parse_form(dict(form))
    if errors:
        return templates.TemplateResponse(request, "admin/settings.html", {
            "nav": NAV, "active": "nastavenia", "defs": settings_svc.DEFINITIONS,
            "values": {**settings_svc.get_all(db), **values}, "days": settings_svc.DAYS,
            "errors": errors, "saved": False,
        }, status_code=422)
    for k, v in values.items():
        settings_svc.set_value(db, k, v)
    db.commit()
    return RedirectResponse("/admin/nastavenia?ok=1", status_code=303)


@router.get("/{slug}", response_class=HTMLResponse)
def entity_list(slug: str, request: Request, db: Session = Depends(get_db)):
    ent = get_entity(slug)
    items = sorted(db.query(ent.model).all(), key=ent.order_by)
    return templates.TemplateResponse(request, f"admin/list_{slug}.html", {
        "nav": NAV, "active": slug, "ent": ent, "items": items, "allergens": ALLERGENS,
    })


def _render_form(request, ent, obj_id, values, errors, status=200):
    return templates.TemplateResponse(request, "admin/form.html", {
        "nav": NAV, "active": ent.slug, "ent": ent, "obj_id": obj_id,
        "values": values, "errors": errors, "allergens": ALLERGENS,
    }, status_code=status)


@router.get("/{slug}/nova", response_class=HTMLResponse)
def entity_new(slug: str, request: Request):
    ent = get_entity(slug)
    return _render_form(request, ent, None, obj_to_form(ent, None), {})


@router.get("/{slug}/{obj_id:int}", response_class=HTMLResponse)
def entity_edit(slug: str, obj_id: int, request: Request, db: Session = Depends(get_db)):
    ent = get_entity(slug)
    obj = db.get(ent.model, obj_id) or _404()
    return _render_form(request, ent, obj_id, obj_to_form(ent, obj), {})


@router.post("/{slug}/nova", response_class=HTMLResponse)
@router.post("/{slug}/{obj_id:int}", response_class=HTMLResponse)
async def entity_save(slug: str, request: Request, obj_id: int | None = None, db: Session = Depends(get_db)):
    ent = get_entity(slug)
    obj = None
    if obj_id is not None:
        obj = db.get(ent.model, obj_id) or _404()
    values, shown, errors = parse_entity_form(ent, await request.form())
    if errors:
        return _render_form(request, ent, obj_id, shown, errors, 422)
    if obj is None:
        obj = ent.model(**values)
        db.add(obj)
    else:
        for k, v in values.items():
            setattr(obj, k, v)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return _render_form(request, ent, obj_id, shown, {"_": ent.unique_msg}, 422)
    return RedirectResponse(f"/admin/{slug}", status_code=303)


@router.post("/{slug}/{obj_id:int}/zmazat")
def entity_delete(slug: str, obj_id: int, db: Session = Depends(get_db)):
    ent = get_entity(slug)
    obj = db.get(ent.model, obj_id) or _404()
    db.delete(obj)
    db.commit()
    return RedirectResponse(f"/admin/{slug}", status_code=303)


@router.post("/{slug}/{obj_id:int}/prepnut", response_class=HTMLResponse)
def entity_toggle(slug: str, obj_id: int, request: Request, db: Session = Depends(get_db)):
    """HTMX: prepne dostupnosť/aktívnosť a vráti nové tlačidlo."""
    ent = get_entity(slug)
    obj = db.get(ent.model, obj_id) or _404()
    setattr(obj, ent.toggle_attr, not getattr(obj, ent.toggle_attr))
    db.commit()
    return templates.TemplateResponse(request, "admin/_toggle.html", {"ent": ent, "item": obj})


def _404():
    raise HTTPException(404, "Položka neexistuje")
