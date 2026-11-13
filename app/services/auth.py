"""Používatelia, PIN kódy a prihlásenie (SPEC 4, 10).

- PIN sa ukladá len ako hash (PBKDF2-SHA256 so soľou).
- Po MAX_ATTEMPTS zlých pokusoch sa účet na LOCK_MINUTES zamkne (4-miestny PIN sa inak dá uhádnuť).
- Prihlásenie je podpísaná cookie: id používateľa, „generácia“ a čas vydania.
  Zmena PIN-u alebo deaktivácia zvýši generáciu → staré cookie na všetkých zariadeniach prestanú platiť.
"""
import base64
import hashlib
import hmac
import re
import secrets
import time
from datetime import timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.user import ROLES, User
from app.timeutil import now_utc

PBKDF2_ITERATIONS = 200_000
MAX_ATTEMPTS = 5
LOCK_MINUTES = 5
SESSION_COOKIE = "uv_session"
SESSION_DAYS = 30
RENEW_AFTER_SECONDS = 24 * 3600  # cookie sa predĺži najviac raz denne

# kam sa kto dostane a kam ide po prihlásení
ROLE_HOME = {"admin": "/pult", "pult": "/pult", "pekar": "/kuchyna", "rozvozar": "/rozvoz"}


class AuthError(ValueError):
    pass


# ---------- PIN ----------

def validate_pin(pin: str) -> str | None:
    if not re.fullmatch(r"\d{4,8}", pin or ""):
        return "PIN musí mať 4 až 8 číslic"
    return None


def hash_pin(pin: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_pin(pin: str, stored: str) -> bool:
    try:
        algo, iters, salt, digest = stored.split("$")
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    dk = hashlib.pbkdf2_hmac("sha256", (pin or "").encode(), bytes.fromhex(salt), int(iters))
    return hmac.compare_digest(dk.hex(), digest)


# ---------- prihlásenie ----------

def authenticate(db: Session, user_id: int, pin: str) -> User:
    """Overí PIN. Pri chybe zvýši počítadlo a vyhodí AuthError so správou pre používateľa."""
    user = db.get(User, user_id)
    if user is None or not user.active:
        raise AuthError("Používateľ neexistuje")
    now = now_utc()
    if user.locked_until and user.locked_until > now:
        minutes = int((user.locked_until - now).total_seconds() // 60) + 1
        raise AuthError(f"Príliš veľa zlých pokusov. Skús znova o {minutes} min.")
    if not verify_pin(pin, user.pin_hash):
        user.failed_attempts += 1
        left = MAX_ATTEMPTS - user.failed_attempts
        if left <= 0:
            user.failed_attempts = 0
            user.locked_until = now + timedelta(minutes=LOCK_MINUTES)
            db.commit()
            raise AuthError(f"Zlý PIN. Účet je na {LOCK_MINUTES} min zamknutý.")
        db.commit()
        raise AuthError(f"Zlý PIN. Zostáva pokusov: {left}")
    user.failed_attempts = 0
    user.locked_until = None
    user.last_login_at = now
    db.commit()
    return user


# ---------- cookie ----------

def _sign(payload: str) -> str:
    key = get_settings().secret_key.encode()
    mac = hmac.new(key, payload.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")


def make_session(user: User, now: float | None = None) -> str:
    payload = f"{user.id}.{user.session_gen}.{int(now if now is not None else time.time())}"
    return f"{payload}.{_sign(payload)}"


def read_session(value: str | None, now: float | None = None) -> tuple[int, int, int] | None:
    """Vráti (user_id, gen, vydané) alebo None, ak je cookie neplatná / vypršaná."""
    if not value:
        return None
    try:
        uid, gen, issued, sig = value.split(".")
        payload = f"{uid}.{gen}.{issued}"
        if not hmac.compare_digest(sig, _sign(payload)):
            return None
        uid_i, gen_i, issued_i = int(uid), int(gen), int(issued)
    except ValueError:
        return None
    now = now if now is not None else time.time()
    if now - issued_i > SESSION_DAYS * 86400 or issued_i > now + 300:
        return None
    return uid_i, gen_i, issued_i


def user_from_session(db: Session, value: str | None) -> tuple[User | None, bool]:
    """(používateľ, treba_predĺžiť_cookie)."""
    data = read_session(value)
    if data is None:
        return None, False
    uid, gen, issued = data
    user = db.get(User, uid)
    if user is None or not user.active or user.session_gen != gen:
        return None, False
    return user, time.time() - issued > RENEW_AFTER_SECONDS


# ---------- správa používateľov ----------

def has_users(db: Session) -> bool:
    return db.query(User.id).first() is not None


def active_admins(db: Session) -> int:
    return db.query(func.count(User.id)).filter(User.role == "admin", User.active.is_(True)).scalar()


def validate_user(db: Session, name: str, role: str, pin: str | None, pin2: str | None,
                  user: User | None = None) -> dict[str, str]:
    """Kontrola formulára používateľa. pin=None/'' pri úprave znamená „PIN nemeniť“."""
    err: dict[str, str] = {}
    name = name.strip()
    if not name:
        err["name"] = "Zadaj meno"
    elif len(name) > 100:
        err["name"] = "Meno je príliš dlhé"
    else:
        other = db.query(User).filter(func.lower(User.name) == name.lower()).one_or_none()
        if other is not None and other is not user:
            err["name"] = "Používateľ s týmto menom už existuje"
    if role not in ROLES:
        err["role"] = "Vyber rolu"
    if user is None or pin:
        if e := validate_pin(pin or ""):
            err["pin"] = e
        elif pin != pin2:
            err["pin2"] = "PIN kódy sa nezhodujú"
    return err


def create_user(db: Session, name: str, role: str, pin: str) -> User:
    user = User(name=name.strip(), role=role, pin_hash=hash_pin(pin), active=True, session_gen=1)
    db.add(user)
    db.flush()
    return user


def update_user(db: Session, user: User, name: str, role: str, active: bool, pin: str | None) -> None:
    demoting = user.role == "admin" and user.active and (role != "admin" or not active)
    if demoting and active_admins(db) <= 1:
        raise AuthError("Musí zostať aspoň jeden aktívny admin")
    if user.active and not active:
        user.session_gen += 1   # odhlási ho zo všetkých zariadení
    user.name = name.strip()
    user.role = role
    user.active = active
    if pin:
        user.pin_hash = hash_pin(pin)
        user.session_gen += 1
        user.failed_attempts = 0
        user.locked_until = None


def home_for(user: User) -> str:
    return ROLE_HOME.get(user.role, "/")


def safe_next(next_url: str | None, user: User) -> str:
    """Presmerovanie po prihlásení len na vlastnú stránku, kam má používateľ prístup."""
    from app.web_auth import allowed_path  # cyklický import
    if next_url and next_url.startswith("/") and not next_url.startswith("//") and "\\" not in next_url \
            and allowed_path(next_url, user):
        return next_url
    return home_for(user)
