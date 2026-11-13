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


@pytest.fixture
def client(db_url):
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
    with TestClient(app) as c:
        yield c
    engine.dispose()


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
