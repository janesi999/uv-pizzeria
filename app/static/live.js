/* Živé aktualizácie (WebSocket) + zvuky. Spoločné pre pult a kuchyňu.
 *
 * Použitie na stránke:
 *   <div id="x" hx-get="..." hx-trigger="live-refresh, every 30s" data-live>   – obnoví sa pri zmene
 *   Live.onMessage(msg => {...})                                              – vlastná reakcia (zvuk…)
 *   <span data-live-status></span>                                            – indikátor spojenia
 *   <button data-sound-toggle></button>                                       – zapnutie zvuku
 */
(function () {
  "use strict";

  // ---------- zvuk (Web Audio – žiadne súbory, funguje offline) ----------
  const SOUND_KEY = "uv-sound";
  let ctx = null;

  function soundWanted() {
    try { return localStorage.getItem(SOUND_KEY) !== "off"; } catch { return true; }
  }
  function setSoundWanted(on) {
    try { localStorage.setItem(SOUND_KEY, on ? "on" : "off"); } catch { /* súkromné okno */ }
  }
  function audioReady() { return !!ctx && ctx.state === "running" && soundWanted(); }

  // iPad/Safari pustí zvuk až po dotyku – kontext vytvoríme/odomkneme pri prvom ťuknutí.
  let readyBeforeGesture = false;
  function unlock() {
    readyBeforeGesture = audioReady();
    try {
      if (!ctx) ctx = new (window.AudioContext || window.webkitAudioContext)();
      if (ctx.state !== "running") ctx.resume().then(renderSoundToggles, () => {});
    } catch { /* bez zvuku */ }
    renderSoundToggles();
  }
  ["pointerdown", "keydown"].forEach(ev => document.addEventListener(ev, unlock, { capture: true }));

  function tone(freq, start, dur, vol) {
    const o = ctx.createOscillator(), g = ctx.createGain();
    o.type = "sine"; o.frequency.value = freq;
    const t = ctx.currentTime + start;
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(vol, t + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    o.connect(g).connect(ctx.destination);
    o.start(t); o.stop(t + dur + 0.05);
  }

  const PATTERNS = {
    // nová objednávka: dva stúpajúce tóny
    "new": [[880, 0, .18], [1175, .2, .3]],
    // čaká na schválenie: tri rýchle vyššie tóny, výraznejšie
    "approval": [[1320, 0, .12], [1320, .16, .12], [1320, .32, .12], [990, .5, .35]],
    // web objednávka na pulte
    "web": [[660, 0, .15], [880, .17, .15], [1100, .34, .3]],
  };

  function play(name) {
    if (!audioReady()) return false;
    (PATTERNS[name] || PATTERNS["new"]).forEach(([f, s, d]) => tone(f, s, d, .35));
    return true;
  }

  function renderSoundToggles() {
    document.querySelectorAll("[data-sound-toggle]").forEach(b => {
      const on = audioReady();
      b.textContent = on ? "🔔 Zvuk zapnutý" : "🔕 Zapnúť zvuk";
      b.classList.toggle("sound-off", !on);
    });
  }

  document.addEventListener("click", e => {
    const b = e.target.closest("[data-sound-toggle]");
    if (!b) return;
    // pozor: odomknutie prebehne už pri pointerdown, preto rozhoduje stav pred ťuknutím
    if (readyBeforeGesture) { setSoundWanted(false); }
    else { setSoundWanted(true); unlock(); setTimeout(() => play("new"), 50); }
    renderSoundToggles();
  });

  // ---------- WebSocket ----------
  const handlers = [];
  let ws = null, retry = 0, retryTimer = null, refreshTimer = null, lastMsgAt = 0;

  function setStatus(state) {
    document.querySelectorAll("[data-live-status]").forEach(el => {
      el.dataset.state = state;
      el.textContent = state === "online" ? "● Spojené" : state === "connecting" ? "● Pripájam…" : "● Bez spojenia";
      el.title = state === "online" ? "Zmeny sa zobrazia okamžite" : "Obnovujem každých 30 s, skúšam sa znova pripojiť";
    });
    document.body.classList.toggle("live-offline", state === "offline");
  }

  // zlúči viac rýchlych zmien do jedného načítania
  function refreshAll() {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => {
      if (!window.htmx) return;
      document.querySelectorAll("[data-live]").forEach(el => htmx.trigger(el, "live-refresh"));
    }, 120);
  }

  function connect() {
    clearTimeout(retryTimer);
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    setStatus("connecting");
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${proto}//${location.host}/ws`);

    ws.onopen = () => { retry = 0; };
    ws.onmessage = ev => {
      lastMsgAt = Date.now();
      let msg; try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.type === "hello") { setStatus("online"); refreshAll(); return; }  // dorovnať, čo sme zmeškali
      if (msg.type === "ping") return;
      refreshAll();
      handlers.forEach(h => { try { h(msg); } catch (e) { console.error(e); } });
    };
    ws.onclose = ev => {
      if (ev.code === 4401) { location.reload(); return; }  // odhlásený → stránka presmeruje na prihlásenie
      setStatus("offline");
      const delay = Math.min(30000, 1000 * 2 ** retry++);
      retryTimer = setTimeout(connect, delay);
    };
    ws.onerror = () => { try { ws.close(); } catch { /* */ } };
  }

  // server posiela ping každých 25 s – ak nič nepríde 60 s, spojenie je mŕtve (napr. po uspaní iPadu)
  setInterval(() => {
    if (ws && ws.readyState === WebSocket.OPEN && Date.now() - lastMsgAt > 60000) ws.close();
  }, 10000);

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    retry = 0;
    if (!ws || ws.readyState !== WebSocket.OPEN) connect(); else refreshAll();
  });

  window.Live = {
    onMessage: fn => handlers.push(fn),
    play,
    soundOn: audioReady,
    refresh: refreshAll,
  };

  document.addEventListener("DOMContentLoaded", () => { renderSoundToggles(); connect(); });
})();
