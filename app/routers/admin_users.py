"""Admin: používatelia a PIN kódy."""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.user import ROLES, User
from app.routers.admin import NAV
from app.services import auth
from app.templating import templates
from app.timeutil import now_utc
from app.web_auth import require

router = APIRouter(prefix="/admin/pouzivatelia", tags=["admin"], dependencies=[Depends(require("admin"))])


def _form(request: Request, user: User | None, values: dict, errors: dict, status: int = 200):
    return templates.TemplateResponse(request, "admin/user_form.html", {
        "nav": NAV, "active": "pouzivatelia", "u": user, "values": values, "errors": errors,
        "roles": ROLES,
    }, status_code=status)


def _get(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "Používateľ neexistuje")
    return user


@router.get("", response_class=HTMLResponse)
def users_list(request: Request, db: Session = Depends(get_db)):
    users = db.query(User).order_by(User.active.desc(), User.name).all()
    return templates.TemplateResponse(request, "admin/users.html", {
        "nav": NAV, "active": "pouzivatelia", "users": users, "roles": ROLES, "now": now_utc(),
    })


@router.get("/nova", response_class=HTMLResponse)
def user_new(request: Request):
    return _form(request, None, {"role": "pult", "active": True}, {})


@router.get("/{user_id:int}", response_class=HTMLResponse)
def user_edit(user_id: int, request: Request, db: Session = Depends(get_db)):
    u = _get(db, user_id)
    return _form(request, u, {"name": u.name, "role": u.role, "active": u.active}, {})


@router.post("/nova", response_class=HTMLResponse)
@router.post("/{user_id:int}", response_class=HTMLResponse)
def user_save(request: Request, user_id: int | None = None, name: str = Form(""), role: str = Form(""),
              active: str | None = Form(None), pin: str = Form(""), pin2: str = Form(""),
              db: Session = Depends(get_db)):
    u = _get(db, user_id) if user_id is not None else None
    is_active = active is not None if u is not None else True
    values = {"name": name, "role": role, "active": is_active}
    errors = auth.validate_user(db, name, role, pin.strip(), pin2.strip(), u)
    if errors:
        return _form(request, u, values, errors, 422)
    if u is None:
        auth.create_user(db, name, role, pin.strip())
    else:
        try:
            auth.update_user(db, u, name, role, is_active, pin.strip() or None)
        except auth.AuthError as e:
            db.rollback()
            return _form(request, u, values, {"_": str(e)}, 422)
    db.commit()
    return RedirectResponse("/admin/pouzivatelia", status_code=303)
