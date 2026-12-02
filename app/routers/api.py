"""API JSON (stessa logica delle pagine): feed per l'e-ink, agenda personale, settimana completa."""

from __future__ import annotations

import secrets
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app import auth, textit
from app.admin_view import task_title
from app.agenda import (
    ResolvedTask, build_agenda, find_conflicts, find_gaps, load_agenda_data, week_bounds, workload,
)
from app.config import get_settings
from app.db import get_session
from app.deps import get_now, token_person
from app.helper_view import person_items
from app.models import Person, PersonKind

router = APIRouter(prefix="/api")

MAX_DAYS = 60


def _who(t: ResolvedTask) -> str:
    if t.assignee:
        return t.assignee.short_label
    return "Mensa" if t.is_canteen else "Da assegnare"


def task_json(t: ResolvedTask) -> dict:
    return {
        "key": t.key,
        "date": t.date.isoformat(),
        "time": textit.hhmm(t.time),
        "until": textit.hhmm(t.until_time) if t.until_time else None,
        "type": t.type,
        "title": task_title(t),
        "child": t.child.name,
        "child_label": t.child.short_label,
        "activity": t.activity_title,
        "place": t.place.name if t.place else None,
        "address": t.place.address if t.place else None,
        "then_place": t.then_place.name if t.then_place else None,
        "assignee": t.assignee.name if t.assignee else None,
        "who": _who(t),
        "published": t.published,
        "exception": t.is_exception,
        "canteen": t.is_canteen,
        "gap": t.is_gap,
        "place_missing": t.missing_place,
        "status": t.status,
        "what_to_bring": t.what_to_bring,
        "note": t.note,
        "starts_at": t.starts_at.isoformat(),
    }


def _key_ok(given: str | None, expected: str) -> bool:
    return bool(expected) and given is not None and secrets.compare_digest(given.encode(), expected.encode())


# --- e-ink ---------------------------------------------------------------------------


@router.get("/eink/today")
def eink_today(key: str | None = None, session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    """JSON compatto per il display e-ink: i compiti di oggi raggruppati per bambino."""
    if not _key_ok(key, get_settings().eink_key):
        raise HTTPException(404, "Non trovato")
    data = load_agenda_data(session)
    tasks = build_agenda(data, now.date(), now.date(), now=now, tz=get_settings().zone, drafts=False)
    children = sorted((p for p in data.persons if p.kind == PersonKind.child and p.active), key=lambda p: p.id)
    return {
        "date": now.date().isoformat(),
        "day": textit.long_date(now.date()),
        "generated": now.isoformat(timespec="seconds"),
        "children": [
            {"name": c.name, "label": c.short_label,
             "tasks": [{"time": textit.hhmm(t.time), "until": textit.hhmm(t.until_time) if t.until_time else None,
                        "title": task_title(t), "who": _who(t), "place": t.place.name if t.place else None,
                        "changed": t.is_exception, "gap": t.is_gap, "status": t.status}
                       for t in tasks if t.child.id == c.id]}
            for c in children
        ],
        "gaps": sum(1 for t in tasks if t.is_gap),
    }


# --- agenda personale ----------------------------------------------------------------


@router.get("/p/{token}/agenda")
def personal_agenda(days: int = 7, me: Person = Depends(token_person), session: Session = Depends(get_session),
                    now: datetime = Depends(get_now)):
    days = max(1, min(days, MAX_DAYS))
    tasks = build_agenda(load_agenda_data(session), now.date(), now.date() + timedelta(days=days - 1), now=now,
                         tz=get_settings().zone, drafts=False)
    return {
        "person": me.name,
        "from": now.date().isoformat(),
        "days": days,
        "items": [
            {"date": i.date.isoformat(), "time": textit.hhmm(i.time), "text": i.text,
             "children": [c.name for c in i.children], "place": i.place_line, "then": i.then_line,
             "what_to_bring": i.what_to_bring, "notes": i.notes, "change": i.change, "status": i.status,
             "keys": [t.key for t in i.tasks]}
            for i in person_items(tasks, me)
        ],
    }


# --- settimana completa --------------------------------------------------------------


def api_access(request: Request, session: Session = Depends(get_session)) -> None:
    """Login admin oppure chiave API (`X-Api-Key` o `?key=`) per Home Assistant e simili."""
    given = request.headers.get("x-api-key") or request.query_params.get("key")
    if _key_ok(given, get_settings().api_key):
        return
    try:
        auth.current_admin(request, session)
    except auth.LoginRequired:
        raise HTTPException(401, "Serve il login admin o una chiave API") from None


@router.get("/week", dependencies=[Depends(api_access)])
def week(raw: str | None = Query(None, alias="date"), session: Session = Depends(get_session),
         now: datetime = Depends(get_now)):
    day = now.date()
    if raw:
        try:
            day = date.fromisoformat(raw)
        except ValueError:
            raise HTTPException(422, "Data non valida (AAAA-MM-GG)") from None
    start, end = week_bounds(day)
    data = load_agenda_data(session)
    tasks = build_agenda(data, start, end, now=now, tz=get_settings().zone)
    conflicts = find_conflicts(tasks, get_settings().conflict_minutes)
    persons = {p.id: p for p in data.persons}
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "published": start in data.published_weeks,
        "tasks": [task_json(t) for t in tasks],
        "gaps": [t.key for t in find_gaps(tasks)],
        "conflicts": [{"person": c.person.name, "first": c.first.key, "second": c.second.key} for c in conflicts],
        "load": {persons[pid].name: n for pid, n in workload(tasks).items()},
    }
