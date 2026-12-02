import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import HTTPException
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.auth import LoginRequired
from app.config import get_settings
from app.db import get_session
from app.deps import templates
from app.routers import admin, admin_plan, api, helper, push

STATIC = Path(__file__).parent / "static"

CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data:; "
    "connect-src 'self' https://fonts.googleapis.com https://fonts.gstatic.com; "
    "manifest-src 'self'; worker-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)

INSECURE_SECRETS = {"", "dev-secret-change-me"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    if settings.secret_key in INSECURE_SECRETS:
        if settings.base_url.startswith("https://"):
            raise RuntimeError("SECRET_KEY non impostata: generala (vedi .env.example) prima di avviare in produzione.")
        log.warning("SECRET_KEY di sviluppo: non usarla in produzione.")
    if not (settings.vapid_public_key and settings.vapid_private_key):
        log.warning("Chiavi VAPID mancanti: le notifiche push sono disattivate (python -m app.cli gen-vapid).")
    scheduler = None
    if settings.scheduler_enabled:
        from app.scheduler import start

        scheduler = start()
    yield
    if scheduler is not None:
        scheduler.shutdown(wait=False)


log = logging.getLogger("agenda")
if not log.handlers:  # uvicorn configura solo i suoi logger: questi messaggi devono finire in `docker logs`
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False

app = FastAPI(title="Agenda Famiglia", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.include_router(helper.router)
app.include_router(push.router)
app.include_router(admin.public)
app.include_router(admin.router)
app.include_router(admin_plan.router)
app.include_router(api.router)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    h = response.headers
    h["X-Robots-Tag"] = "noindex, nofollow"
    h["Referrer-Policy"] = "no-referrer"  # il token nell'URL non deve uscire verso Maps & co.
    h["X-Content-Type-Options"] = "nosniff"
    h.setdefault("Content-Security-Policy", CSP)
    if request.url.path.startswith(("/p/", "/api/")):
        h["Cache-Control"] = "private, no-cache"
    elif request.url.path.startswith("/admin"):
        h["Cache-Control"] = "no-store"
    return response


@app.exception_handler(LoginRequired)
async def login_required(request: Request, _exc: LoginRequired):
    target = "/admin/login?next=" + request.url.path
    if request.headers.get("hx-request") == "true":
        return PlainTextResponse("", status_code=401, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=303)


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/admin", status_code=303)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    if exc.status_code == 404 and request.url.path.startswith("/p/") and "json" not in request.headers.get("accept", ""):
        return templates.TemplateResponse(request, "helper/invalid.html", {"request": request}, status_code=404)
    return PlainTextResponse(str(exc.detail), status_code=exc.status_code)


@app.get("/healthz", include_in_schema=False)
def healthz(session: Session = Depends(get_session)):
    session.execute(text("SELECT 1"))
    return {"status": "ok", "version": get_settings().app_version}


@app.get("/robots.txt", include_in_schema=False, response_class=PlainTextResponse)
def robots():
    return "User-agent: *\nDisallow: /\n"


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    # Servito dalla radice perché il suo scope copra /p/…
    return FileResponse(STATIC / "js" / "sw.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})
