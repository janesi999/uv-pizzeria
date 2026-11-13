// Verejný web UV Pizzeria – Alpine.js komponent.
// DEMO režim: menu zo statického menu.json, objednávka sa NEODOŠLE, len sa zobrazí.
// OSTRÝ režim (Etapa 7): menu, stav a objednávky cez cloudové API (CONFIG.apiBase).
import { CONFIG } from "./config.js";
import { formatEur, isValidPhone, makeCatalog, normalizePhone, priceItem, priceOrder, removalLabel, CREAM_CODE, DOUGH_CODES, HALF_CODE } from "./pricing.js";
import { acceptingAt, estimate, isOpenAt, lastOrderToday, pizzeriaNow, timeSlots, todayHours, toHHMM, windowFor } from "./timing.js";

const STORE_KEY = "uv-web-v1";
const load = () => { try { return JSON.parse(localStorage.getItem(STORE_KEY)) || {}; } catch { return {}; } };
const save = (data) => { try { localStorage.setItem(STORE_KEY, JSON.stringify(data)); } catch { /* súkromné okno */ } };
let keySeq = 0;
const newKey = () => `${Date.now()}-${++keySeq}`;

const CATEGORY_LABELS = { standard: "Prílohy", premium: "Prémiové prílohy", dressing: "Dresingy" };
const PAYMENTS = { karta: "Karta", hotovost: "Hotovosť", stravenky: "Stravenky" };
const FINAL = ["neprijata", "dorucena", "vydana", "zamietnuta", "zrusena"];
const TRACK_HOURS = 12;

function emptyItem(pizza) {
  return { key: null, pizza_id: pizza.id, half_pizza_id: null, qty: 1, extra_ids: [], surcharge_codes: [], folded: false, note: "", removals: [] };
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
    web: { accepting: true, reason: "", message: "", queue_pizzas: 0 },
    sending: false,
    serverErrors: [],
    track: null,   // {id, token, type, created, status: {...}} – sledovanie odoslanej objednávky

    async init() {
      const saved = load();
      this.cart = (saved.cart || []).map((it) => ({ ...it, key: newKey() }));
      Object.assign(this.form, saved.customer || {});
      try {
        this.menu = await this.getJson(CONFIG.menuUrl);
      } catch {
        if (!CONFIG.demo) {  // cloud nedostupný – menu aspoň ukážeme, objednávať sa nedá
          try { this.menu = await this.getJson(CONFIG.fallbackMenuUrl); } catch { /* nič */ }
          this.web = { accepting: false, reason: "offline", message: "", queue_pizzas: 0 };
        }
        if (!this.menu) this.loadError = "Menu sa nepodarilo načítať. Skúste obnoviť stránku.";
      }
      if (this.menu) this.cat = makeCatalog(this.menu);
      this.loading = false;
      if (this.menu) {
        // položky, ktoré medzitým zmizli z menu alebo sa vypredali, z košíka vyhodíme
        this.cart = this.cart.filter((it) => { try { priceItem(this.cat, it); return true; } catch { return false; } });
        if (!this.zones.length) this.form.type = "osobny_odber";
        else if (this.form.zone_id && !this.cat.zones.has(Number(this.form.zone_id))) this.form.zone_id = "";
      }
      setInterval(() => { this.now = pizzeriaNow(); }, 30000);
      if (!CONFIG.demo) {
        if (this.web.reason !== "offline") await this.refreshStatus();  // odhad potrebuje vyťaženosť kuchyne
        setInterval(() => this.refreshStatus(), 30000);
        if (saved.track && Date.now() - saved.track.created < TRACK_HOURS * 3600e3) {
          this.track = saved.track;
          this.pollTrack();
        }
      }
      this.$watch("cart", () => this.persist());
      this.$watch("form", () => this.persist());
    },

    persist() {
      const { name, phone, address, type, zone_id, payment } = this.form;
      save({ cart: this.cart.map(({ key, ...rest }) => rest), customer: { name, phone, address, type, zone_id, payment },
             track: this.track && { ...this.track, status: undefined } });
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
    get isAcceptingNow() { return this.settings ? acceptingAt(this.settings.otvaracie_hodiny, this.now.dayIdx, this.now.minutes) : true; },
    get openBadge() { return this.isAcceptingNow ? "Otvorené" : this.isOpenNow ? "Objednávky len telefonicky" : "Zatvorené"; },
    get afterLastOrderMessage() {
      if (!this.settings || this.isAcceptingNow || !this.isOpenNow) return "";
      const last = lastOrderToday(this.settings.otvaracie_hodiny, this.now.dayIdx);
      return `Dnes už objednávky cez web neprijímame (posledná objednávka o ${last}). Zavolajte nám: ${this.settings.telefon}`;
    },
    get todayHoursText() { return this.settings ? todayHours(this.settings.otvaracie_hodiny, this.now.dayIdx) : ""; },
    get hoursTable() {
      if (!this.settings) return [];
      const names = ["Pondelok", "Utorok", "Streda", "Štvrtok", "Piatok", "Sobota", "Nedeľa"];
      return names.map((n, i) => {
        const w = windowFor(this.settings.otvaracie_hodiny, i);
        const last = lastOrderToday(this.settings.otvaracie_hodiny, i);
        return { day: n, text: w ? `${toHHMM(w[0])} – ${toHHMM(w[1] % 1440)}` + (last ? ` (posl. obj. ${last})` : "") : "zatvorené",
                 today: i === this.now.dayIdx };
      });
    },

    // ---------- úprava pizze ----------
    openEditor(pizza, existing = null) {
      if (!pizza.available) return;
      const item = existing ? JSON.parse(JSON.stringify(existing)) : emptyItem(pizza);
      item.removals = item.removals || [];  // košík uložený staršou verziou stránky
      this.editor = { open: true, item };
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
      it.removals = it.removals.filter((r) => this.edIngredients.includes(r.ingredient));
    },
    // ---- odobratie / výmena surovín ----
    get edIngredients() {
      return [...new Set([this.edPizza, this.edHalf].filter(Boolean).flatMap((p) => p.ingredient_list || []))];
    },
    removalOf(ing) { return this.editor.item.removals.find((r) => r.ingredient === ing) || null; },
    toggleRemoval(ing) {
      const it = this.editor.item;
      it.removals = this.removalOf(ing) ? it.removals.filter((r) => r.ingredient !== ing)
        : [...it.removals, { ingredient: ing, replacement_id: null }];
    },
    setReplacement(ing, value) {
      const r = this.removalOf(ing);
      if (r) r.replacement_id = value ? Number(value) : null;
    },
    replacementChoices(ing) {
      return this.menu.extras.filter((e) => e.category === "standard" && e.available && e.name.toLowerCase() !== ing.toLowerCase());
    },
    modText(m) { return m.kind === "removal" ? removalLabel(m.name, m.replacement).toUpperCase() : m.name + (m.included ? " (v cene)" : ""); },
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
    // ---- ochrana proti žartom (limity z nastavení pizzerie) ----
    get maxPizzas() { return this.settings?.web_max_pizz ?? Infinity; },
    get overMax() { return this.cartCount > this.maxPizzas; },
    get overMaxMessage() { return `Pri väčšej objednávke nám zavolajte: ${this.settings?.telefon || ""}`; },
    get needsApproval() { return this.cartCount > (this.settings?.web_schvalenie_nad_pizz ?? Infinity); },
    get zone() { return this.form.zone_id ? this.cat.zones.get(Number(this.form.zone_id)) : null; },
    get priced() {
      if (!this.cat || !this.cart.length) return null;
      try {
        return priceOrder(this.cat, this.cart, this.form.type, this.form.type === "rozvoz" && this.form.zone_id ? Number(this.form.zone_id) : null);
      } catch (e) { return { error: e.message }; }
    },
    get est() {
      if (!this.settings) return null;
      return estimate(this.settings, this.form.type, this.zone?.delivery_minutes, this.cartCount, this.web.queue_pizzas || 0);
    },
    get asapAt() { return this.est ? toHHMM(Math.ceil((this.now.minutes + this.est.minutes) / 5) * 5) : ""; },
    get slots() { return this.est ? timeSlots(this.settings.otvaracie_hodiny, this.now, this.est.minutes) : []; },

    // ---------- objednávka ----------
    get errors() {
      const e = {};
      const f = this.form;
      if (!this.cart.length) e.cart = "Košík je prázdny.";
      if (this.priced?.error) e.cart = this.priced.error;
      if (this.overMax) e.cart = this.overMaxMessage;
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
    get orderingEnabled() { return CONFIG.demo || (this.web.accepting && !this.sending); },
    get closedMessage() {
      if (CONFIG.demo || this.web.accepting) return "";
      return this.web.message || `Momentálne prijímame objednávky len telefonicky: ${this.settings?.telefon || ""}`;
    },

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
      this.serverErrors = [];
      if (Object.keys(this.errors).length) {
        this.$nextTick(() => document.querySelector("[data-error]")?.scrollIntoView({ behavior: "smooth", block: "center" }));
        return;
      }
      if (!CONFIG.demo) return this.send();
      const p = this.priced;
      this.result = {
        payload: this.payload,
        lines: p.items.map((i) => ({ title: i.title, qty: i.qty, total: i.line_total_cents,
          mods: i.mods.filter((m) => m.code !== HALF_CODE).map((m) => this.modText(m)) })),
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

    // ---------- ostrý režim: cloud ----------
    async getJson(url) {
      const r = await fetch(url, { cache: "no-cache" });
      if (!r.ok) throw new Error(String(r.status));
      return r.json();
    },
    async refreshStatus() {
      try { this.web = await this.getJson(`${CONFIG.apiBase}/api/stav`); }
      catch { this.web = { accepting: false, reason: "offline", message: "", queue_pizzas: 0 }; }
    },
    async send() {
      this.sending = true;
      try {
        const r = await fetch(`${CONFIG.apiBase}/api/objednavky`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ...this.payload, consent: this.form.consent }),
        });
        const data = await r.json().catch(() => ({ ok: false, errors: ["Neočakávaná odpoveď servera."] }));
        if (!r.ok || !data.ok) {
          this.serverErrors = data.errors || data.detail && [data.detail] || ["Objednávku sa nepodarilo odoslať."];
          if (r.status === 503) this.refreshStatus();
          return;
        }
        this.track = { id: data.id, token: data.token, type: this.form.type, created: Date.now(),
                       total: data.total_cents, status: { status: "odoslana" } };
        this.cart = [];
        this.tried = false;
        Object.assign(this.form, { note: "", consent: false, timeMode: "asap", time: "" });
        this.cartOpen = false;
        this.persist();
        window.scrollTo({ top: 0, behavior: "smooth" });
        this.pollTrack();
      } catch {
        this.serverErrors = ["Server neodpovedá. Skontrolujte pripojenie alebo nám zavolajte."];
      } finally {
        this.sending = false;
      }
    },
    async pollTrack() {
      clearTimeout(this._track);
      if (!this.track) return;
      try {
        const st = await this.getJson(`${CONFIG.apiBase}/api/objednavky/${this.track.id}?t=${encodeURIComponent(this.track.token)}`);
        if (this.track) this.track.status = st;
      } catch (e) {
        if (e.message === "404") { this.track = null; this.persist(); return; }  // už je zmazaná
      }
      if (this.track && !FINAL.includes(this.track.status?.status)) this._track = setTimeout(() => this.pollTrack(), 5000);
    },
    dismissTrack() { clearTimeout(this._track); this.track = null; this.persist(); },
    get trackView() {
      const t = this.track;
      if (!t) return null;
      const s = t.status || {};
      const n = s.daily_number ? ` #${s.daily_number}` : "";
      const phone = this.settings?.telefon || "";
      const map = {
        odoslana: ["Odoslaná", "Čakáme, kým objednávku prevezme pizzeria…", "wait"],
        neprijata: ["Neprijatá", `Objednávku sa nepodarilo prijať${s.error ? ": " + s.error : ""}. Zavolajte nám, prosím: ${phone}`, "bad"],
        caka_na_schvalenie: s.proposed_time
          ? ["Navrhujeme iný čas", `${s.requested_time ? "Na " + s.requested_time + " to nestihneme, vieme" : "Vieme ju pripraviť"} o ${s.proposed_time}. Zavoláme vám.`, "wait"]
          : s.requested_time
            ? ["Čaká na potvrdenie času", `Objednávka${n} na ${s.requested_time} – kuchyňa ešte potvrdzuje čas.`, "wait"]
            : ["Čaká na potvrdenie", `Väčšiu objednávku${n} pred prípravou potvrdzujeme – môžeme vám zavolať.`, "wait"],
        prijata: ["Prijatá", `Objednávka${n} je prijatá. ${s.requested_time ? "Na " + s.requested_time : "Odhad: " + (s.estimated_time || "")}.`, "ok"],
        pecie_sa: ["Pečieme", `Objednávka${n} sa práve pečie.`, "ok"],
        upecena: ["Upečená", t.type === "rozvoz" ? `Objednávka${n} je hotová, kuriér čoskoro vyrazí.` : `Objednávka${n} je hotová – môžete si ju vyzdvihnúť.`, "ok"],
        na_ceste: ["Na ceste", `Kuriér s objednávkou${n} je na ceste.`, "ok"],
        dorucena: ["Doručená", "Dobrú chuť!", "ok"],
        vydana: ["Vydaná", "Dobrú chuť!", "ok"],
        zamietnuta: ["Zamietnutá", `Objednávku sme nemohli prijať. Zavolajte nám, prosím: ${phone}`, "bad"],
        zrusena: ["Zrušená", "Objednávka bola zrušená.", "bad"],
      };
      const [title, text, tone] = map[s.status] || ["Odoslaná", "", "wait"];
      return { title, text, tone, final: FINAL.includes(s.status) };
    },

    // ---------- drobnosti ----------
    toast: "",
    flash(msg) { this.toast = msg; clearTimeout(this._t); this._t = setTimeout(() => (this.toast = ""), 2200); },
  }));
});
