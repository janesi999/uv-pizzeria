"""Rozvozári (SPEC 4.1, 4.3, 4.3a): priradenie aj dodatočne, mobil rozvozára, vyúčtovanie dňa, hranica dňa."""
from datetime import UTC, date, timedelta

import pytest

from app.models import DeliveryZone, Order, User
from app.services import couriers, timing
from app.services import orders as svc
from app.services import settings as settings_svc
from app.services.auth import create_user
from tests.conftest import login_as
from tests.test_last_order import at, clock, hours  # noqa: F401 – fixture
from tests.test_pult import order_in


@pytest.fixture
def zone(seeded):
    z = DeliveryZone(name="Centrum", fee_cents=150, min_order_cents=0, delivery_minutes=20)
    seeded.add(z)
    seeded.commit()
    return z


@pytest.fixture
def riders(seeded, users):
    """Dvaja rozvozári: {meno: User}. PIN 5555 / 6666."""
    out = {}
    for name, color, pin in (("Peter", "#d62828", "5555"), ("Ivan", "#1d4ed8", "6666")):
        u = create_user(seeded, name, "rozvozar", pin)
        u.color = color
        out[name] = u
    seeded.commit()
    return out


@pytest.fixture
def rider(app_factory, riders):
    pins = {"Peter": "5555", "Ivan": "6666"}
    return lambda name: login_as(app_factory(), riders[name].id, pins[name])


def make(db, zone, status="prijata", payment="hotovost", qty=1, type_="rozvoz", **kw) -> Order:
    o = svc.create_order(db, order_in(db, zone if type_ == "rozvoz" else None, type=type_, payment=payment,
                                      items=[{"pizza_id": 1, "qty": qty}], **kw))
    path = {"rozvoz": ["pecie_sa", "upecena", "na_ceste", "dorucena"],
            "osobny_odber": ["pecie_sa", "upecena", "vydana"], "na_mieste": ["pecie_sa", "upecena", "vydana"]}[type_]
    if status in ("zrusena", "zamietnuta"):
        path = ["zrusena"]
    for to in path:
        if o.status == status:
            break
        svc.change_status(db, o, to)
    db.commit()
    return o


# ---------- používatelia ----------

def test_admin_creates_courier_with_color(client, seeded):
    page = client.get("/admin/pouzivatelia/nova").text
    assert "Rozvozár" in page and "Farba rozvozára" in page
    r = client.post("/admin/pouzivatelia/nova", data={"name": "Peter", "role": "rozvozar", "pin": "5555", "pin2": "5555",
                                                        "color": "#D62828"}, follow_redirects=False)
    assert r.status_code == 303
    u = seeded.query(User).filter_by(name="Peter").one()
    assert (u.role, u.color) == ("rozvozar", "#d62828")
    r = client.post("/admin/pouzivatelia/nova", data={"name": "Ivan", "role": "rozvozar", "pin": "5555", "pin2": "5555",
                                                        "color": "červená"})
    assert r.status_code == 422 and "Vyber farbu" in r.text
    client.post("/admin/pouzivatelia/nova", data={"name": "Eva", "role": "pult", "pin": "5555", "pin2": "5555",
                                                  "color": "#123456"})
    assert seeded.query(User).filter_by(name="Eva").one().color is None      # farba len pri rozvozárovi
    assert 'class="dot" style="background: #d62828"' in client.get("/admin/pouzivatelia").text


def test_default_color_is_unused(seeded, riders):
    assert couriers.default_color(seeded) not in ("#d62828", "#1d4ed8")


@pytest.mark.parametrize("who,path,code", [
    ("rozvozar", "/rozvoz", 200), ("rozvozar", "/pult", 403), ("rozvozar", "/vyuctovanie", 403),
    ("rozvozar", "/kuchyna", 403), ("pult", "/vyuctovanie", 200), ("pult", "/rozvoz", 403),
    ("pekar", "/vyuctovanie", 403), ("admin", "/rozvoz", 200), ("admin", "/vyuctovanie", 200),
])
def test_access(login, rider, who, path, code):
    c = rider("Peter") if who == "rozvozar" else login(who)
    assert c.get(path, follow_redirects=False).status_code == code


def test_courier_login_goes_to_mobile(anon, riders):
    r = anon.post("/prihlasenie", data={"user_id": riders["Peter"].id, "pin": "5555"}, follow_redirects=False)
    assert r.headers["location"] == "/rozvoz"


# ---------- pult: priradenie ----------

def test_pult_assigns_changes_and_removes(client, seeded, zone, riders):
    o = make(seeded, zone, "upecena")
    pickup = make(seeded, zone, "upecena", type_="osobny_odber")
    lst = client.get("/pult/zoznam").text
    card = lst[lst.index(f">#{o.daily_number}<"):]
    assert "Rozvozár: nepriradený" in card and "needs-courier" in lst
    assert f'/pult/objednavka/{pickup.id}/rozvozar' not in lst                  # osobný odber bez rozvozára
    p, i = riders["Peter"], riders["Ivan"]
    client.post(f"/pult/objednavka/{o.id}/rozvozar", data={"courier_id": p.id})
    seeded.expire_all()
    assert seeded.get(Order, o.id).courier_id == p.id
    client.post(f"/pult/objednavka/{o.id}/rozvozar", data={"courier_id": i.id})      # oprava omylu
    client.post(f"/pult/objednavka/{o.id}/rozvozar", data={"courier_id": ""})        # odobrať
    seeded.expire_all()
    o = seeded.get(Order, o.id)
    assert o.courier_id is None and o.status == "upecena"                     # stav sa nemení
    assert [e.note for e in o.events if e.note and "rozvozár" in e.note] == [
        "rozvozár: Peter", "rozvozár: Ivan (predtým Peter)", "rozvozár odobratý"]


def test_assign_after_delivery_and_from_done_table(client, seeded, zone, riders):
    o = make(seeded, zone, "dorucena")
    done = client.get("/pult/ukoncene").text
    assert 'tr class="needs-courier"' in done and f'/pult/objednavka/{o.id}/rozvozar' in done
    assert "1 bez rozvozára" in done
    r = client.post(f"/pult/objednavka/{o.id}/rozvozar", data={"courier_id": riders["Peter"].id, "view": "done"})
    assert r.status_code == 200 and 'class="done-list"' in r.text and 'tr class="needs-courier"' not in r.text
    seeded.expire_all()
    assert seeded.get(Order, o.id).courier_id == riders["Peter"].id


def test_assign_rejects_non_courier_and_pickup(client, seeded, zone, riders, users):
    o = make(seeded, zone, "upecena")
    r = client.post(f"/pult/objednavka/{o.id}/rozvozar", data={"courier_id": users["pekar"]})
    assert "Neznámy rozvozár" in r.text
    pickup = make(seeded, zone, type_="osobny_odber")
    r = client.post(f"/pult/objednavka/{pickup.id}/rozvozar", data={"courier_id": riders["Peter"].id})
    assert "len objednávke na rozvoz" in r.text


def test_assignment_is_live(client, login, seeded, zone, riders):
    o = make(seeded, zone, "upecena")
    with login("pult").websocket_connect("/ws") as ws:
        ws.receive_json()
        client.post(f"/pult/objednavka/{o.id}/rozvozar", data={"courier_id": riders["Peter"].id})
        assert ws.receive_json()["event"] == "courier"


def test_detail_has_courier_buttons(client, seeded, zone, riders):
    o = make(seeded, zone, "na_ceste")
    html = client.get(f"/pult/objednavka/{o.id}").text
    assert "Peter" in html and "Ivan" in html and '"view": "detail"' in html


# ---------- mobil rozvozára ----------

def test_unassigned_list(rider, seeded, zone, riders):
    baked = make(seeded, zone, "upecena")
    forgot = make(seeded, zone, "dorucena")                       # odviezol a zabudol sa zapísať
    make(seeded, zone, "pecie_sa")                                # ešte sa pečie – nie
    make(seeded, zone, "upecena", type_="osobny_odber")           # nie rozvoz – nie
    other = make(seeded, zone, "na_ceste")
    other.courier_id = riders["Ivan"].id
    seeded.commit()
    html = rider("Peter").get("/rozvoz").text
    section = html[html.index("Nepriradené"):html.index("Moje doručené")]
    nums = [o.daily_number for o in (baked, forgot)]
    assert all(f">#{n}<" in section for n in nums) and section.count('class="rnum"') == 2
    assert "Hotovosť na odovzdanie" in html


def test_take_deliver_release(rider, seeded, zone, riders):
    me = rider("Peter")
    o = make(seeded, zone, "upecena")
    r = me.post(f"/rozvoz/objednavka/{o.id}/moja")
    seeded.expire_all()
    o = seeded.get(Order, o.id)
    assert (o.courier_id, o.status) == (riders["Peter"].id, "na_ceste")      # upečená → na ceste
    assert "Moje – na ceste" in r.text
    me.post(f"/rozvoz/objednavka/{o.id}/dorucene")
    seeded.expire_all()
    assert seeded.get(Order, o.id).status == "dorucena"
    me.post(f"/rozvoz/objednavka/{o.id}/odznacit")                           # omyl
    seeded.expire_all()
    o = seeded.get(Order, o.id)
    assert o.courier_id is None and o.status == "dorucena"


def test_take_afterwards_keeps_status(rider, seeded, zone, riders):
    o = make(seeded, zone, "dorucena")
    rider("Peter").post(f"/rozvoz/objednavka/{o.id}/moja")
    seeded.expire_all()
    assert (seeded.get(Order, o.id).courier_id, seeded.get(Order, o.id).status) == (riders["Peter"].id, "dorucena")


def test_cannot_touch_others_orders(rider, seeded, zone, riders):
    o = make(seeded, zone, "na_ceste")
    o.courier_id = riders["Ivan"].id
    seeded.commit()
    me = rider("Peter")
    assert "už má Ivan" in me.post(f"/rozvoz/objednavka/{o.id}/moja").text
    assert "len svoju" in me.post(f"/rozvoz/objednavka/{o.id}/dorucene").text
    assert "len svoju" in me.post(f"/rozvoz/objednavka/{o.id}/odznacit").text
    seeded.expire_all()
    assert (seeded.get(Order, o.id).courier_id, seeded.get(Order, o.id).status) == (riders["Ivan"].id, "na_ceste")


def test_deliver_from_baked_assigned_by_pult(rider, seeded, zone, riders):
    o = make(seeded, zone, "upecena")
    o.courier_id = riders["Peter"].id
    seeded.commit()
    rider("Peter").post(f"/rozvoz/objednavka/{o.id}/dorucene")
    seeded.expire_all()
    assert [e.to_status for e in seeded.get(Order, o.id).events][-2:] == ["na_ceste", "dorucena"]


def test_courier_summary(rider, seeded, zone, riders):
    p = riders["Peter"].id
    for pay, qty in (("hotovost", 1), ("hotovost", 2), ("karta", 1), ("stravenky", 1)):
        o = make(seeded, zone, "dorucena", payment=pay, qty=qty)
        o.courier_id = p
    cancelled = make(seeded, zone, "zrusena")
    cancelled.courier_id = p
    seeded.commit()
    s = couriers.courier_summary(seeded, riders["Peter"])
    # 1 pizza 8 € + doprava 1,50 €
    assert (s.orders, s.pizzas) == (4, 5)
    assert s.by_payment == {"hotovost": 950 + 1750, "karta": 950, "stravenky": 950}
    assert s.total == 4600
    assert "27,00 €" in rider("Peter").get("/rozvoz").text


# ---------- vyúčtovanie ----------

def test_settlement(login, seeded, zone, riders):
    p, i = riders["Peter"].id, riders["Ivan"].id
    for pay, courier in (("hotovost", p), ("hotovost", p), ("karta", p), ("hotovost", i), ("stravenky", None)):
        o = make(seeded, zone, "dorucena", payment=pay)
        o.courier_id = courier
    make(seeded, zone, "zamietnuta")                                     # nezapočíta sa
    make(seeded, zone, "vydana", type_="osobny_odber", payment="karta", qty=2)
    make(seeded, zone, "vydana", type_="na_mieste", payment="hotovost", table_number="3")
    seeded.commit()
    s = couriers.settlement(seeded, timing.current_business_day(seeded))
    rows = {r.label: r for r in s.couriers}
    assert rows["Peter"].by_payment == {"hotovost": 1900, "karta": 950, "stravenky": 0} and rows["Peter"].orders == 3
    assert rows["Ivan"].by_payment["hotovost"] == 950
    assert (s.unassigned.orders, s.unassigned.by_payment["stravenky"]) == (1, 950)
    assert s.delivery_total.total == 5 * 950
    assert (s.pizzeria.orders, s.pizzeria.pizzas, s.pizzeria.by_payment) == (2, 3, {"hotovost": 800, "karta": 1600, "stravenky": 0})
    assert s.total.total == 5 * 950 + 2400 and s.excluded == 1

    html = login("pult").get("/vyuctovanie").text
    assert "Rozvoz" in html and "Pizzeria" in html and "Nepriradené" in html and "Tlačiť" in html
    assert "1 rozvoz nemá priradeného rozvozára" in html and "19,00 €" in html   # Peter hotovosť


def test_assign_from_settlement(login, seeded, zone, riders):
    o = make(seeded, zone, "dorucena")
    pult = login("pult")
    assert f'/pult/objednavka/{o.id}/rozvozar' in pult.get("/vyuctovanie").text
    r = pult.post(f"/pult/objednavka/{o.id}/rozvozar", data={"courier_id": riders["Ivan"].id, "view": "vyuctovanie"})
    assert r.headers.get("HX-Refresh") == "true"
    assert "nemá priradeného" not in pult.get("/vyuctovanie").text


def test_settlement_other_day_and_bad_date(login, seeded, zone, riders):
    o = make(seeded, zone, "dorucena")
    o.created_at -= timedelta(days=1)
    seeded.commit()
    pult = login("pult")
    yesterday = (timing.current_business_day(seeded) - timedelta(days=1)).isoformat()
    assert "9,50 €" in pult.get(f"/vyuctovanie?den={yesterday}").text
    assert "9,50 €" not in pult.get("/vyuctovanie").text
    assert pult.get("/vyuctovanie?den=nezmysel").status_code == 200           # → dnes


def test_inactive_courier_still_in_old_settlement(seeded, zone, riders):
    o = make(seeded, zone, "dorucena")
    o.courier_id = riders["Peter"].id
    riders["Peter"].active = False
    seeded.commit()
    s = couriers.settlement(seeded, timing.current_business_day(seeded))
    assert [r.label for r in s.couriers] == ["Ivan", "Peter"] and s.unassigned.orders == 0


# ---------- hranica dňa po polnoci ----------

LATE = hours(pi={"open": "17:00", "close": "01:00"}, so={"open": "17:00", "close": "01:00"})


@pytest.mark.parametrize("moment,day", [
    (at("23:30"), "2026-11-20"),
    (at("00:40", "2026-11-21"), "2026-11-20"),               # po polnoci, piatok ešte otvorený
    (at("01:50", "2026-11-21"), "2026-11-20"),               # do hodiny po zatvorení
    (at("02:10", "2026-11-21"), "2026-11-21"),
    (at("12:00", "2026-11-21"), "2026-11-21"),
])
def test_business_day_late_closing(moment, day):
    assert timing.business_day(LATE, moment) == date.fromisoformat(day)


def test_business_day_normal_closing():
    h = hours()                                               # 11:00–23:00
    assert timing.business_day(h, at("00:30", "2026-11-21")) == date(2026, 11, 21)


def test_after_midnight_belongs_to_previous_day(login, seeded, zone, riders, clock):
    settings_svc.set_value(seeded, "otvaracie_hodiny", LATE)
    seeded.commit()
    clock(at("23:50"))
    a = make(seeded, zone, "dorucena")
    a.created_at = at("23:50").astimezone(UTC).replace(tzinfo=None)
    clock(at("00:40", "2026-11-21"))
    b = make(seeded, zone, "dorucena")
    b.created_at = at("00:40", "2026-11-21").astimezone(UTC).replace(tzinfo=None)
    b.courier_id = riders["Peter"].id
    seeded.commit()
    assert b.daily_number == a.daily_number + 1               # číslovanie pokračuje, nezačína od 1
    s = couriers.settlement(seeded, date(2026, 11, 20))
    assert s.delivery_total.orders == 2
    assert couriers.settlement(seeded, date(2026, 11, 21)).delivery_total.orders == 0
    html = login("pult").get("/vyuctovanie").text              # „dnes“ = piatok
    assert "20. 11. 2026" in html and "· dnes" in html


def test_release_only_in_current_day(rider, seeded, zone, riders, clock):
    settings_svc.set_value(seeded, "otvaracie_hodiny", LATE)
    seeded.commit()
    o = make(seeded, zone, "dorucena")
    o.courier_id = riders["Peter"].id
    o.created_at = at("22:00").astimezone(UTC).replace(tzinfo=None)
    seeded.commit()
    clock(at("12:00", "2026-11-21"))                          # ďalší pracovný deň
    with pytest.raises(couriers.CourierError, match="uzavretý"):
        couriers.release(seeded, o, riders["Peter"])
