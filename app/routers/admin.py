"""Pannello admin (genitori): /admin."""

from __future__ import annotations

import io
from urllib.parse import quote
import logging
import re
import secrets
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app import auth, textit
from app.admin_view import (
    availability,
    build_plan_days,
    build_week_grid,
    draft_alert,
    initials,
    next_gap,
    task_title,
    time_label,
)
from app.agenda import build_agenda, load_agenda_data, week_bounds
from app.config import get_settings
from app.db import get_session
from app.deps import get_now, templates
from app.helper_view import maps_url
from app.notify import send_changes, send_test, send_week_summary, snapshot
from app.models import (
    Activity,
    ActivityDay,
    ActivityKind,
    OneOffEvent,
    OneOffTask,
    Override,
    OverrideKind,
    Person,
    PersonKind,
    Place,
    PushSubscription,
    Role,
    TaskTemplate,
    WeekPlan,
    new_token,
)
from app.services import (
    clear_override,
    copy_previous_week,
    publish_week,
    set_assignment,
    set_day_place,
    set_override,
)

log = logging.getLogger("agenda.admin")

def mark_draft(request: Request, session: Session = Depends(get_session), now: datetime = Depends(get_now)) -> None:
    """Ogni pagina admin avvisa se la settimana in corso (o, dal venerdì, la prossima) è ancora in bozza."""
    if request.method == "GET":
        request.state.draft_alert = draft_alert(load_agenda_data(session), now, get_settings().zone)


public = APIRouter(prefix="/admin")
router = APIRouter(prefix="/admin", dependencies=[Depends(auth.current_admin), Depends(auth.check_csrf),
                                                   Depends(mark_draft)])

LOGIN_CSRF_COOKIE = "agenda_login_csrf"
HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")


def render(request: Request, name: str, ctx: dict, status_code: int = 200):
    ctx.setdefault("request", request)
    ctx.setdefault("csrf", getattr(request.state, "csrf", ""))
    ctx.setdefault("draft_alert", getattr(request.state, "draft_alert", None))
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def is_htmx(request: Request) -> bool:
    return request.headers.get("hx-request") == "true"


def see_other(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def personal_url(person: Person) -> str:
    return f"{get_settings().base_url.rstrip('/')}/p/{person.access_token}"


def base_ctx(me: Person, section: str) -> dict:
    return {"me": me, "section": section, "my_link": f"/p/{me.access_token}", "initials": initials}


# --- Login ---------------------------------------------------------------------------


def _form_with_csrf(request: Request, template: str, ctx: dict, status_code: int = 200):
    """Pagine pubbliche (login, primo avvio): CSRF con cookie dedicato."""
    token = secrets.token_urlsafe(24)
    ctx["csrf"] = token
    resp = render(request, template, ctx, status_code=status_code)
    resp.set_cookie(LOGIN_CSRF_COOKIE, token, httponly=True, samesite="strict",
                    secure=get_settings().base_url.startswith("https://"), max_age=3600, path="/admin")
    return resp


def _login_csrf_ok(request: Request, form) -> bool:
    cookie_token = request.cookies.get(LOGIN_CSRF_COOKIE, "")
    return bool(cookie_token) and secrets.compare_digest(cookie_token, str(form.get("csrf", "")))


@public.get("/benvenuto")
def setup_form(request: Request, session: Session = Depends(get_session)):
    if auth.has_admin(session):
        return see_other("/admin/login")
    local = auth.is_local_address(request.client.host if request.client else None)
    return _form_with_csrf(request, "admin/setup.html", {"local": local, "errors": {}, "form": {}})


@public.post("/benvenuto")
async def setup(request: Request, session: Session = Depends(get_session)):
    if auth.has_admin(session):
        return see_other("/admin/login")
    form = await request.form()
    if not _login_csrf_ok(request, form):
        return see_other("/admin/benvenuto")
    if not auth.is_local_address(request.client.host if request.client else None):
        raise HTTPException(403, "Il primo accesso si crea dalla rete di casa.")
    f = {k: str(v).strip() for k, v in form.items() if k not in ("csrf", "password", "password2")}
    password, password2 = str(form.get("password", "")), str(form.get("password2", ""))
    errors = {}
    if not f.get("name"):
        errors["name"] = "Scrivi il tuo nome (es. Mamma)."
    if "@" not in f.get("email", ""):
        errors["email"] = "Serve un'email valida: è il tuo nome utente."
    if len(password) < 10:
        errors["password"] = "La password deve avere almeno 10 caratteri."
    elif password != password2:
        errors["password2"] = "Le due password non coincidono."
    if errors:
        return _form_with_csrf(request, "admin/setup.html", {"local": True, "errors": errors, "form": f},
                               status_code=422)
    person = auth.make_admin(session, f["name"], f["email"], password, f.get("phone") or None)
    resp = see_other("/admin/persone")
    resp.set_cookie(auth.COOKIE, auth.make_session_cookie(person), **auth.cookie_params())
    resp.delete_cookie(LOGIN_CSRF_COOKIE, path="/admin")
    return resp


@public.get("/login")
def login_form(request: Request, next: str = "/admin", session: Session = Depends(get_session)):
    if not auth.has_admin(session):
        return see_other("/admin/benvenuto")
    token = secrets.token_urlsafe(24)
    resp = render(request, "admin/login.html", {"csrf": token, "next": _safe_next(next), "error": None})
    resp.set_cookie(LOGIN_CSRF_COOKIE, token, httponly=True, samesite="strict",
                    secure=get_settings().base_url.startswith("https://"), max_age=3600, path="/admin")
    return resp


def _safe_next(url: str) -> str:
    return url if url.startswith("/admin") and not url.startswith("//") else "/admin"


@public.post("/login")
async def login(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    email = str(form.get("email", "")).strip().lower()
    password = str(form.get("password", ""))
    next_url = _safe_next(str(form.get("next", "/admin")))
    cookie_token = request.cookies.get(LOGIN_CSRF_COOKIE, "")
    if not cookie_token or not secrets.compare_digest(cookie_token, str(form.get("csrf", ""))):
        return see_other("/admin/login")

    ip = request.client.host if request.client else "?"
    keys = (f"ip:{ip}", f"email:{email}")

    def fail(msg: str, status: int):
        resp = render(request, "admin/login.html",
                      {"csrf": cookie_token, "next": next_url, "error": msg, "email": email}, status_code=status)
        return resp

    if auth.login_blocked(*keys):
        return fail("Troppi tentativi. Riprova tra un quarto d'ora.", 429)

    person = session.scalar(select(Person).where(func.lower(Person.email) == email, Person.role == Role.admin,
                                                 Person.active.is_(True)))
    if not auth.verify_password(person.password_hash if person else None, password):
        auth.record_failure(*keys)
        return fail("Email o password non corretti.", 401)

    auth.clear_failures(*keys)
    resp = see_other(next_url)
    resp.set_cookie(auth.COOKIE, auth.make_session_cookie(person), **auth.cookie_params())
    resp.delete_cookie(LOGIN_CSRF_COOKIE, path="/admin")
    return resp


@router.post("/logout")
def logout():
    resp = see_other("/admin/login")
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


# --- Settimana -----------------------------------------------------------------------


def _parse_day(value: str | None, fallback: date) -> date:
    try:
        return date.fromisoformat(value) if value else fallback
    except ValueError:
        return fallback


def _push_status(session: Session) -> tuple[list[dict], int, int]:
    people = session.scalars(
        select(Person).where(Person.active.is_(True), Person.role.in_([Role.admin, Role.helper])).order_by(Person.id)
    ).all()
    subs = session.scalars(select(PushSubscription)).all()
    rows = []
    for p in people:
        mine = [s for s in subs if s.person_id == p.id]
        ok = [s for s in mine if s.failing_since is None]
        failing = [s for s in mine if s.failing_since is not None]
        rows.append({"person": p, "ok": len(ok), "failing": failing})
    return rows, sum(1 for r in rows if r["ok"]), len(rows)


@router.get("")
def week(request: Request, w: str | None = None, apri: str | None = None, msg: str | None = None,
         me: Person = Depends(auth.current_admin), session: Session = Depends(get_session),
         now: datetime = Depends(get_now)):
    settings = get_settings()
    start, end = week_bounds(_parse_day(w, now.date()))
    data = load_agenda_data(session)
    tasks = build_agenda(data, start, end, now=now, tz=settings.zone, include_cancelled=True)
    grid = build_week_grid(data, tasks, start, settings.conflict_minutes)
    _rows, push_ok, push_total = _push_status(session)
    this_week = start <= now.date() <= end
    upcoming = None
    if this_week:
        # Dalla settimana in corso: promemoria per pianificare la prossima finché è in bozza
        nxt = start + timedelta(days=7)
        if nxt not in data.published_weeks:
            nxt_tasks = build_agenda(data, nxt, nxt + timedelta(days=6), now=now, tz=settings.zone)
            upcoming = {"start": nxt, "open": sum(1 for t in nxt_tasks if t.needs_decision)}
    ctx = base_ctx(me, "settimana")
    ctx.update(
        grid=grid,
        today=now.date(),
        title=textit.week_range(start, end),
        prev=(start - timedelta(days=7)).isoformat(),
        next=(start + timedelta(days=7)).isoformat(),
        this_week=this_week,
        plan=session.get(WeekPlan, start),
        upcoming=upcoming,
        is_past=end < now.date(),
        open_url=apri if apri and apri.startswith("/admin/compito/") else None,
        msg=msg,
        push_ok=push_ok,
        push_total=push_total,
        week_param=start.isoformat(),
        time_label=time_label,
        short_wd=lambda d: f"{textit.WEEKDAYS_SHORT[d.weekday()].capitalize()} {d.day}",
    )
    return render(request, "admin/week.html", ctx)


def _plan_ctx(me: Person, session: Session, start: date, now: datetime, msg: str | None = None) -> dict:
    settings = get_settings()
    end = start + timedelta(days=6)
    data = load_agenda_data(session)
    tasks = build_agenda(data, start, end, now=now, tz=settings.zone, include_cancelled=True)
    grid = build_week_grid(data, tasks, start, settings.conflict_minutes)
    ctx = base_ctx(me, "organizza")
    ctx.update(
        days=build_plan_days(data, tasks, start, _adults(session), settings.conflict_minutes),
        grid=grid,
        places=session.scalars(select(Place).order_by(Place.name)).all(),
        today=now.date(),
        title=textit.week_range(start, end),
        prev=(start - timedelta(days=7)).isoformat(),
        next=(start + timedelta(days=7)).isoformat(),
        this_week=start <= now.date() <= end,
        plan=session.get(WeekPlan, start),
        is_past=end < now.date(),
        week_param=start.isoformat(),
        msg=msg,
    )
    return ctx


@router.get("/organizza")
def organize(request: Request, w: str | None = None, msg: str | None = None,
             me: Person = Depends(auth.current_admin), session: Session = Depends(get_session),
             now: datetime = Depends(get_now)):
    """La settimana giorno per giorno: per ogni attività chi porta, chi ritira, chi sta con lui e dove."""
    if w is None:
        # Di default la settimana da organizzare: la prossima se è in bozza, altrimenti questa
        this_monday = week_bounds(now.date())[0]
        nxt = this_monday + timedelta(days=7)
        start = nxt if session.get(WeekPlan, nxt) is None and now.weekday() >= 4 else this_monday
    else:
        start = week_bounds(_parse_day(w, now.date()))[0]
    return render(request, "admin/organize.html", _plan_ctx(me, session, start, now, msg))


def _choice(value: str) -> int | None | str:
    """Valore di una tendina: id numerico, "none" → None, oppure una parola chiave ("canteen")."""
    if value in ("", "none"):
        return None
    return int(value) if value.isdigit() else value


@router.post("/organizza")
async def organize_save(request: Request, w: str, me: Person = Depends(auth.current_admin),
                        session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    start = week_bounds(_parse_day(w, now.date()))[0]
    end = start + timedelta(days=6)
    form = await request.form()
    before = snapshot(session, now)
    data = load_agenda_data(session)
    tasks = build_agenda(data, start, end, now=now, tz=get_settings().zone, include_cancelled=True)
    by_field = {}
    for t in tasks:
        if t.template_id is not None:
            by_field[f"a_{t.template_id}_{t.date.isoformat()}"] = t
        else:
            by_field[f"o_{t.one_off_task_id}"] = t
    adults = {p.id for p in _adults(session)}
    place_ids = {p.id for p in data.places}
    days_now = {(d.activity_id, d.date): d for d in data.activity_days}
    changed = 0

    # Prima i luoghi (la mensa toglie gli altri compiti del pranzo), poi le persone
    for key, raw in form.items():
        if not key.startswith("p_"):
            continue
        _p, act_id, day = key.split("_", 2)
        try:
            day_d, act_id = date.fromisoformat(day), int(act_id)
        except ValueError:
            continue
        if not start <= day_d <= end:
            continue
        val = _choice(str(raw))
        occurrence = next((t for t in tasks if t.activity_id == act_id and t.date == day_d), None)
        if occurrence is None or not occurrence.variable_place:
            continue
        canteen = val == "canteen" and occurrence.activity_kind == ActivityKind.meal
        place_id = val if isinstance(val, int) and val in place_ids else None
        old = days_now.get((act_id, day_d))
        if (canteen, place_id) != ((old.canteen, old.place_id) if old else (False, None)):
            set_day_place(session, act_id, day_d, place_id, canteen=canteen)
            changed += 1

    for key, raw in form.items():
        t = by_field.get(key)
        if t is None:
            continue
        val = _choice(str(raw))
        person_id = val if isinstance(val, int) and val in adults else None
        if person_id == (t.assignee.id if t.assignee else None):
            continue
        if t.template_id is not None:
            set_assignment(session, t.template_id, t.date, person_id, created_by=me.id)
        else:
            session.get(OneOffTask, t.one_off_task_id).assignee_id = person_id
        changed += 1

    # "Non c'è questa volta" (o "C'è"): tutti i compiti dell'attività in quel giorno
    skip_day, skip_msg = None, None
    for action in ("skip", "unskip"):
        act_id, _, day = str(form.get(action, "")).partition("_")
        try:
            day_d, act_id = date.fromisoformat(day), int(act_id)
        except ValueError:
            continue
        occurrence = next((t for t in tasks if t.activity_id == act_id and t.date == day_d
                           and t.template_id is not None), None)
        if occurrence is None:
            continue
        for tpl_id in session.scalars(select(TaskTemplate.id).where(TaskTemplate.activity_id == act_id)):
            if action == "skip":
                set_override(session, tpl_id, day_d, OverrideKind.cancel, created_by=me.id)
            else:
                ov = session.scalar(select(Override).where(Override.task_template_id == tpl_id,
                                                           Override.date == day_d))
                if ov is not None and ov.kind == OverrideKind.cancel:
                    clear_override(session, tpl_id, day_d)
        what = f"{occurrence.activity_title} di {textit.kid_name(occurrence.child)}"
        when = textit.long_date(day_d).lower()
        skip_day = day_d.isoformat()
        skip_msg = (f"{what}: non c'è {when}." if action == "skip" else f"{what}: di nuovo in programma {when}.")
    session.commit()
    send_changes(session, before, now, actor=me)  # solo se la settimana è pubblicata e tocca oggi/domani
    msg = f"Salvato: {changed} modific{'a' if changed == 1 else 'he'}." if changed else "Nessuna modifica."
    if skip_msg:
        msg = skip_msg + (f" {msg}" if changed else "")
    if start not in data.published_weeks and end >= now.date():
        msg += " La settimana è ancora in bozza: chi aiuta la vede solo dopo «Pubblica e avvisa»."
    day_anchor = form.get("day") or skip_day
    anchor = f"#giorno-{day_anchor}" if day_anchor else ""
    return see_other(f"/admin/organizza?w={start.isoformat()}&msg={quote(msg)}{anchor}")


def _back_page(request: Request) -> str:
    """Copia e pubblica si fanno sia dalla griglia sia da "Organizza": si torna dove si era."""
    return "/admin/organizza" if "/admin/organizza" in request.headers.get("referer", "") else "/admin"


@router.post("/settimana/{start}/copia")
def week_copy(request: Request, start: date, me: Person = Depends(auth.current_admin), session: Session = Depends(get_session),
              now: datetime = Depends(get_now)):
    start = week_bounds(start)[0]
    before = snapshot(session, now)
    n, places = copy_previous_week(session, start, now.date(), created_by=me.id)
    session.commit()
    send_changes(session, before, now, actor=me)  # conta solo se la settimana è già pubblicata
    parts = []
    if n:
        parts.append(f"{n} compit{'o' if n == 1 else 'i'}")
    if places:
        parts.append(f"{places} luog{'o' if places == 1 else 'hi'}")
    msg = (f"Copiati dalla settimana scorsa: {' e '.join(parts)}." if parts
           else "Niente da copiare: è già tutto deciso o la settimana scorsa era vuota.")
    return see_other(f"{_back_page(request)}?w={start.isoformat()}&msg={quote(msg)}")


@router.post("/settimana/{start}/pubblica")
def week_publish(request: Request, start: date, me: Person = Depends(auth.current_admin), session: Session = Depends(get_session),
                 now: datetime = Depends(get_now)):
    """Rende visibile la settimana a chi aiuta e manda a ognuno il riepilogo dei suoi compiti."""
    start = week_bounds(start)[0]
    publish_week(session, start, now, published_by=me.id)
    session.commit()
    sent = send_week_summary(session, start, now, actor=me)
    msg = "Settimana pubblicata." + (f" Riepilogo inviato a {sent} person{'a' if sent == 1 else 'e'}." if sent else "")
    return see_other(f"{_back_page(request)}?w={start.isoformat()}&msg={quote(msg)}")


@router.get("/promemoria")
def reminders(request: Request, me: Person = Depends(auth.current_admin), session: Session = Depends(get_session)):
    rows, ok, total = _push_status(session)
    ctx = base_ctx(me, "settimana")
    ctx.update(rows=rows, ok=ok, total=total, partial=is_htmx(request))
    return render(request, "admin/reminders.html", ctx)


# --- Modifica compito ----------------------------------------------------------------


def _load_task(session: Session, tpl_id: int, day: date, now: datetime):
    tpl = session.get(TaskTemplate, tpl_id)
    if tpl is None:
        raise HTTPException(404, "Compito non trovato")
    data = load_agenda_data(session)
    tasks = build_agenda(data, day, day, now=now, tz=get_settings().zone, include_cancelled=True)
    task = next((t for t in tasks if t.template_id == tpl_id), None)
    if task is None:
        raise HTTPException(404, "Questo compito non c'è in quella data")
    return tpl, task, tasks


def _adults(session: Session) -> list[Person]:
    return session.scalars(
        select(Person).where(Person.kind == PersonKind.adult, Person.active.is_(True)).order_by(Person.id)
    ).all()


def _week_tasks(session: Session, day: date):
    start, end = week_bounds(day)
    return build_agenda(load_agenda_data(session), start, end, tz=get_settings().zone)


def _task_ctx(request, me, session, tpl, task, tasks, day, errors=None, form=None) -> dict:
    ov = session.scalar(select(Override).where(Override.task_template_id == tpl.id, Override.date == day))
    people = _adults(session)
    ctx = base_ctx(me, "settimana")
    current = str(task.assignee.id) if task.assignee else "none"
    act_day = (session.scalar(select(ActivityDay).where(ActivityDay.activity_id == task.activity_id,
                                                         ActivityDay.date == day))
               if task.variable_place else None)
    if act_day is not None and act_day.canteen:
        current_where = "canteen"
    elif act_day is not None and act_day.place_id:
        current_where = str(act_day.place_id)
    else:
        current_where = "none"
    if form and form.get("where"):
        current_where = str(form["where"])
    ctx.update(
        # Orari di quel giorno senza gli aggiustamenti automatici per gli eventi singoli
        day_time=ov.new_time if ov and ov.new_time else tpl.time,
        day_until=ov.new_until_time if ov and ov.new_until_time else tpl.until_time,
        interruption=textit.interruption(task) if task.interrupted_by else None,
        current_where=current_where,
        places=session.scalars(select(Place).order_by(Place.name)).all() if task.variable_place else [],
        tpl=tpl,
        task=task,
        current=current,
        is_meal=task.activity_kind == ActivityKind.meal,
        published=task.published,
        has_next_gap=next_gap(_week_tasks(session, day), task) is not None,
        override=ov,
        day=day,
        title=task_title(task),
        weekday=textit.WEEKDAYS[day.weekday()],
        options=availability(tasks, task, people, get_settings().conflict_minutes),
        week_param=week_bounds(day)[0].isoformat(),
        partial=is_htmx(request),
        errors=errors or {},
        form=form or {},
        place_maps=maps_url(task.place),
    )
    return ctx


@router.get("/compito/{tpl_id}/{day}")
def task_edit(request: Request, tpl_id: int, day: date, me: Person = Depends(auth.current_admin),
              session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    tpl, task, tasks = _load_task(session, tpl_id, day, now)
    return render(request, "admin/task.html", _task_ctx(request, me, session, tpl, task, tasks, day))


def _parse_time(value: str) -> time | None:
    try:
        return time.fromisoformat(value) if value else None
    except ValueError:
        return None


@router.post("/compito/{tpl_id}/{day}")
async def task_save(request: Request, tpl_id: int, day: date, me: Person = Depends(auth.current_admin),
                    session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    tpl, task, tasks = _load_task(session, tpl_id, day, now)
    before = snapshot(session, now)
    form = await request.form()
    action = form.get("action", "save")
    back = see_other(f"/admin?w={week_bounds(day)[0].isoformat()}")
    if action == "cancel_task":
        set_override(session, tpl.id, day, OverrideKind.cancel, note=str(form.get("note") or "") or None,
                     created_by=me.id)
        session.commit()
        _notify_change(session, form, before, now, me)
        return back
    if action == "restore":
        clear_override(session, tpl.id, day)
        session.commit()
        _notify_change(session, form, before, now, me)
        return back

    errors: dict[str, str] = {}
    where = str(form.get("where", "none")) if task.variable_place else "none"
    place_id: int | None = None
    canteen = where == "canteen" and task.activity_kind == ActivityKind.meal
    if where == "new":
        if not str(form.get("new_place_name", "")).strip():
            errors["new_place_name"] = "Scrivi il nome del luogo."
    elif where not in ("", "none", "canteen"):
        try:
            place_id = int(where)
        except ValueError:
            place_id = None
        if place_id is None or session.get(Place, place_id) is None:
            errors["where"] = "Scegli un luogo."

    choice = str(form.get("assignee", ""))
    assignee_id: int | None = None
    if canteen:
        choice = "none"  # mangia a scuola: nessuno da assegnare
    if choice == "new":
        if not str(form.get("new_name", "")).strip():
            errors["new_name"] = "Scrivi il nome della persona."
    elif choice not in ("", "none"):
        try:
            assignee_id = int(choice)
        except ValueError:
            errors["assignee"] = "Scegli una persona."
        else:
            if session.get(Person, assignee_id) is None:
                errors["assignee"] = "Scegli una persona."

    new_time = _parse_time(str(form.get("time", "")))
    if form.get("time") and new_time is None:
        errors["time"] = "Orario non valido."
    new_until = _parse_time(str(form.get("until_time", ""))) if tpl.until_time else None
    if tpl.until_time and form.get("until_time"):
        if new_until is None:
            errors["until_time"] = "Orario non valido."
        elif new_until <= (new_time or tpl.time):
            errors["until_time"] = "La fine deve essere dopo l'inizio."
    note = str(form.get("note", "")).strip() or None

    if errors:
        ctx = _task_ctx(request, me, session, tpl, task, tasks, day, errors=errors, form=dict(form))
        ctx["current"] = choice
        return render(request, "admin/task.html", ctx, status_code=422)

    if choice == "new":
        person = Person(name=str(form["new_name"]).strip(), short_label=str(form["new_name"]).strip()[:20],
                        kind=PersonKind.adult, role=Role.helper, color_hex="#55595F",
                        phone=str(form.get("new_phone", "")).strip() or None)
        session.add(person)
        session.flush()
        assignee_id = person.id
    if where == "new":
        place = Place(name=str(form["new_place_name"]).strip(), address=str(form.get("new_place_address", "")).strip())
        session.add(place)
        session.flush()
        place_id = place.id

    if task.variable_place:
        set_day_place(session, task.activity_id, day, place_id, canteen=canteen)
    set_assignment(session, tpl.id, day, assignee_id, created_by=me.id)
    time_changed = new_time is not None and new_time != tpl.time
    until_changed = new_until is not None and new_until != tpl.until_time
    if not task.cancelled or task.interrupted_by:
        if time_changed or until_changed or note:
            set_override(session, tpl.id, day, OverrideKind.time_change, new_time=new_time if time_changed else None,
                         new_until_time=new_until if until_changed else None, note=note, created_by=me.id)
        else:
            clear_override(session, tpl.id, day)
    session.commit()

    _notify_change(session, form, before, now, me)
    if action == "save_next":
        week_tasks = _week_tasks(session, day)
        nxt = next_gap(week_tasks, next((t for t in week_tasks if t.key == task.key), task))
        if nxt is not None:
            return see_other(f"/admin?w={week_bounds(day)[0].isoformat()}&apri=" +
                             quote(f"/admin/compito/{nxt.template_id}/{nxt.date.isoformat()}"))
    return back


def _notify_change(session: Session, form, before, now: datetime, me: Person) -> None:
    """Con la casella "Avvisa subito" spuntata: notifica a chi guadagna o perde il compito."""
    if form.get("notify"):
        send_changes(session, before, now, actor=me)


# --- Persone e luoghi ----------------------------------------------------------------


@router.get("/persone")
def people(request: Request, msg: str | None = None, me: Person = Depends(auth.current_admin),
           session: Session = Depends(get_session)):
    persons = session.scalars(select(Person).order_by(Person.kind.desc(), Person.id)).all()
    places = session.scalars(select(Place).order_by(Place.name)).all()
    rows, _ok, _total = _push_status(session)
    push = {r["person"].id: r for r in rows}
    ctx = base_ctx(me, "persone")
    ctx.update(adults=[p for p in persons if p.kind == PersonKind.adult],
               children=[p for p in persons if p.kind == PersonKind.child],
               places=places, push=push, personal_url=personal_url,
               places_by_id={p.id: p for p in places}, maps_url=maps_url, msg=msg)
    return render(request, "admin/people.html", ctx)


def _person_form_ctx(me, person, session, errors=None, form=None):
    ctx = base_ctx(me, "persone")
    ctx.update(person=person, errors=errors or {}, form=form or {},
               places=session.scalars(select(Place).order_by(Place.name)).all())
    return ctx


def _blank_person(kind: str) -> Person:
    """Persona non salvata con i valori di default già impostati (per i form)."""
    child = kind == PersonKind.child
    return Person(kind=PersonKind.child if child else PersonKind.adult, name="", short_label="",
                  color_hex="#FCE4D6" if child else "#1D4ED8", role=Role.none if child else Role.helper,
                  notify_lead_minutes=30, notify_evening_time=time(20, 0), active=True)


@router.get("/persone/nuova")
def person_new(request: Request, kind: str = "adult", me: Person = Depends(auth.current_admin),
               session: Session = Depends(get_session)):
    person = _blank_person(kind)
    return render(request, "admin/person_form.html", _person_form_ctx(me, person, session))


@router.get("/persone/{pid}")
def person_edit(request: Request, pid: int, me: Person = Depends(auth.current_admin),
                session: Session = Depends(get_session)):
    person = session.get(Person, pid) or _not_found()
    return render(request, "admin/person_form.html", _person_form_ctx(me, person, session))


def _not_found():
    raise HTTPException(404, "Non trovato")


@router.post("/persone/{pid}")
@router.post("/persone/nuova")
async def person_save(request: Request, pid: int | None = None, me: Person = Depends(auth.current_admin),
                      session: Session = Depends(get_session)):
    form = await request.form()
    person = session.get(Person, pid) if pid else Person()
    if person is None:
        _not_found()
    errors: dict[str, str] = {}
    f = {k: str(v).strip() for k, v in form.items() if k != "csrf"}

    kind = PersonKind.child if f.get("kind") == "child" else PersonKind.adult
    name = f.get("name", "")
    if not name:
        errors["name"] = "Il nome è obbligatorio."
    color = f.get("color_hex", "#55595F")
    if not HEX_COLOR.match(color):
        errors["color_hex"] = "Colore non valido."
    role = f.get("role", Role.none) if kind == PersonKind.adult else Role.none
    if role not in (Role.admin, Role.helper, Role.none):
        role = Role.none
    email = f.get("email", "").lower() or None
    password = form.get("password") or ""
    if role == Role.admin:
        if not email:
            errors["email"] = "Per un genitore admin serve l'email."
        elif session.scalar(select(Person).where(func.lower(Person.email) == email, Person.id != (person.id or 0))):
            errors["email"] = "Email già usata da un'altra persona."
        if not person.password_hash and not password:
            errors["password"] = "Imposta una password per il primo accesso."
    if password and len(str(password)) < 10:
        errors["password"] = "La password deve avere almeno 10 caratteri."
    if person.id == me.id and (role != Role.admin or f.get("active") != "on"):
        errors["role"] = "Non puoi togliere a te stesso l'accesso admin."
    try:
        lead = int(f.get("notify_lead_minutes") or 30)
        if not 0 <= lead <= 240:
            raise ValueError
    except ValueError:
        errors["notify_lead_minutes"] = "Minuti tra 0 e 240."
        lead = 30
    evening = _parse_time(f.get("notify_evening_time", "")) or time(20, 0)
    home = f.get("home_place_id")

    if errors:
        person_view = person if person.id else _blank_person(kind)
        ctx = _person_form_ctx(me, person_view, session, errors=errors, form=f)
        return render(request, "admin/person_form.html", ctx, status_code=422)

    person.kind = kind
    person.name = name
    person.short_label = (f.get("short_label") or (name.upper() if kind == PersonKind.child else name))[:20]
    person.color_hex = color.upper()
    person.phone = f.get("phone") or None
    person.role = role
    person.email = email
    if password:
        person.password_hash = auth.hash_password(str(password))
    person.notify_lead_minutes = lead
    person.notify_evening_time = evening
    person.home_place_id = int(home) if home and home.isdigit() else None
    person.active = f.get("active") == "on"
    if person.id is None:
        session.add(person)
    session.commit()
    resp = see_other("/admin/persone")
    if person.id == me.id and password:
        # La password è cambiata: la sessione corrente va rinnovata
        resp.set_cookie(auth.COOKIE, auth.make_session_cookie(person), **auth.cookie_params())
    return resp


@router.post("/persone/{pid}/token")
def person_new_token(pid: int, session: Session = Depends(get_session)):
    person = session.get(Person, pid) or _not_found()
    person.access_token = new_token()
    session.query(PushSubscription).filter(PushSubscription.person_id == pid).delete()
    session.commit()
    return see_other(f"/admin/persone#persona-{pid}")


@router.post("/persone/{pid}/prova")
def person_test_push(pid: int, session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    person = session.get(Person, pid) or _not_found()
    result = send_test(session, person, now)
    if result.sent:
        msg = f"Notifica di prova inviata a {person.name}."
    elif result.removed and not result.failed:
        msg = f"Il telefono di {person.name} non accetta più notifiche: deve riattivare i promemoria."
    else:
        msg = f"Invio a {person.name} non riuscito: controlla le chiavi VAPID e la connessione."
    return see_other(f"/admin/persone?msg={quote(msg)}#persona-{pid}")


@router.get("/persone/{pid}/qr.svg")
def person_qr(pid: int, session: Session = Depends(get_session)):
    import qrcode
    from qrcode.image.svg import SvgPathImage

    person = session.get(Person, pid) or _not_found()
    img = qrcode.make(personal_url(person), image_factory=SvgPathImage, box_size=12, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return Response(buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@router.get("/luoghi/nuovo")
def place_new(request: Request, me: Person = Depends(auth.current_admin)):
    ctx = base_ctx(me, "persone")
    ctx.update(place=Place(name="", address=""), errors={}, form={}, used=False)
    return render(request, "admin/place_form.html", ctx)


def _place_used(session: Session, place_id: int) -> bool:
    checks = [
        select(Activity.id).where(Activity.place_id == place_id),
        select(TaskTemplate.id).where(or_(TaskTemplate.place_override_id == place_id,
                                          TaskTemplate.then_place_id == place_id)),
        select(OneOffEvent.id).where(OneOffEvent.place_id == place_id),
        select(OneOffTask.id).where(OneOffTask.then_place_id == place_id),
        select(Person.id).where(Person.home_place_id == place_id),
    ]
    return any(session.scalar(q.limit(1)) is not None for q in checks)


@router.get("/luoghi/{place_id}")
def place_edit(request: Request, place_id: int, me: Person = Depends(auth.current_admin),
               session: Session = Depends(get_session)):
    place = session.get(Place, place_id) or _not_found()
    ctx = base_ctx(me, "persone")
    ctx.update(place=place, errors={}, form={}, used=_place_used(session, place_id), test_url=maps_url(place))
    return render(request, "admin/place_form.html", ctx)


@router.post("/luoghi/{place_id}")
@router.post("/luoghi/nuovo")
async def place_save(request: Request, place_id: int | None = None, me: Person = Depends(auth.current_admin),
                     session: Session = Depends(get_session)):
    form = await request.form()
    place = session.get(Place, place_id) if place_id else Place()
    if place is None:
        _not_found()
    f = {k: str(v).strip() for k, v in form.items() if k != "csrf"}
    errors = {}
    if not f.get("name"):
        errors["name"] = "Il nome è obbligatorio."
    maps = f.get("maps_url") or None
    if maps and not maps.startswith("https://"):
        errors["maps_url"] = "Il link deve iniziare con https:// (copialo da Google Maps → Condividi)."
    if errors:
        ctx = base_ctx(me, "persone")
        ctx.update(place=place, errors=errors, form=f, used=bool(place_id) and _place_used(session, place_id))
        return render(request, "admin/place_form.html", ctx, status_code=422)
    place.name = f["name"]
    place.address = f.get("address", "")
    place.maps_url = maps
    place.notes = f.get("notes") or None
    if place.id is None:
        session.add(place)
    session.commit()
    return see_other("/admin/persone#luoghi")


@router.post("/luoghi/{place_id}/elimina")
def place_delete(place_id: int, session: Session = Depends(get_session)):
    place = session.get(Place, place_id) or _not_found()
    if _place_used(session, place_id):
        raise HTTPException(409, "Il luogo è usato da attività o persone: prima cambia quelle.")
    session.delete(place)
    session.commit()
    return see_other("/admin/persone#luoghi")
