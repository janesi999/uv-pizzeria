// Pult – nová objednávka.
// Stav formulára drží prehliadač, CENU VŽDY POČÍTA SERVER (/pult/api/cena),
// aby pravidlá cien boli na jednom mieste.
"use strict";

(() => {
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

  // h('div', {class: 'x', onclick: fn}, 'text', child, ...)
  function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === false || v == null) continue;
      if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k === "class") el.className = v;
      else if (v === true) el.setAttribute(k, "");
      else el.setAttribute(k, v);
    }
    for (const c of children.flat()) {
      if (c == null || c === false) continue;
      el.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return el;
  }

  const eur = (c) => (c < 0 ? "-" : "") + Math.floor(Math.abs(c) / 100) + "," + String(Math.abs(c) % 100).padStart(2, "0") + " €";
  const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

  const DOUGH = [["", "Klasické"], ["spalda", "Špaldové"], ["bezlepkove", "Bezlepkové"]];
  const EXTRA_GROUPS = [["standard", "Prílohy"], ["premium", "Prémiové prílohy"], ["dressing", "Dresingy"]];

  let menu = null;          // z /api/menu
  let pizzaById = new Map();
  let surchargeByCode = new Map();
  let nextKey = 1;
  let quote = null;         // posledná odpoveď z /pult/api/cena
  let autofilled = { name: "", address: "", zone_id: "" };
  let editing = null;       // pizza otvorená v editore
  let submitted = false;

  const state = {
    type: "rozvoz", source: "telefon", payment: "hotovost", timeMode: "asap",
    items: [],
  };

  // ---------- menu ----------

  async function loadMenu() {
    const r = await fetch("/api/menu");
    menu = await r.json();
    pizzaById = new Map(menu.pizzas.map((p) => [p.id, p]));
    surchargeByCode = new Map(menu.surcharges.map((s) => [s.code, s]));
    renderGrid();
  }

  function renderGrid() {
    const q = $("#pizza-filter").value.trim().toLowerCase();
    const grid = $("#pizza-grid");
    grid.replaceChildren(...menu.pizzas
      .filter((p) => !q || String(p.number) === q || p.name.toLowerCase().includes(q))
      .map((p) => h("button", {
        type: "button", class: "pizza-btn" + (p.available ? "" : " soldout"),
        disabled: !p.available, title: p.ingredients,
        onclick: () => addPizza(p),
      }, h("span", { class: "pnum" }, p.number), h("span", { class: "pname" }, p.name),
         h("span", { class: "pprice" }, p.available ? eur(p.price_cents) : "vypredaná"))));
  }

  // ---------- košík ----------

  function addPizza(p) {
    const item = { key: nextKey++, pizza_id: p.id, half_pizza_id: null, qty: 1,
                   extra_ids: [], surcharge_codes: [], folded: false, note: "", removals: [] };
    state.items.push(item);
    // UV Pizza (prílohy v cene) – rovno otvor úpravu
    if (p.included_extras) openEditor(item); else changed();
    flash($(`[data-key="${item.key}"]`));
  }

  function flash(el) {
    if (!el) return;
    el.classList.add("flash");
    setTimeout(() => el.classList.remove("flash"), 600);
  }

  function itemSummary(item) {
    // popis zmien podľa toho, čo vrátil server (vie, čo je v cene)
    const idx = state.items.indexOf(item);
    const q = quote && quote.items && quote.items[idx];
    if (q) {
      return q.mods.filter((m) => m.code !== "pol_na_pol")
        .map((m) => m.kind === "removal" ? m.label.toUpperCase()
          : (m.kind === "extra" ? "+ " : "") + m.name + (m.included ? " (v cene)" : ""));
    }
    return [];
  }

  function itemTitle(item) {
    const p = pizzaById.get(item.pizza_id);
    if (item.half_pizza_id) {
      const hp = pizzaById.get(item.half_pizza_id);
      return `½ ${p.number}. ${p.name} + ½ ${hp.number}. ${hp.name}`;
    }
    return `${p.number}. ${p.name}`;
  }

  function renderCart() {
    const cart = $("#cart");
    if (!state.items.length) {
      cart.replaceChildren(h("p", { class: "empty small" }, "Ťukni na pizzu vľavo."));
      return;
    }
    cart.replaceChildren(...state.items.map((item, i) => {
      const q = quote && quote.items && quote.items[i];
      const mods = itemSummary(item);
      return h("div", { class: "cart-item", "data-key": item.key },
        h("div", { class: "ci-main", onclick: () => openEditor(item) },
          h("div", { class: "ci-title" }, h("strong", {}, item.qty + "× "), itemTitle(item),
            item.folded ? h("span", { class: "tag strong" }, "prekladaná") : null),
          mods.length ? h("div", { class: "ci-mods small" }, mods.join(", ")) : null,
          item.note ? h("div", { class: "item-note" }, "✎ " + item.note) : null),
        h("div", { class: "ci-side" },
          h("div", { class: "ci-price" }, q ? eur(q.line_total_cents) : ""),
          h("div", { class: "ci-btns" },
            h("button", { type: "button", class: "btn sm", onclick: () => { if (item.qty > 1) { item.qty--; changed(); } else removeItem(item); }, "aria-label": "Menej" }, "−"),
            h("button", { type: "button", class: "btn sm", onclick: () => { item.qty++; changed(); }, "aria-label": "Viac" }, "+"),
            h("button", { type: "button", class: "btn sm", onclick: () => openEditor(item) }, "Upraviť"))));
    }));
  }

  function removeItem(item) {
    state.items = state.items.filter((x) => x !== item);
    changed();
  }

  // ---------- editor pizze ----------

  function openEditor(item) {
    const dlg = $("#editor");
    editing = item;
    renderEditor(item);
    if (!dlg.open) dlg.showModal();
    dlg.onclose = () => { editing = null; changed(); };
  }

  function renderEditor(item) {
    const p = pizzaById.get(item.pizza_id);
    const half = item.half_pizza_id ? pizzaById.get(item.half_pizza_id) : null;
    const halves = [p, half].filter(Boolean);
    const creamAllowed = halves.some((x) => x.base === "paradajkovy");
    if (!creamAllowed) item.surcharge_codes = item.surcharge_codes.filter((c) => c !== "smotanovy_zaklad");
    if (half || !p.can_fold) item.folded = false;
    // suroviny oboch polovíc; odobratia, ktoré po zmene polovice nedávajú zmysel, zahodíme
    const ingredients = [...new Set(halves.flatMap((x) => x.ingredient_list || []))];
    item.removals = (item.removals || []).filter((r) => ingredients.includes(r.ingredient));
    const rerender = () => { renderEditor(item); refresh(); };
    const has = (c) => item.surcharge_codes.includes(c);
    const toggleCode = (c, on) => {
      item.surcharge_codes = item.surcharge_codes.filter((x) => x !== c);
      if (on) item.surcharge_codes.push(c);
    };
    const sPrice = (c) => surchargeByCode.has(c) ? " +" + eur(surchargeByCode.get(c).price_cents) : "";
    const sAvail = (c) => surchargeByCode.has(c) && surchargeByCode.get(c).available;

    $("#ed-title").textContent = itemTitle(item);
    const body = $("#ed-body");

    const qty = h("div", { class: "row" },
      h("button", { type: "button", class: "btn", onclick: () => { item.qty = Math.max(1, item.qty - 1); rerender(); } }, "−"),
      h("strong", { class: "qty" }, item.qty + " ks"),
      h("button", { type: "button", class: "btn", onclick: () => { item.qty++; rerender(); } }, "+"),
      h("button", { type: "button", class: "btn danger push-right", onclick: () => { removeItem(item); $("#editor").close(); } }, "Odstrániť"));

    const halfSel = h("select", { onchange: (e) => { item.half_pizza_id = e.target.value ? Number(e.target.value) : null; rerender(); } },
      h("option", { value: "" }, "— celá pizza —"),
      menu.pizzas.filter((x) => x.id !== p.id && x.available).map((x) =>
        h("option", { value: x.id, selected: x.id === item.half_pizza_id }, `${x.number}. ${x.name} (${eur(x.price_cents)})`)));

    const dough = h("div", { class: "seg" }, DOUGH.filter(([c]) => !c || sAvail(c)).map(([c, label]) => {
      const active = c ? has(c) : !DOUGH.some(([d]) => d && has(d));
      return h("button", { type: "button", class: active ? "on" : "", onclick: () => {
        DOUGH.forEach(([d]) => d && toggleCode(d, false));
        if (c) toggleCode(c, true);
        rerender();
      } }, label + (c ? sPrice(c) : ""));
    }));

    const check = (label, checked, disabled, onchange) =>
      h("label", { class: "check" + (disabled ? " disabled" : "") },
        h("input", { type: "checkbox", checked, disabled, onchange: (e) => { onchange(e.target.checked); rerender(); } }), label);

    const options = h("div", { class: "options" },
      sAvail("plnene_kraje") ? check("Plnené kraje" + sPrice("plnene_kraje"), has("plnene_kraje"), false, (on) => toggleCode("plnene_kraje", on)) : null,
      sAvail("smotanovy_zaklad") ? check("Smotanový základ" + sPrice("smotanovy_zaklad") + (creamAllowed ? "" : " – len pri paradajkovom základe"),
        has("smotanovy_zaklad"), !creamAllowed, (on) => toggleCode("smotanovy_zaklad", on)) : null,
      p.can_fold && !half ? check("Prekladaná (bez príplatku)", item.folded, false, (on) => { item.folded = on; }) : null);

    const included = Math.max(...halves.map((x) => x.included_extras || 0));
    const extras = EXTRA_GROUPS.map(([cat, label]) => {
      const list = menu.extras.filter((e) => e.category === cat).sort((x, y) => x.name.localeCompare(y.name, "sk"));
      if (!list.length) return null;
      return h("div", {},
        h("h3", {}, label, cat === "standard" && included ? h("span", { class: "tag strong" }, `${included} v cene`) : null),
        h("div", { class: "chips" }, list.map((e) => {
          const on = item.extra_ids.includes(e.id);
          return h("button", { type: "button", class: "chip" + (on ? " on" : "") + (e.available ? "" : " soldout"),
            disabled: !e.available && !on,
            onclick: () => {
              item.extra_ids = on ? item.extra_ids.filter((x) => x !== e.id) : [...item.extra_ids, e.id];
              rerender();
            } }, e.name, h("small", {}, " " + eur(e.price_cents)));
        })));
    });

    const removalOf = (ing) => item.removals.find((r) => r.ingredient === ing);
    const replacements = menu.extras.filter((e) => e.category === "standard" && e.available)
      .sort((x, y) => x.name.localeCompare(y.name, "sk"));
    const ingredientRows = ingredients.length ? h("div", { class: "field" },
      h("label", {}, "Zloženie – odobrať alebo nahradiť (bez príplatku)"),
      h("div", { class: "ingredients" }, ingredients.map((ing) => {
        const r = removalOf(ing);
        return h("div", { class: "ing" + (r ? " removed" : "") },
          h("span", { class: "ing-name" }, ing),
          r ? h("select", { "aria-label": `Náhrada za ${ing}`, onchange: (e) => {
                r.replacement_id = e.target.value ? Number(e.target.value) : null; rerender(); } },
              h("option", { value: "" }, "bez náhrady"),
              replacements.filter((e) => e.name.toLowerCase() !== ing.toLowerCase()).map((e) =>
                h("option", { value: e.id, selected: e.id === r.replacement_id }, "→ " + e.name))) : null,
          h("button", { type: "button", class: "btn sm" + (r ? "" : " danger"), onclick: () => {
            item.removals = r ? item.removals.filter((x) => x !== r) : [...item.removals, { ingredient: ing, replacement_id: null }];
            rerender();
          } }, r ? "Vrátiť" : "Odobrať"));
      }))) : null;

    const note = h("textarea", { rows: 2, placeholder: "napr. bez cibule, dobre prepečená…",
      oninput: debounce((e) => { item.note = e.target.value; refresh(); }, 300) });
    note.value = item.note;

    const q = quote && quote.items && quote.items[state.items.indexOf(item)];
    body.replaceChildren(
      qty,
      h("div", { class: "field" }, h("label", {}, "Pol na pol – druhá polovica"), halfSel,
        half ? h("div", { class: "help" }, "Cena: drahšia z dvoch pízz + príplatok pol na pol.") : null),
      h("div", { class: "field" }, h("label", {}, "Cesto"), dough),
      options,
      ingredientRows,
      ...extras,
      h("div", { class: "field" }, h("label", {}, "Poznámka k pizzi"), note),
      h("div", { class: "ed-price", id: "ed-price" }, q ? `Cena za kus: ${eur(q.unit_total_cents)}` : ""));
  }

  // ---------- zákazník ----------

  const lookupCustomer = debounce(async () => {
    const raw = $("#phone").value.trim();
    const info = $("#customer-info");
    if (raw.replace(/\D/g, "").length < 9) { info.textContent = ""; return; }
    try {
      const r = await fetch("/pult/api/zakaznik?telefon=" + encodeURIComponent(raw));
      const c = await r.json();
      if (!c.found) { info.textContent = "Nový zákazník"; return; }
      info.textContent = `Stály zákazník · ${c.orders_count} ${c.orders_count === 1 ? "objednávka" : c.orders_count < 5 ? "objednávky" : "objednávok"}`;
      // doplň len prázdne polia alebo tie, ktoré sme predtým doplnili automaticky
      const fill = (id, value) => {
        const el = $("#" + id);
        if (value == null || value === "") return;
        if (!el.value || el.value === autofilled[id]) { el.value = value; autofilled[id] = String(value); }
      };
      fill("name", c.name);
      fill("address", c.last_address);
      if (c.last_zone_id) fill("zone_id", String(c.last_zone_id));
      refresh();
    } catch { info.textContent = ""; }
  }, 350);

  // ---------- segmenty a polia ----------

  function bindSegments() {
    $$("[data-bind]").forEach((seg) => {
      seg.addEventListener("click", (e) => {
        const b = e.target.closest("button[data-value]");
        if (!b) return;
        state[seg.dataset.bind] = b.dataset.value;
        syncUI();
        refresh();
      });
    });
  }

  function syncUI() {
    $$("[data-bind]").forEach((seg) => $$("button", seg).forEach((b) =>
      b.classList.toggle("on", state[seg.dataset.bind] === b.dataset.value)));
    $$("[data-show-for]").forEach((el) => { el.hidden = el.dataset.showFor !== state.type; });
    $$("[data-hide-for]").forEach((el) => { el.hidden = el.dataset.hideFor === state.type; });
    const t = $("#requested_time");
    t.hidden = state.timeMode !== "time";
    if (!t.hidden && !t.value) {
      const d = new Date(Date.now() + 60 * 60 * 1000);
      d.setMinutes(Math.ceil(d.getMinutes() / 15) * 15, 0, 0);
      t.value = d.toTimeString().slice(0, 5);
    }
  }

  function payload() {
    return {
      type: state.type,
      source: state.type === "na_mieste" ? "pizzeria" : state.source,
      phone: $("#phone").value,
      name: $("#name").value,
      address: state.type === "rozvoz" ? $("#address").value : "",
      zone_id: state.type === "rozvoz" && $("#zone_id").value ? Number($("#zone_id").value) : null,
      table_number: state.type === "na_mieste" ? $("#table_number").value : "",
      payment: state.payment,
      note: $("#note").value,
      requested_time: state.timeMode === "time" ? ($("#requested_time").value || null) : null,
      items: state.items.map(({ key, ...rest }) => rest),
    };
  }

  // ---------- cena ----------

  let quoteSeq = 0;
  async function fetchQuote() {
    const seq = ++quoteSeq;
    const body = payload();  // aj so zvoleným časom – server vráti odhad a upozornenia k času
    try {
      const r = await fetch("/pult/api/cena", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const data = await r.json();
      if (seq !== quoteSeq) return; // prišla novšia požiadavka
      quote = data.ok ? data : null;
      renderAll(data.ok ? [] : data.errors, data.warnings || []);
    } catch {
      if (seq === quoteSeq) renderAll(["Server neodpovedá – skontroluj Wi-Fi."], []);
    }
  }
  const refresh = debounce(fetchQuote, 150);

  function changed() { renderCart(); refresh(); }

  function renderAll(errors, warnings) {
    renderCart();
    const tot = $("#totals");
    if (quote) {
      tot.replaceChildren(
        h("dt", {}, "Medzisúčet"), h("dd", {}, eur(quote.subtotal_cents)),
        ...(state.type === "rozvoz" ? [h("dt", {}, "Doprava"), h("dd", {}, eur(quote.delivery_fee_cents))] : []),
        h("dt", {}, h("strong", {}, "Spolu")), h("dd", {}, h("strong", {}, eur(quote.total_cents))),
        ...(state.timeMode === "asap" && quote.estimate_minutes != null
          ? [h("dt", {}, "Odhad"), h("dd", {}, `~${quote.estimate_minutes} min (${quote.estimated_time})`)] : []));
    } else tot.replaceChildren();
    showMessages(errors, warnings);
    $("#submit").textContent = "Uložiť objednávku" + (quote && state.items.length ? " · " + eur(quote.total_cents) : "");
    const dlg = $("#editor");
    if (dlg.open && editing) {
      const q = quote && quote.items && quote.items[state.items.indexOf(editing)];
      const el = $("#ed-price");
      if (el) el.textContent = q ? `Cena za kus: ${eur(q.unit_total_cents)}` : (errors[0] || "");
    }
  }

  function showMessages(errors, warnings) {
    $("#messages").replaceChildren(
      ...errors.map((e) => h("p", { class: "alert" }, e)),
      ...warnings.map((w) => h("p", { class: "warn" }, w)));
  }

  // ---------- uloženie ----------

  async function submit() {
    const btn = $("#submit");
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      const r = await fetch("/pult/api/objednavky", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload()) });
      const data = await r.json();
      if (data.ok) { submitted = true; location.href = "/pult?nova=" + data.daily_number; return; }
      showMessages(data.errors || ["Objednávku sa nepodarilo uložiť"], []);
      $("#messages").scrollIntoView({ behavior: "smooth", block: "center" });
    } catch {
      showMessages(["Server neodpovedá – objednávka NEBOLA uložená. Skús znova."], []);
    } finally {
      btn.disabled = false;
    }
  }

  // ---------- štart ----------

  document.addEventListener("DOMContentLoaded", async () => {
    bindSegments();
    syncUI();
    $("#pizza-filter").addEventListener("input", renderGrid);
    $("#pizza-filter").addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      const first = $("#pizza-grid .pizza-btn:not([disabled])");
      if (first) { first.click(); e.target.value = ""; renderGrid(); }
    });
    $("#phone").addEventListener("input", lookupCustomer);
    ["name", "address", "zone_id", "note", "table_number", "requested_time"].forEach((id) => $("#" + id).addEventListener("change", refresh));
    $("#submit").addEventListener("click", submit);
    window.addEventListener("beforeunload", (e) => { if (state.items.length && !submitted) e.preventDefault(); });
    await loadMenu();
    changed();
  });
})();
