"""Ochrana webových objednávok proti žartom (SPEC 4.4):
max. počet pízz, schválenie veľkých objednávok, zamietnutie jedným ťuknutím. Na pult sa nevzťahuje."""
import pytest

from app.models import Order, Pizza
from app.services import orders as svc
from app.services import settings as settings_svc
from app.timeutil import now_utc
from tests.test_cloud import bridge, cloud, cloud_db, cloud_url, local, web_order  # noqa: F401 – fixtures
from tests.test_pult import order_in, payload
from tests.test_web import NODE, run_node, shop  # noqa: F401 – fixture

PHONE_MSG = "Pri väčšej objednávke nám zavolajte: +421 904 877 087"


def items(db, n):
    return [{"pizza_id": db.query(Pizza).filter_by(number=1).one().id, "qty": n}]


def set_(db, **values):
    for k, v in values.items():
        settings_svc.set_value(db, k, v)
    db.commit()


# ---------- nastavenia ----------

def test_defaults_and_admin_form(client, seeded):
    s = settings_svc.get_all(seeded)
    assert s["web_max_pizz"] == 10 and s["web_schvalenie_nad_pizz"] == 5
    html = client.get("/admin/nastavenia").text
    assert "Max. pízz vo webovej objednávke" in html and "najprv schváliť" in html
    form = {d.key: str(v) for d, v in ((d, s[d.key]) for d in settings_svc.DEFINITIONS) if d.type in ("int", "str")}
    form.update({"web_max_pizz": "0"})
    r = client.post("/admin/nastavenia", data=form)
    assert r.status_code == 422                                        # min. 1


# ---------- max. počet pízz (cloud) ----------

def test_cloud_rejects_over_max(cloud, local, bridge):
    run, _ = bridge
    run()
    assert cloud.post("/api/objednavky", json=web_order(local, items=items(local, 10))).status_code == 200
    r = cloud.post("/api/objednavky", json=web_order(local, items=items(local, 11)))
    assert r.status_code == 422 and r.json()["errors"] == [PHONE_MSG] and "items" in r.json()["fields"]


def test_max_counts_all_lines(cloud, local, bridge):
    run, _ = bridge
    run()
    two_lines = items(local, 6) + items(local, 5)                      # 6 + 5 = 11 kusov
    r = cloud.post("/api/objednavky", json=web_order(local, items=two_lines))
    assert r.status_code == 422 and PHONE_MSG in r.json()["errors"][0]


def test_max_is_configurable_and_synced(cloud, local, bridge):
    run, _ = bridge
    set_(local, web_max_pizz=3)
    run()
    assert cloud.get("/api/menu").json()["settings"]["web_max_pizz"] == 3
    r = cloud.post("/api/objednavky", json=web_order(local, items=items(local, 4)))
    assert r.status_code == 422 and r.json()["errors"] == [PHONE_MSG]


def test_pult_has_no_limit(client, seeded):
    from app.models import DeliveryZone
    z = DeliveryZone(name="Centrum", fee_cents=0, min_order_cents=0, delivery_minutes=20)
    seeded.add(z)
    seeded.commit()
    r = client.post("/pult/api/objednavky", json=payload(seeded, z, items=items(seeded, 30)))
    assert r.status_code == 200
    assert seeded.get(Order, r.json()["id"]).status == "prijata"   # bez schvaľovania


# ---------- veľká objednávka „čo najskôr“ → schválenie ----------

@pytest.mark.parametrize("qty,status", [(5, "prijata"), (6, "caka_na_schvalenie")])
def test_big_web_order_waits(local, qty, status):
    o = svc.create_order(local, order_in(local, None, type="osobny_odber", source="web", items=items(local, qty)))
    assert o.status == status and o.size_check is (status == "caka_na_schvalenie")


def test_threshold_configurable(local):
    set_(local, web_schvalenie_nad_pizz=0)
    o = svc.create_order(local, order_in(local, None, type="osobny_odber", source="web", items=items(local, 1)))
    assert o.status == "caka_na_schvalenie"


def test_big_phone_order_not_waiting(local):
    o = svc.create_order(local, order_in(local, None, type="osobny_odber", items=items(local, 8)))
    assert o.status == "prijata"


def test_pult_approves_big_web_order_and_estimate_restarts(cloud, local, bridge, login):
    run, _ = bridge
    run()
    r = cloud.post("/api/objednavky", json=web_order(local, items=items(local, 8))).json()
    run()
    run()
    status = cloud.get(f"/api/objednavky/{r['id']}", params={"t": r["token"]}).json()
    assert status["status"] == "caka_na_schvalenie" and status["requested_time"] is None

    pult = login("pult")
    lst = pult.get("/pult/zoznam").text
    assert "Veľká webová objednávka (8 pízz)" in lst and "Schváliť" in lst and "Zamietnuť" in lst
    board = login("pekar").get("/kuchyna/tabula").text
    assert "Veľká webová objednávka · 8 pízz" in board and "Iný čas" not in board

    local.expire_all()
    o = local.get(Order, r["id"])
    o.estimated_time = now_utc()                                       # „starý“ odhad z odoslania
    local.commit()
    pult.post(f"/pult/objednavka/{r['id']}/stav", data={"to": "prijata"})
    local.expire_all()
    o = local.get(Order, r["id"])
    assert o.status == "prijata" and o.estimated_time > now_utc()      # prepočítaný od schválenia
    run()
    assert cloud.get(f"/api/objednavky/{r['id']}", params={"t": r["token"]}).json()["status"] == "prijata"


def test_kitchen_can_approve_big_web_order(local, login):
    o = svc.create_order(local, order_in(local, None, type="osobny_odber", source="web", items=items(local, 8)))
    r = login("pekar").post(f"/kuchyna/objednavka/{o.id}/stav", data={"to": "prijata"})
    assert r.status_code == 200
    local.expire_all()
    assert local.get(Order, o.id).status == "prijata"


def test_timed_phone_order_still_kitchen_only(local, login):
    from tests.test_timing import later
    o = svc.create_order(local, order_in(local, None, type="osobny_odber", requested_time=later(90)))
    assert svc.pult_actions(o) == ["zrusena"]                          # telefonickú na čas schvaľuje kuchyňa


# ---------- zamietnutie jedným ťuknutím ----------

def test_pult_rejects_web_order_in_one_tap(cloud, local, bridge, login):
    run, _ = bridge
    run()
    r = cloud.post("/api/objednavky", json=web_order(local)).json()
    run()
    local.expire_all()
    assert local.get(Order, r["id"]).status == "prijata"
    pult = login("pult")
    lst = pult.get("/pult/zoznam").text
    # tlačidlo Zamietnuť pri webovej objednávke nemá potvrdzovacie okno
    btn = lst[lst.index('"to": "zamietnuta"') - 300: lst.index('"to": "zamietnuta"') + 300]
    assert "hx-confirm" not in btn.split("Zamietnuť")[0].split("<button")[-1]
    pult.post(f"/pult/objednavka/{r['id']}/stav", data={"to": "zamietnuta"})
    local.expire_all()
    assert local.get(Order, r["id"]).status == "zamietnuta"
    run()
    assert cloud.get(f"/api/objednavky/{r['id']}", params={"t": r["token"]}).json()["status"] == "zamietnuta"


def test_kitchen_rejects_web_order_in_one_tap(local, login):
    o = svc.create_order(local, order_in(local, None, type="osobny_odber", source="web"))
    pekar = login("pekar")
    board = pekar.get("/kuchyna/tabula").text
    assert "WEB" in board and "Zamietnuť" in board and "hx-confirm" not in board
    pekar.post(f"/kuchyna/objednavka/{o.id}/stav", data={"to": "zamietnuta"})
    local.expire_all()
    assert local.get(Order, o.id).status == "zamietnuta"


def test_reject_rules(local):
    web = svc.create_order(local, order_in(local, None, type="osobny_odber", source="web"))
    phone = svc.create_order(local, order_in(local, None, type="osobny_odber"))
    assert "zamietnuta" in svc.next_statuses(web) and "zamietnuta" not in svc.next_statuses(phone)
    svc.change_status(local, web, "pecie_sa")
    assert "zamietnuta" not in svc.next_statuses(web)                  # keď sa už pečie, nie
    with pytest.raises(svc.OrderError):
        svc.change_status(local, phone, "zamietnuta")


def test_pult_cannot_reject_phone_order(local, login):
    o = svc.create_order(local, order_in(local, None, type="osobny_odber"))
    r = login("pult").post(f"/pult/objednavka/{o.id}/stav", data={"to": "zamietnuta"})
    assert "nie je povolená" in r.text
    local.expire_all()
    assert local.get(Order, o.id).status == "prijata"


# ---------- web ----------

JS_LIMITS = r"""
import { readFileSync } from "node:fs";
let factory;
globalThis.localStorage = { getItem: () => null, setItem() {} };
globalThis.window = { Alpine: { data: (n, f) => { factory = f; } }, scrollTo() {} };
globalThis.document = { addEventListener: (ev, fn) => ev === "alpine:init" && fn(), querySelector: () => null };
globalThis.location = { hostname: "uv-pizzeria.github.io", search: "", protocol: "https:" };
const menu = JSON.parse(readFileSync(0, "utf-8"));
globalThis.fetch = async () => ({ ok: true, json: async () => menu });
await import("./app.js");
const c = factory(); c.$watch = () => {}; c.$nextTick = (f) => f();
await c.init();
const p1 = menu.pizzas.find((p) => p.number === 1);
const out = [];
for (const n of [5, 6, 10, 11]) {
  c.cart = [{ key: "a", pizza_id: p1.id, half_pizza_id: null, qty: n, extra_ids: [], surcharge_codes: [], folded: false, note: "", removals: [] }];
  out.push([n, c.overMax, c.needsApproval, c.errors.cart || null]);
}
console.log(JSON.stringify(out));
process.exit(0);
"""


def test_web_shows_limits(shop):
    from app import export_web
    if NODE is None:
        pytest.skip("Node.js nie je nainštalovaný")
    assert run_node(JS_LIMITS, export_web.build(shop)) == [
        [5, False, False, None],
        [6, False, True, None],
        [10, False, True, None],
        [11, True, True, PHONE_MSG],
    ]


def test_overdue_banner_for_big_web_order(client, local):
    from datetime import timedelta
    o = svc.create_order(local, order_in(local, None, type="osobny_odber", source="web", items=items(local, 8)))
    o.created_at = now_utc() - timedelta(minutes=12)
    local.commit()
    html = client.get("/pult/zoznam").text
    assert 'data-overdue="1"' in html and "(veľká webová) čaká na schválenie už 12 min" in html
