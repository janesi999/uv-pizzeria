// Nastavenie webu. V Etape 7 sa demo vypne a menu/objednávky pôjdu cez cloudové API.
export const CONFIG = {
  demo: true,                 // TESTOVACIA VERZIA – objednávky sa neodosielajú
  menuUrl: "menu.json",       // statický export: python -m app.export_web
  apiBase: null,              // Etapa 7: adresa cloudového API
};
