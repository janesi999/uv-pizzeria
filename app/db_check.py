"""Kontrola, či je databáza aktuálna (všetky migrácie spustené).

Po stiahnutí novej verzie treba spustiť `alembic upgrade head`. Ak sa na to zabudne,
server to povie jasne pri štarte aj v prehliadači – namiesto dlhého výpisu chyby.
"""
import logging
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

ROOT = Path(__file__).resolve().parent.parent
FIX = "alembic upgrade head"
log = logging.getLogger("uvicorn.error")


def head_revision() -> str | None:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    return ScriptDirectory.from_config(cfg).get_current_head()


def current_revision(engine: Engine) -> str | None:
    try:
        with engine.connect() as conn:
            return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    except OperationalError:
        return None


def warn_if_outdated(engine: Engine) -> None:
    try:
        current, head = current_revision(engine), head_revision()
    except Exception:  # kontrola nesmie zabrániť štartu
        return
    if current != head:
        log.warning("=" * 70)
        log.warning("DATABÁZA NIE JE AKTUÁLNA (verzia %s, potrebná %s).", current or "žiadna", head)
        log.warning("Zastav server a spusti:  %s", FIX)
        log.warning("=" * 70)


PAGE = f"""<!doctype html><html lang="sk"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Databáza nie je aktuálna</title>
<style>body{{font:18px/1.5 system-ui,sans-serif;max-width:36rem;margin:3rem auto;padding:0 1rem}}
h1{{color:#b3261e}}code{{background:#eee;padding:.2rem .4rem;border-radius:4px}}</style></head><body>
<h1>Databáza nie je aktuálna</h1>
<p>Táto verzia programu potrebuje novšiu databázu. Zastav server (Ctrl+C) a v priečinku projektu spusti:</p>
<p><code>source .venv/bin/activate && {FIX}</code></p>
<p>Potom server znova spusti. Údaje sa pri tom nestratia.</p></body></html>"""


def install(app: FastAPI) -> None:
    @app.exception_handler(OperationalError)
    async def _db_error(request: Request, exc: OperationalError):
        msg = str(exc.orig) if exc.orig else str(exc)
        if "no such table" not in msg and "no such column" not in msg:
            raise exc
        log.error("Chýba tabuľka/stĺpec v databáze (%s) – spusti: %s", msg, FIX)
        if "/api/" in request.url.path:
            return JSONResponse({"ok": False, "errors": [f"Databáza nie je aktuálna – spusti {FIX}"]},
                                status_code=503)
        return HTMLResponse(PAGE, status_code=503)
