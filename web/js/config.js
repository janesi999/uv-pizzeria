// Nastavenie webu.
//  - GitHub Pages / iná verejná adresa: DEMO (objednávky sa neodosielajú), menu zo statického menu.json
//  - localhost alebo IP v domácej sieti: OSTRÝ režim proti cloudu na porte 9000 (lokálny test, tools/dev.py)
//  - ?demo vždy vynúti demo, ?api=http://adresa:port nastaví cloud ručne
// Etapa 9: tu pribudne adresa skutočného cloudu na VPS.
const params = new URLSearchParams(location.search);
const host = location.hostname;
const localNet = host === "localhost" || host === "127.0.0.1"
  || /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(host);
const apiBase = (params.get("api") || (localNet ? `${location.protocol}//${host}:9000` : "")).replace(/\/$/, "");
const demo = params.has("demo") || !apiBase;

export const CONFIG = {
  demo,                                         // TESTOVACIA VERZIA – objednávky sa neodosielajú
  apiBase: demo ? null : apiBase,
  menuUrl: demo ? "menu.json" : `${apiBase}/api/menu`,
  fallbackMenuUrl: "menu.json",                 // keď cloud nie je dostupný, menu sa aspoň zobrazí
};
