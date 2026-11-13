// Nastavenie webu – kedy je DEMO a kedy sa objednávky naozaj odosielajú.
//
// VEREJNÝ WEB (GitHub Pages, doména): ostrý režim LEN ak je vyplnené CLOUD_API nižšie.
//   Kým cloud nie je nasadený (Etapa 9), CLOUD_API ostáva prázdne → web je vždy DEMO.
//   Parameter ?api= sa na verejnej adrese ZÁMERNE ignoruje: inak by stačil podvrhnutý odkaz
//   (…github.io/?api=https://cudzi-server) a údaje zákazníkov by odchádzali na cudzí server.
//
// LOKÁLNY TEST (localhost alebo IP v domácej sieti, tools/dev.py): ostrý režim proti cloudu
//   na porte 9000; ?api=http://adresa:port nastaví iný cloud.
//
// ?demo vynúti demo kdekoľvek.

export const CLOUD_API = "";   // Etapa 9: napr. "https://api.uvpizzeria.sk" – až keď cloud beží

export function resolveConfig(loc, cloudApi = CLOUD_API) {
  const params = new URLSearchParams(loc.search);
  const host = loc.hostname;
  const localNet = host === "localhost" || host === "127.0.0.1"
    || /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)\d+\.\d+$/.test(host);
  const apiBase = (localNet ? params.get("api") || `${loc.protocol}//${host}:9000` : cloudApi).replace(/\/$/, "");
  const demo = params.has("demo") || !apiBase;
  return {
    demo,                                       // TESTOVACIA VERZIA – objednávky sa neodosielajú
    apiBase: demo ? null : apiBase,
    menuUrl: demo ? "menu.json" : `${apiBase}/api/menu`,
    fallbackMenuUrl: "menu.json",               // keď cloud nie je dostupný, menu sa aspoň zobrazí
  };
}

export const CONFIG = resolveConfig(location);
