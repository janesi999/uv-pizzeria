from sqlalchemy import inspect

from app.db import make_engine


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["mode"] in ("local", "cloud")
    assert data["database"]["journal_mode"] == "wal"
    assert data["database"]["alembic_revision"]


def test_index_page(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Server beží" in r.text


def test_migrations_create_tables(db_url):
    tables = inspect(make_engine(db_url)).get_table_names()
    assert "settings" in tables
    assert "alembic_version" in tables


def test_outdated_database_shows_fix(app_factory, db_url):
    """Zabudnutý `alembic upgrade head` → zrozumiteľná stránka, nie 500 s výpisom chyby."""
    from sqlalchemy import text
    engine = make_engine(db_url)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE users"))
    engine.dispose()
    c = app_factory()
    r = c.get("/prihlasenie")
    assert r.status_code == 503 and "alembic upgrade head" in r.text
    # bez prihlásenia sa API do databázy používateľov ani nedostane
    assert c.post("/pult/api/objednavky", json={}).status_code == 401


def test_head_revision_matches_migrated_db(db_url):
    from app.db_check import current_revision, head_revision
    engine = make_engine(db_url)
    assert current_revision(engine) == head_revision()
    engine.dispose()
