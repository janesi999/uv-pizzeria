import asyncio
import threading
from datetime import timedelta

import pytest

from app.models import DeliveryZone, Order
from app.services import orders as svc
from app.services.live import Hub
from app.timeutil import now_local
from tests.test_pult import order_in, payload, pz


@pytest.fixture
def zone(seeded):
    z = DeliveryZone(name="Centrum", fee_cents=150, min_order_cents=0, delivery_minutes=20)
    seeded.add(z)
    seeded.commit()
    return z


def later(hours=1) -> str:
    t = (now_local() + timedelta(hours=hours)).strftime("%H:%M")
    if t < now_local().strftime("%H:%M"):
        pytest.skip("o polnoci sa čas preklopí na ďalší deň")
    return t


def columns(html: str) -> tuple[str, str]:
    """Rozdelí tabuľu na stĺpec Rozvoz a stĺpec Pizzeria."""
    a = html.index("col-rozvoz")
    b = html.index("col-pizzeria")
    return html[a:b], html[b:]


# ---------- tabuľa ----------

def test_board_two_columns(client, seeded, zone):
    client.post("/pult/api/objednavky", json=payload(seeded, zone))                       # #1 rozvoz
    client.post("/pult/api/objednavky", json=payload(seeded, zone, type="osobny_odber"))  # #2
    client.post("/pult/api/objednavky", json=payload(seeded, None, type="na_mieste", phone="", name="",
                                                      address="", table_number="5"))     # #3
    r = client.get("/kuchyna")
    assert r.status_code == 200 and "/static/live.js" in r.text
    rozvoz, pizzeria = columns(r.text)
    assert "#1" in rozvoz and "#2" not in rozvoz and "#3" not in rozvoz
    assert "#2" in pizzeria and "#3" in pizzeria and "stôl 5" in pizzeria
    assert "Pečie sa" in rozvoz


def test_board_shows_changes(client, seeded, zone):
    client.post("/pult/api/objednavky", json=payload(seeded, zone, note="zazvoniť 2x", items=[
        {"pizza_id": pz(seeded, 1).id, "half_pizza_id": pz(seeded, 2).id,
         "surcharge_codes": ["spalda", "smotanovy_zaklad"], "note": "bez cesnaku"},
        {"pizza_id": pz(seeded, 9).id, "folded": True},
    ]))
    html = client.get("/kuchyna/tabula").text
    for text in ["POL NA POL", "špaldovej", "Smotanový základ", "PREKLADANÁ", "bez cesnaku", "zazvoniť 2x",
                 "Margherita", "Calabrese", "Bruscetta"]:
        assert text in html, text
    # príplatok „pol na pol“ sa ako samostatný čip neopakuje
    assert "Pizza skombinovaná" not in html


def test_board_hides_finished_and_sorts_by_due(client, seeded, zone):
    o1 = svc.create_order(seeded, order_in(seeded, zone, requested_time=later(2)))   # na neskôr
    o2 = svc.create_order(seeded, order_in(seeded, zone))                            # čo najskôr
    o3 = svc.create_order(seeded, order_in(seeded, zone))
    svc.change_status(seeded, o1, "prijata")
    for to in ("pecie_sa", "upecena"):
        svc.change_status(seeded, o3, to)
    seeded.commit()
    rozvoz, _ = columns(client.get("/kuchyna/tabula").text)
    assert f"#{o3.daily_number}<" not in rozvoz          # upečená už v kuchyni nie je
    assert rozvoz.index(f"#{o2.daily_number}<") < rozvoz.index(f"#{o1.daily_number}<")


def test_approval_first_with_buttons(client, seeded, zone):
    svc.create_order(seeded, order_in(seeded, zone))                                # #1
    timed = svc.create_order(seeded, order_in(seeded, zone, requested_time=later()))  # #2
    rozvoz, _ = columns(client.get("/kuchyna/tabula").text)
    assert rozvoz.index("#2<") < rozvoz.index("#1<")
    assert "Čaká na schválenie" in rozvoz and "Schváliť" in rozvoz and "Zamietnuť" in rozvoz
    assert 'data-pending="1"' in client.get("/kuchyna/tabula").text

    r = client.post(f"/kuchyna/objednavka/{timed.id}/stav", data={"to": "prijata"})
    assert r.status_code == 200 and 'data-pending="0"' in r.text
    seeded.expire_all()
    assert seeded.get(Order, timed.id).status == "prijata"


# ---------- akcie ----------

def test_kitchen_flow(client, seeded, zone):
    oid = client.post("/pult/api/objednavky", json=payload(seeded, zone)).json()["id"]
    r = client.post(f"/kuchyna/objednavka/{oid}/stav", data={"to": "pecie_sa"})
    assert "Upečené" in r.text
    r = client.post(f"/kuchyna/objednavka/{oid}/stav", data={"to": "upecena"})
    assert "Nič na pečenie" in r.text
    seeded.expire_all()
    o = seeded.get(Order, oid)
    assert o.status == "upecena"
    assert [e.user_name for e in o.events][-2:] == ["kuchyňa", "kuchyňa"]


def test_kitchen_cannot_do_counter_actions(client, seeded, zone):
    oid = client.post("/pult/api/objednavky", json=payload(seeded, zone)).json()["id"]
    r = client.post(f"/kuchyna/objednavka/{oid}/stav", data={"to": "zrusena"})
    assert "robí na pulte" in r.text
    seeded.expire_all()
    assert seeded.get(Order, oid).status == "prijata"


def test_stale_click_does_not_fail(client, seeded, zone):
    """Dva tablety / dvojklik: druhé „Pečie sa“ len obnoví tabuľu s upozornením."""
    oid = client.post("/pult/api/objednavky", json=payload(seeded, zone)).json()["id"]
    client.post(f"/kuchyna/objednavka/{oid}/stav", data={"to": "pecie_sa"})
    r = client.post(f"/kuchyna/objednavka/{oid}/stav", data={"to": "pecie_sa"})
    assert r.status_code == 200 and "medzitým zmenil" in r.text
    r = client.post("/kuchyna/objednavka/neexistuje/stav", data={"to": "pecie_sa"})
    assert r.status_code == 200 and "neexistuje" in r.text


# ---------- WebSocket ----------

def test_websocket_receives_new_order_and_status(client, seeded, zone):
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json() == {"type": "hello"}
        oid = client.post("/pult/api/objednavky", json=payload(seeded, zone)).json()["id"]
        msg = ws.receive_json()
        assert msg["type"] == "order" and msg["event"] == "created" and msg["id"] == oid
        assert msg["status"] == "prijata" and msg["order_type"] == "rozvoz" and msg["daily_number"] == 1

        client.post(f"/kuchyna/objednavka/{oid}/stav", data={"to": "pecie_sa"})
        msg = ws.receive_json()
        assert (msg["event"], msg["status"]) == ("status", "pecie_sa")

        client.post(f"/pult/objednavka/{oid}/stav", data={"to": "upecena"})
        assert ws.receive_json()["status"] == "upecena"


def test_websocket_no_message_on_failed_change(client, seeded, zone):
    oid = client.post("/pult/api/objednavky", json=payload(seeded, zone)).json()["id"]
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()  # hello
        client.post(f"/kuchyna/objednavka/{oid}/stav", data={"to": "upecena"})  # nepovolené (preskočí pečenie)
        client.post(f"/pult/api/objednavky", json=payload(seeded, zone, items=[]))  # neplatná
        client.post(f"/kuchyna/objednavka/{oid}/stav", data={"to": "pecie_sa"})   # platná
        msg = ws.receive_json()
        assert (msg["id"], msg["status"]) == (oid, "pecie_sa")


def test_two_clients_both_notified(client, seeded, zone):
    with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
        a.receive_json(); b.receive_json()
        client.post("/pult/api/objednavky", json=payload(seeded, zone))
        assert a.receive_json()["event"] == "created"
        assert b.receive_json()["event"] == "created"


def test_hub_publish_from_thread():
    """Sync endpointy bežia vo vláknach – publish odtiaľ musí doručiť správu do async slučky."""
    hub = Hub()

    async def main():
        sub = hub.subscribe()
        threading.Thread(target=hub.publish, args=({"type": "x"},)).start()
        msg = await asyncio.wait_for(sub.queue.get(), 2)
        hub.unsubscribe(sub)
        return msg

    assert asyncio.run(main()) == {"type": "x"}
    assert hub.count == 0
    hub.publish({"type": "nikto nepočúva"})  # nesmie spadnúť


def test_hub_slow_client_drops_oldest():
    hub = Hub()

    async def main():
        sub = hub.subscribe()
        for i in range(150):
            hub.publish({"n": i})
        await asyncio.sleep(0.05)
        first = sub.queue.get_nowait()
        return first, sub.queue.qsize()

    first, rest = asyncio.run(main())
    assert first == {"n": 50} and rest == 99


def test_pult_pages_use_live(client, seeded, zone):
    html = client.get("/pult").text
    assert "/static/live.js" in html and "live-refresh" in html and "data-live-status" in html
    assert 'href="/kuchyna"' in html
