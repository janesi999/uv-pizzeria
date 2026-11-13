"""Verejné čítacie API (menu) – používa ho web; v cloude sa menu plní synchronizáciou z pizzerie."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db import get_db
from app.services import settings as settings_svc
from app.services.menu import PUBLIC_SETTINGS, menu_payload

router = APIRouter(prefix="/api", tags=["api"])


@router.get("/menu")
def menu(db: Session = Depends(get_db)) -> dict:
    all_settings = settings_svc.get_all(db)
    return {**menu_payload(db), "settings": {k: all_settings[k] for k in PUBLIC_SETTINGS}}
