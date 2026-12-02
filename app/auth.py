"""Login degli admin: password argon2, cookie di sessione firmato, CSRF, limite ai tentativi."""

from __future__ import annotations

import hashlib
import ipaddress
import secrets
import time
from collections import defaultdict, deque

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session
from app.models import Person, PersonKind, Role

COOKIE = "agenda_session"
SESSION_DAYS = 30
MAX_FAILURES = 5
FAILURE_WINDOW = 15 * 60  # secondi

_hasher = PasswordHasher()
# Un solo processo uvicorn: basta un registro in memoria dei tentativi falliti
_failures: dict[str, deque[float]] = defaultdict(deque)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    if not password_hash:
        # Stesso tempo di calcolo anche se l'utente non esiste
        _hasher.hash(password)
        return False
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().secret_key, salt="agenda-session")


def _password_tag(person: Person) -> str:
    """Cambia quando cambia la password: le sessioni vecchie decadono."""
    return hashlib.sha256((person.password_hash or "").encode()).hexdigest()[:16]


def make_session_cookie(person: Person) -> str:
    return _serializer().dumps({"pid": person.id, "pw": _password_tag(person), "csrf": secrets.token_urlsafe(24)})


def read_session(request: Request) -> dict | None:
    raw = request.cookies.get(COOKIE)
    if not raw:
        return None
    try:
        return _serializer().loads(raw, max_age=SESSION_DAYS * 86400)
    except BadSignature:
        return None


def cookie_params() -> dict:
    return {
        "httponly": True,
        "secure": get_settings().base_url.startswith("https://"),
        "samesite": "lax",
        "max_age": SESSION_DAYS * 86400,
        "path": "/",
    }


class LoginRequired(Exception):
    """Sollevata per le pagine admin senza sessione: diventa un redirect al login."""


def current_admin(request: Request, session: Session = Depends(get_session)) -> Person:
    data = read_session(request)
    if data is None:
        raise LoginRequired()
    person = session.get(Person, data.get("pid"))
    if (
        person is None or not person.active or person.role != Role.admin
        or not secrets.compare_digest(_password_tag(person), data.get("pw", ""))
    ):
        raise LoginRequired()
    request.state.csrf = data["csrf"]
    return person


async def check_csrf(request: Request) -> None:
    """Le form POST devono riportare il token della sessione (campo `csrf` o header)."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    expected = getattr(request.state, "csrf", None)
    sent = request.headers.get("x-csrf-token")
    if sent is None:
        form = await request.form()
        sent = form.get("csrf")
    if not expected or not sent or not secrets.compare_digest(str(sent), expected):
        raise HTTPException(status_code=403, detail="Sessione scaduta: ricarica la pagina e riprova.")


def _prune(key: str, now: float) -> deque[float]:
    q = _failures[key]
    while q and now - q[0] > FAILURE_WINDOW:
        q.popleft()
    return q


def login_blocked(*keys: str) -> bool:
    now = time.monotonic()
    return any(len(_prune(k, now)) >= MAX_FAILURES for k in keys)


def record_failure(*keys: str) -> None:
    now = time.monotonic()
    for k in keys:
        _prune(k, now).append(now)


def clear_failures(*keys: str) -> None:
    for k in keys:
        _failures.pop(k, None)


# --- Primo avvio ---------------------------------------------------------------------


def has_admin(session: Session) -> bool:
    """Esiste almeno un genitore che può entrare (admin attivo con password)?"""
    return session.scalar(select(Person.id).where(
        Person.role == Role.admin, Person.active.is_(True), Person.password_hash.is_not(None)
    ).limit(1)) is not None


def make_admin(session: Session, name: str, email: str, password: str, phone: str | None = None) -> Person:
    """Crea un admin, o promuove la persona con quell'email o quel nome (es. "Mamma" dei dati di esempio)."""
    email = email.strip().lower()
    person = session.scalar(select(Person).where(Person.email == email))
    if person is None:
        person = session.scalar(select(Person).where(Person.name == name, Person.kind == PersonKind.adult))
    if person is None:
        person = Person(name=name, short_label=name[:20], kind=PersonKind.adult, color_hex="#1E6B35")
        session.add(person)
    person.email = email
    person.role = Role.admin
    person.active = True
    person.password_hash = hash_password(password)
    if phone:
        person.phone = phone
    session.commit()
    return person


def is_local_address(host: str | None) -> bool:
    """Richiesta dalla rete di casa (o dalla macchina stessa)?"""
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback
