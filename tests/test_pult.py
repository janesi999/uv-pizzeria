from datetime import timedelta

import pytest

from app.models import DeliveryZone, Extra, Order, Pizza, Surcharge
from app.schemas import ItemIn, OrderIn
from app.services import orders as svc
from app.services.pricing import Catalog, PricingError, price_item
from app.timeutil import now_local


def pz(db, number) -> Pizza:
    return db.query(Pizza).filter_by(number=number).one()


def ex(db, name) -> Extra:
    return db.query(Extra).filter_by(name=name).one()


@pytest.fixture
def zone(seeded):
    z = DeliveryZone(name="Centrum", fee_cents=150, min_order_cents=1500, delivery_minutes=20)
    seeded.add(z)
    seeded.commit()
    return z


def price(db, **kw):
    return price_item(Catalog(db), ItemIn(**kw))


# ---------- ceny ----------

def test_plain_pizza(seeded):
    it = price(seeded, pizza_id=pz(seeded, 1).id, qty=2)
    assert it.unit_total_cents == 800 and it.line_total_cents == 1600


def test_extras_and_surcharges(seeded):
    it = price(seeded, pizza_id=pz(seeded, 1).id,
               extra_ids=[ex(seeded, "Šunka").id, ex(seeded, "Kečup").id],
               surcharge_codes=["spalda", "plnene_kraje"])
    # 800 + 130 + 70 + 250 + 250
    assert it.unit_total_cents == 1500


def test_half_and_half_takes_more_expensive_plus_surcharge(seeded):
    a, b = pz(seeded, 1), pz(seeded, 2)
    b.price_cents = 950
    seeded.commit()
    it = price(seeded, pizza_id=a.id, half_pizza_id=b.id)
    assert it.base_cents == 950
    assert it.unit_total_cents == 1000  # 950 + 50
    assert it.title == "½ Margherita + ½ Calabrese"


def test_half_same_pizza_rejected(seeded):
    with pytest.raises(PricingError):
        price(seeded, pizza_id=pz(seeded, 1).id, half_pizza_id=pz(seeded, 1).id)


def test_uv_pizza_three_standard_extras_included(seeded):
    uv = pz(seeded, 21)
    names = ["Šunka", "Kukurica", "Kuracie prsia", "Cibuľa", "Krevety", "Kečup"]
    it = price(seeded, pizza_id=uv.id, extra_ids=[ex(seeded, n).id for n in names])
    inc = {m.name for m in it.mods if m.included}
    # zadarmo 3 najdrahšie štandardné: Kuracie prsia 2,30; Šunka 1,30; Kukurica 1,20
    assert inc == {"Kuracie prsia", "Šunka", "Kukurica"}
    # platí sa: Cibuľa 0,70 + Krevety (prémiová) 2,80 + Kečup (dresing) 0,70
    assert it.unit_total_cents == 800 + 70 + 280 + 70


def test_uv_pizza_less_than_three(seeded):
    it = price(seeded, pizza_id=pz(seeded, 21).id, extra_ids=[ex(seeded, "Šunka").id])
    assert it.unit_total_cents == 800


def test_cream_base_only_on_tomato(seeded):
    assert price(seeded, pizza_id=pz(seeded, 1).id, surcharge_codes=["smotanovy_zaklad"]).unit_total_cents == 870
    with pytest.raises(PricingError, match="paradajkovým"):
        price(seeded, pizza_id=pz(seeded, 22).id, surcharge_codes=["smotanovy_zaklad"])


def test_two_doughs_rejected(seeded):
    with pytest.raises(PricingError, match="špaldové aj bezlepkové"):
        price(seeded, pizza_id=pz(seeded, 1).id, surcharge_codes=["spalda", "bezlepkove"])


def test_folded_only_where_allowed(seeded):
    it = price(seeded, pizza_id=pz(seeded, 9).id, folded=True)
    assert it.folded and it.unit_total_cents == 800
    with pytest.raises(PricingError, match="prekladaná"):
        price(seeded, pizza_id=pz(seeded, 1).id, folded=True)


def test_sold_out_rejected(seeded):
    pz(seeded, 1).available = False
    ex(seeded, "Šunka").available = False
    seeded.query(Surcharge).filter_by(code="spalda").one().available = False
    seeded.commit()
    for kw in [dict(pizza_id=pz(seeded, 1).id),
               dict(pizza_id=pz(seeded, 2).id, extra_ids=[ex(seeded, "Šunka").id]),
               dict(pizza_id=pz(seeded, 2).id, surcharge_codes=["spalda"])]:
        with pytest.raises(PricingError):
            price(seeded, **kw)


# ---------- telefón ----------

@pytest.mark.parametrize("raw,norm", [
    ("0904 877 087", "+421904877087"), ("+421 904 877 087", "+421904877087"),
    ("00421904877087", "+421904877087"), ("904877087", "+421904877087"), ("+420 777 123 456", "+420777123456"),
])
def test_normalize_phone(raw, norm):
    assert svc.normalize_phone(raw) == norm


# ---------- objednávky ----------

def order_in(db, zone=None, **kw) -> OrderIn:
    base = dict(type="rozvoz", phone="0904 111 222", name="Jana", address="Námestie 1",
                zone_id=zone.id if zone else None, payment="karta",
                items=[{"pizza_id": pz(db, 1).id, "qty": 2}])
    base.update(kw)
    return OrderIn(**base)


def test_create_delivery_order(seeded, zone):
    o = svc.create_order(seeded, order_in(seeded, zone))
    assert o.status == "prijata" and o.daily_number == 1
    assert (o.subtotal_cents, o.delivery_fee_cents, o.total_cents) == (1600, 150, 1750)
    assert o.phone == "+421904111222" and o.zone_name == "Centrum"
    assert o.items[0].pizza_name == "Margherita" and o.items[0].unit_price_cents == 800
    assert [e.to_status for e in o.events] == ["prijata"]
    assert o.customer.last_address == "Námestie 1" and o.customer.last_zone_id == zone.id
    # druhá objednávka: ďalšie číslo, ten istý zákazník
    o2 = svc.create_order(seeded, order_in(seeded, zone, name="Jana K."))
    assert o2.daily_number == 2 and o2.customer_id == o.customer_id
    assert o2.customer.name == "Jana K."


def test_price_snapshot_survives_menu_change(seeded, zone):
    o = svc.create_order(seeded, order_in(seeded, zone))
    p = pz(seeded, 1)
    p.price_cents, p.name = 1200, "Zmenená"
    seeded.commit()
    seeded.refresh(o)
    assert o.items[0].pizza_name == "Margherita" and o.total_cents == 1750


def test_required_fields_by_type(seeded, zone):
    errs = svc.validate(order_in(seeded, None, phone="", name="", address=""))
    assert set(errs) == {"phone", "name", "address", "zone_id"}
    errs = svc.validate(order_in(seeded, None, type="osobny_odber", address=""))
    assert errs == {}
    errs = svc.validate(order_in(seeded, None, type="na_mieste", phone="", name="", address=""))
    assert errs == {}
    assert "items" in svc.validate(order_in(seeded, zone, items=[]))


def test_dine_in_order(seeded):
    o = svc.create_order(seeded, order_in(seeded, None, type="na_mieste", phone="", name="",
                                          address="", table_number="5", source="telefon"))
    assert o.source == "pizzeria" and o.table_number == "5" and o.customer is None
    assert o.delivery_fee_cents == 0


def test_timed_order_waits_for_approval(seeded, zone):
    t = (now_local() + timedelta(hours=1)).strftime("%H:%M")
    if t < now_local().strftime("%H:%M"):
        pytest.skip("o polnoci sa čas preklopí na ďalší deň")
    o = svc.create_order(seeded, order_in(seeded, zone, requested_time=t))
    assert o.status == "caka_na_schvalenie" and o.requested_time is not None


def test_past_time_rejected(seeded, zone):
    t = (now_local() - timedelta(minutes=5)).strftime("%H:%M")
    if t > now_local().strftime("%H:%M"):
        pytest.skip("tesne po polnoci")
    assert "requested_time" in svc.validate(order_in(seeded, zone, requested_time=t))


def test_status_flow_delivery(seeded, zone):
    o = svc.create_order(seeded, order_in(seeded, zone))
    for to in ["pecie_sa", "upecena", "na_ceste", "dorucena"]:
        assert svc.next_statuses(o)[0] == to
        svc.change_status(seeded, o, to)
    assert svc.next_statuses(o) == []
    assert [e.to_status for e in o.events] == ["prijata", "pecie_sa", "upecena", "na_ceste", "dorucena"]
    assert o.events[2].from_status == "pecie_sa"


def test_status_flow_pickup_skips_on_the_way(seeded):
    o = svc.create_order(seeded, order_in(seeded, None, type="osobny_odber"))
    svc.change_status(seeded, o, "pecie_sa")
    svc.change_status(seeded, o, "upecena")
    assert "na_ceste" not in svc.next_statuses(o)
    svc.change_status(seeded, o, "vydana")
    assert o.status == "vydana"


def test_invalid_transitions(seeded, zone):
    o = svc.create_order(seeded, order_in(seeded, zone))
    with pytest.raises(svc.OrderError):
        svc.change_status(seeded, o, "dorucena")
    for to in ["pecie_sa", "upecena", "na_ceste"]:
        svc.change_status(seeded, o, to)
    with pytest.raises(svc.OrderError):  # zrušiť už nejde, keď je na ceste
        svc.change_status(seeded, o, "zrusena")


# ---------- HTTP ----------

def payload(db, zone, **kw):
    return order_in(db, zone, **kw).model_dump()


def test_pages_render(client, seeded, zone):
    assert client.get("/pult").status_code == 200
    assert "Nová objednávka" in client.get("/pult/nova").text
    r = client.post("/pult/api/objednavky", json=payload(seeded, zone, items=[
        {"pizza_id": pz(seeded, 9).id, "folded": True, "note": "dobre prepečená",
         "extra_ids": [ex(seeded, "Kečup").id, ex(seeded, "Šunka").id]},
        {"pizza_id": pz(seeded, 1).id, "half_pizza_id": pz(seeded, 2).id, "qty": 2},
    ]))
    assert r.status_code == 200, r.text
    oid = r.json()["id"]
    lst = client.get("/pult/zoznam").text
    assert "#1" in lst and "Bruscetta" in lst and "prekladaná" in lst
    detail = client.get(f"/pult/objednavka/{oid}").text
    assert "Margherita" in detail and "Calabrese" in detail and "dobre prepečená" in detail
    pack = client.get(f"/pult/objednavka/{oid}/balenie").text
    assert "Krabica 3/3" in pack and "Pribaliť" in pack and "Kečup" in pack and "Námestie 1" in pack


def test_api_price_preview(client, seeded, zone):
    r = client.post("/pult/api/cena", json=payload(seeded, zone))
    assert r.json()["total_cents"] == 1750
    assert r.json()["warnings"] == []
    r = client.post("/pult/api/cena", json=payload(seeded, zone, items=[{"pizza_id": pz(seeded, 1).id}]))
    assert "Minimálna objednávka" in r.json()["warnings"][0]
    r = client.post("/pult/api/cena", json=payload(seeded, zone, items=[{"pizza_id": pz(seeded, 1).id, "folded": True}]))
    assert r.status_code == 422 and "prekladaná" in r.json()["errors"][0]


def test_api_create_validation(client, seeded, zone):
    r = client.post("/pult/api/objednavky", json=payload(seeded, None, phone="12", name=""))
    assert r.status_code == 422
    assert {"phone", "name", "zone_id"} <= set(r.json()["fields"])
    r = client.post("/pult/api/objednavky", json=payload(seeded, zone, source="web"))
    assert r.status_code == 422
    assert seeded.query(Order).count() == 0


def test_api_customer_lookup(client, seeded, zone):
    assert client.get("/pult/api/zakaznik", params={"telefon": "0904111222"}).json()["found"] is False
    client.post("/pult/api/objednavky", json=payload(seeded, zone))
    c = client.get("/pult/api/zakaznik", params={"telefon": "+421 904 111 222"}).json()
    assert c["found"] and c["name"] == "Jana" and c["last_address"] == "Námestie 1"
    assert c["last_zone_id"] == zone.id and c["orders_count"] == 1


def test_http_status_change(client, seeded, zone):
    oid = client.post("/pult/api/objednavky", json=payload(seeded, zone)).json()["id"]
    r = client.post(f"/pult/objednavka/{oid}/stav", data={"to": "pecie_sa"})
    assert r.status_code == 200 and "Pečie sa" in r.text
    r = client.post(f"/pult/objednavka/{oid}/stav", data={"to": "dorucena"})
    assert "nie je povolená" in r.text
    r = client.post(f"/pult/objednavka/{oid}/stav", data={"to": "upecena", "view": "detail"})
    assert r.headers["HX-Redirect"] == f"/pult/objednavka/{oid}"
    seeded.expire_all()
    assert seeded.get(Order, oid).status == "upecena"
