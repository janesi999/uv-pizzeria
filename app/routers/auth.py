"""Prihlásenie PIN kódom, odhlásenie, prvé spustenie (vytvorenie admina)."""
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.user import ROLES, User
from app.services import auth
from app.templating import templates
from app.web_auth import clear_session_cookie, current_user, set_session_cookie

router = APIRouter(tags=["prihlasenie"])


def _login_page(request: Request, db: Session, next_url: str, error: str | None = None,
                selected: int | None = None, status: int = 200):
    users = db.query(User).filter_by(active=True).order_by(User.name).all()
    return templates.TemplateResponse(request, "auth/login.html", {
        "users": users, "roles": ROLES, "next": next_url, "error": error, "selected": selected,
    }, status_code=status)


def _logged_in(user: User, target: str) -> RedirectResponse:
    resp = RedirectResponse(target, status_code=303)
    set_session_cookie(resp, auth.make_session(user))
    return resp


@router.get("/prihlasenie", response_class=HTMLResponse)
def login_page(request: Request, next: str = "", db: Session = Depends(get_db)):
    if not auth.has_users(db):
        return RedirectResponse("/prvy-start", status_code=303)
    return _login_page(request, db, next)


@router.post("/prihlasenie", response_class=HTMLResponse)
def login(request: Request, user_id: int = Form(...), pin: str = Form(""), next: str = Form(""),
          db: Session = Depends(get_db)):
    try:
        user = auth.authenticate(db, user_id, pin.strip())
    except auth.AuthError as e:
        return _login_page(request, db, next, str(e), selected=user_id, status=401)
    return _logged_in(user, auth.safe_next(next, user))


@router.post("/odhlasenie")
def logout():
    resp = RedirectResponse("/prihlasenie", status_code=303)
    clear_session_cookie(resp)
    return resp


@router.get("/start")
def start(user: User | None = Depends(current_user)):
    """Úvodná adresa aplikácie na ploche iPadu – pošle každého na jeho obrazovku."""
    return RedirectResponse(auth.home_for(user) if user else "/prihlasenie", status_code=303)


# ---------- prvé spustenie ----------

@router.get("/prvy-start", response_class=HTMLResponse)
def first_run_page(request: Request, db: Session = Depends(get_db)):
    if auth.has_users(db):
        return RedirectResponse("/prihlasenie", status_code=303)
    return templates.TemplateResponse(request, "auth/first_run.html", {"values": {}, "errors": {}})


@router.post("/prvy-start", response_class=HTMLResponse)
def first_run(request: Request, name: str = Form(""), pin: str = Form(""), pin2: str = Form(""),
              db: Session = Depends(get_db)):
    if auth.has_users(db):  # niekto už admina vytvoril – formulár sa nedá zneužiť opakovane
        return RedirectResponse("/prihlasenie", status_code=303)
    errors = auth.validate_user(db, name, "admin", pin, pin2)
    if errors:
        return templates.TemplateResponse(request, "auth/first_run.html", {
            "values": {"name": name}, "errors": errors}, status_code=422)
    user = auth.create_user(db, name, "admin", pin)
    db.commit()
    return _logged_in(user, "/admin/pouzivatelia")
