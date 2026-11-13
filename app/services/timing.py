"""Odhad času a pravidlá pre objednávky na čas (SPEC 8).

    odhad = základná_príprava
          + ceil((pizze_v_kuchyni + pizze_tejto_objednávky) / kapacita_pece) × čas_pečenia
          + manuálne_navýšenie
          + čas_rozvozu_zóny (len pri rozvoze)

Pizze tejto objednávky sa rátajú tiež – inak by pri prázdnej kuchyni vyšlo pečenie 0 min.
"""
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session, selectinload

from app.models import Order
from app.services import settings as settings_svc
from app.timeutil import TZ, now_local, now_utc, to_local

IN_KITCHEN = ("prijata", "pecie_sa")
# objednávka na čas zaťažuje pec, len ak má byť hotová v najbližších X minútach
HORIZON_MIN = 30
ROUND_TO_MIN = 5
MAX_BOOST_MIN = 120


@dataclass(frozen=True)
class Estimate:
    minutes: int          # spolu – kedy to zákazník dostane
    kitchen_minutes: int  # kedy bude upečené
    delivery_minutes: int
    queue_pizzas: int     # pizze, ktoré už sú v kuchyni

    @property
    def ready_at_local(self) -> datetime:
        return round_up(now_local() + timedelta(minutes=self.minutes))


def round_up(dt: datetime, step: int = ROUND_TO_MIN) -> datetime:
    dt = dt.replace(second=0, microsecond=0) + (timedelta(minutes=1) if dt.second or dt.microsecond else timedelta())
    extra = (-dt.minute) % step
    return dt + timedelta(minutes=extra)


def pizzas_in_kitchen(db: Session) -> int:
    limit = now_utc() + timedelta(minutes=HORIZON_MIN)
    orders = db.query(Order).options(selectinload(Order.items)).filter(Order.status.in_(IN_KITCHEN)).all()
    return sum(o.pizza_count for o in orders if o.requested_time is None or o.ready_by <= limit)


def estimate(db: Session, order_type: str, zone_minutes: int | None, new_pizzas: int,
             queue: int | None = None) -> Estimate:
    """queue = pizze v kuchyni; ak nie je zadané, spočíta sa z objednávok (cloud ho berie z heartbeatu)."""
    s = settings_svc.get_all(db)
    if queue is None:
        queue = pizzas_in_kitchen(db)
    batches = math.ceil((queue + max(new_pizzas, 1)) / max(s["kapacita_pece"], 1))
    kitchen = s["zakladna_priprava_min"] + batches * s["cas_pecenia_min"] + s["manualne_navysenie_min"]
    delivery = (zone_minutes or 0) if order_type == "rozvoz" else 0
    return Estimate(kitchen + delivery, kitchen, delivery, queue)


# ---------- otváracie hodiny ----------

DAY_KEYS = [d for d, _ in settings_svc.DAYS]  # po..ne = weekday() 0..6


def _window(hours: dict, day: date) -> tuple[datetime, datetime] | None:
    h = hours.get(DAY_KEYS[day.weekday()]) or {}
    if h.get("closed") or not h.get("open") or not h.get("close"):
        return None
    o = datetime.combine(day, datetime.strptime(h["open"], "%H:%M").time(), tzinfo=TZ)
    c = datetime.combine(day, datetime.strptime(h["close"], "%H:%M").time(), tzinfo=TZ)
    if c <= o:  # zatvára po polnoci
        c += timedelta(days=1)
    return o, c


def accepting_window(hours: dict, day: date) -> tuple[datetime, datetime] | None:
    """Kedy web prijíma objednávky v daný deň: [otvorenie, posledná objednávka] – koniec VRÁTANE celej minúty.
    Bez vyplnenej poslednej objednávky platí čas zatvorenia."""
    w = _window(hours, day)
    if w is None:
        return None
    last = (hours.get(DAY_KEYS[day.weekday()]) or {}).get("last") or ""
    if not last:
        return w[0], w[1]
    end = datetime.combine(day, datetime.strptime(last, "%H:%M").time(), tzinfo=TZ)
    if end <= w[0]:  # posledná objednávka po polnoci
        end += timedelta(days=1)
    return w[0], min(end, w[1])


def accepting_at(hours: dict, dt_local: datetime) -> bool:
    """Prijíma web objednávky v tejto chvíli? 22:45:59 pri poslednej 22:45 ešte áno, 22:46 už nie."""
    minute = dt_local.replace(second=0, microsecond=0)
    for day in (dt_local.date(), dt_local.date() - timedelta(days=1)):
        w = accepting_window(hours, day)
        if w and w[0] <= minute <= w[1]:
            return True
    return False


def last_order_today(hours: dict, dt_local: datetime) -> str | None:
    """HH:MM poslednej objednávky dnes (ak je vyplnená), pre správu zákazníkovi."""
    h = hours.get(DAY_KEYS[dt_local.weekday()]) or {}
    return h.get("last") or None


# ---------- pracovný deň (SPEC 4.3: objednávky po polnoci pri neskorom zatváraní patria k predošlému dňu) ----------

AFTER_CLOSE_GRACE = timedelta(hours=1)  # objednávky prijaté chvíľu po zatvorení (pult) patria ešte k tomu dňu


def day_start(hours: dict, day: date) -> datetime:
    """Začiatok pracovného dňa `day` (lokálne, aware): polnoc, alebo neskôr, ak predošlý deň zatvára po polnoci."""
    midnight = datetime.combine(day, datetime.min.time(), tzinfo=TZ)
    prev = _window(hours, day - timedelta(days=1))
    if prev and prev[1] > midnight:
        return prev[1] + AFTER_CLOSE_GRACE
    return midnight


def business_day(hours: dict, dt_local: datetime) -> date:
    d = dt_local.date()
    return d if dt_local >= day_start(hours, d) else d - timedelta(days=1)


def business_day_bounds_utc(hours: dict, day: date) -> tuple[datetime, datetime]:
    from app.timeutil import local_to_utc
    return local_to_utc(day_start(hours, day)), local_to_utc(day_start(hours, day + timedelta(days=1)))


def current_business_day(db: Session) -> date:
    return business_day(settings_svc.get(db, "otvaracie_hodiny"), now_local())


def today_bounds_utc(db: Session) -> tuple[datetime, datetime]:
    """Hranice aktuálneho pracovného dňa v UTC (pre „dnešné“ objednávky)."""
    hours = settings_svc.get(db, "otvaracie_hodiny")
    return business_day_bounds_utc(hours, business_day(hours, now_local()))


def is_open_at(hours: dict, dt_local: datetime) -> bool:
    for day in (dt_local.date(), dt_local.date() - timedelta(days=1)):
        w = _window(hours, day)
        if w and w[0] <= dt_local < w[1]:
            return True
    return False


# ---------- objednávka na čas ----------

def requested_time_warnings(db: Session, requested_local: datetime, est: Estimate) -> list[str]:
    """Upozornenia k zvolenému času. Pult ich len zobrazí, web (Etapa 7) ich bude brať ako chybu."""
    out = []
    earliest = est.ready_at_local
    if requested_local < earliest:
        out.append(f"Zvolený čas je skôr, ako sa dá stihnúť – najskôr o {earliest:%H:%M} (odhad {est.minutes} min).")
    if not is_open_at(settings_svc.get(db, "otvaracie_hodiny"), requested_local):
        out.append("Zvolený čas je mimo otváracích hodín.")
    return out


def proposal_suggestions(order: Order, count: int = 4) -> list[str]:
    """Časy, ktoré kuchyňa môže jedným ťuknutím navrhnúť (každých 15 min po zvolenom čase)."""
    base = to_local(order.requested_time) if order.requested_time else now_local()
    start = max(base + timedelta(minutes=15), now_local() + timedelta(minutes=15))
    first = round_up(start, 15)
    return [(first + timedelta(minutes=15 * i)).strftime("%H:%M") for i in range(count)]


def set_boost(db: Session, minutes: int) -> int:
    minutes = max(0, min(MAX_BOOST_MIN, int(minutes)))
    settings_svc.set_value(db, "manualne_navysenie_min", minutes)
    return minutes
