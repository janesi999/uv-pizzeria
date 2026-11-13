import json

import pytest
from sqlalchemy.orm import sessionmaker

from app.db import make_engine
from app.models import DeliveryZone, Extra, Pizza, Setting, Surcharge
from app.money import format_eur, parse_eur
from app.seed import DEFAULT_SEED, import_menu
from app.services import settings as settings_svc


@pytest.fixture
def db(db_url):
    engine = make_engine(db_url)
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s
    s.close()
    engine.dispose()


@pytest.fixture
def seeded(db):
    import_menu(db, json.loads(DEFAULT_SEED.read_text(encoding="utf-8")))
    return db


# ---- peniaze ----

@pytest.mark.parametrize("text,cents", [("8", 800), ("8,50", 850), ("8.5", 850), ("2,80 €", 280), ("0,7", 70), ("1,005", 101)])
def test_parse_eur(text, cents):
    assert parse_eur(text) == cents


@pytest.mark.parametrize("bad", ["", "abc", "-1", "1,2,3"])
def test_parse_eur_invalid(bad):
    with pytest.raises(ValueError):
        parse_eur(bad)


def test_format_eur():
    assert format_eur(800) == "8,00 €"
    assert format_eur(70) == "0,70 €"
    assert format_eur(1234) == "12,34 €"


# ---- import menu ----

def test_seed_import(seeded):
    db = seeded
    assert db.query(Pizza).count() == 31
    assert db.query(Extra).count() == 43
    assert db.query(Extra).filter_by(category="premium").count() == 5
    assert db.query(Extra).filter_by(category="dressing").count() == 4
    assert db.query(Surcharge).count() == 5
    assert db.query(DeliveryZone).count() == 0

    uv = db.query(Pizza).filter_by(number=21).one()
    assert uv.included_extras == 3 and uv.weight_g is None and uv.allergens == ""
    bruscetta = db.query(Pizza).filter_by(number=9).one()
    assert bruscetta.can_fold is True
    assert db.query(Pizza).filter_by(can_fold=True).count() == 1
    tuniak = db.query(Pizza).filter_by(number=8).one()
    assert tuniak.allergen_list == [1, 4, 7]
    assert db.query(Surcharge).filter_by(code="smotanovy_zaklad").one().price_cents == 70
    # predvolené nastavenia
    assert db.query(Setting).count() == len(settings_svc.DEFINITIONS)


def test_seed_is_idempotent_and_keeps_edits(seeded):
    db = seeded
    m = db.query(Pizza).filter_by(number=1).one()
    m.price_cents = 999
    db.commit()
    data = json.loads(DEFAULT_SEED.read_text(encoding="utf-8"))

    res = import_menu(db, data)
    assert sum(res.created.values()) == 0
    assert db.query(Pizza).count() == 31
    assert db.query(Pizza).filter_by(number=1).one().price_cents == 999

    import_menu(db, data, overwrite=True)
    assert db.query(Pizza).filter_by(number=1).one().price_cents == 800


# ---- admin: pizze ----

def test_admin_lists(client, seeded):
    for slug, text in [("pizze", "Margherita"), ("prilohy", "Ananás"), ("priplatky", "spalda"), ("zony", "Zatiaľ žiadne zóny")]:
        r = client.get(f"/admin/{slug}")
        assert r.status_code == 200, slug
        assert text in r.text
    assert client.get("/admin/neexistuje").status_code == 404


def test_admin_edit_pizza(client, seeded):
    p = seeded.query(Pizza).filter_by(number=1).one()
    assert client.get(f"/admin/pizze/{p.id}").status_code == 200
    r = client.post(f"/admin/pizze/{p.id}", data={
        "number": "1", "name": "Margherita Special", "ingredients": "paradajky, mozzarella",
        "weight_g": "", "allergens": ["1", "7", "3"], "price_cents": "8,90", "base": "paradajkovy",
        "included_extras": "", "sort_order": "1", "available": "1",
    }, follow_redirects=False)
    assert r.status_code == 303
    seeded.expire_all()
    p = seeded.get(Pizza, p.id)
    assert (p.name, p.price_cents, p.allergens, p.weight_g, p.can_fold) == ("Margherita Special", 890, "1,3,7", None, False)


def test_admin_pizza_validation(client, seeded):
    r = client.post("/admin/pizze/nova", data={"number": "1", "name": "", "price_cents": "abc", "base": "paradajkovy"})
    assert r.status_code == 422
    assert "Povinné pole" in r.text and "Zadaj cenu" in r.text
    # duplicitné číslo
    r = client.post("/admin/pizze/nova", data={"number": "1", "name": "Duplikát", "price_cents": "8", "base": "paradajkovy"})
    assert r.status_code == 422
    assert "už existuje" in r.text
    assert seeded.query(Pizza).count() == 31


def test_admin_create_and_delete_pizza(client, seeded):
    r = client.post("/admin/pizze/nova", data={"number": "40", "name": "Nová", "price_cents": "9,50",
                                               "base": "smotanovy", "available": "1"}, follow_redirects=False)
    assert r.status_code == 303
    p = seeded.query(Pizza).filter_by(number=40).one()
    assert p.price_cents == 950 and p.base == "smotanovy" and p.available
    assert client.post(f"/admin/pizze/{p.id}/zmazat", follow_redirects=False).status_code == 303
    seeded.expire_all()
    assert seeded.query(Pizza).filter_by(number=40).count() == 0


def test_admin_toggle_available(client, seeded):
    e = seeded.query(Extra).filter_by(name="Ananás").one()
    r = client.post(f"/admin/prilohy/{e.id}/prepnut")
    assert r.status_code == 200 and "vypredané" in r.text
    seeded.expire_all()
    assert seeded.get(Extra, e.id).available is False
    r = client.post(f"/admin/prilohy/{e.id}/prepnut")
    assert "dostupné" in r.text


# ---- admin: zóny ----

def test_admin_zone_crud(client, db):
    r = client.post("/admin/zony/nova", data={"name": "Centrum", "fee_cents": "1,50", "min_order_cents": "10",
                                              "delivery_minutes": "20", "active": "1"}, follow_redirects=False)
    assert r.status_code == 303
    z = db.query(DeliveryZone).one()
    assert (z.fee_cents, z.min_order_cents, z.delivery_minutes, z.active) == (150, 1000, 20, True)
    r = client.post(f"/admin/zony/{z.id}/prepnut")
    assert "neaktívna" in r.text
    menu = client.get("/api/menu").json()
    assert menu["delivery_zones"] == []  # neaktívna zóna sa nezobrazí


# ---- admin: nastavenia ----

def _settings_form(**over):
    form = {d.key: str(d.default) for d in settings_svc.DEFINITIONS if d.type in ("int", "str")}
    form["prijimame_web_objednavky"] = "1"
    for day, _ in settings_svc.DAYS:
        form[f"otvaracie_hodiny.{day}.open"] = "11:00"
        form[f"otvaracie_hodiny.{day}.close"] = "22:00"
    form.update(over)
    return form


def test_admin_settings(client, db):
    assert client.get("/admin/nastavenia").status_code == 200
    form = _settings_form(manualne_navysenie_min="20", **{"otvaracie_hodiny.po.closed": "1"})
    del form["prijimame_web_objednavky"]
    r = client.post("/admin/nastavenia", data=form, follow_redirects=False)
    assert r.status_code == 303
    vals = settings_svc.get_all(db)
    assert vals["manualne_navysenie_min"] == 20
    assert vals["prijimame_web_objednavky"] is False
    assert vals["otvaracie_hodiny"]["po"]["closed"] is True
    assert vals["otvaracie_hodiny"]["ut"] == {"open": "11:00", "close": "22:00", "closed": False}


def test_admin_settings_validation(client, db):
    r = client.post("/admin/nastavenia", data=_settings_form(kapacita_pece="0", **{"otvaracie_hodiny.st.open": "25:00"}))
    assert r.status_code == 422
    assert "celé číslo" in r.text and "Streda" in r.text
    assert settings_svc.get(db, "kapacita_pece") == 4  # nič sa neuložilo


# ---- API ----

def test_api_menu(client, seeded):
    m = client.get("/api/menu").json()
    assert len(m["pizzas"]) == 31 and m["pizzas"][0]["number"] == 1
    assert m["pizzas"][0]["allergens"] == [1, 7]
    assert len(m["extras"]) == 43 and len(m["surcharges"]) == 5
    assert m["allergens"]["7"] == "Mlieko"
