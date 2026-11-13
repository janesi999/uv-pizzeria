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
