// Odhad času a otváracie hodiny na webe – kópia app/services/timing.py (kontroluje tests/test_web.py).
// Všetko sa počíta v čase pizzerie (Europe/Bratislava), nie v časovom pásme telefónu zákazníka.

export const TZ = "Europe/Bratislava";
export const DAY_KEYS = ["po", "ut", "st", "stv", "pi", "so", "ne"]; // pondelok = 0

// Aktuálny „nástenný“ čas v pizzerii: {dayIdx (po=0), minutes od polnoci, hhmm}
export function pizzeriaNow(date = new Date()) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-GB", {
    timeZone: TZ, weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(date).map((p) => [p.type, p.value]));
  const dayIdx = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].indexOf(parts.weekday);
  const minutes = Number(parts.hour) * 60 + Number(parts.minute);
  return { dayIdx, minutes, hhmm: toHHMM(minutes) };
}

export const toMinutes = (hhmm) => { const [h, m] = hhmm.split(":").map(Number); return h * 60 + m; };
export const toHHMM = (min) => `${String(Math.floor(min / 60) % 24).padStart(2, "0")}:${String(min % 60).padStart(2, "0")}`;

// okno otvorenia pre deň: [od, do] v minútach od polnoci daného dňa; do môže byť > 1440 (po polnoci)
export function windowFor(hours, dayIdx) {
  const h = hours[DAY_KEYS[(dayIdx + 7) % 7]] || {};
  if (h.closed || !h.open || !h.close) return null;
  const o = toMinutes(h.open);
  let c = toMinutes(h.close);
  if (c <= o) c += 1440;
  return [o, c];
}

export function isOpenAt(hours, dayIdx, minutes) {
  const today = windowFor(hours, dayIdx);
  if (today && today[0] <= minutes && minutes < today[1]) return true;
  const prev = windowFor(hours, dayIdx - 1);  // zatvára po polnoci
  return !!(prev && prev[0] <= minutes + 1440 && minutes + 1440 < prev[1]);
}

// Kedy web prijíma objednávky: [otvorenie, posledná objednávka] vrátane celej minúty; bez „last“ = zatvorenie.
export function acceptingWindow(hours, dayIdx) {
  const w = windowFor(hours, dayIdx);
  if (!w) return null;
  const last = (hours[DAY_KEYS[(dayIdx + 7) % 7]] || {}).last || "";
  if (!last) return w;
  let end = toMinutes(last);
  if (end <= w[0]) end += 1440;  // posledná objednávka po polnoci
  return [w[0], Math.min(end, w[1])];
}

export function acceptingAt(hours, dayIdx, minutes) {
  const today = acceptingWindow(hours, dayIdx);
  if (today && today[0] <= minutes && minutes <= today[1]) return true;
  const prev = acceptingWindow(hours, dayIdx - 1);
  return !!(prev && prev[0] <= minutes + 1440 && minutes + 1440 <= prev[1]);
}

export const lastOrderToday = (hours, dayIdx) => (hours[DAY_KEYS[(dayIdx + 7) % 7]] || {}).last || null;

export function estimate(settings, orderType, zoneMinutes, newPizzas, queuePizzas = 0) {
  const batches = Math.ceil((queuePizzas + Math.max(newPizzas, 1)) / Math.max(settings.kapacita_pece, 1));
  const kitchen = settings.zakladna_priprava_min + batches * settings.cas_pecenia_min + settings.manualne_navysenie_min;
  const delivery = orderType === "rozvoz" ? (zoneMinutes || 0) : 0;
  return { minutes: kitchen + delivery, kitchen_minutes: kitchen, delivery_minutes: delivery };
}

export const roundUp = (minutes, step = 5) => Math.ceil(minutes / step) * step;

// Časy na výber pre objednávku na čas: dnes, každých 15 min, od najskoršieho možného do zatvorenia.
export function timeSlots(hours, now, estimateMinutes, step = 15) {
  const out = [];
  if (!acceptingAt(hours, now.dayIdx, now.minutes)) return out;  // po poslednej objednávke už ani na čas
  for (let m = roundUp(now.minutes + estimateMinutes, step); m < 1440; m += step) {
    if (isOpenAt(hours, now.dayIdx, m)) out.push(toHHMM(m));
  }
  return out;
}

// Text o otváracích hodinách na dnes, napr. „Dnes 11:00 – 22:00“ / „Dnes zatvorené“
export function todayHours(hours, dayIdx) {
  const w = windowFor(hours, dayIdx);
  if (!w) return "Dnes zatvorené";
  const last = lastOrderToday(hours, dayIdx);
  return `Dnes ${toHHMM(w[0])} – ${toHHMM(w[1] % 1440)}` + (last ? ` · posledná objednávka ${last}` : "");
}
