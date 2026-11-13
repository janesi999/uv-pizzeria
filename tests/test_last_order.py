"""SPEC 4.3/4.4: posledná objednávka – web prijíma objednávky do tohto času vrátane (rozhoduje čas na serveri)."""
import sys
from datetime import UTC, datetime

import pytest

import app.timeutil as tu
from app.models import Order
from app.services import settings as settings_svc
from app.services import timing
from app.timeutil import TZ
from tests.test_cloud import bridge, cloud, cloud_db, cloud_url, local, web_order  # noqa: F401 – fixtures
from tests.test_pult import order_in
from tests.test_web import NODE, run_node

FRIDAY = "2026-11-20"  # piatok
ORIG_UTC, ORIG_LOCAL = tu.now_utc, tu.now_local


def at(hhmm: str, day: str = FRIDAY, second: int = 0) -> datetime:
    return datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M").replace(second=second, tzinfo=TZ)


@pytest.fixture
def clock(monkeypatch):
    """clock(dt) – nastaví „teraz“ pre aplikáciu aj testy (všetky moduly, ktoré si now_* importovali)."""
    def set_(local_dt: datetime):
        loc = lambda: local_dt  # noqa: E731
        utc = lambda: local_dt.astimezone(UTC).replace(tzinfo=None)  # noqa: E731
        for name, mod in list(sys.modules.items()):
            if name.startswith(("app", "tests")) and mod is not None:
                for attr, orig, new in (("now_local", ORIG_LOCAL, loc), ("now_utc", ORIG_UTC, utc)):
                    current = getattr(mod, attr, None)
                    if current is not None and current in (orig, getattr(set_, attr, None)):
                        monkeypatch.setattr(mod, attr, new)
        set_.now_local, set_.now_utc = loc, utc
    return set_


def hours(**days) -> dict:
    """Predvolene každý deň 11:00–23:00 bez poslednej objednávky; days prepíše konkrétne dni."""
    h = {d: {"open": "11:00", "close": "23:00", "last": "", "closed": False} for d, _ in settings_svc.DAYS}
    for d, v in days.items():
        h[d] = {**h[d], **v}
    return h


# ---------- pravidlo ----------

H = hours(pi={"last": "22:45"}, so={"open": "17:00", "close": "01:00", "last": "00:30"},
          ne={"last": "23:00"}, po={"closed": True, "last": "20:00"})


@pytest.mark.parametrize("when,ok", [
    (at("22:44"), True),
    (at("22:45"), True),
    (at("22:45", second=59), True),            # celá minúta 22:45 ešte platí
    (at("22:46"), False),
    (at("22:59"), False),                      # ešte otvorené, ale po poslednej objednávke
    (at("10:59"), False),
    (at("11:00"), True),
    (at("23:00", "2026-11-19"), True),         # štvrtok bez „last“ = do zatvorenia vrátane
    (at("23:01", "2026-11-19"), False),
    (at("23:50", "2026-11-21"), True),         # sobota do 01:00, posledná 00:30 (už v nedeľu)
    (at("00:30", "2026-11-22"), True),
    (at("00:31", "2026-11-22"), False),
    (at("12:00", "2026-11-23"), False),        # pondelok zatvorené (aj keď má „last“)
])
def test_accepting_at(when, ok):
    assert timing.accepting_at(H, when) is ok


def test_last_order_after_close_is_capped():
    h = hours(pi={"last": "23:30"})            # neplatné (po zatvorení) – nikdy nepredĺži otváracie hodiny
    assert timing.accepting_at(h, at("23:00")) and not timing.accepting_at(h, at("23:01"))


# ---------- admin ----------

def form_for(h: dict, **extra) -> dict:
    from tests.test_menu_admin import _settings_form
    data = _settings_form(**extra)
    for d, v in h.items():
        for k in ("open", "close", "last"):
            data[f"otvaracie_hodiny.{d}.{k}"] = v[k]
    return data


def test_admin_saves_last_order(client, seeded):
    r = client.post("/admin/nastavenia", data=form_for(hours(pi={"last": "22:45"})), follow_redirects=False)
    assert r.status_code == 303
    h = settings_svc.get(seeded, "otvaracie_hodiny")
    assert h["pi"]["last"] == "22:45" and h["so"]["last"] == ""
    page = client.get("/admin/nastavenia").text
    assert "Posledná objednávka (web)" in page and 'name="otvaracie_hodiny.pi.last" value="22:45"' in page


@pytest.mark.parametrize("last,msg", [("10:00", "po otvorení"), ("23:30", "najneskôr pri zatvorení"),
                                      ("11:00", "po otvorení"), ("25:00", "HH:MM")])
def test_admin_validates_last_order(client, last, msg):
    r = client.post("/admin/nastavenia", data=form_for(hours(pi={"last": last})))
    assert r.status_code == 422 and msg in r.text


def test_admin_last_order_after_midnight(client, seeded):
    r = client.post("/admin/nastavenia", data=form_for(hours(so={"open": "17:00", "close": "01:00", "last": "00:30"})),
                    follow_redirects=False)
    assert r.status_code == 303
    assert settings_svc.get(seeded, "otvaracie_hodiny")["so"]["last"] == "00:30"


# ---------- cloud: rozhoduje čas prijatia na serveri ----------

@pytest.fixture
def friday(local, clock):
    settings_svc.set_value(local, "otvaracie_hodiny", hours(pi={"last": "22:45"}))
    local.commit()
    clock(at("20:00"))
    return clock


def test_cloud_accepts_until_last_order_inclusive(cloud, local, bridge, friday):
    run, _ = bridge
    friday(at("22:45", second=59))
    run()
    assert cloud.get("/api/stav").json()["accepting"] is True
    r = cloud.post("/api/objednavky", json=web_order(local))
    assert r.status_code == 200, r.text
    friday(at("22:46"))
    run()
    st = cloud.get("/api/stav").json()
    assert st["accepting"] is False and st["reason"] == "po_poslednej"
    assert "posledná objednávka o 22:45" in st["message"] and "+421 904 877 087" in st["message"]
    r = cloud.post("/api/objednavky", json=web_order(local))
    assert r.status_code == 503 and "posledná objednávka o 22:45" in r.json()["errors"][0]


def test_after_close_message_is_closed(cloud, local, bridge, friday):
    run, _ = bridge
    friday(at("23:10"))
    run()
    assert cloud.get("/api/stav").json()["reason"] == "zatvorene"


def test_timed_order_sent_before_last_may_be_until_close(cloud, local, bridge, friday):
    run, _ = bridge
    friday(at("22:30"))                                    # osobný odber: odhad 18 min → najskôr 22:50
    run()
    r = cloud.post("/api/objednavky", json=web_order(local, type="osobny_odber", requested_time="22:55"))
    assert r.status_code == 200, r.text                    # zvolený čas po poslednej objednávke, pred zatvorením
    r = cloud.post("/api/objednavky", json=web_order(local, type="osobny_odber", requested_time="23:15"))
    assert r.status_code == 422 and "mimo otváracích hodín" in r.json()["errors"][0]


def test_timed_order_sent_after_last_rejected(cloud, local, bridge, friday):
    run, _ = bridge
    friday(at("22:50"))
    run()
    r = cloud.post("/api/objednavky", json=web_order(local, requested_time="22:58"))
    assert r.status_code == 503


def test_pult_not_limited(client, local, friday):
    friday(at("22:58"))
    r = client.post("/pult/api/objednavky", json=order_in(local, None, type="osobny_odber").model_dump())
    assert r.status_code == 200
    assert local.get(Order, r.json()["id"]).status == "prijata"


def test_last_order_synced_to_cloud(cloud, local, bridge, friday):
    run, _ = bridge
    run()
    assert cloud.get("/api/menu").json()["settings"]["otvaracie_hodiny"]["pi"]["last"] == "22:45"


# ---------- web (JS) = Python ----------

JS = r"""
import { readFileSync } from "node:fs";
import { acceptingAt, timeSlots, todayHours } from "./timing.js";
const { hours, checks } = JSON.parse(readFileSync(0, "utf-8"));
console.log(JSON.stringify({
  ok: checks.map(([d, m]) => acceptingAt(hours, d, m)),
  slotsBefore: timeSlots(hours, { dayIdx: 4, minutes: 22 * 60 + 40 }, 0),
  slotsAfter: timeSlots(hours, { dayIdx: 4, minutes: 22 * 60 + 46 }, 0),
  text: todayHours(hours, 4),
}));
"""


def test_js_matches_python():
    if NODE is None:
        pytest.skip("Node.js nie je nainštalovaný")
    moments = [at("22:44"), at("22:45"), at("22:46"), at("10:59"), at("11:00"), at("23:00", "2026-11-19"),
               at("23:01", "2026-11-19"), at("23:50", "2026-11-21"), at("00:30", "2026-11-22"),
               at("00:31", "2026-11-22"), at("12:00", "2026-11-23")]
    js = run_node(JS, {"hours": H, "checks": [[m.weekday(), m.hour * 60 + m.minute] for m in moments]})
    assert js["ok"] == [timing.accepting_at(H, m) for m in moments]
    assert js["slotsBefore"] == ["22:45"]                    # na čas do zatvorenia (23:00 už nie)
    assert js["slotsAfter"] == []                            # po poslednej objednávke ani na čas
    assert js["text"] == "Dnes 11:00 – 23:00 · posledná objednávka 22:45"
