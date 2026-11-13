from datetime import datetime, timedelta

import pytest

from app.models import DeliveryZone, Order
from app.services import orders as svc
from app.services import settings as settings_svc
from app.services import timing
from app.timeutil import TZ, local_to_utc, now_local, now_utc
from tests.test_pult import order_in, payload, pz


@pytest.fixture
def zone(seeded):
    z = DeliveryZone(name="Centrum", fee_cents=150, min_order_cents=0, delivery_minutes=20)
    seeded.add(z)
    seeded.commit()
    return z


@pytest.fixture
def cfg(seeded):
    """Predvídateľné nastavenia: príprava 10, pec 4 pizze, pečenie 8 min, bez navýšenia, otvorené nonstop."""
    for k, v in {"zakladna_priprava_min": 10, "kapacita_pece": 4, "cas_pecenia_min": 8,
                 "manualne_navysenie_min": 0, "schvalenie_limit_min": 10,
                 "otvaracie_hodiny": {d: {"open": "00:00", "close": "00:00", "closed": False}
                                      for d, _ in settings_svc.DAYS}}.items():
        settings_svc.set_value(seeded, k, v)
    seeded.commit()
    return seeded


def later(minutes=60) -> str:
    t = (now_local() + timedelta(minutes=minutes))
    if t.date() != now_local().date():
        pytest.skip("čas by sa preklopil na ďalší deň")
    return t.strftime("%H:%M")


def items(n, db):
    return [{"pizza_id": pz(db, 1).id, "qty": n}]


# ---------- vzorec ----------

def test_estimate_empty_kitchen(cfg):
    e = timing.estimate(cfg, "osobny_odber", None, 2)
    assert (e.minutes, e.kitchen_minutes, e.delivery_minutes, e.queue_pizzas) == (18, 18, 0, 0)


def test_estimate_delivery_adds_zone(cfg):
    e = timing.estimate(cfg, "rozvoz", 20, 1)
    assert (e.minutes, e.kitchen_minutes, e.delivery_minutes) == (38, 18, 20)
    assert timing.estimate(cfg, "osobny_odber", 20, 1).delivery_minutes == 0  # zóna sa ráta len pri rozvoze


def test_estimate_counts_kitchen_load(cfg, zone):
    for _ in range(2):  # 2 × 2 pizze = 4 v kuchyni
        svc.create_order(cfg, order_in(cfg, zone, items=items(2, cfg)))
    e = timing.estimate(cfg, "osobny_odber", None, 1)  # 4 + 1 = 5 → 2 várky
    assert e.queue_pizzas == 4 and e.minutes == 10 + 2 * 8


def test_estimate_ignores_finished_and_far_timed(cfg, zone):
    done = svc.create_order(cfg, order_in(cfg, zone, items=items(4, cfg)))
    for to in ("pecie_sa", "upecena"):
        svc.change_status(cfg, done, to)
    far = svc.create_order(cfg, order_in(cfg, zone, items=items(4, cfg), requested_time=later(180)))
    svc.change_status(cfg, far, "prijata")  # schválená, ale až o 3 hodiny
    waiting = svc.create_order(cfg, order_in(cfg, zone, items=items(4, cfg), requested_time=later(40)))
    cfg.commit()
    assert waiting.status == "caka_na_schvalenie"
    assert timing.pizzas_in_kitchen(cfg) == 0


def test_estimate_manual_boost(cfg):
    timing.set_boost(cfg, 20)
    assert timing.estimate(cfg, "osobny_odber", None, 1).minutes == 38
    assert timing.set_boost(cfg, 999) == timing.MAX_BOOST_MIN
    assert timing.set_boost(cfg, -5) == 0


def test_round_up():
    dt = datetime(2026, 11, 13, 18, 41, 10, tzinfo=TZ)
    assert timing.round_up(dt).strftime("%H:%M") == "18:45"
    assert timing.round_up(datetime(2026, 11, 13, 18, 45, tzinfo=TZ)).strftime("%H:%M") == "18:45"
    assert timing.round_up(datetime(2026, 11, 13, 18, 45, 1, tzinfo=TZ)).strftime("%H:%M") == "18:50"
    assert timing.round_up(datetime(2026, 11, 13, 18, 46, tzinfo=TZ), 15).strftime("%H:%M") == "19:00"


# ---------- objednávka si odhad uloží ----------

def test_order_stores_estimate_and_ready_by(cfg, zone):
    o = svc.create_order(cfg, order_in(cfg, zone, items=items(1, cfg)))
    assert o.delivery_minutes == 20
    minutes = (o.estimated_time - now_utc()).total_seconds() / 60
    assert 38 <= minutes <= 38 + timing.ROUND_TO_MIN
    assert o.ready_by == o.estimated_time - timedelta(minutes=20)


def test_timed_order_target_is_requested(cfg, zone):
    o = svc.create_order(cfg, order_in(cfg, zone, requested_time=later(90)))
    assert o.estimated_time == o.requested_time == o.target_time
    assert o.ready_by == o.requested_time - timedelta(minutes=20)


def test_pickup_has_no_delivery_minutes(cfg, zone):
    o = svc.create_order(cfg, order_in(cfg, zone, type="osobny_odber"))
    assert o.delivery_minutes == 0 and o.ready_by == o.estimated_time


# ---------- otváracie hodiny ----------

HOURS = {"po": {"open": "11:00", "close": "22:00", "closed": False},
         "ut": {"open": "11:00", "close": "22:00", "closed": True},
         "pi": {"open": "17:00", "close": "01:00", "closed": False}}


@pytest.mark.parametrize("when,ok", [
    ("2026-11-16 10:59", False), ("2026-11-16 11:00", True), ("2026-11-16 21:59", True),
    ("2026-11-16 22:00", False),                                # pondelok
    ("2026-11-17 12:00", False),                                # utorok zatvorené
    ("2026-11-20 23:30", True), ("2026-11-21 00:30", True),     # piatok do 1:00 v noci
    ("2026-11-21 01:00", False), ("2026-11-18 12:00", False),   # streda nie je v rozvrhu
])
def test_opening_hours(when, ok):
    dt = datetime.strptime(when, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
    assert timing.is_open_at(HOURS, dt) is ok


def test_requested_time_warnings(cfg, zone):
    est = timing.estimate(cfg, "rozvoz", 20, 1)  # 38 min
    soon = timing.requested_time_warnings(cfg, now_local() + timedelta(minutes=15), est)
    assert len(soon) == 1 and "najskôr o" in soon[0]
    assert timing.requested_time_warnings(cfg, now_local() + timedelta(minutes=60), est) == []
    settings_svc.set_value(cfg, "otvaracie_hodiny", {d: {"open": "", "close": "", "closed": True}
                                                     for d, _ in settings_svc.DAYS})
    closed = timing.requested_time_warnings(cfg, now_local() + timedelta(minutes=60), est)
    assert closed == ["Zvolený čas je mimo otváracích hodín."]


# ---------- návrh iného času ----------

def test_propose_accept(cfg, zone):
    o = svc.create_order(cfg, order_in(cfg, zone, requested_time=later(60)))
    new = later(90)
    svc.propose_time(cfg, o, new, user_name="Pekar")
    assert o.status == "caka_na_schvalenie" and o.awaiting_customer
    assert o.events[-1].note == f"navrhnutý iný čas {new}"
    svc.accept_proposal(cfg, o, user_name="Pult")
    assert o.status == "prijata" and o.proposed_time is None and not o.awaiting_customer
    assert o.requested_time == o.estimated_time == local_to_utc(svc.parse_today_time(new))
    assert "súhlasí" in o.events[-1].note


def test_propose_decline(cfg, zone):
    o = svc.create_order(cfg, order_in(cfg, zone, requested_time=later(60)))
    svc.propose_time(cfg, o, later(90))
    svc.decline_proposal(cfg, o)
    assert o.status == "zrusena" and "nesúhlasí" in o.events[-1].note


def test_propose_validation(cfg, zone):
    o = svc.create_order(cfg, order_in(cfg, zone, requested_time=later(60)))
    with pytest.raises(svc.OrderError, match="HH:MM"):
        svc.propose_time(cfg, o, "25:00")
    with pytest.raises(svc.OrderError, match="prešiel"):
        past = (now_local() - timedelta(minutes=5))
        if past.date() != now_local().date():
            pytest.skip("tesne po polnoci")
        svc.propose_time(cfg, o, past.strftime("%H:%M"))
    with pytest.raises(svc.OrderError, match="rovnaký"):
        svc.propose_time(cfg, o, later(60))
    asap = svc.create_order(cfg, order_in(cfg, zone))
    with pytest.raises(svc.OrderError):
        svc.propose_time(cfg, asap, later(90))
    with pytest.raises(svc.OrderError):
        svc.accept_proposal(cfg, o)  # nič nenavrhnuté


def test_suggestions_are_after_requested(cfg, zone):
    later(150)  # preskočí test, ak by sa návrhy preklopili cez polnoc
    req = later(60)
    o = svc.create_order(cfg, order_in(cfg, zone, requested_time=req))
    s = timing.proposal_suggestions(o)
    assert len(s) == 4 and all(t[-2:] in ("00", "15", "30", "45") for t in s)
    assert s == sorted(s) and all(t > req for t in s)


# ---------- pult: neschválené do 10 min ----------

def test_overdue_approvals(cfg, zone):
    o = svc.create_order(cfg, order_in(cfg, zone, requested_time=later(90)))
    assert svc.overdue_approvals(cfg, [o]) == []
    o.created_at = now_utc() - timedelta(minutes=11)
    assert svc.overdue_approvals(cfg, [o]) == [o]
    svc.propose_time(cfg, o, later(120))  # už sa čaká na zákazníka, nie na kuchyňu
    assert svc.overdue_approvals(cfg, [o]) == []


# ---------- HTTP ----------

def test_api_quote_returns_estimate_and_time_warnings(client, cfg, zone):
    r = client.post("/pult/api/cena", json=payload(cfg, zone, items=items(1, cfg))).json()
    assert r["estimate_minutes"] == 38 and len(r["estimated_time"]) == 5
    r = client.post("/pult/api/cena", json=payload(cfg, zone, items=items(1, cfg), requested_time=later(15))).json()
    assert r["ok"] and any("najskôr o" in w for w in r["warnings"])


def test_pult_cannot_approve_timed_order(client, cfg, zone):
    oid = client.post("/pult/api/objednavky", json=payload(cfg, zone, requested_time=later(90))).json()["id"]
    lst = client.get("/pult/zoznam").text
    assert "Čaká na schválenie kuchyňou" in lst and ">\n      Schváliť" not in lst
    r = client.post(f"/pult/objednavka/{oid}/stav", data={"to": "prijata"})
    assert "robí kuchyňa" in r.text
    cfg.expire_all()
    assert cfg.get(Order, oid).status == "caka_na_schvalenie"
    client.post(f"/pult/objednavka/{oid}/stav", data={"to": "zrusena"})  # zrušiť smie
    cfg.expire_all()
    assert cfg.get(Order, oid).status == "zrusena"


def test_full_proposal_flow_http(login, cfg, zone):
    pult, pekar = login("pult"), login("pekar")
    oid = pult.post("/pult/api/objednavky", json=payload(cfg, zone, requested_time=later(60))).json()["id"]
    new = later(105)
    with pult.websocket_connect("/ws") as ws:
        ws.receive_json()
        r = pekar.post(f"/kuchyna/objednavka/{oid}/navrh", data={"cas": new})
        assert f"Navrhnuté {new}" in r.text and "Iný čas" not in r.text
        assert 'data-pending="0"' in r.text
        msg = ws.receive_json()
        assert (msg["event"], msg["id"]) == ("proposal", oid)
    # kuchyňa už nemôže schváliť pôvodný čas – čaká sa na zákazníka
    r = pekar.post(f"/kuchyna/objednavka/{oid}/stav", data={"to": "prijata"})
    assert "odpoveď zákazníka" in r.text
    lst = pult.get("/pult/zoznam").text
    assert f"Kuchyňa navrhla {new}" in lst and "Zákazník súhlasí" in lst and "tel:+421904111222" in lst
    r = pult.post(f"/pult/objednavka/{oid}/navrh/suhlasi", data={"view": "detail"})
    assert r.headers["HX-Redirect"] == f"/pult/objednavka/{oid}"
    cfg.expire_all()
    o = cfg.get(Order, oid)
    assert o.status == "prijata" and o.requested_time == local_to_utc(svc.parse_today_time(new))
    detail = pult.get(f"/pult/objednavka/{oid}").text
    assert f"navrhnutý iný čas {new}" in detail and "súhlasí" in detail


def test_kitchen_shows_ready_by_and_late(client, cfg, zone):
    oid = client.post("/pult/api/objednavky", json=payload(cfg, zone)).json()["id"]
    html = client.get("/kuchyna/tabula").text
    assert "hotové do" in html and "MEŠKÁ" not in html
    o = cfg.get(Order, oid)
    o.estimated_time = now_utc() - timedelta(minutes=1)  # mal byť u zákazníka pred minútou, rozvoz 20 min
    cfg.commit()
    assert "MEŠKÁ 21 min" in client.get("/kuchyna/tabula").text


def test_kitchen_sorted_by_ready_by(client, cfg, zone):
    """Rozhoduje „hotové do“, nie čas zákazníka: ďalšia zóna sa musí piecť skôr."""
    far = DeliveryZone(name="Ďaleko", fee_cents=300, min_order_cents=0, delivery_minutes=40)
    cfg.add(far)
    cfg.commit()
    a = svc.create_order(cfg, order_in(cfg, zone, requested_time=later(70)))           # hotové do +50
    b = svc.create_order(cfg, order_in(cfg, None, zone_id=far.id, requested_time=later(80)))  # hotové do +40
    for o in (a, b):
        svc.change_status(cfg, o, "prijata")
    cfg.commit()
    assert b.ready_by < a.ready_by and a.requested_time < b.requested_time
    html = client.get("/kuchyna/tabula").text
    assert html.index(f"#{b.daily_number}<") < html.index(f"#{a.daily_number}<")


def test_boost_widget(login, cfg):
    pekar = login("pekar")
    assert "Navýšenie" in pekar.get("/cas/navysenie?theme=kuchyna").text
    with login("pult").websocket_connect("/ws") as ws:
        ws.receive_json()
        r = pekar.post("/cas/navysenie", data={"minutes": 20, "theme": "kuchyna"})
        assert r.status_code == 200 and 'class="on"' in r.text and "~38 min" in r.text  # 10 + 8 + 20
        assert ws.receive_json() == {"type": "settings"}
    assert settings_svc.get(cfg, "manualne_navysenie_min") == 20
    assert login("pult").get("/cas/navysenie").status_code == 200


def test_boost_requires_login(anon, users):
    assert anon.post("/cas/navysenie", data={"minutes": 10}, follow_redirects=False).status_code == 303


def test_pult_overdue_banner(client, cfg, zone):
    o = svc.create_order(cfg, order_in(cfg, zone, requested_time=later(90)))
    assert 'data-overdue="0"' in client.get("/pult/zoznam").text
    o.created_at = now_utc() - timedelta(minutes=12)
    cfg.commit()
    html = client.get("/pult/zoznam").text
    assert 'data-overdue="1"' in html and "čaká na schválenie kuchyňou už 12 min" in html and "is-overdue" in html
