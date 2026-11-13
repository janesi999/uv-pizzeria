"""SPEC 5: odobratie a výmena surovín – bez príplatku, len štandardnou prílohou, mimo príloh v cene."""
import pytest

from app.models import DeliveryZone, Extra, Order, OrderItemMod, Pizza
from app.schemas import ItemIn
from app.services import orders as svc
from app.services.menu import menu_payload
from app.services.pricing import Catalog, PricingError, ingredient_list, price_item
from tests.test_cloud import bridge, cloud, cloud_db, cloud_url, local  # noqa: F401 – fixtures
from tests.test_pult import order_in, payload
from tests.test_web import shop  # noqa: F401 – fixture


def pz(db, n) -> Pizza:
    return db.query(Pizza).filter_by(number=n).one()


def ex(db, name) -> Extra:
    return db.query(Extra).filter_by(name=name).one()


def price(db, **kw):
    return price_item(Catalog(db), ItemIn(**kw))


def removals(item):
    return [(m.name, m.replacement, m.price_cents) for m in item.mods if m.kind == "removal"]


@pytest.fixture
def zone(seeded):
    z = DeliveryZone(name="Centrum", fee_cents=150, min_order_cents=0, delivery_minutes=20)
    seeded.add(z)
    seeded.commit()
    return z


# ---------- zoznam surovín ----------

def test_ingredient_list():
    assert ingredient_list("paradajkový základ, syr, šunka, kukurica") == ["paradajkový základ", "syr", "šunka", "kukurica"]
    assert ingredient_list("paradajkový základ, syr, 3 prílohy podľa vlastného výberu") == ["paradajkový základ", "syr"]
    assert ingredient_list(" a ,, b ") == ["a", "b"] and ingredient_list(None) == []


def test_menu_exposes_ingredient_list(seeded):
    menu = {p["number"]: p for p in menu_payload(seeded)["pizzas"]}
    assert menu[3]["ingredient_list"] == ["paradajkový základ", "syr", "šunka", "kukurica"]
    assert menu[21]["ingredient_list"] == ["paradajkový základ", "syr"]


# ---------- cena a pravidlá ----------

def test_removal_does_not_change_price(seeded):
    plain = price(seeded, pizza_id=pz(seeded, 3).id)
    it = price(seeded, pizza_id=pz(seeded, 3).id, removals=[{"ingredient": "kukurica"}])
    assert it.unit_total_cents == plain.unit_total_cents == 800
    assert removals(it) == [("kukurica", None, 0)]
    assert it.mods[-1].label == "bez kukurica"


def test_swap_for_standard_extra_is_free_and_unlimited(seeded):
    std = [e for e in seeded.query(Extra).filter_by(category="standard", available=True)]
    pizza = pz(seeded, 3)
    swaps = [{"ingredient": ing, "replacement_id": std[i].id} for i, ing in enumerate(ingredient_list(pizza.ingredients))]
    it = price(seeded, pizza_id=pizza.id, removals=swaps)
    assert it.unit_total_cents == 800 and len(removals(it)) == 4  # všetky suroviny, bez limitu
    assert all(r[1] and r[2] == 0 for r in removals(it))
    assert it.mods[-1].label == f"kukurica → {std[3].name}"


@pytest.mark.parametrize("category", ["premium", "dressing"])
def test_premium_or_dressing_cannot_replace(seeded, category):
    e = seeded.query(Extra).filter_by(category=category).first()
    with pytest.raises(PricingError, match="len štandardnou prílohou"):
        price(seeded, pizza_id=pz(seeded, 3).id, removals=[{"ingredient": "šunka", "replacement_id": e.id}])


def test_removal_errors(seeded):
    p3 = pz(seeded, 3).id
    with pytest.raises(PricingError, match="nie je v zložení"):
        price(seeded, pizza_id=p3, removals=[{"ingredient": "cibuľa"}])
    with pytest.raises(PricingError, match="dvakrát"):
        price(seeded, pizza_id=p3, removals=[{"ingredient": "šunka"}, {"ingredient": "ŠUNKA"}])
    with pytest.raises(PricingError, match="rovnaká"):
        price(seeded, pizza_id=p3, removals=[{"ingredient": "šunka", "replacement_id": ex(seeded, "Šunka").id}])
    ex(seeded, "Brokolica").available = False
    with pytest.raises(PricingError, match="vypredaná"):
        price(seeded, pizza_id=p3, removals=[{"ingredient": "šunka", "replacement_id": ex(seeded, "Brokolica").id}])
    with pytest.raises(PricingError, match="nie je v zložení"):
        price(seeded, pizza_id=pz(seeded, 21).id, removals=[{"ingredient": "3 prílohy podľa vlastného výberu"}])


def test_case_and_spaces_normalized(seeded):
    it = price(seeded, pizza_id=pz(seeded, 3).id, removals=[{"ingredient": "  KUKURICA "}])
    assert removals(it) == [("kukurica", None, 0)]  # uloží sa názov zo zloženia


def test_replacement_not_counted_into_uv_included_extras(seeded):
    """UV Pizza: 3 prílohy v cene ostávajú pre pridané prílohy, náhrada ich neminie."""
    std = ["Šunka", "Kukurica", "Brokolica"]
    base = price(seeded, pizza_id=pz(seeded, 21).id, extra_ids=[ex(seeded, n).id for n in std])
    swapped = price(seeded, pizza_id=pz(seeded, 21).id, extra_ids=[ex(seeded, n).id for n in std],
                    removals=[{"ingredient": "syr", "replacement_id": ex(seeded, "Artičoky").id}])
    assert base.unit_total_cents == swapped.unit_total_cents == 800
    assert sum(m.included for m in swapped.mods) == 3


def test_half_and_half_uses_both_halves(seeded):
    it = price(seeded, pizza_id=pz(seeded, 1).id, half_pizza_id=pz(seeded, 2).id,
               removals=[{"ingredient": "jalapeño"}, {"ingredient": "syr"}])
    assert [r[0] for r in removals(it)] == ["jalapeño", "syr"]


# ---------- uloženie a zobrazenie ----------

def swap_items(db):
    return [{"pizza_id": pz(db, 3).id, "qty": 2,
             "removals": [{"ingredient": "kukurica"}, {"ingredient": "šunka", "replacement_id": ex(db, "Brokolica").id}]}]


def test_order_stores_removals(seeded, zone):
    o = svc.create_order(seeded, order_in(seeded, zone, items=swap_items(seeded)))
    rms = [m for m in o.items[0].mods if m.is_removal]
    assert [(m.name, m.replacement_name, m.code, m.price_cents, m.label) for m in rms] == [
        ("kukurica", None, "bez", 0, "bez kukurica"),
        ("šunka", "Brokolica", "nahrada", 0, "šunka → Brokolica"),
    ]
    assert o.total_cents == 2 * 800 + 150
    # názov náhrady je uložený (snímka) – premenovanie prílohy v admine objednávku nezmení
    ex(seeded, "Brokolica").name = "Brokolica čerstvá"
    seeded.commit()
    seeded.expire_all()
    assert seeded.query(OrderItemMod).filter_by(code="nahrada").one().label == "šunka → Brokolica"


def test_api_quote_and_rejection(client, seeded, zone):
    r = client.post("/pult/api/cena", json=payload(seeded, zone, items=swap_items(seeded))).json()
    assert r["total_cents"] == 1750
    assert [m["label"] for m in r["items"][0]["mods"]] == ["bez kukurica", "šunka → Brokolica"]
    premium = seeded.query(Extra).filter_by(category="premium").first()
    bad = [{"pizza_id": pz(seeded, 3).id, "removals": [{"ingredient": "šunka", "replacement_id": premium.id}]}]
    r = client.post("/pult/api/objednavky", json=payload(seeded, zone, items=bad))
    assert r.status_code == 422 and "len štandardnou prílohou" in r.json()["errors"][0]
    assert seeded.query(Order).count() == 0


def test_kitchen_packing_detail_show_removals(client, seeded, zone):
    oid = client.post("/pult/api/objednavky", json=payload(seeded, zone, items=swap_items(seeded))).json()["id"]
    board = client.get("/kuchyna/tabula").text
    assert '<span class="rm">bez kukurica</span>' in board and '<span class="rm">šunka → Brokolica</span>' in board
    pack = client.get(f"/pult/objednavka/{oid}/balenie").text
    assert pack.count('class="box-removals"') == 2  # 2 krabice, v každej
    assert "<li>bez kukurica</li>" in pack and "<li>šunka → Brokolica</li>" in pack
    assert "<li>kukurica</li>" not in pack           # nesmie sa tváriť ako pridaná príloha
    for page in (client.get(f"/pult/objednavka/{oid}").text, client.get("/pult/zoznam").text):
        assert '<span class="rm">bez kukurica</span>' in page and '<span class="rm">šunka → Brokolica</span>' in page


# ---------- web → cloud → pizzeria ----------

def test_removals_travel_from_cloud(cloud, local, bridge):
    from tests.test_cloud import web_order
    run, _ = bridge
    run()
    r = cloud.post("/api/objednavky", json=web_order(local, items=swap_items(local)))
    assert r.status_code == 200, r.text
    run()
    local.expire_all()
    o = local.get(Order, r.json()["id"])
    assert [m.label for m in o.items[0].mods if m.is_removal] == ["bez kukurica", "šunka → Brokolica"]
    premium = local.query(Extra).filter_by(category="premium").first()
    bad = [{"pizza_id": pz(local, 3).id, "qty": 2, "removals": [{"ingredient": "šunka", "replacement_id": premium.id}]}]
    r = cloud.post("/api/objednavky", json=web_order(local, items=bad))
    assert r.status_code == 422 and "len štandardnou prílohou" in r.json()["errors"][0]


# ---------- web: úprava pizze ----------

JS_EDITOR = r"""
import { readFileSync } from "node:fs";
let factory;
const store = {};
globalThis.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } };
globalThis.window = { Alpine: { data: (n, f) => { factory = f; } }, scrollTo() {} };
globalThis.document = { addEventListener: (ev, fn) => ev === "alpine:init" && fn(), querySelector: () => null };
globalThis.location = { hostname: "uv-pizzeria.github.io", search: "", protocol: "https:" };
const menu = JSON.parse(readFileSync(0, "utf-8"));
globalThis.fetch = async () => ({ ok: true, json: async () => menu });
await import("./app.js");
const c = factory(); c.$watch = () => {}; c.$nextTick = (f) => f();
await c.init();
const pizza = (n) => menu.pizzas.find((p) => p.number === n);
const out = {};
c.openEditor(pizza(3));
out.ingredients = c.edIngredients;
c.toggleRemoval("kukurica");
c.toggleRemoval("šunka");
c.setReplacement("šunka", String(menu.extras.find((e) => e.name === "Brokolica").id));
out.choicesHaveOnlyStandard = c.replacementChoices("šunka").every((e) => e.category === "standard");
out.choicesExcludeSame = !c.replacementChoices("šunka").some((e) => e.name === "Šunka");
out.price = c.draft.line_total_cents;
out.texts = c.draft.mods.map((m) => c.modText(m));
c.saveEditor();
// pol na pol: odobratie suroviny, ktorá v novej kombinácii nie je, sa zahodí
c.openEditor(pizza(2));
c.toggleRemoval("jalapeño");
c.setHalf(String(pizza(1).id));
out.keptAfterHalf = c.editor.item.removals.map((r) => r.ingredient);
c.setHalf("");
c.editor.item.pizza_id = pizza(1).id; c.setHalf(String(pizza(4).id));
out.droppedAfterHalf = c.editor.item.removals.map((r) => r.ingredient);
out.payloadRemovals = c.payload.items[0].removals;
console.log(JSON.stringify(out));
process.exit(0);
"""


def test_web_editor_removals(shop):
    from app import export_web
    from tests.test_web import needs_node, run_node, NODE
    if NODE is None:
        pytest.skip("Node.js nie je nainštalovaný")
    js = run_node(JS_EDITOR, export_web.build(shop))
    assert js["ingredients"] == ["paradajkový základ", "syr", "šunka", "kukurica"]
    assert js["choicesHaveOnlyStandard"] and js["choicesExcludeSame"]
    assert js["price"] == 800
    assert js["texts"] == ["BEZ KUKURICA", "ŠUNKA → BROKOLICA"]
    assert js["keptAfterHalf"] == ["jalapeño"] and js["droppedAfterHalf"] == []
    assert js["payloadRemovals"] == [{"ingredient": "kukurica", "replacement_id": None},
                                     {"ingredient": "šunka", "replacement_id": ex(shop, "Brokolica").id}]
