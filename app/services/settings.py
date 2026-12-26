"""Prevádzkové nastavenia uložené v tabuľke `settings` (key/value).

Každé nastavenie má definíciu (typ, popis, predvolenú hodnotu). Admin formulár
sa generuje z DEFINITIONS, takže nové nastavenie stačí pridať sem.
"""
import json
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.models import Setting

DAYS = [("po", "Pondelok"), ("ut", "Utorok"), ("st", "Streda"), ("stv", "Štvrtok"),
        ("pi", "Piatok"), ("so", "Sobota"), ("ne", "Nedeľa")]

# Placeholder – otváracie hodiny sú zatiaľ otvorená otázka (SPEC 11).
# "last" = posledná objednávka cez web (prázdne = čas zatvorenia).
DEFAULT_HOURS = {d: {"open": "11:00", "close": "22:00", "last": "", "closed": False} for d, _ in DAYS}


@dataclass(frozen=True)
class SettingDef:
    key: str
    label: str
    type: str  # int | bool | str | hours
    default: Any
    help: str = ""
    group: str = "Všeobecné"
    min: int | None = None


DEFINITIONS: list[SettingDef] = [
    SettingDef("prijimame_web_objednavky", "Prijímame web objednávky", "bool", True,
               "Vypínač pre verejný web.", "Objednávky"),
    SettingDef("telefon", "Telefón pizzerie", "str", "+421 904 877 087",
               "Zobrazí sa na webe, keď sú web objednávky vypnuté.", "Objednávky"),
    SettingDef("web_max_pizz", "Max. pízz vo webovej objednávke", "int", 10,
               "Väčšiu objednávku web odmietne a ukáže telefón. Na pult sa limit nevzťahuje.", "Objednávky", min=1),
    SettingDef("web_schvalenie_nad_pizz", "Webovú objednávku nad toľko pízz najprv schváliť", "int", 5,
               "Aj „čo najskôr“ pôjde do stavu Čaká na schválenie – potvrdí ju pult alebo kuchyňa.",
               "Objednávky", min=0),
    SettingDef("heartbeat_timeout_s", "Výpadok servera po (s)", "int", 120,
               "Ak sa lokálny server neozve cloudu dlhšie, web prestane prijímať objednávky.",
               "Objednávky", min=30),
    SettingDef("zakladna_priprava_min", "Základná príprava (min)", "int", 10, "", "Odhad času", min=0),
    SettingDef("kapacita_pece", "Kapacita pece (pízz naraz)", "int", 4, "", "Odhad času", min=1),
    SettingDef("cas_pecenia_min", "Čas pečenia (min)", "int", 8, "", "Odhad času", min=1),
    SettingDef("manualne_navysenie_min", "Manuálne navýšenie (min)", "int", 0,
               "Napr. +20 v piatok večer.", "Odhad času", min=0),
    SettingDef("schvalenie_limit_min", "Upozorniť na neschválenú objednávku po (min)", "int", 10,
               "", "Odhad času", min=1),
    SettingDef("anonymizacia_mesiacov", "Anonymizovať objednávky po (mesiacoch)", "int", 12,
               "Vymaže sa meno, telefón, adresa a poznámka; počty a sumy ostanú. Lehotu potvrdiť s majiteľom.",
               "Osobné údaje", min=1),
    SettingDef("vymazanie_zakaznikov_mesiacov", "Vymazať zákazníka bez objednávky po (mesiacoch)", "int", 24,
               "Pri ďalšej objednávke sa mu už nedoplní meno ani adresa.", "Osobné údaje", min=1),
    SettingDef("otvaracie_hodiny", "Otváracie hodiny", "hours", DEFAULT_HOURS, "", "Otváracie hodiny"),
]
BY_KEY = {d.key: d for d in DEFINITIONS}

TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _decode(d: SettingDef, raw: str) -> Any:
    if d.type == "int":
        return int(raw)
    if d.type == "bool":
        return raw == "1"
    if d.type == "hours":
        return json.loads(raw)
    return raw


def _encode(d: SettingDef, value: Any) -> str:
    if d.type == "bool":
        return "1" if value else "0"
    if d.type == "hours":
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def get_all(db: Session) -> dict[str, Any]:
    stored = {s.key: s.value for s in db.query(Setting).all()}
    out: dict[str, Any] = {}
    for d in DEFINITIONS:
        try:
            out[d.key] = _decode(d, stored[d.key]) if d.key in stored else d.default
        except (ValueError, json.JSONDecodeError):
            out[d.key] = d.default
    return out


def get(db: Session, key: str) -> Any:
    return get_all(db)[key]


def set_value(db: Session, key: str, value: Any) -> None:
    d = BY_KEY[key]
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=_encode(d, value)))
    else:
        row.value = _encode(d, value)


def ensure_defaults(db: Session) -> int:
    """Doplní chýbajúce nastavenia predvolenými hodnotami. Vráti počet pridaných."""
    existing = {k for (k,) in db.query(Setting.key).all()}
    added = 0
    for d in DEFINITIONS:
        if d.key not in existing:
            db.add(Setting(key=d.key, value=_encode(d, d.default)))
            added += 1
    return added


def _minutes(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


def _last_in_window(open_: str, close: str, last: str) -> bool:
    """open < last ≤ close; zatvorenie aj posledná objednávka môžu byť po polnoci."""
    o, c, x = _minutes(open_), _minutes(close), _minutes(last)
    if c <= o:
        c += 1440
    if x <= o:
        x += 1440
    return o < x <= c


def parse_form(form: dict[str, str]) -> tuple[dict[str, Any], dict[str, str]]:
    """Z formulára (key -> text) vyrobí hodnoty. Vráti (hodnoty, chyby)."""
    values: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for d in DEFINITIONS:
        if d.type == "bool":
            values[d.key] = form.get(d.key) in ("1", "on", "true")
        elif d.type == "int":
            raw = (form.get(d.key) or "").strip()
            try:
                v = int(raw)
                if d.min is not None and v < d.min:
                    raise ValueError
                values[d.key] = v
            except ValueError:
                errors[d.key] = f"Zadaj celé číslo ≥ {d.min if d.min is not None else 0}"
        elif d.type == "hours":
            hours = {}
            for day, label in DAYS:
                closed = form.get(f"{d.key}.{day}.closed") in ("1", "on")
                o = (form.get(f"{d.key}.{day}.open") or "").strip()
                c = (form.get(f"{d.key}.{day}.close") or "").strip()
                last = (form.get(f"{d.key}.{day}.last") or "").strip()
                if not closed and not (TIME_RE.match(o) and TIME_RE.match(c)):
                    errors[f"{d.key}.{day}"] = f"{label}: zadaj čas v tvare HH:MM"
                elif last and not TIME_RE.match(last):
                    errors[f"{d.key}.{day}"] = f"{label}: posledná objednávka v tvare HH:MM"
                elif last and not closed and not _last_in_window(o, c, last):
                    errors[f"{d.key}.{day}"] = f"{label}: posledná objednávka musí byť po otvorení a najneskôr pri zatvorení"
                hours[day] = {"open": o, "close": c, "last": last, "closed": closed}
            values[d.key] = hours
        else:
            values[d.key] = (form.get(d.key) or "").strip()
    return values, errors
