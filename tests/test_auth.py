import time
from datetime import timedelta

import pytest
from starlette.websockets import WebSocketDisconnect

from app.models import Order, User
from app.services import auth
from app.timeutil import now_utc
from tests.conftest import PINS, login_as, make_user
from tests.test_pult import payload


# ---------- PIN ----------

def test_pin_hash_and_verify():
    h = auth.hash_pin("1234")
    assert "1234" not in h and h.startswith("pbkdf2_sha256$")
    assert auth.verify_pin("1234", h)
    assert not auth.verify_pin("1235", h)
    assert not auth.verify_pin("1234", "nezmysel")
    assert auth.hash_pin("1234") != h  # soľ


@pytest.mark.parametrize("pin,ok", [("1234", True), ("12345678", True), ("123", False),
                                    ("123456789", False), ("12a4", False), ("", False)])
def test_pin_rules(pin, ok):
    assert (auth.validate_pin(pin) is None) == ok


# ---------- prvé spustenie ----------

def test_first_run_creates_admin(anon, db):
    assert anon.get("/prihlasenie", follow_redirects=False).headers["location"] == "/prvy-start"
    r = anon.post("/prvy-start", data={"name": "Ján", "pin": "1234", "pin2": "9999"})
    assert r.status_code == 422 and "nezhodujú" in r.text
    r = anon.post("/prvy-start", data={"name": "Ján", "pin": "1234", "pin2": "1234"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/pouzivatelia"
    assert anon.get("/admin/pouzivatelia").status_code == 200   # rovno prihlásený
    u = db.query(User).one()
    assert (u.name, u.role) == ("Ján", "admin") and "1234" not in u.pin_hash


def test_first_run_closed_once_users_exist(anon, users):
    assert anon.get("/prvy-start", follow_redirects=False).headers["location"] == "/prihlasenie"
    r = anon.post("/prvy-start", data={"name": "Útočník", "pin": "1234", "pin2": "1234"}, follow_redirects=False)
    assert r.headers["location"] == "/prihlasenie"
    assert anon.get("/admin/pouzivatelia", follow_redirects=False).status_code == 303


# ---------- neprihlásený ----------

@pytest.mark.parametrize("path", ["/pult", "/pult/nova", "/kuchyna", "/admin/pizze", "/admin/pouzivatelia"])
def test_anonymous_redirected_to_login(anon, users, path):
    r = anon.get(path, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == f"/prihlasenie?next={path}"


def test_anonymous_htmx_and_api(anon, users, seeded):
    r = anon.get("/kuchyna/tabula", headers={"HX-Request": "true", "HX-Current-URL": "http://x:8000/kuchyna"})
    assert r.headers["HX-Redirect"] == "/prihlasenie?next=/kuchyna"
    r = anon.post("/pult/api/objednavky", json={"type": "na_mieste"})
    assert r.status_code == 401 and r.json()["ok"] is False
    for path in ["/admin/pizze/1/zmazat", "/kuchyna/objednavka/x/stav"]:
        r = anon.post(path, data={"to": "pecie_sa"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/prihlasenie", path
    from app.models import Pizza
    assert seeded.get(Pizza, 1) is not None  # nič sa nezmazalo


def test_public_endpoints(anon):
    assert anon.get("/health").status_code == 200
    assert anon.get("/api/menu").status_code == 200
    assert anon.get("/").status_code == 200
    assert anon.get("/start", follow_redirects=False).headers["location"] == "/prihlasenie"


# ---------- prihlásenie ----------

def test_login_page_lists_active_users(anon, users, db):
    db.get(User, users["pult"]).active = False
    db.commit()
    html = anon.get("/prihlasenie").text
    assert "Admin" in html and "Pekar" in html and ">Pult<" not in html.replace("urole\">Pult<", "")
    assert 'name="pin"' in html and "keypad" in html


@pytest.mark.parametrize("role,home", [("admin", "/pult"), ("pult", "/pult"), ("pekar", "/kuchyna")])
def test_login_goes_to_role_home(anon, users, role, home):
    r = anon.post("/prihlasenie", data={"user_id": users[role], "pin": PINS[role]}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == home
    cookie = r.headers["set-cookie"]
    assert auth.SESSION_COOKIE in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie.replace("Lax", "lax")
    assert anon.get("/start", follow_redirects=False).headers["location"] == home


@pytest.mark.parametrize("next_url,expected", [
    ("/pult/nova", "/pult/nova"),
    ("//evil.example/pult", "/pult"),
    ("https://evil.example/", "/pult"),
    ("/admin/pizze", "/pult"),        # pult do adminu nesmie → ide domov
])
def test_login_next_is_safe(anon, users, next_url, expected):
    r = anon.post("/prihlasenie", data={"user_id": users["pult"], "pin": PINS["pult"], "next": next_url},
                  follow_redirects=False)
    assert r.headers["location"] == expected


def test_wrong_pin_and_lockout(anon, users, db):
    uid = users["pult"]
    r = anon.post("/prihlasenie", data={"user_id": uid, "pin": "0000"})
    assert r.status_code == 401 and "Zostáva pokusov: 4" in r.text
    for _ in range(3):
        anon.post("/prihlasenie", data={"user_id": uid, "pin": "0000"})
    r = anon.post("/prihlasenie", data={"user_id": uid, "pin": "0000"})
    assert "zamknutý" in r.text
    # ani správny PIN počas zámku nepustí
    r = anon.post("/prihlasenie", data={"user_id": uid, "pin": PINS["pult"]})
    assert r.status_code == 401 and "Skús znova" in r.text
    # po uplynutí zámku áno
    db.get(User, uid).locked_until = now_utc() - timedelta(seconds=1)
    db.commit()
    r = anon.post("/prihlasenie", data={"user_id": uid, "pin": PINS["pult"]}, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert db.get(User, uid).failed_attempts == 0


def test_inactive_user_cannot_login(anon, users, db):
    db.get(User, users["pekar"]).active = False
    db.commit()
    r = anon.post("/prihlasenie", data={"user_id": users["pekar"], "pin": PINS["pekar"]})
    assert r.status_code == 401


def test_logout(login):
    c = login("pult")
    assert c.get("/pult").status_code == 200
    r = c.post("/odhlasenie", follow_redirects=False)
    assert r.headers["location"] == "/prihlasenie"
    assert c.get("/pult", follow_redirects=False).status_code == 303


# ---------- roly ----------

@pytest.mark.parametrize("role,path,code", [
    ("pult", "/pult", 200), ("pult", "/kuchyna", 403), ("pult", "/admin/pizze", 403),
    ("pekar", "/kuchyna", 200), ("pekar", "/pult", 403), ("pekar", "/admin/pizze", 403),
    ("pekar", "/admin/pouzivatelia", 403),
    ("admin", "/pult", 200), ("admin", "/kuchyna", 200), ("admin", "/admin/pizze", 200),
    ("admin", "/admin/pouzivatelia", 200),
])
def test_role_access(login, role, path, code):
    r = login(role).get(path, follow_redirects=False)
    assert r.status_code == code
    if code == 403:
        assert "Sem nemáš prístup" in r.text


def test_pekar_cannot_change_status_via_pult(login, seeded):
    from app.models import DeliveryZone
    z = DeliveryZone(name="Centrum", fee_cents=0, min_order_cents=0, delivery_minutes=20)
    seeded.add(z); seeded.commit()
    oid = login("pult").post("/pult/api/objednavky", json=payload(seeded, z)).json()["id"]
    r = login("pekar").post(f"/pult/objednavka/{oid}/stav", data={"to": "zrusena"})
    assert r.status_code == 403
    seeded.expire_all()
    assert seeded.get(Order, oid).status == "prijata"


def test_events_record_who(login, users, seeded):
    from app.models import DeliveryZone
    z = DeliveryZone(name="Centrum", fee_cents=0, min_order_cents=0, delivery_minutes=20)
    seeded.add(z); seeded.commit()
    oid = login("pult").post("/pult/api/objednavky", json=payload(seeded, z)).json()["id"]
    login("pekar").post(f"/kuchyna/objednavka/{oid}/stav", data={"to": "pecie_sa"})
    seeded.expire_all()
    o = seeded.get(Order, oid)
    assert o.created_by == "Pult"
    assert [(e.to_status, e.user_name, e.user_id) for e in o.events] == [
        ("prijata", "Pult", users["pult"]), ("pecie_sa", "Pekar", users["pekar"])]


def test_nav_depends_on_role(login):
    assert 'href="/admin"' not in login("pult").get("/pult").text
    assert 'href="/admin"' in login("admin").get("/pult").text
    k = login("pekar").get("/kuchyna").text
    assert 'href="/pult"' not in k and "Odhlásiť" in k and "Pekar" in k


# ---------- cookie ----------

def test_session_cookie_tampering(db, users):
    u = db.get(User, users["pult"])
    value = auth.make_session(u)
    assert auth.read_session(value)[0] == u.id
    uid, gen, issued, sig = value.split(".")
    assert auth.read_session(f"{users['admin']}.{gen}.{issued}.{sig}") is None  # iné id, rovnaký podpis
    assert auth.read_session(value[:-2] + "xx") is None
    assert auth.read_session("nezmysel") is None and auth.read_session(None) is None
    old = auth.make_session(u, now=time.time() - (auth.SESSION_DAYS + 1) * 86400)
    assert auth.read_session(old) is None


def test_session_renewed_after_a_day(app_factory, users, db):
    c = app_factory()
    u = db.get(User, users["pekar"])
    c.cookies.set(auth.SESSION_COOKIE, auth.make_session(u, now=time.time() - 2 * 86400))
    r = c.get("/kuchyna")
    assert r.status_code == 200 and auth.SESSION_COOKIE in r.headers.get("set-cookie", "")
    r = c.get("/kuchyna")  # čerstvá cookie sa už znova neposiela
    assert "set-cookie" not in r.headers


def test_pin_change_and_deactivation_log_out_everywhere(login, users, db):
    tablet = login("pekar")
    assert tablet.get("/kuchyna").status_code == 200
    admin = login("admin")
    r = admin.post(f"/admin/pouzivatelia/{users['pekar']}",
                   data={"name": "Pekar", "role": "pekar", "active": "1", "pin": "4444", "pin2": "4444"},
                   follow_redirects=False)
    assert r.status_code == 303
    assert tablet.get("/kuchyna", follow_redirects=False).status_code == 303   # odhlásený
    login_as(tablet, users["pekar"], "4444")
    assert tablet.get("/kuchyna").status_code == 200
    admin.post(f"/admin/pouzivatelia/{users['pekar']}", data={"name": "Pekar", "role": "pekar"})  # bez active
    assert tablet.get("/kuchyna", follow_redirects=False).status_code == 303


# ---------- WebSocket ----------

def test_websocket_requires_login(anon, login, users):
    with anon.websocket_connect("/ws") as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
    assert e.value.code == 4401
    with login("pekar").websocket_connect("/ws") as ws:
        assert ws.receive_json() == {"type": "hello"}


# ---------- správa používateľov ----------

def test_admin_creates_user(client, db):
    assert "Používatelia" in client.get("/admin/pouzivatelia").text
    r = client.post("/admin/pouzivatelia/nova", data={"name": "Mária", "role": "pult", "pin": "5678", "pin2": "5678"},
                    follow_redirects=False)
    assert r.status_code == 303
    u = db.query(User).filter_by(name="Mária").one()
    assert u.role == "pult" and u.active and auth.verify_pin("5678", u.pin_hash)
    r = client.post("/admin/pouzivatelia/nova", data={"name": "mária", "role": "pult", "pin": "5678", "pin2": "5678"})
    assert r.status_code == 422 and "už existuje" in r.text
    r = client.post("/admin/pouzivatelia/nova", data={"name": "Eva", "role": "kuchar", "pin": "12", "pin2": "12"})
    assert r.status_code == 422 and "Vyber rolu" in r.text and "4 až 8" in r.text


def test_edit_without_pin_keeps_pin(client, users, db):
    r = client.post(f"/admin/pouzivatelia/{users['pult']}", data={"name": "Pult 2", "role": "pult", "active": "1"},
                    follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    u = db.get(User, users["pult"])
    assert u.name == "Pult 2" and auth.verify_pin(PINS["pult"], u.pin_hash)


def test_last_admin_cannot_be_removed(client, users, db):
    r = client.post(f"/admin/pouzivatelia/{users['admin']}", data={"name": "Admin", "role": "pult", "active": "1"})
    assert r.status_code == 422 and "aspoň jeden aktívny admin" in r.text
    r = client.post(f"/admin/pouzivatelia/{users['admin']}", data={"name": "Admin", "role": "admin"})
    assert r.status_code == 422
    # s druhým adminom to už ide
    make_user(str(db.get_bind().url), "Šéf", "admin", "9999")
    r = client.post(f"/admin/pouzivatelia/{users['admin']}", data={"name": "Admin", "role": "pult", "active": "1"},
                    follow_redirects=False)
    assert r.status_code == 303


# ---------- PWA ----------

def test_pwa(anon, login):
    m = anon.get("/manifest.webmanifest")
    assert m.headers["content-type"].startswith("application/manifest+json")
    data = m.json()
    assert data["start_url"] == "/start" and data["display"] == "standalone"
    for icon in data["icons"]:
        r = anon.get(icon["src"])
        assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert anon.get("/static/icons/apple-touch-icon.png").status_code == 200
    sw = anon.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
    assert anon.get("/static/offline.html").status_code == 200
    for path in ["/pult", "/kuchyna", "/admin/pizze"]:
        html = login("admin").get(path).text
        assert 'rel="manifest"' in html and "apple-touch-icon" in html, path
    assert 'rel="manifest"' in anon.get("/prihlasenie").text
