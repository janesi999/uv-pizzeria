"""SPEC 10: uchovávanie osobných údajov; SPEC 10a: ukončené objednávky na pulte zbalené a stránkované."""
from datetime import UTC, datetime, timedelta

import pytest

from app.models import Customer, DeliveryZone, Order
from app.services import orders as svc
from app.services import retention
from app.services import settings as settings_svc
from app.timeutil import TZ, now_utc
from tests.test_pult import order_in


@pytest.fixture
def zone(seeded):
    z = DeliveryZone(name="Centrum", fee_cents=150, min_order_cents=0, delivery_minutes=20)
    seeded.add(z)
    seeded.commit()
    return z


def order(db, zone, phone="0904 111 222", days_ago=0, **kw) -> Order:
    o = svc.create_order(db, order_in(db, zone, phone=phone, note="zvonček nefunguje", **kw))
    o.created_at = now_utc() - timedelta(days=days_ago)
    db.commit()
    return o


def months_ago(n: int, extra_days: int = 0) -> int:
    """Počet dní späť zodpovedajúci n kalendárnym mesiacom (+ rezerva)."""
    now = datetime.now(TZ)
    return (now - retention.months_before(now, n)).days + extra_days


# ---------- kalendárne mesiace ----------

@pytest.mark.parametrize("dt,months,expected", [
    ("2026-11-14", 12, "2025-11-14"),
    ("2026-03-31", 1, "2026-02-28"),     # kratší mesiac
    ("2028-03-30", 1, "2028-02-29"),     # priestupný rok
    ("2026-01-15", 24, "2024-01-15"),
])
def test_months_before(dt, months, expected):
    assert retention.months_before(datetime.fromisoformat(dt), months).date().isoformat() == expected


# ---------- automatické čistenie ----------

def test_defaults_in_settings(client, seeded):
    s = settings_svc.get_all(seeded)
    assert (s["anonymizacia_mesiacov"], s["vymazanie_zakaznikov_mesiacov"]) == (12, 24)
    assert "Anonymizovať objednávky po" in client.get("/admin/nastavenia").text


def test_anonymizes_old_orders_keeps_sums(seeded, zone):
    old = order(seeded, zone, days_ago=months_ago(12, 1))
    fresh = order(seeded, zone, days_ago=months_ago(12, -1))
    total, pizzas = old.total_cents, old.pizza_count
    r = retention.run(seeded)
    seeded.expire_all()
    old, fresh = seeded.get(Order, old.id), seeded.get(Order, fresh.id)
    assert (old.name, old.phone, old.address, old.note) == ("", "", "", "")
    assert (old.total_cents, old.pizza_count, old.status) == (total, pizzas, "prijata")   # sumy a počty ostávajú
    assert fresh.phone == "+421904111222" and fresh.note == "zvonček nefunguje"
    assert r.anonymized_orders == 1
    assert retention.run(seeded).anonymized_orders == 0                                  # druhýkrát nič


def test_deletes_inactive_customers(seeded, zone):
    order(seeded, zone, phone="0904 000 001", days_ago=months_ago(24, 1))                # neaktívny
    order(seeded, zone, phone="0904 000 002", days_ago=months_ago(24, 1))
    order(seeded, zone, phone="0904 000 002", days_ago=3)                                # znova objednal
    lonely = Customer(phone="+421904000003", name="Bez objednávky")
    lonely.created_at = now_utc() - timedelta(days=months_ago(24, 1))
    seeded.add(lonely)
    seeded.commit()
    r = retention.run(seeded)
    phones = {c.phone for c in seeded.query(Customer).all()}
    assert phones == {"+421904000002"} and r.deleted_customers == 2
    # pri ďalšej objednávke sa mu už nedoplní adresa
    assert svc.find_customer(seeded, "0904 000 001") is None


def test_customer_kept_while_active_after_anonymization(seeded, zone):
    """Prvá objednávka pred 30 mesiacmi, posledná pred 13 – zákazník sa ešte nesmie vymazať."""
    order(seeded, zone, phone="0904 000 009", days_ago=months_ago(30))
    order(seeded, zone, phone="0904 000 009", days_ago=months_ago(13))
    c = svc.find_customer(seeded, "0904 000 009")
    c.created_at = now_utc() - timedelta(days=months_ago(30))
    seeded.commit()
    r = retention.run(seeded)
    assert r.anonymized_orders == 2 and r.deleted_customers == 0
    assert svc.find_customer(seeded, "0904 000 009") is not None


def test_configurable_periods(seeded, zone):
    o = order(seeded, zone, days_ago=40)
    settings_svc.set_value(seeded, "anonymizacia_mesiacov", 1)
    seeded.commit()
    retention.run(seeded)
    seeded.expire_all()
    assert seeded.get(Order, o.id).phone == ""


def test_runs_once_a_day(seeded):
    assert retention.due(seeded)
    retention.run(seeded)
    assert not retention.due(seeded)
    lr = retention.last_run(seeded)
    lr_dt = datetime.fromisoformat(lr.ran_at) - timedelta(days=1)
    seeded.get(retention.Setting, retention.LAST_RUN_KEY).value = (
        f'{{"ran_at": "{lr_dt.isoformat(timespec="minutes")}", "anonymized_orders": 0, "deleted_customers": 0}}')
    seeded.commit()
    assert retention.due(seeded)


def test_background_task_disabled_in_tests():
    """Úloha na pozadí pracuje s TVOJOU databázou – testy ju musia mať vypnutú."""
    from app.config import get_settings
    assert get_settings().retention_task is False


# ---------- vymazanie zákazníka na žiadosť ----------

def test_admin_forgets_customer(client, seeded, zone):
    a = order(seeded, zone, phone="0904 111 222")
    b = order(seeded, zone, phone="0904 111 222", type="osobny_odber")
    other = order(seeded, zone, phone="0905 999 999")
    c = svc.find_customer(seeded, "0904 111 222")
    page = client.get("/admin/zakaznici").text
    assert "+421904111222" in page and "Vymazať zákazníka" in page and "Spustiť čistenie teraz" in page
    assert "+421905999999" not in client.get("/admin/zakaznici?q=0904 111").text            # hľadanie
    r = client.post(f"/admin/zakaznici/{c.id}/vymazat", follow_redirects=False)
    assert r.status_code == 303 and "vymazany-2" in r.headers["location"]
    seeded.expire_all()
    assert svc.find_customer(seeded, "0904 111 222") is None
    for o in (a, b):
        o = seeded.get(Order, o.id)
        assert (o.name, o.phone, o.address, o.note) == ("", "", "", "") and o.total_cents > 0
    assert seeded.get(Order, other.id).phone == "+421905999999"


def test_admin_run_now(client, seeded, zone):
    order(seeded, zone, days_ago=months_ago(12, 2))
    r = client.post("/admin/zakaznici/cistenie", follow_redirects=True)
    assert "anonymizovaných objednávok 1" in r.text


def test_customers_page_admin_only(login):
    assert login("pult").get("/admin/zakaznici", follow_redirects=False).status_code == 403


def test_privacy_text_on_web_has_periods(seeded):
    from app import export_web
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "web" / "index.html").read_text(encoding="utf-8")
    assert "settings?.anonymizacia_mesiacov" in html and "48 hodín" in html
    assert export_web.build(seeded)["settings"]["vymazanie_zakaznikov_mesiacov"] == 24


# ---------- pult: ukončené zbalené a stránkované ----------

def test_done_orders_collapsed_and_paginated(client, seeded, zone):
    for _ in range(30):
        o = svc.create_order(seeded, order_in(seeded, zone, type="osobny_odber"))
        for to in ("pecie_sa", "upecena", "vydana"):
            svc.change_status(seeded, o, to)
    seeded.commit()
    page = client.get("/pult").text
    assert '<details class="status-group done" id="done-box">' in page and "Ukončené dnes <small>(30)</small>" in page
    assert page.count("<tr") == 0                                     # tabuľka sa načíta až po rozbalení
    assert client.get("/pult/zoznam").text.count("<tr") == 0          # živá aktualizácia nenačítava ukončené
    p1 = client.get("/pult/ukoncene").text
    assert p1.count("<tr") == 25 and "strana 1 / 2" in p1 and "Staršie" in p1
    p2 = client.get("/pult/ukoncene?strana=2").text
    assert p2.count("<tr") == 5 and 'hx-get="/pult/ukoncene?strana=2"' in p2 and "Novšie" in p2
    assert client.get("/pult/ukoncene?strana=99").text.count("<tr") == 5   # mimo rozsahu → posledná
