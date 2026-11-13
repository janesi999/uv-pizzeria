"""Čas: v DB ukladáme UTC (naive), zobrazujeme v čase pizzerie."""
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Bratislava")


def now_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def now_local() -> datetime:
    return datetime.now(TZ)


def to_local(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC).astimezone(TZ)


def local_to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(UTC).replace(tzinfo=None)


def local_day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(0), tzinfo=TZ)
    end = start + timedelta(days=1)
    return local_to_utc(start), local_to_utc(end)


def dmhm(dt: datetime | None) -> str:
    loc = to_local(dt)
    return loc.strftime("%-d. %-m. %H:%M") if loc else ""


def hhmm(dt: datetime | None) -> str:
    loc = to_local(dt)
    return loc.strftime("%H:%M") if loc else ""
