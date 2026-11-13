"""Verejné čítacie API (menu). Neskôr ho bude používať web a synchronizácia do cloudu."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db import get_db
from app.services.menu import menu_payload

router = APIRouter(prefix="/api", tags=["api"])


@router.get("/menu")
def menu(db: Session = Depends(get_db)) -> dict:
    return menu_payload(db)
