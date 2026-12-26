"""Záťažový test (SPEC 10a): 500 pízz za deň vrátane špičky 80 pízz za hodinu.

    source .venv/bin/activate
    python tools/zataz.py                 # 90 dní histórie + dnešok, ~1–2 min
    python tools/zataz.py --dni 400       # aj s ročnou históriou (pomalšie generovanie)

Pracuje VÝHRADNE s dočasnými databázami – tvoju databázu ani .env nepoužije.
Spustí skutočný lokálny server aj cloud (uvicorn), naplní ich dátami a zmeria:
  1. každú obrazovku / akciu zvlášť (pult, kuchyňa, rozvozár, vyúčtovanie, admin, cloud),
  2. špičku: pult, kuchyňa a 2 rozvozári sa obnovujú naraz, kým pribúdajú objednávky a menia sa stavy.
Na konci vypíše tabuľku (medián, 95. percentil, maximum) a porovná ju s limitmi.
"""
import argparse
import json
import os
import random
import secrets
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from http.cookiejar import CookieJar
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

# hodinový profil dňa (pizze za hodinu, od najstaršej po aktuálnu); posledná hodina = špička 80
PROFILE = [15, 30, 35, 25, 20, 30, 45, 60, 75, 85, 80]
PROFILE[-2] += 500 - sum(PROFILE)  # spolu presne 500
PEAK = PROFILE[-1]

# limity (ms, 95. percentil) – čo ešte personál vníma ako okamžité
LIMITS = {"stránka": 500, "fragment": 300, "akcia": 400, "vyúčtovanie": 1000, "cloud": 300, "admin": 1000}


# ---------- príprava ----------

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(cmd: list[str], env: dict) -> None:
    r = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"Príkaz zlyhal: {' '.join(cmd)}\n{r.stderr[-2000:]}")


def prepare(tmp: Path, days: int, rng: random.Random) -> dict:
    local_url = f"sqlite:///{tmp / 'pizzeria.db'}"
    cloud_url = f"sqlite:///{tmp / 'cloud.db'}"
    base = {**os.environ, "PYTHONUNBUFFERED": "1", "RETENTION_TASK": "0", "CLOUD_URL": "", "DEBUG": "false"}
    for url in (local_url, cloud_url):
        run([PY, "-m", "alembic", "upgrade", "head"], {**base, "DATABASE_URL": url})
    run([PY, "-m", "app.seed"], {**base, "DATABASE_URL": local_url})

    # od tohto bodu pracujeme priamo s dočasnou DB pizzerie
    os.environ.update({"DATABASE_URL": local_url, "RETENTION_TASK": "0", "CLOUD_URL": ""})
    sys.path.insert(0, str(ROOT))
    from sqlalchemy import insert
    from sqlalchemy.orm import sessionmaker

    from app.db import make_engine
    from app.models import Customer, DeliveryZone, Order, OrderItem, Pizza
    from app.schemas import OrderIn
    from app.services import auth, couriers, orders as svc, settings as settings_svc
    from app.timeutil import TZ, local_to_utc, now_local, now_utc

    engine = make_engine(local_url)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    settings_svc.set_value(db, "otvaracie_hodiny", {d: {"open": "00:00", "close": "00:00", "last": "", "closed": False}
                                                    for d, _ in settings_svc.DAYS})
    settings_svc.set_value(db, "web_schvalenie_nad_pizz", 50)
    zones = [DeliveryZone(name=n, fee_cents=f, min_order_cents=0, delivery_minutes=m)
             for n, f, m in (("Centrum", 150, 15), ("Štefultov", 200, 20), ("Banská Belá", 300, 25), ("Hodruša", 400, 35))]
    db.add_all(zones)
    users = {"pult": auth.create_user(db, "Pult", "pult", "1111"), "pekar": auth.create_user(db, "Pekár", "pekar", "2222"),
             "admin": auth.create_user(db, "Admin", "admin", "3333")}
    riders = []
    for i, name in enumerate(("Peter", "Ivan", "Marek", "Jozef")):
        u = auth.create_user(db, name, "rozvozar", "4444")
        u.color = ["#d62828", "#1d4ed8", "#15803d", "#c2410c"][i]
        riders.append(u)
    db.commit()
    pizzas = [p.id for p in db.query(Pizza).all()]
    phones = [f"+4219{rng.randint(0, 99999999):08d}" for _ in range(3000)]

    # --- história (rýchly hromadný zápis) ---
    t0 = time.perf_counter()
    if days:
        cust_rows = [{"phone": p, "name": f"Zákazník {i}", "last_address": f"Ulica {i}", "created_at": now_utc() - timedelta(days=days)}
                     for i, p in enumerate(phones)]
        db.execute(insert(Customer), cust_rows)
        cust_ids = {c.phone: c.id for c in db.query(Customer).all()}
        order_rows, item_rows = [], []
        for d in range(days, 0, -1):
            day = (now_local() - timedelta(days=d)).date()
            n = 1
            for hour_idx, hour_pizzas in enumerate(PROFILE):
                left = hour_pizzas
                while left > 0:
                    qty = min(left, rng.choice((1, 1, 2, 2, 3, 4)))
                    left -= qty
                    oid = secrets.token_hex(16)
                    typ = rng.choices(("rozvoz", "osobny_odber", "na_mieste"), (6, 3, 1))[0]
                    phone = rng.choice(phones)
                    created = local_to_utc(datetime.combine(day, datetime.min.time(), tzinfo=TZ)
                                           + timedelta(hours=11 + hour_idx, minutes=rng.randint(0, 59)))
                    z = rng.choice(zones)
                    order_rows.append({
                        "id": oid, "daily_number": n, "source": "telefon", "type": typ, "status":
                        "dorucena" if typ == "rozvoz" else "vydana", "customer_id": cust_ids[phone],
                        "name": "Zákazník", "phone": phone, "address": "Ulica 1" if typ == "rozvoz" else "",
                        "zone_id": z.id if typ == "rozvoz" else None, "zone_name": z.name if typ == "rozvoz" else "",
                        "payment": rng.choice(("hotovost", "karta", "stravenky")), "note": "",
                        "subtotal_cents": 800 * qty, "delivery_fee_cents": z.fee_cents if typ == "rozvoz" else 0,
                        "total_cents": 800 * qty + (z.fee_cents if typ == "rozvoz" else 0), "delivery_minutes": 0,
                        "courier_id": rng.choice(riders).id if typ == "rozvoz" else None,
                        "created_at": created, "updated_at": created + timedelta(minutes=40)})
                    item_rows.append({"order_id": oid, "pizza_id": rng.choice(pizzas), "pizza_number": 1,
                                      "pizza_name": "Margherita", "unit_price_cents": 800, "qty": qty, "note": "", "folded": False})
                    n += 1
            if len(order_rows) > 5000:
                db.execute(insert(Order), order_rows)
                db.execute(insert(OrderItem), item_rows)
                order_rows, item_rows = [], []
        if order_rows:
            db.execute(insert(Order), order_rows)
            db.execute(insert(OrderItem), item_rows)
        db.commit()
    history_s = time.perf_counter() - t0

    # --- dnešok: 500 pízz cez skutočnú logiku objednávok ---
    t0 = time.perf_counter()
    now = now_local()
    day_start = now.replace(hour=0, minute=1, second=0, microsecond=0)
    span = min(timedelta(hours=len(PROFILE)), now - day_start)  # skoro ráno sa deň „stlačí“ do času od polnoci
    hour_len = span / len(PROFILE)
    today = []
    for hour_idx, hour_pizzas in enumerate(PROFILE):
        left = hour_pizzas
        while left > 0:
            qty = min(left, rng.choice((1, 1, 2, 2, 3)))
            left -= qty
            typ = rng.choices(("rozvoz", "osobny_odber", "na_mieste"), (6, 3, 1))[0]
            data = OrderIn(type=typ, phone=rng.choice(phones), name="Zákazník", address="Ulica 1",
                           zone_id=rng.choice(zones).id if typ == "rozvoz" else None,
                           payment=rng.choice(("hotovost", "karta", "stravenky")),
                           items=[{"pizza_id": rng.choice(pizzas), "qty": qty,
                                   "extra_ids": [], "surcharge_codes": rng.choice(([], [], ["plnene_kraje"]))}])
            o = svc.create_order(db, data, created_by="Pult")
            o.created_at = local_to_utc(now - span + hour_idx * hour_len + rng.random() * hour_len)
            today.append((o, hour_idx))
    # stavy: staršie objednávky sú ukončené (s rozvozárom), posledná hodina je rozpracovaná
    for o, hour_idx in today:
        if hour_idx < len(PROFILE) - 1:
            for to in ("pecie_sa", "upecena", "na_ceste" if o.type == "rozvoz" else "vydana", "dorucena"):
                if to in svc.next_statuses(o):
                    svc.change_status(db, o, to)
            if o.type == "rozvoz" and rng.random() > 0.05:
                o.courier_id = rng.choice(riders).id
        else:
            for to in rng.choice(([], ["pecie_sa"], ["pecie_sa", "upecena"])):
                svc.change_status(db, o, to)
    db.commit()
    today_s = time.perf_counter() - t0

    from app.services import retention, sync, timing
    t0 = time.perf_counter()
    ret = retention.run(db)
    retention_s = time.perf_counter() - t0
    menu_body, _ = sync._menu_body(db)
    est = timing.estimate(db, "rozvoz", 20, 2)
    stats = {
        "today_orders": len(today), "today_pizzas": sum(o.pizza_count for o, _ in today), "peak_pizzas": PEAK,
        "active": sum(o.status in ("prijata", "pecie_sa", "upecena") for o, _ in today),
        "history_orders": db.query(Order).count() - len(today), "customers": db.query(Customer).count(),
        "history_s": history_s, "today_s": today_s, "queue": est.queue_pizzas, "estimate": est.minutes,
        "settlement_rows": len(couriers.settlement(db, timing.current_business_day(db)).couriers),
        "retention_s": retention_s, "anonymized": ret.anonymized_orders, "deleted": ret.deleted_customers,
    }
    ids = {"users": {k: u.id for k, u in users.items()}, "riders": [u.id for u in riders],
           "pizzas": pizzas, "zones": [z.id for z in zones],
           "active": [(o.id, o.status) for o, _ in today if o.status in ("prijata", "pecie_sa")],
           "baked": [o.id for o, _ in today if o.status == "upecena" and o.type == "rozvoz"]}
    db.close()
    engine.dispose()
    return {"local_url": local_url, "cloud_url": cloud_url, "base": base, "stats": stats, "ids": ids, "menu": menu_body}


# ---------- HTTP ----------

class Client:
    def __init__(self, base: str, headers: dict | None = None):
        self.base = base
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.headers = headers or {}

    def call(self, method: str, path: str, form: dict | None = None, js: dict | None = None,
             body: list | None = None) -> tuple[int, float]:
        """Vráti (kód, ms); ak je zadané `body` (zoznam), pridá doň telo odpovede."""
        data, h = None, dict(self.headers)
        if form is not None:
            data, h["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
        if js is not None:
            data, h["Content-Type"] = json.dumps(js).encode(), "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        t = time.perf_counter()
        try:
            with self.op.open(req, timeout=30) as r:
                raw = r.read()
                if body is not None:
                    body.append(raw)
                # presmerovanie na prihlásenie = meriame nesprávnu stránku → započítať ako chybu
                code = 401 if "/prihlasenie" in r.geturl() and not path.startswith("/prihlasenie") else r.status
        except urllib.error.HTTPError as e:
            e.read()
            code = e.code
        return code, (time.perf_counter() - t) * 1000

    def login(self, user_id: int, pin: str) -> "Client":
        req = urllib.request.Request(self.base + "/prihlasenie", method="POST",
                                     data=urllib.parse.urlencode({"user_id": user_id, "pin": pin}).encode())
        with self.op.open(req, timeout=30) as r:
            r.read()
            assert "/prihlasenie" not in r.geturl(), "prihlásenie zlyhalo"
        return self


def start(env: dict, port: int, log: Path) -> subprocess.Popen:
    p = subprocess.Popen([PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port),
                          "--log-level", "warning"], cwd=ROOT, env=env, stdout=log.open("w"), stderr=subprocess.STDOUT)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1).read()
            return p
        except OSError:
            time.sleep(0.1)
    p.kill()
    sys.exit(f"Server na porte {port} sa nespustil – pozri {log}")


# ---------- meranie ----------

class Results:
    def __init__(self):
        self.data: dict[tuple[str, str], list[float]] = {}
        self.errors: dict[tuple[str, str], int] = {}
        self.lock = threading.Lock()

    def add(self, group: str, name: str, code: int, ms: float, ok=(200, 303)) -> None:
        with self.lock:
            self.data.setdefault((group, name), []).append(ms)
            if code not in ok:
                self.errors[(group, name)] = self.errors.get((group, name), 0) + 1


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


def report(title: str, res: Results, kinds: dict[str, str]) -> bool:
    print(f"\n{title}")
    print(f"  {'čo':<44} {'n':>4} {'medián':>8} {'p95':>8} {'max':>8}  limit p95")
    ok_all = True
    for (group, name), vals in res.data.items():
        kind = kinds.get(name) or ("cloud" if group == "cloud" else "fragment")
        limit = LIMITS[kind]
        p95 = pct(vals, 95)
        errs = res.errors.get((group, name), 0)
        ok = p95 <= limit and not errs
        ok_all &= ok
        flag = "OK" if ok else ("CHYBY" if errs else "POMALÉ")
        print(f"  {group + ' · ' + name:<44} {len(vals):>4} {statistics.median(vals):>7.0f}ms {p95:>7.0f}ms "
              f"{max(vals):>7.0f}ms  {limit:>5}ms {flag}{f' ({errs} chýb)' if errs else ''}")
    return ok_all


def measure_single(local: str, cloud: str, prep: dict, reps: int, rng: random.Random) -> Results:
    ids, res = prep["ids"], Results()
    pult = Client(local).login(ids["users"]["pult"], "1111")
    pekar = Client(local).login(ids["users"]["pekar"], "2222")
    admin = Client(local).login(ids["users"]["admin"], "3333")
    rider = Client(local).login(ids["riders"][0], "4444")
    order = {"type": "rozvoz", "phone": "0904 111 222", "name": "Test", "address": "Námestie 1",
             "zone_id": ids["zones"][0], "payment": "hotovost",
             "items": [{"pizza_id": ids["pizzas"][0], "qty": 2}]}
    for _ in range(reps):
        res.add("pult", "stránka /pult", *pult.call("GET", "/pult"))
        res.add("pult", "zoznam (živá aktualizácia)", *pult.call("GET", "/pult/zoznam"))
        res.add("pult", "ukončené – 1. strana", *pult.call("GET", "/pult/ukoncene"))
        res.add("pult", "ukončené – posledná strana", *pult.call("GET", "/pult/ukoncene?strana=99"))
        res.add("pult", "výpočet ceny", *pult.call("POST", "/pult/api/cena", js=order))
        res.add("pult", "zákazník podľa telefónu", *pult.call("GET", "/pult/api/zakaznik?telefon=0904111222"))
        res.add("kuchyňa", "stránka /kuchyna", *pekar.call("GET", "/kuchyna"))
        res.add("kuchyňa", "tabuľa (živá aktualizácia)", *pekar.call("GET", "/kuchyna/tabula"))
        res.add("rozvozár", "mobil /rozvoz", *rider.call("GET", "/rozvoz"))
        res.add("vyúčtovanie", "dnešok (500 pízz)", *pult.call("GET", "/vyuctovanie"))
        res.add("vyúčtovanie", "deň z histórie", *pult.call("GET", f"/vyuctovanie?den={(datetime.now() - timedelta(days=3)).date()}"))
        res.add("admin", "zákazníci", *admin.call("GET", "/admin/zakaznici"))
        res.add("admin", "zákazníci – hľadanie", *admin.call("GET", "/admin/zakaznici?q=0904"))
    # zápisy (menia dáta – každý raz na inej objednávke)
    for _ in range(reps):
        res.add("pult", "uloženie objednávky", *pult.call("POST", "/pult/api/objednavky", js=order))
    for oid, status in ids["active"][:reps]:
        res.add("kuchyňa", "zmena stavu (Pečie sa / Upečené)",
                *pekar.call("POST", f"/kuchyna/objednavka/{oid}/stav",
                            form={"to": "pecie_sa" if status == "prijata" else "upecena"}), ok=(200,))
    for oid in ids["baked"][:reps]:
        res.add("pult", "priradenie rozvozára",
                *pult.call("POST", f"/pult/objednavka/{oid}/rozvozar", form={"courier_id": rng.choice(ids["riders"])}))

    # cloud
    sync_c = Client(cloud, {"Authorization": f"Bearer {prep['token']}"})
    web = Client(cloud)
    web_order = {**order, "consent": True, "type": "osobny_odber", "address": "", "zone_id": None}
    for _ in range(reps):
        res.add("cloud", "menu pre web", *web.call("GET", "/api/menu"))
        res.add("cloud", "stav (prijímame?)", *web.call("GET", "/api/stav"))
        res.add("cloud", "objednávka z webu", *web.call("POST", "/api/objednavky", js=web_order))
    res.add("cloud", f"synchronizácia ({reps} objednávok vo fronte)", *sync_c.call("POST", "/sync/poll", js={
        "heartbeat": {"accepting": True, "queue_pizzas": 20}, "wait": 0}))
    for _ in range(reps - 1):
        res.add("cloud", "synchronizácia (heartbeat)", *sync_c.call("POST", "/sync/poll", js={
            "heartbeat": {"accepting": True, "queue_pizzas": 20}, "wait": 0}))
    return res


def measure_peak(local: str, prep: dict, seconds: float, rng: random.Random, reps: int) -> tuple[Results, int]:
    """Špička: 4 zariadenia sa obnovujú naraz, kým pult zapisuje objednávky a kuchyňa mení stavy."""
    ids, res, stop = prep["ids"], Results(), threading.Event()
    created = [0]
    new_orders: list[str] = []  # pult ich uloží, kuchyňa ich posúva ďalej
    # za hodinu 80 pízz ≈ 1 objednávka každé ~1,5 min; tu 10× zrýchlene, aby sa za pár sekúnd ukázal vplyv zápisov
    def writer():
        c = Client(local).login(ids["users"]["pult"], "1111")
        while not stop.is_set():
            out: list = []
            code, ms = c.call("POST", "/pult/api/objednavky", js={
                "type": "osobny_odber", "phone": "0904 222 333", "name": "Špička", "payment": "karta",
                "items": [{"pizza_id": rng.choice(ids["pizzas"]), "qty": rng.choice((1, 2, 3))}]}, body=out)
            res.add("špička", "pult: uloženie objednávky", code, ms)
            if code == 200:
                new_orders.append(json.loads(out[0])["id"])
            created[0] += 1
            stop.wait(0.8)

    def kitchen_writer():
        c = Client(local).login(ids["users"]["pekar"], "2222")
        baking: list[str] = []
        while not stop.is_set():
            if new_orders:                      # nová objednávka → Pečie sa
                oid, to = new_orders.pop(0), "pecie_sa"
                baking.append(oid)
            elif baking:                        # inak dopiecť najstaršiu → Upečené
                oid, to = baking.pop(0), "upecena"
            else:
                stop.wait(0.2)
                continue
            out: list = []
            code, ms = c.call("POST", f"/kuchyna/objednavka/{oid}/stav", form={"to": to}, body=out)
            # kuchyňa pri chybe vracia tabuľu s hláškou (200) – skutočnú chybu poznáme podľa textu
            res.add("špička", "kuchyňa: zmena stavu", 409 if b"kalert" in out[0] else code, ms, ok=(200,))
            stop.wait(0.6)

    def reader(name: str, user_id: int, pin: str, path: str):
        c = Client(local).login(user_id, pin)
        while not stop.is_set():
            res.add("špička", name, *c.call("GET", path))
            stop.wait(0.25)  # každá zmena vyvolá obnovenie na všetkých zariadeniach

    threads = [threading.Thread(target=writer), threading.Thread(target=kitchen_writer),
               threading.Thread(target=reader, args=("pult: zoznam", ids["users"]["pult"], "1111", "/pult/zoznam")),
               threading.Thread(target=reader, args=("kuchyňa: tabuľa", ids["users"]["pekar"], "2222", "/kuchyna/tabula")),
               threading.Thread(target=reader, args=("rozvozár 1: mobil", ids["riders"][0], "4444", "/rozvoz")),
               threading.Thread(target=reader, args=("rozvozár 2: mobil", ids["riders"][1], "4444", "/rozvoz"))]
    for t in threads:
        t.start()
    time.sleep(seconds)
    stop.set()
    for t in threads:
        t.join()
    return res, created[0]


KINDS = {"stránka /pult": "stránka", "stránka /kuchyna": "stránka", "mobil /rozvoz": "stránka",
         "rozvozár 1: mobil": "stránka", "rozvozár 2: mobil": "stránka",
         "uloženie objednávky": "akcia", "pult: uloženie objednávky": "akcia", "výpočet ceny": "akcia",
         "zmena stavu (Pečie sa / Upečené)": "akcia", "kuchyňa: zmena stavu": "akcia", "priradenie rozvozára": "akcia",
         "dnešok (500 pízz)": "vyúčtovanie", "deň z histórie": "vyúčtovanie",
         "zákazníci": "admin", "zákazníci – hľadanie": "admin",
         "menu pre web": "cloud", "stav (prijímame?)": "cloud", "objednávka z webu": "cloud",
         "synchronizácia (heartbeat)": "cloud"}


def main() -> None:
    ap = argparse.ArgumentParser(description="Záťažový test: 500 pízz za deň, špička 80 pízz/h")
    ap.add_argument("--dni", type=int, default=90, help="dni histórie v databáze (predvolene 90)")
    ap.add_argument("--opakovania", type=int, default=30, help="koľkokrát zmerať každú obrazovku")
    ap.add_argument("--spicka-s", type=float, default=20, help="dĺžka simulácie špičky v sekundách")
    ap.add_argument("--nechat", action="store_true", help="nemazať dočasné databázy (vypíše cestu)")
    args = ap.parse_args()
    rng = random.Random(42)

    tmp = Path(tempfile.mkdtemp(prefix="uv-zataz-"))
    procs = []
    try:
        print(f"Pripravujem dáta (história {args.dni} dní + dnešok 500 pízz)…")
        prep = prepare(tmp, args.dni, rng)
        st = prep["stats"]
        print(f"  dnes: {st['today_orders']} objednávok, {st['today_pizzas']} pízz, špička {st['peak_pizzas']} pízz/h, "
              f"rozpracovaných {st['active']}")
        print(f"  história: {st['history_orders']} objednávok, {st['customers']} zákazníkov "
              f"(vygenerované za {st['history_s']:.1f} s + dnešok {st['today_s']:.1f} s)")
        print(f"  databáza: {(tmp / 'pizzeria.db').stat().st_size / 1e6:.1f} MB")
        print(f"  čistenie osobných údajov: {st['retention_s'] * 1000:.0f} ms "
              f"(anonymizovaných {st['anonymized']} objednávok, vymazaných {st['deleted']} zákazníkov)")
        print(f"  odhad pri plnej kuchyni: {st['queue']} pízz v kuchyni → rozvoz 2 pizze ~{st['estimate']} min")

        token = secrets.token_urlsafe(24)
        prep["token"] = token
        lp, cp = free_port(), free_port()
        procs.append(start({**prep["base"], "APP_MODE": "local", "DATABASE_URL": prep["local_url"],
                            "SECRET_KEY": secrets.token_urlsafe(24)}, lp, tmp / "lokal.log"))
        procs.append(start({**prep["base"], "APP_MODE": "cloud", "DATABASE_URL": prep["cloud_url"], "SYNC_TOKEN": token,
                            "ORDER_RATE_LIMIT": "100000"}, cp, tmp / "cloud.log"))
        local, cloud = f"http://127.0.0.1:{lp}", f"http://127.0.0.1:{cp}"
        sync_c = Client(cloud, {"Authorization": f"Bearer {token}"})
        assert sync_c.call("PUT", "/sync/menu", js=prep["menu"])[0] == 200
        assert sync_c.call("POST", "/sync/poll", js={"heartbeat": {"accepting": True}, "wait": 0})[0] == 200

        print(f"Meriam jednotlivé obrazovky ({args.opakovania}×)…")
        single = measure_single(local, cloud, prep, args.opakovania, rng)
        print(f"Simulujem špičku {args.spicka_s:.0f} s (pult + kuchyňa + 2 rozvozári naraz)…")
        peak, created = measure_peak(local, prep, args.spicka_s, rng, args.opakovania)

        ok1 = report("JEDNOTLIVO", single, KINDS)
        ok2 = report(f"ŠPIČKA – 6 zariadení naraz, počas nej uložených {created} objednávok", peak, KINDS)
        print("\nVýsledok:", "VŠETKO V LIMITE ✔" if ok1 and ok2 else "NIEČO JE NAD LIMITOM ✘")
        print("Pozn.: merané na tomto počítači; mini PC v pizzerii môže byť pomalší – pustite test aj na ňom.")
        if args.nechat:
            print(f"Dočasné databázy a logy: {tmp}")
        sys.exit(0 if ok1 and ok2 else 1)
    finally:
        for p in procs:
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        if not args.nechat:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
