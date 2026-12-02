"""Vista personale (helper): /p/{token}."""

from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import textit
from app.admin_view import draft_alert
from app.agenda import build_agenda, load_agenda_data, week_bounds
from app.config import get_settings
from app.db import get_session
from app.deps import get_now, templates, token_person
from app.helper_view import by_day, everyone_items, person_items
from app.ics import person_feed
from app.models import Person, PersonKind, Role

router = APIRouter(prefix="/p/{token}")

LOOKAHEAD_DAYS = 30
# Riepilogo di tutti: fin dove si può scorrere con le frecce
EVERYONE_RANGE_DAYS = 60


def _call_buttons(session: Session, me: Person) -> list[dict]:
    admins = session.scalars(
        select(Person).where(Person.role == Role.admin, Person.active.is_(True), Person.phone.is_not(None))
        .order_by(Person.id)
    )
    return [
        {"label": f"Chiama {p.short_label.lower()}", "tel": p.phone.replace(" ", "")}
        for p in admins if p.id != me.id and p.phone
    ]


def _others(session: Session, me: Person) -> list[Person]:
    """Per un genitore: gli altri che hanno una pagina (l'altro genitore, i nonni…)."""
    if me.role != Role.admin:
        return []
    people = session.scalars(
        select(Person).where(Person.kind == PersonKind.adult, Person.active.is_(True),
                             Person.role.in_([Role.admin, Role.helper]), Person.id != me.id)
        .order_by(Person.id)
    )
    return list(people)


def _context(request: Request, session: Session, me: Person, now: datetime, tab: str,
             viewing: Person | None = None) -> dict:
    children = session.scalars(
        select(Person).where(Person.kind == PersonKind.child, Person.active.is_(True)).order_by(Person.id)
    ).all()
    base = f"/p/{me.access_token}"
    return {
        "request": request,
        "me": me,
        "tab": tab,
        "base": base,
        # Le schede portano alla pagina di chi si sta guardando
        "nav": f"{base}/vedi/{viewing.id}" if viewing else base,
        "viewing": viewing,
        "subject": viewing or me,
        "others": _others(session, me),
        "now": now,
        "generated": textit.hhmm(now.time()),
        "calls": _call_buttons(session, me),
        "example_child": textit.kid_name(children[0]) if children else "Marco",
        "vapid": bool(get_settings().vapid_public_key),
        # Solo ai genitori: la settimana in bozza non la vede nessuno
        "draft_alert": draft_alert(load_agenda_data(session), now, get_settings().zone)
        if me.role == Role.admin else None,
    }


def admin_person(me: Person = Depends(token_person)) -> Person:
    if me.role != Role.admin:
        raise HTTPException(status_code=404, detail="Link non valido")
    return me


def _viewed(session: Session, me: Person, pid: int) -> Person:
    """La persona di cui un genitore guarda la pagina: deve averne una."""
    if pid not in {p.id for p in _others(session, me)}:
        raise HTTPException(status_code=404, detail="Persona non trovata")
    return session.get(Person, pid)


def _day_page(request, me: Person, session, now, day: date, tab: str, viewing: Person | None = None):
    subject = viewing or me
    data = load_agenda_data(session)
    tz = get_settings().zone
    tasks = build_agenda(data, day, day + timedelta(days=LOOKAHEAD_DAYS), now=now, tz=tz, drafts=False)
    items = person_items(tasks, subject)
    today_items = [i for i in items if i.date == day]
    preview = None
    if not today_items:
        upcoming = [i for i in items if i.date > day]
        if upcoming:
            first_day = upcoming[0].date
            preview = by_day([i for i in upcoming if i.date == first_day], first_day, first_day)[0]
    ctx = _context(request, session, me, now, tab, viewing)
    ctx.update(
        day=by_day(today_items, day, day)[0],
        preview=preview,
        relative=textit.relative,
        is_today=day == now.date(),
    )
    return templates.TemplateResponse(request, "helper/day.html", ctx)


def _week_page(request, me: Person, session, now, w: str | None, viewing: Person | None = None):
    subject = viewing or me
    this_monday = week_bounds(now.date())[0]
    next_monday = this_monday + timedelta(days=7)
    data = load_agenda_data(session)
    tz = get_settings().zone
    # Solo questa settimana o la prossima. Senza scelta: questa, a meno che non resti più niente da fare
    # (es. nel weekend) e la prossima sia già pubblicata.
    if w == next_monday.isoformat():
        start = next_monday
    elif w == this_monday.isoformat():
        start = this_monday
    else:
        rest = build_agenda(data, now.date(), this_monday + timedelta(days=6), now=now, tz=tz, drafts=False)
        left = [i for i in person_items(rest, subject) if i.status != "done"]
        start = next_monday if not left and next_monday in data.published_weeks else this_monday
    end = start + timedelta(days=6)
    tasks = build_agenda(data, start, end, now=now, tz=tz, drafts=False)
    days = by_day(person_items(tasks, subject), start, end)
    ctx = _context(request, session, me, now, "settimana", viewing)
    ctx.update(
        is_next=start == next_monday,
        published=start in data.published_weeks,
        next_param=next_monday.isoformat(),
        this_param=this_monday.isoformat(),
        days=days,
        today=now.date(),
        title_range=textit.week_range(start, end),
        busy_days=sum(1 for d in days if d.items),
        feed_url=f"{get_settings().base_url.rstrip('/')}/p/{me.access_token}/calendar.ics",
        days_label=textit.days_label,
    )
    return templates.TemplateResponse(request, "helper/week.html", ctx)


@router.get("")
def today(request: Request, me: Person = Depends(token_person),
          session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    return _day_page(request, me, session, now, now.date(), "oggi")


@router.get("/domani")
def tomorrow(request: Request, me: Person = Depends(token_person),
             session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    return _day_page(request, me, session, now, now.date() + timedelta(days=1), "domani")


@router.get("/settimana")
def week(request: Request, w: str | None = None, me: Person = Depends(token_person),
         session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    return _week_page(request, me, session, now, w)


@router.get("/vedi/{pid}")
def other_today(request: Request, pid: int, me: Person = Depends(admin_person),
                session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    return _day_page(request, me, session, now, now.date(), "oggi", _viewed(session, me, pid))


@router.get("/vedi/{pid}/domani")
def other_tomorrow(request: Request, pid: int, me: Person = Depends(admin_person),
                   session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    return _day_page(request, me, session, now, now.date() + timedelta(days=1), "domani",
                     _viewed(session, me, pid))


@router.get("/vedi/{pid}/settimana")
def other_week(request: Request, pid: int, w: str | None = None, me: Person = Depends(admin_person),
               session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    return _week_page(request, me, session, now, w, _viewed(session, me, pid))


@router.get("/tutti")
def everyone(request: Request, d: str | None = None, me: Person = Depends(admin_person),
             session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    """La giornata di tutti, in ordine di orario, con i buchi in evidenza."""
    today_ = now.date()
    try:
        day = date.fromisoformat(d) if d else today_
    except ValueError:
        day = today_
    if abs((day - today_).days) > EVERYONE_RANGE_DAYS:
        return RedirectResponse(f"/p/{me.access_token}/tutti", status_code=303)
    data = load_agenda_data(session)
    tasks = build_agenda(data, day, day, now=now, tz=get_settings().zone, drafts=False)
    ctx = _context(request, session, me, now, "tutti")
    ctx.update(
        day=day,
        today=today_,
        items=everyone_items(tasks),
        published=week_bounds(day)[0] in data.published_weeks,
        prev_day=day - timedelta(days=1) if (today_ - day).days < EVERYONE_RANGE_DAYS else None,
        next_day=day + timedelta(days=1) if (day - today_).days < EVERYONE_RANGE_DAYS else None,
        tomorrow=today_ + timedelta(days=1),
    )
    return templates.TemplateResponse(request, "helper/everyone.html", ctx)


@router.get("/calendar.ics")
def calendar_feed(me: Person = Depends(token_person), session: Session = Depends(get_session),
                  now: datetime = Depends(get_now)):
    """Feed per il calendario del telefono: 14 giorni passati e 60 futuri."""
    settings = get_settings()
    start, end = now.date() - timedelta(days=14), now.date() + timedelta(days=60)
    tasks = build_agenda(load_agenda_data(session), start, end, now=now, tz=settings.zone, drafts=False)
    body = person_feed(me.name, person_items(tasks, me), now, f"{settings.base_url.rstrip('/')}/p/{me.access_token}")
    return Response(body, media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": 'inline; filename="agenda.ics"'})


@router.get("/manifest.webmanifest")
def manifest(me: Person = Depends(token_person)):
    base = f"/p/{me.access_token}"
    return JSONResponse(
        {
            "id": base,
            "name": "Agenda Famiglia",
            "short_name": "Agenda",
            "description": f"I compiti di {me.name}",
            "start_url": base,
            "scope": "/",
            "display": "standalone",
            "orientation": "portrait",
            "lang": "it",
            "background_color": "#FBF8F3",
            "theme_color": "#FBF8F3",
            "icons": [
                {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
                {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
                {"src": "/static/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png",
                 "purpose": "maskable"},
            ],
        },
        media_type="application/manifest+json",
    )
