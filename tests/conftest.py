import os

# testy nikdy nesmú použiť cloud z tvojho .env (synchronizácia by bežala na pozadí)
os.environ["CLOUD_URL"] = ""
os.environ["SYNC_TOKEN"] = ""
# čistenie osobných údajov na pozadí pracuje so SessionLocal = TVOJA databáza – v testoch nikdy
os.environ["RETENTION_TASK"] = "0"

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import json

from sqlalchemy.orm import sessionmaker

from app.db import get_db, make_engine
from app.main import create_app

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def db_url(tmp_path) -> str:
    url = f"sqlite:///{tmp_path / 'test.db'}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.attributes["database_url"] = url
    command.upgrade(cfg, "head")
    return url


PINS = {"admin": "1111", "pult": "2222", "pekar": "3333"}


@pytest.fixture
def app_factory(db_url):
    """Vytvorí aplikáciu nad testovacou DB a vráti funkciu na nového (neprihláseného) klienta."""
    engine = make_engine(db_url)
    TestSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def _get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app = create_app()
    app.dependency_overrides[get_db] = _get_db
    clients = []

    def new_client() -> TestClient:
        c = TestClient(app)
        c.__enter__()
        clients.append(c)
        return c

    yield new_client
    for c in clients:
        c.__exit__(None, None, None)
    engine.dispose()


def make_user(db_url, name, role, pin):
    from app.services.auth import create_user
    engine = make_engine(db_url)
    with sessionmaker(bind=engine)() as s:
        uid = create_user(s, name, role, pin).id
        s.commit()
    engine.dispose()
    return uid


def login_as(c: TestClient, user_id: int, pin: str) -> TestClient:
    r = c.post("/prihlasenie", data={"user_id": user_id, "pin": pin}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return c


@pytest.fixture
def users(db_url) -> dict[str, int]:
    """Po jednom používateľovi každej roly: {rola: id}. PIN-y sú v PINS."""
    return {role: make_user(db_url, role.capitalize(), role, pin) for role, pin in PINS.items()}


@pytest.fixture
def anon(app_factory):
    return app_factory()


@pytest.fixture
def login(app_factory, users):
    """login('pekar') → nový klient prihlásený danou rolou."""
    return lambda role: login_as(app_factory(), users[role], PINS[role])


@pytest.fixture
def client(login):
    """Prihlásený admin – vidí všetko (pre testy pultu, kuchyne a adminu)."""
    return login("admin")


@pytest.fixture
def db(db_url):
    engine = make_engine(db_url)
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    yield s
    s.close()
    engine.dispose()


@pytest.fixture
def seeded(db):
    from app.seed import DEFAULT_SEED, import_menu
    import_menu(db, json.loads(DEFAULT_SEED.read_text(encoding="utf-8")))
    return db
