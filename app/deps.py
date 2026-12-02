import secrets
from datetime import datetime
from pathlib import Path

from fastapi import Depends, HTTPException
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import textit
from app.config import get_settings
from app.db import get_session
from app.models import Person, Role

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["hhmm"] = textit.hhmm
templates.env.filters["long_date"] = textit.long_date
templates.env.filters["day_month"] = textit.day_month
templates.env.filters["ink"] = textit.ink
templates.env.filters["tint"] = textit.tint
templates.env.globals["WEEKDAYS"] = textit.WEEKDAYS
templates.env.globals["WEEKDAYS_SHORT"] = textit.WEEKDAYS_SHORT


def get_now() -> datetime:
    return datetime.now(get_settings().zone)


def find_person_by_token(session: Session, token: str) -> Person | None:
    """Confronto in tempo costante con tutti i token attivi (una famiglia: pochi record)."""
    found = None
    candidates = session.scalars(
        select(Person).where(Person.active.is_(True), Person.role.in_([Role.admin, Role.helper]))
    )
    for person in candidates:
        if secrets.compare_digest(person.access_token.encode(), token.encode()):
            found = person
    return found


def token_person(token: str, session: Session = Depends(get_session)) -> Person:
    person = find_person_by_token(session, token)
    if person is None:
        raise HTTPException(status_code=404, detail="Link non valido")
    return person
