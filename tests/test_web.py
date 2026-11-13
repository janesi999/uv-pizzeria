"""Statický web (Etapa 6): export menu a zhoda výpočtu ceny/času v JS s Pythonom.

JS súbory web/js/pricing.js a timing.js sú kópie pravidiel z Pythonu. Tento test ich spustí
cez Node na rovnakých dátach a porovná výsledky – ak niekto zmení pravidlá len na jednom mieste,
test zlyhá.
"""
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from app import export_web
from app.models import DeliveryZone, Extra, Pizza, Surcharge
from app.schemas import ItemIn
from app.services import settings as settings_svc
from app.services import timing
from app.services.pricing import Catalog, PricingError, price_item, price_order
from app.timeutil import TZ

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node.js nie je nainštalovaný")


def run_node(script: str, data: dict) -> dict:
    r = subprocess.run([NODE, "--input-type=module", "-e", script], input=json.dumps(data),
                       capture_output=True, text=True, cwd=WEB / "js", timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.fixture
def shop(seeded):
    db = seeded
    db.add_all([
        DeliveryZone(name="Centrum", fee_cents=150, min_order_cents=1500, delivery_minutes=20),
        DeliveryZone(name="Zatvorená", fee_cents=0, min_order_cents=0, delivery_minutes=5, active=False),
    ])
    db.query(Pizza).filter_by(number=30).one().available = False
    db.query(Extra).filter_by(name="Ananás").one().available = False
    db.commit()
    return db


def ids(db):
    p = {x.number: x.id for x in db.query(Pizza).all()}
    e = {x.name: x.id for x in db.query(Extra).all()}
    cream_pizza = db.query(Pizza).filter_by(base="smotanovy").first()
    return p, e, cream_pizza.id


def cases(db) -> list[dict]:
    p, e, cream = ids(db)
    std = [e["Šunka"], e["Kukurica"], e["Brokolica"], e["Artičoky"]]
    premium = next(x.id for x in db.query(Extra).filter_by(category="premium"))
    dressing = next(x.id for x in db.query(Extra).filter_by(category="dressing"))
    return [
        {"pizza_id": p[1]},
        {"pizza_id": p[1], "qty": 3},
        {"pizza_id": p[3], "extra_ids": [e["Kečup"], e["Šunka"]], "surcharge_codes": ["plnene_kraje"]},
        {"pizza_id": p[1], "half_pizza_id": p[2], "qty": 2},
        {"pizza_id": p[1], "half_pizza_id": p[28]},                                   # rôzne ceny → drahšia
        {"pizza_id": p[1], "half_pizza_id": p[1]},                                    # chyba
        {"pizza_id": p[21], "extra_ids": std},                                        # UV: 3 najdrahšie v cene
        {"pizza_id": p[21], "extra_ids": std[:2] + [premium, dressing]},
        {"pizza_id": p[21], "extra_ids": [e["Šunka"], e["Šunka"], e["Šunka"], e["Šunka"]]},
        {"pizza_id": p[1], "half_pizza_id": p[21], "extra_ids": std},                 # UV ako polovica
        {"pizza_id": p[1], "surcharge_codes": ["smotanovy_zaklad"]},
        {"pizza_id": cream, "surcharge_codes": ["smotanovy_zaklad"]},                 # chyba
        {"pizza_id": cream, "half_pizza_id": p[1], "surcharge_codes": ["smotanovy_zaklad"]},
        {"pizza_id": p[1], "surcharge_codes": ["spalda", "bezlepkove"]},              # chyba
        {"pizza_id": p[1], "surcharge_codes": ["spalda", "spalda", "plnene_kraje"]},  # duplikát
        {"pizza_id": p[1], "surcharge_codes": ["pol_na_pol"]},                        # chyba
        {"pizza_id": p[1], "surcharge_codes": ["neexistuje"]},                        # chyba
        {"pizza_id": p[9], "folded": True},
        {"pizza_id": p[1], "folded": True},                                           # chyba
        {"pizza_id": p[9], "half_pizza_id": p[1], "folded": True},                    # chyba
        {"pizza_id": p[30]},                                                          # vypredaná
        {"pizza_id": p[1], "half_pizza_id": p[30]},                                   # vypredaná polovica
        {"pizza_id": p[1], "extra_ids": [e["Ananás"]]},                               # vypredaná príloha
        {"pizza_id": p[1], "extra_ids": [99999]},                                     # chyba
        {"pizza_id": 99999},                                                          # chyba
        {"pizza_id": p[1], "note": "  bez cibule  "},
        # odobratie / výmena surovín
        {"pizza_id": p[3], "removals": [{"ingredient": "kukurica"}]},
        {"pizza_id": p[3], "removals": [{"ingredient": "Kukurica", "replacement_id": e["Brokolica"]},
                                        {"ingredient": "šunka", "replacement_id": e["Kukurica"]}]},
        {"pizza_id": p[3], "removals": [{"ingredient": "  syr "}]},                    # medzery, veľké písmená
        {"pizza_id": p[3], "removals": [{"ingredient": "cibuľa"}]},                    # chyba: nie je v zložení
        {"pizza_id": p[3], "removals": [{"ingredient": "šunka"}, {"ingredient": "Šunka"}]},  # chyba: dvakrát
        {"pizza_id": p[3], "removals": [{"ingredient": "šunka", "replacement_id": premium}]},   # chyba: prémiová
        {"pizza_id": p[3], "removals": [{"ingredient": "šunka", "replacement_id": dressing}]},  # chyba: dresing
        {"pizza_id": p[3], "removals": [{"ingredient": "šunka", "replacement_id": e["Ananás"]}]},  # vypredaná
        {"pizza_id": p[3], "removals": [{"ingredient": "šunka", "replacement_id": e["Šunka"]}]},   # rovnaká
        {"pizza_id": p[3], "removals": [{"ingredient": "šunka", "replacement_id": 99999}]},
        {"pizza_id": p[21], "extra_ids": std, "removals": [{"ingredient": "syr", "replacement_id": e["Šunka"]}]},
        {"pizza_id": p[21], "removals": [{"ingredient": "3 prílohy podľa vlastného výberu"}]},  # nie je surovina
        {"pizza_id": p[1], "half_pizza_id": p[2], "removals": [{"ingredient": "jalapeño"}]},   # z druhej polovice
    ]


def py_item(db, case):
    try:
        it = price_item(Catalog(db), ItemIn(**case))
    except PricingError as e:
        return {"error": str(e)}
    return {"base": it.base_cents, "unit": it.unit_total_cents, "line": it.line_total_cents, "title": it.title,
            "note": it.note, "mods": [[m.kind, m.code, m.name, m.price_cents, m.included, m.replacement] for m in it.mods]}


JS_ITEMS = """
import { makeCatalog, priceItem, priceOrder } from "./pricing.js";
let input = ""; for await (const c of process.stdin) input += c;
const { menu, cases, orders } = JSON.parse(input);
const cat = makeCatalog(menu);
const items = cases.map((c) => {
  try {
    const it = priceItem(cat, c);
    return { base: it.base_cents, unit: it.unit_total_cents, line: it.line_total_cents, title: it.title, note: it.note,
             mods: it.mods.map((m) => [m.kind, m.code, m.name, m.price_cents, m.included, m.replacement]) };
  } catch (e) { return { error: e.message }; }
});
const ords = orders.map(([its, type, zone]) => {
  try { const o = priceOrder(cat, its, type, zone);
        return { subtotal: o.subtotal_cents, fee: o.delivery_fee_cents, total: o.total_cents, warnings: o.warnings }; }
  catch (e) { return { error: e.message }; }
});
console.log(JSON.stringify({ items, orders: ords }));
"""


@needs_node
def test_js_pricing_matches_python(shop):
    menu = export_web.build(shop)
    cs = cases(shop)
    p, _, _ = ids(shop)
    zone = shop.query(DeliveryZone).filter_by(name="Centrum").one()
    inactive = shop.query(DeliveryZone).filter_by(name="Zatvorená").one()
    one, many = [{"pizza_id": p[1]}], [{"pizza_id": p[1], "qty": 2}]
    orders = [[one, "rozvoz", zone.id], [many, "rozvoz", zone.id], [one, "osobny_odber", zone.id],
              [one, "rozvoz", None], [one, "rozvoz", inactive.id], [[], "rozvoz", zone.id]]

    js = run_node(JS_ITEMS, {"menu": menu, "cases": cs, "orders": orders})

    for case, js_res in zip(cs, js["items"]):
        assert js_res == py_item(shop, case), case
    for (its, typ, zid), js_res in zip(orders, js["orders"]):
        try:
            o = price_order(shop, [ItemIn(**i) for i in its], typ, zid)
            py = {"subtotal": o.subtotal_cents, "fee": o.delivery_fee_cents, "total": o.total_cents, "warnings": o.warnings}
        except PricingError as e:
            py = {"error": str(e)}
        assert js_res == py, (its, typ, zid)
    # test naozaj pokrýva chyby aj úspešné prípady
    assert sum("error" in r for r in js["items"]) >= 10 and sum("error" not in r for r in js["items"]) >= 10


JS_PHONE = """
import { normalizePhone, isValidPhone } from "./pricing.js";
let input = ""; for await (const c of process.stdin) input += c;
console.log(JSON.stringify(JSON.parse(input).map((p) => [normalizePhone(p), isValidPhone(normalizePhone(p))])));
"""


@needs_node
def test_js_phone_matches_python():
    from app.services.orders import is_valid_phone, normalize_phone
    raw = ["0904 877 087", "+421 904 877 087", "00421904877087", "904877087", "+420 777 123 456", "12", "",
           "0904-877-087", "(0904) 877 087", "421904877087"]
    js = run_node(JS_PHONE, raw)
    assert js == [[normalize_phone(r), is_valid_phone(normalize_phone(r))] for r in raw]


JS_TIMING = """
import { isOpenAt, estimate, timeSlots } from "./timing.js";
let input = ""; for await (const c of process.stdin) input += c;
const { hours, checks, settings, est_cases, slot_now } = JSON.parse(input);
console.log(JSON.stringify({
  open: checks.map(([d, m]) => isOpenAt(hours, d, m)),
  est: est_cases.map(([t, z, n]) => estimate(settings, t, z, n).minutes),
  slots: timeSlots(hours, slot_now, 30),
}));
"""


@needs_node
def test_js_timing_matches_python(seeded):
    hours = {"po": {"open": "11:00", "close": "22:00", "closed": False},
             "ut": {"open": "11:00", "close": "22:00", "closed": True},
             "pi": {"open": "17:00", "close": "01:00", "closed": False}}
    moments = ["2026-11-16 10:59", "2026-11-16 11:00", "2026-11-16 21:59", "2026-11-16 22:00", "2026-11-17 12:00",
               "2026-11-20 23:30", "2026-11-21 00:30", "2026-11-21 01:00", "2026-11-18 12:00", "2026-11-22 00:10"]
    dts = [datetime.strptime(m, "%Y-%m-%d %H:%M").replace(tzinfo=TZ) for m in moments]
    checks = [[d.weekday(), d.hour * 60 + d.minute] for d in dts]

    s = settings_svc.get_all(seeded)
    est_cases = [["osobny_odber", None, 1], ["rozvoz", 20, 2], ["rozvoz", 20, 9], ["osobny_odber", 30, 5]]
    js = run_node(JS_TIMING, {"hours": hours, "checks": checks, "settings": s, "est_cases": est_cases,
                              "slot_now": {"dayIdx": 0, "minutes": 20 * 60 + 7}})

    assert js["open"] == [timing.is_open_at(hours, d) for d in dts]
    assert js["est"] == [timing.estimate(seeded, t, z, n).minutes for t, z, n in est_cases]  # prázdna kuchyňa
    # pondelok 20:07 + 30 min → od 20:45 po 15 min do zatvorenia 22:00
    assert js["slots"] == ["20:45", "21:00", "21:15", "21:30", "21:45"]


# ---------- export ----------

def test_export_contains_only_public_data(shop):
    data = export_web.build(shop)
    assert set(data["settings"]) == set(export_web.PUBLIC_SETTINGS)
    assert "heartbeat_timeout_s" not in data["settings"] and "prijimame_web_objednavky" not in data["settings"]
    assert [z["name"] for z in data["delivery_zones"]] == ["Centrum"]       # neaktívne zóny nie
    assert len(data["pizzas"]) == 31 and data["allergens"]["1"]
    assert set(data) == {"pizzas", "extras", "surcharges", "delivery_zones", "allergens", "settings", "generated_at"}
    text = json.dumps(data)
    for secret in ("pin_hash", "secret_key", "SECRET_KEY", "last_address", "customers"):
        assert secret not in text


def test_export_cli_writes_file(shop, tmp_path, monkeypatch):
    import app.db
    from sqlalchemy.orm import sessionmaker
    monkeypatch.setattr(app.db, "SessionLocal", sessionmaker(bind=shop.get_bind()))
    out = tmp_path / "menu.json"
    monkeypatch.setattr("sys.argv", ["export_web", "--out", str(out)])
    export_web.main()
    assert json.loads(out.read_text(encoding="utf-8"))["pizzas"][0]["name"] == "Margherita"


def test_api_menu_same_shape_as_export(client, shop):
    api = client.get("/api/menu").json()
    exp = export_web.build(shop)
    assert {k: v for k, v in exp.items() if k != "generated_at"} == api


# ---------- statické súbory webu ----------

def test_committed_web_files():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert "TESTOVACIA VERZIA – objednávky sa neodosielajú" in html
    assert 'src="js/app.js"' in html and "alpinejs@3." in html and "cdn.tailwindcss.com/3." in html
    assert 'name="robots" content="noindex"' in html
    assert 'export const CLOUD_API = "";' in (WEB / "js" / "config.js").read_text(encoding="utf-8")
    menu = json.loads((WEB / "menu.json").read_text(encoding="utf-8"))
    assert len(menu["pizzas"]) >= 31 and "settings" in menu
    for icon in ("icon-192.png", "apple-touch-icon.png"):
        assert (WEB / icon).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


@needs_node
def test_web_js_syntax():
    for f in (WEB / "js").glob("*.js"):
        r = subprocess.run([NODE, "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, (f.name, r.stderr)


# ---------- logika stránky (Alpine komponent bez prehliadača) ----------

JS_COMPONENT = r"""
import { readFileSync } from "node:fs";
let factory;
const store = {};
globalThis.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } };
globalThis.window = { Alpine: { data: (name, f) => { factory = f; } }, scrollTo() {} };
globalThis.location = { hostname: "uv-pizzeria.github.io", search: "", protocol: "https:" };  // GitHub Pages → demo
globalThis.document = { addEventListener: (ev, fn) => ev === "alpine:init" && fn(), querySelector: () => null };
const menu = JSON.parse(readFileSync(0, "utf-8"));
globalThis.fetch = async () => ({ ok: true, json: async () => menu });
await import("./app.js");

const c = factory();
c.$watch = () => {}; c.$nextTick = (f) => f();
await c.init();
const out = {};
const pizza = (n) => menu.pizzas.find((p) => p.number === n);
const extra = (name) => menu.extras.find((e) => e.name === name);

// UV Pizza so 4 prílohami: 3 v cene
c.openEditor(pizza(21));
["Šunka", "Kukurica", "Brokolica", "Artičoky"].forEach((n) => c.toggleExtra(extra(n).id));
out.uvIncluded = ["Šunka", "Kukurica", "Brokolica", "Artičoky"].map((n) => c.includedInfo(extra(n).id));
out.uvLine = c.draft.line_total_cents;
c.saveEditor();

// pol na pol + smotanový základ, potom zmena polovice na smotanovú → chyba sa ukáže, uložiť nejde
c.openEditor(pizza(1));
c.setHalf(String(pizza(2).id));
c.toggleCode("smotanovy_zaklad");
out.halfOk = c.draft.ok;
c.setDough("spalda"); c.setDough("bezlepkove");
out.dough = c.editor.item.surcharge_codes.filter((x) => x === "spalda" || x === "bezlepkove");
c.editor.item.qty = 2;
c.saveEditor();
out.count = c.cartCount;

// vypredaná pizza sa nedá otvoriť
const sold = menu.pizzas.find((p) => !p.available);
if (sold) { c.editor.open = false; c.openEditor(sold); out.soldOpened = c.editor.open; }

// prázdny formulár → chyby; vyplnený → výsledok
c.submit();
out.errorsEmpty = Object.keys(c.errors).sort();
Object.assign(c.form, { name: "Jana", phone: "0904 111 222", consent: true, type: "osobny_odber" });
out.errorsFilled = Object.keys(c.errors);
c.submit();
out.payload = c.result && c.result.payload;
out.total = c.result && c.result.total;
out.saved = JSON.parse(store["uv-web-v1"] || "null");
c.persist();
out.savedAfter = JSON.parse(store["uv-web-v1"]).cart.length;
c.newOrder();
out.afterNew = c.cart.length;
console.log(JSON.stringify(out));
process.exit(0);
"""


@needs_node
def test_shop_component_flow(shop):
    menu = export_web.build(shop)
    js = run_node(JS_COMPONENT, menu)
    p, e, _ = ids(shop)
    uv = py_item(shop, {"pizza_id": p[21], "extra_ids": [e["Šunka"], e["Kukurica"], e["Brokolica"], e["Artičoky"]]})
    assert js["uvIncluded"] == [m[4] for m in uv["mods"]] and js["uvIncluded"].count(True) == 3
    assert js["uvLine"] == uv["line"]
    assert js["halfOk"] is True and js["dough"] == ["bezlepkove"]  # cesto sa prepína, nikdy nie obe
    assert js["count"] == 3
    assert js.get("soldOpened") is False
    assert js["errorsEmpty"] == ["consent", "name", "phone"]
    assert js["errorsFilled"] == []
    payload = js["payload"]
    assert payload["source"] == "web" and payload["phone"] == "+421904111222" and payload["type"] == "osobny_odber"
    assert len(payload["items"]) == 2 and "key" not in payload["items"][0]
    # tvar objednávky prejde validáciou servera a cena sa zhoduje
    from app.schemas import OrderIn
    data = OrderIn(**payload)
    o = price_order(shop, data.items, data.type, data.zone_id)
    assert js["total"] == o.total_cents
    assert js["savedAfter"] == 2 and js["afterNew"] == 0


JS_CONFIG = r"""
import { readFileSync } from "node:fs";
globalThis.location = { hostname: "localhost", search: "", protocol: "http:" };
const { resolveConfig, CLOUD_API } = await import("./config.js");
const cases = JSON.parse(readFileSync(0, "utf-8"));
console.log(JSON.stringify({
  committed: CLOUD_API,
  out: cases.map(([hostname, search, cloudApi]) => {
    const c = resolveConfig({ hostname, search, protocol: hostname.endsWith(".io") ? "https:" : "http:" },
                            cloudApi ?? CLOUD_API);
    return [c.demo, c.apiBase, c.menuUrl];
  }),
}));
"""

DEMO = [True, None, "menu.json"]


@needs_node
def test_web_config_modes():
    cases = [
        ["uv-pizzeria.github.io", "", None],                                    # GitHub Pages
        ["uv-pizzeria.github.io", "?api=https://utocnik.example", None],        # podvrhnutý odkaz
        ["www.uvpizzeria.sk", "?api=https://api.uvpizzeria.sk", None],          # ani na doméne
        ["8.8.8.8", "", None],                                                  # cudzia verejná IP
        ["192.168.1.20.utocnik.example", "", None],                             # nie je domáca sieť
        ["localhost", "", None],                                                # lokálny test
        ["192.168.1.20", "", None],                                             # mobil v domácej sieti
        ["localhost", "?api=http://127.0.0.1:9100", None],                      # iný lokálny cloud
        ["localhost", "?demo", None],
        ["www.uvpizzeria.sk", "", "https://api.uvpizzeria.sk/"],                # Etapa 9: nastavené
        ["www.uvpizzeria.sk", "?demo", "https://api.uvpizzeria.sk"],
    ]
    js = run_node(JS_CONFIG, cases)
    assert js["out"] == [
        DEMO, DEMO, DEMO, DEMO, DEMO,
        [False, "http://localhost:9000", "http://localhost:9000/api/menu"],
        [False, "http://192.168.1.20:9000", "http://192.168.1.20:9000/api/menu"],
        [False, "http://127.0.0.1:9100", "http://127.0.0.1:9100/api/menu"],
        DEMO,
        [False, "https://api.uvpizzeria.sk", "https://api.uvpizzeria.sk/api/menu"],
        DEMO,
    ]


@needs_node
def test_published_web_stays_demo_until_cloud_is_deployed():
    """Poistka: verejný web (GitHub Pages) musí byť v demo režime, kým cloud nie je nasadený (Etapa 9).

    Keď sa cloud nasadí a CLOUD_API sa v web/js/config.js vyplní, tento test sa vedome upraví.
    """
    js = run_node(JS_CONFIG, [["uv-pizzeria.github.io", "", None]])
    assert js["committed"] == "", "web/js/config.js: CLOUD_API musí ostať prázdne, kým cloud nebeží"
    assert js["out"] == [DEMO]


JS_LIVE = r"""
import { readFileSync } from "node:fs";
let factory;
const store = {};
const input = JSON.parse(readFileSync(0, "utf-8"));
const menu = input.menu;
let stav = { accepting: true, reason: "online", message: "", phone: "+421 904 877 087", queue_pizzas: 8 };
const calls = [];
globalThis.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } };
globalThis.window = { Alpine: { data: (n, f) => { factory = f; } }, scrollTo() {} };
globalThis.document = { addEventListener: (ev, fn) => ev === "alpine:init" && fn(), querySelector: () => null };
globalThis.location = { hostname: "localhost", search: "", protocol: "http:" };
const resp = (status, body) => ({ ok: status < 400, status, json: async () => body });
globalThis.fetch = async (url, opts = {}) => {
  calls.push([opts.method || "GET", url, opts.body ? JSON.parse(opts.body) : null]);
  if (url.endsWith("/api/menu")) return resp(200, menu);
  if (url.endsWith("/api/stav")) return resp(200, stav);
  if (url.endsWith("/api/objednavky") && opts.method === "POST")
    return stav.accepting ? resp(200, { ok: true, id: "abc", token: "tok", total_cents: 1750 })
                          : resp(503, { ok: false, errors: [stav.message] });
  if (url.includes("/api/objednavky/abc?t=tok")) return resp(200, { status: "prijata", daily_number: 7, estimated_time: "18:40" });
  return resp(404, {});
};
globalThis.setTimeout = (f) => 0;  // sledovanie stavu neopakovať v teste
await import("./app.js");
const c = factory();
c.$watch = () => {}; c.$nextTick = (f) => f();
await c.init();
const out = { menuFromApi: calls[0][1], queueInEstimate: c.est.minutes };
const p1 = menu.pizzas.find((p) => p.number === 1);
c.openEditor(p1); c.editor.item.qty = 2; c.saveEditor();
Object.assign(c.form, { name: "Jana", phone: "0904111222", consent: true, type: "osobny_odber" });
await c.send();
out.posted = calls.find((x) => x[0] === "POST")[2];
await new Promise((r) => setImmediate(r));
out.track = c.trackView;
out.cartAfter = c.cart.length;
out.savedTrack = JSON.parse(store["uv-web-v1"]).track.id;
// pizzeria offline → objednávať sa nedá, ukáže sa telefón
stav = { accepting: false, reason: "offline", message: "Momentálne prijímame objednávky len telefonicky: +421 904 877 087", phone: "", queue_pizzas: 0 };
await c.refreshStatus();
out.enabledOffline = c.orderingEnabled;
out.closedMessage = c.closedMessage;
c.openEditor(p1); c.saveEditor();
await c.send();
out.serverErrors = c.serverErrors;
console.log(JSON.stringify(out));
process.exit(0);
"""


@needs_node
def test_web_live_mode_flow(shop):
    menu = export_web.build(shop)
    js = run_node(JS_LIVE, {"menu": menu})
    assert js["menuFromApi"] == "http://localhost:9000/api/menu"
    s = menu["settings"]
    # 8 pízz v kuchyni (z /api/stav) + 1 nová → 3 várky po 4
    assert js["queueInEstimate"] == s["zakladna_priprava_min"] + 3 * s["cas_pecenia_min"] + s["manualne_navysenie_min"]
    assert js["posted"]["consent"] is True and js["posted"]["source"] == "web" and js["posted"]["items"][0]["qty"] == 2
    assert js["track"]["title"] == "Prijatá" and "#7" in js["track"]["text"] and "18:40" in js["track"]["text"]
    assert js["cartAfter"] == 0 and js["savedTrack"] == "abc"
    assert js["enabledOffline"] is False and "len telefonicky" in js["closedMessage"]
    assert js["serverErrors"] == ["Momentálne prijímame objednávky len telefonicky: +421 904 877 087"]
