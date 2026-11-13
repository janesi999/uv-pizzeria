"""Etapa 7: cloud + synchronizácia s pizzeriou.

V teste bežia dve aplikácie naraz – lokálny server (pult, kuchyňa) a cloud – každá s vlastnou
databázou. Synchronizácia ide cez skutočné HTTP endpointy cloudu (TestClient namiesto siete).
"""
import json
from datetime import timedelta

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.config import AppMode, Settings
from app.db import get_db, make_engine
from app.main import create_app
from app.models import DeliveryZone, Order, OutboxOrder, Pizza
from app.services import cloud as cloud_svc
from app.services import settings as settings_svc
from app.services import orders as order_svc
from app.services import sync
from app.timeutil import now_local, now_utc
from tests.conftest import ROOT

TOKEN = "test-sync-token"
NONSTOP = {d: {"open": "00:00", "close": "00:00", "closed": False} for d, _ in settings_svc.DAYS}


# ---------- dve aplikácie ----------

@pytest.fixture
def cloud_url(tmp_path) -> str:
    url = f"sqlite:///{tmp_path / 'cloud.db'}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.attributes["database_url"] = url
    command.upgrade(cfg, "head")
    return url


@pytest.fixture
def cloud_db(cloud_url):
    engine = make_engine(cloud_url)
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s
    s.close()
    engine.dispose()


@pytest.fixture
def cloud(cloud_url):
    engine = make_engine(cloud_url)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def _get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app = create_app(Settings(app_mode=AppMode.cloud, sync_token=TOKEN, database_url=cloud_url,
                              cors_origins="http://web.test"))
    app.dependency_overrides[get_db] = _get_db
    with TestClient(app) as c:
        yield c
    engine.dispose()


class BridgeClient(sync.CloudClient):
    """Synchronizácia cez TestClient cloudu namiesto siete."""

    def __init__(self, tc: TestClient, token: str = TOKEN):
        super().__init__("http://cloud", token)
        self.tc = tc

    def request(self, method, path, body, timeout):
        r = self.tc.request(method, path, json=body, headers={"Authorization": f"Bearer {self.token}"})
        if r.status_code >= 400:
            raise sync.SyncError(f"cloud odpovedal {r.status_code}: {r.text[:200]}")
        return r.json()


@pytest.fixture
def local(seeded):
    """Lokálna DB s menu, zónou a otváracími hodinami nonstop (testy nezávisia od času)."""
    seeded.add(DeliveryZone(name="Centrum", fee_cents=150, min_order_cents=1500, delivery_minutes=20))
    settings_svc.set_value(seeded, "otvaracie_hodiny", NONSTOP)
    seeded.commit()
    return seeded


@pytest.fixture
def bridge(cloud, local):
    factory = sessionmaker(bind=local.get_bind(), autoflush=False, expire_on_commit=False)
    st = sync.SyncState()
    client = BridgeClient(cloud)
    return lambda: sync.sync_once(factory, client, st, wait=0), st


def web_order(local, **kw) -> dict:
    zone = local.query(DeliveryZone).filter_by(name="Centrum").one()
    pz = {p.number: p.id for p in local.query(Pizza).all()}
    body = {"type": "rozvoz", "phone": "0904 111 222", "name": "Jana", "address": "Námestie 1",
            "zone_id": zone.id, "payment": "karta", "consent": True,
            "items": [{"pizza_id": pz[1], "qty": 2}]}
    body.update(kw)
    return body


def later(minutes) -> str:
    t = now_local() + timedelta(minutes=minutes)
    if t.date() != now_local().date():
        pytest.skip("čas by sa preklopil na ďalší deň")
    return t.strftime("%H:%M")


# ---------- prístup ----------

def test_sync_requires_token(cloud):
    assert cloud.post("/sync/poll", json={}).status_code == 401
    assert cloud.post("/sync/poll", json={}, headers={"Authorization": "Bearer zly"}).status_code == 401
    assert cloud.put("/sync/menu", json={}, headers={"Authorization": "Bearer zly"}).status_code == 401


def test_cloud_has_no_local_screens(cloud):
    for path in ("/pult", "/kuchyna", "/admin/pizze", "/prihlasenie"):
        assert cloud.get(path).status_code == 404


def test_cors_for_web(cloud):
    r = cloud.options("/api/objednavky", headers={"Origin": "http://web.test", "Access-Control-Request-Method": "POST",
                                                  "Access-Control-Request-Headers": "content-type"})
    assert r.headers.get("access-control-allow-origin") == "http://web.test"
    r = cloud.get("/api/stav", headers={"Origin": "http://zly.test"})
    assert "access-control-allow-origin" not in r.headers


# ---------- pred prvým spojením ----------

def test_cloud_without_pizzeria_refuses(cloud, local):
    st = cloud.get("/api/stav").json()
    assert st["accepting"] is False and st["reason"] == "bez_menu"
    r = cloud.post("/api/objednavky", json=web_order(local))
    assert r.status_code == 503 and "len telefonicky" in r.json()["errors"][0]


def test_menu_sync_and_status(cloud, local, bridge, cloud_db):
    run, st = bridge
    run()
    menu = cloud.get("/api/menu").json()
    assert len(menu["pizzas"]) == 31 and [z["name"] for z in menu["delivery_zones"]] == ["Centrum"]
    assert menu["settings"]["otvaracie_hodiny"] == NONSTOP
    assert "heartbeat_timeout_s" not in menu["settings"]                  # interné nastavenie nie je verejné
    assert cloud.get("/api/stav").json() == {"accepting": True, "reason": "online", "message": "",
                                             "phone": "+421 904 877 087", "queue_pizzas": 0}
    # menu sa posiela len pri zmene
    first = st.menu_hash
    run()
    assert st.menu_hash == first
    local.query(Pizza).filter_by(number=1).one().price_cents = 900
    local.commit()
    run()
    assert st.menu_hash != first
    assert cloud.get("/api/menu").json()["pizzas"][0]["price_cents"] == 900


# ---------- objednávka z webu až do pizzerie a späť ----------

def test_full_web_order_flow(cloud, local, bridge, login):
    run, st = bridge
    run()
    r = cloud.post("/api/objednavky", json=web_order(local))
    assert r.status_code == 200, r.text
    oid, token = r.json()["id"], r.json()["token"]
    assert r.json()["total_cents"] == 2 * 800 + 150
    status = cloud.get(f"/api/objednavky/{oid}", params={"t": token}).json()
    assert status["status"] == "odoslana" and status["daily_number"] is None

    pult = login("pult")
    with pult.websocket_connect("/ws") as ws:
        ws.receive_json()
        assert run() == 1                                        # pizzeria si ju stiahla
        msg = ws.receive_json()
        assert (msg["event"], msg["source"], msg["id"]) == ("created", "web", oid)  # pult zazvoní

    local.expire_all()
    o = local.get(Order, oid)
    assert o.source == "web" and o.status == "prijata" and o.phone == "+421904111222" and o.total_cents == 1750
    assert "web" in pult.get("/pult/zoznam").text

    run()                                                        # potvrdenie + stav späť do cloudu
    status = cloud.get(f"/api/objednavky/{oid}", params={"t": token}).json()
    assert status["status"] == "prijata" and status["daily_number"] == o.daily_number
    assert status["estimated_time"]

    login("pekar").post(f"/kuchyna/objednavka/{oid}/stav", data={"to": "pecie_sa"})
    run()
    assert cloud.get(f"/api/objednavky/{oid}", params={"t": token}).json()["status"] == "pecie_sa"


def test_order_status_needs_token(cloud, local, bridge):
    run, _ = bridge
    run()
    oid = cloud.post("/api/objednavky", json=web_order(local)).json()["id"]
    assert cloud.get(f"/api/objednavky/{oid}", params={"t": "zly"}).status_code == 404
    assert cloud.get("/api/objednavky/neexistuje", params={"t": "x"}).status_code == 404


def test_redelivery_does_not_duplicate(cloud, local, bridge, cloud_db):
    """Pizzeria objednávku prijala, ale odpoveď sa stratila → cloud ju pošle znova; duplikát nevznikne."""
    run, st = bridge
    run()
    oid = cloud.post("/api/objednavky", json=web_order(local)).json()["id"]
    assert run() == 1
    # potvrdenie aj hlásenie stavu „sa stratili“ – cloud nevie, že objednávka je v pizzerii
    st.acks.clear()
    st.updates_since = now_utc() + timedelta(hours=1)
    assert run() == 0                                            # prišla znova, ale nevytvorila sa
    assert local.query(Order).filter_by(id=oid).count() == 1
    assert st.acks == [{"id": oid, "ok": True}]                  # a znova sa potvrdí
    run()
    cloud_db.expire_all()
    row = cloud_db.get(OutboxOrder, oid)
    assert row.delivered_at is not None and row.attempts == 2


def test_status_update_counts_as_delivery(cloud, local, bridge, cloud_db):
    """Stratí sa len potvrdenie – zmena stavu z pizzerie stačí, cloud ju už znova neposiela."""
    run, st = bridge
    run()
    oid = cloud.post("/api/objednavky", json=web_order(local)).json()["id"]
    run()
    st.acks.clear()
    assert run() == 0
    cloud_db.expire_all()
    assert cloud_db.get(OutboxOrder, oid).attempts == 1


def test_pizzeria_cannot_accept(cloud, local, bridge, cloud_db):
    """Pizza sa v pizzerii vypredala skôr, než prišla objednávka → zákazník uvidí „neprijatá“."""
    run, _ = bridge
    run()
    r = cloud.post("/api/objednavky", json=web_order(local)).json()
    local.query(Pizza).filter_by(number=1).one().available = False
    local.commit()
    assert run() == 0
    run()
    status = cloud.get(f"/api/objednavky/{r['id']}", params={"t": r["token"]}).json()
    assert status["status"] == "neprijata" and "vypredaná" in status["error"]
    assert local.query(Order).count() == 0


def test_timed_web_order_and_proposal(cloud, local, bridge, login):
    run, _ = bridge
    run()
    r = cloud.post("/api/objednavky", json=web_order(local, requested_time=later(90))).json()
    run()
    run()
    status = cloud.get(f"/api/objednavky/{r['id']}", params={"t": r["token"]}).json()
    assert status["status"] == "caka_na_schvalenie" and status["requested_time"] == later(90)
    new = later(120)
    login("pekar").post(f"/kuchyna/objednavka/{r['id']}/navrh", data={"cas": new})
    run()
    status = cloud.get(f"/api/objednavky/{r['id']}", params={"t": r["token"]}).json()
    assert status["proposed_time"] == new


# ---------- kedy cloud objednávky neprijíma ----------

def test_heartbeat_timeout(cloud, local, bridge, cloud_db):
    run, _ = bridge
    run()
    assert cloud.get("/api/stav").json()["accepting"] is True
    hb = json.loads(cloud_db.get(cloud_svc.Setting, cloud_svc.HEARTBEAT_KEY).value)
    hb["at"] = (now_utc() - timedelta(seconds=121)).isoformat()
    cloud_db.get(cloud_svc.Setting, cloud_svc.HEARTBEAT_KEY).value = json.dumps(hb)
    cloud_db.commit()
    st = cloud.get("/api/stav").json()
    assert st["accepting"] is False and st["reason"] == "offline"
    assert st["message"] == "Momentálne prijímame objednávky len telefonicky: +421 904 877 087"
    assert cloud.post("/api/objednavky", json=web_order(local)).status_code == 503
    run()                                                        # pizzeria sa znova ozve
    assert cloud.get("/api/stav").json()["accepting"] is True


def test_web_orders_switched_off(cloud, local, bridge):
    run, _ = bridge
    settings_svc.set_value(local, "prijimame_web_objednavky", False)
    local.commit()
    run()
    assert cloud.get("/api/stav").json()["reason"] == "vypnute"
    assert cloud.post("/api/objednavky", json=web_order(local)).status_code == 503


def test_closed_hours(cloud, local, bridge):
    run, _ = bridge
    settings_svc.set_value(local, "otvaracie_hodiny", {d: {"open": "", "close": "", "closed": True}
                                                       for d, _ in settings_svc.DAYS})
    local.commit()
    run()
    st = cloud.get("/api/stav").json()
    assert st["reason"] == "zatvorene" and "zatvorené" in st["message"]


@pytest.mark.parametrize("change,field", [
    ({"consent": False}, "consent"),
    ({"phone": "12"}, "phone"),
    ({"name": ""}, "name"),
    ({"address": ""}, "address"),
    ({"items": []}, "items"),
])
def test_web_order_validation(cloud, local, bridge, change, field):
    run, _ = bridge
    run()
    r = cloud.post("/api/objednavky", json=web_order(local, **change))
    assert r.status_code == 422 and field in r.json()["fields"]


def test_web_order_strict_rules(cloud, local, bridge):
    run, _ = bridge
    run()
    pz1 = local.query(Pizza).filter_by(number=1).one().id
    r = cloud.post("/api/objednavky", json=web_order(local, items=[{"pizza_id": pz1}]))  # 8 € < min 15 €
    assert r.status_code == 422 and "Minimálna objednávka" in r.json()["errors"][0]
    r = cloud.post("/api/objednavky", json=web_order(local, requested_time=later(10)))   # nestihne sa
    assert r.status_code == 422 and "najskôr o" in r.json()["errors"][0]
    r = cloud.post("/api/objednavky", json=web_order(local, type="na_mieste"))           # len rozvoz/odber
    assert r.status_code == 422
    r = cloud.post("/api/objednavky", json=web_order(local, items=[{"pizza_id": pz1, "folded": True, "qty": 2}]))
    assert r.status_code == 422 and "prekladaná" in r.json()["errors"][0]
    r = cloud.post("/api/objednavky", content=b"nie je json", headers={"Content-Type": "application/json"})
    assert r.status_code == 422


def test_rate_limit(cloud, local, bridge):
    run, _ = bridge
    run()
    codes = [cloud.post("/api/objednavky", json=web_order(local)).status_code for _ in range(6)]
    assert codes == [200] * 5 + [429]


def test_purge_old_orders(cloud, local, bridge, cloud_db):
    run, _ = bridge
    run()
    oid = cloud.post("/api/objednavky", json=web_order(local)).json()["id"]
    run()
    run()
    cloud_db.expire_all()
    cloud_db.get(OutboxOrder, oid).created_at = now_utc() - timedelta(hours=49)
    cloud_db.commit()
    run()
    cloud_db.expire_all()
    assert cloud_db.get(OutboxOrder, oid) is None                # osobné údaje sa v cloude nehromadia


def test_undelivered_orders_are_not_purged(cloud, local, bridge, cloud_db):
    run, _ = bridge
    run()
    oid = cloud.post("/api/objednavky", json=web_order(local)).json()["id"]
    cloud_db.get(OutboxOrder, oid).created_at = now_utc() - timedelta(hours=49)
    cloud_db.commit()
    cloud.post("/sync/poll", json={"wait": 0}, headers={"Authorization": f"Bearer {TOKEN}"})
    cloud_db.expire_all()
    assert cloud_db.get(OutboxOrder, oid) is not None


# ---------- odolnosť ----------

def test_sync_survives_cloud_outage(local):
    class Down(sync.CloudClient):
        def request(self, *a, **kw):
            raise sync.SyncError("cloud nedostupný")

    factory = sessionmaker(bind=local.get_bind())
    st = sync.SyncState()
    with pytest.raises(sync.SyncError):
        sync.sync_once(factory, Down("http://x", TOKEN), st, wait=0)
    assert st.acks == [] and st.menu_hash is None                # nič sa nestratilo, pri ďalšom pokuse sa pošle


def test_wrong_token_on_pizzeria_side(cloud, local):
    factory = sessionmaker(bind=local.get_bind())
    with pytest.raises(sync.SyncError, match="401"):
        sync.sync_once(factory, BridgeClient(cloud, token="zly"), sync.SyncState(), wait=0)


def test_long_poll_returns_new_order_quickly(cloud, local, bridge):
    """Long-poll: cloud nečaká celý čas, keď už objednávka čaká."""
    run, _ = bridge
    run()
    cloud.post("/api/objednavky", json=web_order(local))
    import time
    t = time.monotonic()
    r = cloud.post("/sync/poll", json={"wait": 10}, headers={"Authorization": f"Bearer {TOKEN}"})
    assert len(r.json()["orders"]) == 1 and time.monotonic() - t < 2


def test_pult_shows_web_state(client, local):
    html = client.get("/cas/navysenie").text
    assert "Web: bez cloudu" in html
