// Verejný web UV Pizzeria – Alpine.js komponent.
// DEMO režim (Etapa 6): menu zo statického menu.json, objednávka sa NEODOŠLE, len sa zobrazí.
import { CONFIG } from "./config.js";
import { formatEur, isValidPhone, makeCatalog, normalizePhone, priceItem, priceOrder, CREAM_CODE, DOUGH_CODES, HALF_CODE } from "./pricing.js";
import { estimate, isOpenAt, pizzeriaNow, timeSlots, todayHours, toHHMM, windowFor } from "./timing.js";

const STORE_KEY = "uv-web-v1";
const load = () => { try { return JSON.parse(localStorage.getItem(STORE_KEY)) || {}; } catch { return {}; } };
const save = (data) => { try { localStorage.setItem(STORE_KEY, JSON.stringify(data)); } catch { /* súkromné okno */ } };
let keySeq = 0;
const newKey = () => `${Date.now()}-${++keySeq}`;

const CATEGORY_LABELS = { standard: "Prílohy", premium: "Prémiové prílohy", dressing: "Dresingy" };
const PAYMENTS = { karta: "Karta", hotovost: "Hotovosť", stravenky: "Stravenky" };

function emptyItem(pizza) {
  return { key: null, pizza_id: pizza.id, half_pizza_id: null, qty: 1, extra_ids: [], surcharge_codes: [], folded: false, note: "" };
}

document.addEventListener("alpine:init", () => {
  window.Alpine.data("shop", () => ({
    config: CONFIG,
    eur: formatEur,
    payments: PAYMENTS,
    loading: true,
    loadError: "",
    menu: null,
    cat: null,
    search: "",
    now: pizzeriaNow(),

    cart: [],
    editor: { open: false, item: null },
    cartOpen: false,
    form: { type: "osobny_odber", zone_id: "", timeMode: "asap", time: "", payment: "karta",
            name: "", phone: "", address: "", note: "", consent: false },
    tried: false,
    result: null,

    async init() {
      const saved = load();
      this.cart = (saved.cart || []).map((it) => ({ ...it, key: newKey() }));
      Object.assign(this.form, saved.customer || {});
      try {
        const r = await fetch(CONFIG.menuUrl, { cache: "no-cache" });
        if (!r.ok) throw new Error(r.status);
        this.menu = await r.json();
        this.cat = makeCatalog(this.menu);
      } catch {
        this.loadError = "Menu sa nepodarilo načítať. Skúste obnoviť stránku.";
      }
      this.loading = false;
      if (this.menu) {
        // položky, ktoré medzitým zmizli z menu alebo sa vypredali, z košíka vyhodíme
        this.cart = this.cart.filter((it) => { try { priceItem(this.cat, it); return true; } catch { return false; } });
        if (!this.zones.length) this.form.type = "osobny_odber";
        else if (this.form.zone_id && !this.cat.zones.has(Number(this.form.zone_id))) this.form.zone_id = "";
      }
      setInterval(() => { this.now = pizzeriaNow(); }, 30000);
      this.$watch("cart", () => this.persist());
      this.$watch("form", () => this.persist());
    },

    persist() {
      const { name, phone, address, type, zone_id, payment } = this.form;
      save({ cart: this.cart.map(({ key, ...rest }) => rest), customer: { name, phone, address, type, zone_id, payment } });
    },

    // ---------- menu ----------
    get pizzas() {
      if (!this.menu) return [];
      const q = this.search.trim().toLowerCase();
      if (!q) return this.menu.pizzas;
      return this.menu.pizzas.filter((p) => String(p.number) === q || p.name.toLowerCase().includes(q)
        || (p.ingredients || "").toLowerCase().includes(q));
    },
    get zones() { return this.menu ? this.menu.delivery_zones : []; },
    get settings() { return this.menu ? this.menu.settings : null; },
    allergenTitle(nums) { return (nums || []).map((n) => `${n} – ${this.menu.allergens[n]}`).join("\n"); },
    get phoneHref() { return "tel:" + (this.settings?.telefon || "").replace(/\s/g, ""); },

    // ---------- otváracie hodiny ----------
    get isOpenNow() { return this.settings ? isOpenAt(this.settings.otvaracie_hodiny, this.now.dayIdx, this.now.minutes) : true; },
    get todayHoursText() { return this.settings ? todayHours(this.settings.otvaracie_hodiny, this.now.dayIdx) : ""; },
    get hoursTable() {
      if (!this.settings) return [];
      const names = ["Pondelok", "Utorok", "Streda", "Štvrtok", "Piatok", "Sobota", "Nedeľa"];
      return names.map((n, i) => {
        const w = windowFor(this.settings.otvaracie_hodiny, i);
        return { day: n, text: w ? `${toHHMM(w[0])} – ${toHHMM(w[1] % 1440)}` : "zatvorené", today: i === this.now.dayIdx };
      });
    },

    // ---------- úprava pizze ----------
    openEditor(pizza, existing = null) {
      if (!pizza.available) return;
      this.editor = { open: true, item: existing ? JSON.parse(JSON.stringify(existing)) : emptyItem(pizza) };
    },
    closeEditor() { this.editor.open = false; },
    get edPizza() { return this.editor.item && this.cat.pizzas.get(this.editor.item.pizza_id); },
    get edHalf() { return this.editor.item?.half_pizza_id ? this.cat.pizzas.get(this.editor.item.half_pizza_id) : null; },
    get halfChoices() { return this.menu.pizzas.filter((p) => p.available && p.id !== this.editor.item.pizza_id); },
    surcharge(code) { const s = this.cat.surcharges.get(code); return s && s.available ? s : null; },
    get canCream() { const hs = [this.edPizza, this.edHalf].filter(Boolean); return hs.some((p) => p.base === "paradajkovy"); },
    get canFold() { return this.edPizza?.can_fold && !this.edHalf; },
    get dough() { return DOUGH_CODES.find((c) => this.editor.item.surcharge_codes.includes(c)) || ""; },
    setDough(code) {
      const it = this.editor.item;
      it.surcharge_codes = it.surcharge_codes.filter((c) => !DOUGH_CODES.includes(c));
      if (code) it.surcharge_codes.push(code);
    },
    hasCode(code) { return this.editor.item.surcharge_codes.includes(code); },
    toggleCode(code) {
      const it = this.editor.item;
      it.surcharge_codes = this.hasCode(code) ? it.surcharge_codes.filter((c) => c !== code) : [...it.surcharge_codes, code];
    },
    setHalf(value) {
      const it = this.editor.item;
      it.half_pizza_id = value ? Number(value) : null;
      if (it.half_pizza_id) it.folded = false;
      if (!this.canCream) it.surcharge_codes = it.surcharge_codes.filter((c) => c !== CREAM_CODE);
    },
    get extraGroups() {
      return ["standard", "premium", "dressing"].map((cat) => ({
        cat, label: CATEGORY_LABELS[cat], items: this.menu.extras.filter((e) => e.category === cat),
      })).filter((g) => g.items.length);
    },
    hasExtra(id) { return this.editor.item.extra_ids.includes(id); },
    toggleExtra(id) {
      const it = this.editor.item;
      it.extra_ids = this.hasExtra(id) ? it.extra_ids.filter((x) => x !== id) : [...it.extra_ids, id];
    },
    get draft() {
      try { return { ok: true, ...priceItem(this.cat, this.editor.item) }; }
      catch (e) { return { ok: false, error: e.message }; }
    },
    includedInfo(extraId) {  // je táto príloha v cene (UV Pizza)?
      const d = this.draft;
      return d.ok && d.mods.some((m) => m.kind === "extra" && m.ref_id === extraId && m.included);
    },
    saveEditor() {
      if (!this.draft.ok) return;
      const it = this.editor.item;
      if (it.key) this.cart = this.cart.map((x) => (x.key === it.key ? it : x));
      else this.cart = [...this.cart, { ...it, key: newKey() }];
      this.editor.open = false;
      this.flash(`${this.draft.title} v košíku`);
    },

    // ---------- košík ----------
    get cartCount() { return this.cart.reduce((s, it) => s + it.qty, 0); },
    line(it) { try { return priceItem(this.cat, it); } catch (e) { return { error: e.message, title: "?", mods: [] }; } },
    changeQty(it, d) {
      const q = it.qty + d;
      if (q < 1) this.cart = this.cart.filter((x) => x.key !== it.key);
      else this.cart = this.cart.map((x) => (x.key === it.key ? { ...x, qty: Math.min(q, 50) } : x));
    },
    removeItem(it) { this.cart = this.cart.filter((x) => x.key !== it.key); },
    get zone() { return this.form.zone_id ? this.cat.zones.get(Number(this.form.zone_id)) : null; },
    get priced() {
      if (!this.cat || !this.cart.length) return null;
      try {
        return priceOrder(this.cat, this.cart, this.form.type, this.form.type === "rozvoz" && this.form.zone_id ? Number(this.form.zone_id) : null);
      } catch (e) { return { error: e.message }; }
    },
    get est() {
      if (!this.settings) return null;
      return estimate(this.settings, this.form.type, this.zone?.delivery_minutes, this.cartCount);
    },
    get asapAt() { return this.est ? toHHMM(Math.ceil((this.now.minutes + this.est.minutes) / 5) * 5) : ""; },
    get slots() { return this.est ? timeSlots(this.settings.otvaracie_hodiny, this.now, this.est.minutes) : []; },

    // ---------- objednávka ----------
    get errors() {
      const e = {};
      const f = this.form;
      if (!this.cart.length) e.cart = "Košík je prázdny.";
      if (this.priced?.error) e.cart = this.priced.error;
      if (!f.name.trim()) e.name = "Zadajte meno.";
      if (!isValidPhone(normalizePhone(f.phone))) e.phone = "Zadajte platné telefónne číslo, napr. 0904 123 456.";
      if (f.type === "rozvoz") {
        if (!f.address.trim()) e.address = "Zadajte adresu.";
        if (!this.zone) e.zone = "Vyberte, kam doručiť.";
        else if (this.priced && !this.priced.error && this.priced.subtotal_cents < this.zone.min_order_cents)
          e.zone = `Minimálna objednávka pre ${this.zone.name} je ${formatEur(this.zone.min_order_cents)}.`;
      }
      if (f.timeMode === "time" && !this.slots.includes(f.time)) e.time = "Vyberte čas.";
      if (!f.consent) e.consent = "Bez súhlasu so spracovaním údajov objednávku nemôžeme prijať.";
      return e;
    },
    err(field) { return this.tried ? this.errors[field] : ""; },
    get orderingEnabled() { return CONFIG.demo || this.isOpenNow; },

    // Tvar dát rovnaký ako OrderIn na serveri (app/schemas.py) – v Etape 7 sa pošle na API.
    get payload() {
      const f = this.form;
      return {
        type: f.type, source: "web", phone: normalizePhone(f.phone), name: f.name.trim(),
        address: f.type === "rozvoz" ? f.address.trim() : "", zone_id: f.type === "rozvoz" ? Number(f.zone_id) || null : null,
        table_number: "", payment: f.payment, note: f.note.trim(),
        requested_time: f.timeMode === "time" ? f.time : null,
        items: this.cart.map(({ key, ...rest }) => rest),
      };
    },
    submit() {
      this.tried = true;
      if (Object.keys(this.errors).length) {
        this.$nextTick(() => document.querySelector("[data-error]")?.scrollIntoView({ behavior: "smooth", block: "center" }));
        return;
      }
      const p = this.priced;
      this.result = {
        payload: this.payload,
        lines: p.items.map((i) => ({ title: i.title, qty: i.qty, total: i.line_total_cents,
          mods: i.mods.filter((m) => m.code !== HALF_CODE).map((m) => m.name + (m.included ? " (v cene)" : "")) })),
        subtotal: p.subtotal_cents, fee: p.delivery_fee_cents, total: p.total_cents,
        when: this.form.timeMode === "time" ? `na ${this.form.time}` : `čo najskôr (~${this.est.minutes} min, okolo ${this.asapAt})`,
      };
      this.cartOpen = false;
    },
    newOrder() {
      this.cart = [];
      this.result = null;
      this.tried = false;
      Object.assign(this.form, { note: "", consent: false, timeMode: "asap", time: "" });
      window.scrollTo({ top: 0, behavior: "smooth" });
    },

    // ---------- drobnosti ----------
    toast: "",
    flash(msg) { this.toast = msg; clearTimeout(this._t); this._t = setTimeout(() => (this.toast = ""), 2200); },
  }));
});
