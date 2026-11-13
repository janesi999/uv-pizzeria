// Výpočet ceny na webe – PRESNÁ KÓPIA pravidiel z app/services/pricing.py.
// Zhodu s Pythonom kontroluje test tests/test_web.py (spúšťa tento súbor cez Node).
// Pri zmene pravidiel uprav OBE miesta, inak test zlyhá.
// V Etape 7 bude záväznú cenu počítať server; toto ostane ako okamžitý náhľad.

export const HALF_CODE = "pol_na_pol";
export const CREAM_CODE = "smotanovy_zaklad";
export const DOUGH_CODES = ["spalda", "bezlepkove"];
export const REMOVAL_KIND = "removal";

// „bez X“ / „X → Y“
export const removalLabel = (ingredient, replacement) => (replacement ? `${ingredient} → ${replacement}` : `bez ${ingredient}`);

export class PricingError extends Error {}

export function formatEur(cents) {
  if (cents == null) return "";
  const sign = cents < 0 ? "-" : "";
  const c = Math.abs(cents);
  return `${sign}${Math.floor(c / 100)},${String(c % 100).padStart(2, "0")} €`;
}

export function makeCatalog(menu) {
  const byId = (list) => new Map(list.map((x) => [x.id, x]));
  return {
    pizzas: byId(menu.pizzas),
    extras: byId(menu.extras),
    surcharges: new Map(menu.surcharges.map((s) => [s.code, s])),
    zones: byId(menu.delivery_zones),
  };
}

function pizzaOf(cat, pid) {
  const p = cat.pizzas.get(pid);
  if (!p) throw new PricingError("Neznáma pizza");
  if (!p.available) throw new PricingError(`Pizza ${p.number}. ${p.name} je vypredaná`);
  return p;
}

function surchargeOf(cat, code) {
  const s = cat.surcharges.get(code);
  if (!s) throw new PricingError(`Neznámy príplatok: ${code}`);
  if (!s.available) throw new PricingError(`${s.name} momentálne nie je dostupné`);
  return s;
}

const smod = (s) => ({ kind: "surcharge", ref_id: s.id, code: s.code, name: s.name, price_cents: s.price_cents, included: false, replacement: null });

// item: {pizza_id, half_pizza_id?, qty, extra_ids[], surcharge_codes[], folded, note, removals[{ingredient, replacement_id}]}
// Suroviny na odobratie berie z pizza.ingredient_list (vyrába ho server – app/services/pricing.py: ingredient_list).
export function priceItem(cat, item) {
  const pizza = pizzaOf(cat, item.pizza_id);
  let half = null;
  const mods = [];

  if (item.half_pizza_id != null) {
    half = pizzaOf(cat, item.half_pizza_id);
    if (half.id === pizza.id) throw new PricingError("Pol na pol musí byť z dvoch rôznych pízz");
    mods.push(smod(surchargeOf(cat, HALF_CODE)));
  }
  const halves = half ? [pizza, half] : [pizza];
  const base = Math.max(...halves.map((p) => p.price_cents));

  const codes = [...new Set(item.surcharge_codes || [])]; // bez duplikátov, zachová poradie
  if (codes.includes(HALF_CODE)) throw new PricingError("Pol na pol sa nastavuje výberom druhej pizze");
  if (DOUGH_CODES.every((c) => codes.includes(c))) throw new PricingError("Nedá sa zvoliť špaldové aj bezlepkové cesto naraz");
  if (codes.includes(CREAM_CODE) && !halves.some((p) => p.base === "paradajkovy"))
    throw new PricingError("Smotanový základ sa dá zvoliť len pri pizzi s paradajkovým základom");
  for (const code of codes) mods.push(smod(surchargeOf(cat, code)));

  if (item.folded && (half || !pizza.can_fold)) throw new PricingError(`${pizza.name} sa nedá pripraviť prekladaná`);

  const extras = (item.extra_ids || []).map((eid) => {
    const e = cat.extras.get(eid);
    if (!e) throw new PricingError("Neznáma príloha");
    if (!e.available) throw new PricingError(`Príloha ${e.name} je vypredaná`);
    return e;
  });

  // v cene je `included_extras` najdrahších štandardných príloh (UV Pizza: 3)
  const freeSlots = Math.max(...halves.map((p) => p.included_extras || 0));
  let freeIdx = [];
  if (freeSlots) {
    freeIdx = extras.map((e, i) => i).filter((i) => extras[i].category === "standard")
      .sort((a, b) => extras[b].price_cents - extras[a].price_cents) // stabilné triedenie ako v Pythone
      .slice(0, freeSlots);
  }
  extras.forEach((e, i) => mods.push({ kind: "extra", ref_id: e.id, code: e.category, name: e.name,
    price_cents: e.price_cents, included: freeIdx.includes(i), replacement: null }));

  // odobratie / výmena surovín – bez príplatku, mimo príloh v cene
  const allowed = [...new Set(halves.flatMap((p) => p.ingredient_list || []))];
  const byKey = new Map(allowed.map((a) => [a.toLowerCase(), a]));
  const seen = new Set();
  for (const r of item.removals || []) {
    const ing = (r.ingredient || "").trim();
    const name = byKey.get(ing.toLowerCase());
    if (name === undefined) throw new PricingError(`${ing} nie je v zložení pizze`);
    if (seen.has(name.toLowerCase())) throw new PricingError(`Surovina ${name} je odobratá dvakrát`);
    seen.add(name.toLowerCase());
    let repl = null;
    if (r.replacement_id != null) {
      repl = cat.extras.get(r.replacement_id);
      if (!repl) throw new PricingError("Neznáma príloha");
      if (!repl.available) throw new PricingError(`Príloha ${repl.name} je vypredaná`);
      if (repl.category !== "standard") throw new PricingError(`${repl.name} nemôže byť náhradou – nahradiť sa dá len štandardnou prílohou`);
      if (repl.name.toLowerCase() === name.toLowerCase()) throw new PricingError(`Náhrada ${repl.name} je rovnaká ako odobratá surovina`);
    }
    mods.push({ kind: REMOVAL_KIND, ref_id: repl ? repl.id : null, code: repl ? "nahrada" : "bez", name, price_cents: 0,
      included: false, replacement: repl ? repl.name : null });
  }

  const qty = item.qty || 1;
  const unit = base + mods.filter((m) => !m.included).reduce((s, m) => s + m.price_cents, 0);
  return {
    pizza, half, qty, base_cents: base, mods, folded: !!item.folded, note: (item.note || "").trim(),
    unit_total_cents: unit, line_total_cents: unit * qty,
    title: half ? `½ ${pizza.name} + ½ ${half.name}` : pizza.name,
  };
}

export function priceOrder(cat, items, orderType, zoneId) {
  const priced = items.map((it) => priceItem(cat, it));
  const subtotal = priced.reduce((s, p) => s + p.line_total_cents, 0);
  let zone = null, fee = 0;
  const warnings = [];
  if (orderType === "rozvoz" && zoneId != null) {
    zone = cat.zones.get(zoneId);
    if (!zone || zone.active === false) throw new PricingError("Neznáma alebo neaktívna zóna rozvozu");
    fee = zone.fee_cents;
    if (priced.length && subtotal < zone.min_order_cents)
      warnings.push(`Minimálna objednávka pre zónu ${zone.name} je ${formatEur(zone.min_order_cents)}`);
  }
  return { items: priced, zone, subtotal_cents: subtotal, delivery_fee_cents: fee, total_cents: subtotal + fee, warnings };
}

// ---------- telefón (kópia app/services/orders.py: normalize_phone, is_valid_phone) ----------

export function normalizePhone(raw) {
  let s = (raw || "").replace(/[^\d+]/g, "");
  if (s.startsWith("00")) s = "+" + s.slice(2);
  else if (s.startsWith("0")) s = "+421" + s.slice(1);
  else if (s && !s.startsWith("+")) s = s.length === 9 ? "+421" + s : "+" + s;
  return s;
}

export const isValidPhone = (phone) => /^\+\d{9,15}$/.test(phone);
