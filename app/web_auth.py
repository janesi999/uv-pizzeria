"""Prihlásenie vo webovej vrstve: závislosti pre routery, presmerovania, predlžovanie cookie."""
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, Request, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from app.db import get_db
from app.models.user import User
from app.services import auth

# kto smie do ktorej časti aplikácie (admin smie všade)
ACCESS: dict[str, set[str]] = {
    "/admin": {"admin"},
    "/pult": {"pult", "admin"},
    "/kuchyna": {"pekar", "admin"},
    "/rozvoz": {"rozvozar", "admin"},
    "/vyuctovanie": {"pult", "admin"},
}


def allowed_path(path: str, user: User) -> bool:
    for prefix, roles in ACCESS.items():
        if path == prefix or path.startswith(prefix + "/") or path.startswith(prefix + "?"):
            return user.role in roles
    return True


class LoginRequired(Exception):
    pass


class Forbidden(Exception):
    def __init__(self, user: User):
        self.user = user


def _load_user(request: Request, db: Session) -> User | None:
    if "user" in request.state._state:
        return request.state.user
    user, renew = auth.user_from_session(db, request.cookies.get(auth.SESSION_COOKIE))
    request.state.user = user
    if user is not None and renew:
        request.state.set_session = auth.make_session(user)
    return user


def current_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    """Nepovinné prihlásenie (napr. úvodná stránka)."""
    return _load_user(request, db)


def require(*roles: str):
    def dep(request: Request, db: Session = Depends(get_db)) -> User:
        user = _load_user(request, db)
        if user is None:
            raise LoginRequired()
        if user.role not in roles:
            raise Forbidden(user)
        return user
    return dep


def ws_user(websocket: WebSocket, db: Session) -> User | None:
    user, _ = auth.user_from_session(db, websocket.cookies.get(auth.SESSION_COOKIE))
    return user


def set_session_cookie(response: Response, value: str) -> None:
    response.set_cookie(auth.SESSION_COOKIE, value, max_age=auth.SESSION_DAYS * 86400,
                        httponly=True, samesite="lax", path="/")


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(auth.SESSION_COOKIE, path="/")


def _login_url(request: Request) -> str:
    target = request.url.path
    if request.url.query:
        target += "?" + request.url.query
    # pri HTMX čiastkových požiadavkách sa vrátime na stránku, z ktorej prišli
    if request.headers.get("HX-Request") and request.headers.get("HX-Current-URL"):
        cur = urlsplit(request.headers["HX-Current-URL"])
        target = (cur.path or "/") + ("?" + cur.query if cur.query else "")
    return "/prihlasenie?next=" + quote(target, safe="/")


def install(app: FastAPI) -> None:
    from app.templating import templates

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, exc: LoginRequired):
        url = _login_url(request)
        if request.headers.get("HX-Request"):
            return Response(status_code=200, headers={"HX-Redirect": url})
        if "/api/" in request.url.path:
            # fetch() z formulára objednávky – vyplnený formulár sa nesmie stratiť presmerovaním
            return JSONResponse({"ok": False, "errors": ["Nie si prihlásený. Obnov stránku a prihlás sa."],
                                 "login": url}, status_code=401)
        if request.method != "GET":  # odoslaný formulár → po prihlásení späť na stránku, nie na POST adresu
            url = "/prihlasenie"
        return RedirectResponse(url, status_code=303)

    @app.exception_handler(Forbidden)
    async def _forbidden(request: Request, exc: Forbidden):
        if request.headers.get("HX-Request"):
            return HTMLResponse('<p class="alert">Na túto akciu nemáš oprávnenie.</p>', status_code=403)
        return templates.TemplateResponse(request, "auth/forbidden.html",
                                          {"user": exc.user, "home": auth.home_for(exc.user)}, status_code=403)

    @app.middleware("http")
    async def _renew_session(request: Request, call_next):
        response = await call_next(request)
        value = getattr(request.state, "set_session", None)
        if value:
            set_session_cookie(response, value)
        return response
