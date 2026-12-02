"""Pannello admin, pianificazione: settimana tipo, eventi singoli, calendario scolastico."""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta

from dateutil.rrule import rrulestr
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import auth, textit
from app.db import get_session
from app.deps import get_now
from app.ics import parse_closures
from app.models import (
    Activity,
    ActivityKind,
    Closure,
    ClosureScope,
    OneOffEvent,
    OneOffTask,
    Person,
    PersonKind,
    Place,
    TaskTemplate,
    TaskType,
    VARIABLE_PLACE_KINDS,
)
from app.notify import send_changes, snapshot
from app.routers.admin import _adults, _not_found, _parse_time, base_ctx, mark_draft, render, see_other
from app.services import end_activity, is_started, split_activity, typical_tasks

log = logging.getLogger("agenda.admin")


def watch_changes(request: Request, session: Session = Depends(get_session), now: datetime = Depends(get_now),
                  me: Person = Depends(auth.current_admin)):
    """Settimana tipo, eventi e chiusure: se una modifica tocca oggi o domani, avvisa subito chi è coinvolto."""
    if request.method != "POST":
        yield
        return
    before = snapshot(session, now)
    yield
    try:
        send_changes(session, before, now, actor=me)
    except Exception:
        log.exception("Invio degli avvisi di cambiamento fallito")


router = APIRouter(prefix="/admin", dependencies=[Depends(auth.current_admin), Depends(auth.check_csrf),
                                                   Depends(watch_changes), Depends(mark_draft)])

KIND_LABELS = {
    ActivityKind.school: "Scuola", ActivityKind.sport: "Sport", ActivityKind.meal: "Pranzo",
    ActivityKind.afternoon: "Pomeriggio", ActivityKind.medical: "Visita medica", ActivityKind.other: "Altro",
}
TYPE_LABELS = {
    TaskType.dropoff: "Andata (portare)", TaskType.pickup: "Ritiro", TaskType.meal: "Pranzo",
    TaskType.stay: "Stare con (fino alle…)", TaskType.accompany: "Accompagnare",
}


def _form(form) -> dict[str, str]:
    return {k: str(v).strip() for k, v in form.items() if k != "csrf" and not hasattr(v, "read")}


def _int_or_none(value: str | None) -> int | None:
    return int(value) if value and value.isdigit() else None


def _date_or_none(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _lists(session: Session) -> dict:
    return {
        "children": session.scalars(select(Person).where(Person.kind == PersonKind.child, Person.active.is_(True))
                                    .order_by(Person.id)).all(),
        "adults": _adults(session),
        "places": session.scalars(select(Place).order_by(Place.name)).all(),
        "KIND_LABELS": KIND_LABELS,
        "TYPE_LABELS": TYPE_LABELS,
        "WEEKDAYS": textit.WEEKDAYS,
    }


# --- Settimana tipo ------------------------------------------------------------------


def _chains(activities: list[Activity]) -> list[list[Activity]]:
    """Raggruppa le versioni della stessa attività, in ordine di data."""
    by_id = {a.id: a for a in activities}

    def root(a: Activity) -> int:
        seen = set()
        while a.previous_id and a.previous_id in by_id and a.id not in seen:
            seen.add(a.id)
            a = by_id[a.previous_id]
        return a.id

    groups: dict[int, list[Activity]] = {}
    for a in activities:
        groups.setdefault(root(a), []).append(a)
    return [sorted(g, key=lambda a: a.dtstart_date) for g in groups.values()]


def _version_today(chain: list[Activity], today: date) -> tuple[Activity, list[Activity]]:
    """(versione da mostrare, versioni pianificate dopo di essa)."""
    for i, a in enumerate(chain):
        if a.until_date is None or a.until_date >= today:
            return a, chain[i + 1:]
    return chain[-1], []


@router.get("/settimana-tipo")
def plan(request: Request, me: Person = Depends(auth.current_admin), session: Session = Depends(get_session),
         now: datetime = Depends(get_now)):
    today = now.date()
    lists = _lists(session)
    persons = {p.id: p for p in session.scalars(select(Person))}
    places = {p.id: p for p in lists["places"]}
    activities = session.scalars(select(Activity).order_by(Activity.child_id, Activity.start_time)).all()
    templates = session.scalars(select(TaskTemplate).order_by(TaskTemplate.time)).all()
    by_child = []
    for child in session.scalars(select(Person).where(Person.kind == PersonKind.child).order_by(Person.id)):
        items, ended = [], []
        for chain in _chains([a for a in activities if a.child_id == child.id]):
            a, planned = _version_today(chain, today)
            if a.until_date is not None and a.until_date < today:
                ended.append(a)
                continue
            tpls = [t for t in templates if t.activity_id == a.id]
            items.append({
                "activity": a, "templates": tpls,
                "rule_text": textit.rrule_text(a.rrule, a.start_time, a.end_time),
                "planned": [{"activity": p, "rule_text": textit.rrule_text(p.rrule, p.start_time, p.end_time)}
                            for p in planned],
            })
        items.sort(key=lambda it: it["activity"].start_time)
        by_child.append({"child": child, "items": items, "ended": ended})
    ctx = base_ctx(me, "tipo")
    ctx.update(lists, by_child=by_child, persons=persons, places_by_id=places, today=today)
    return render(request, "admin/plan.html", ctx)


def _activity_ctx(me, session, activity, now, errors=None, form=None) -> dict:
    today = now.date()
    ctx = base_ctx(me, "tipo")
    ctx.update(_lists(session))
    weekly = textit.parse_weekly(activity.rrule) if activity.rrule else None
    tpls = []
    if activity.id:
        for t in session.scalars(select(TaskTemplate).where(TaskTemplate.activity_id == activity.id)
                                 .order_by(TaskTemplate.time)):
            tpls.append(t)
    previous = session.get(Activity, activity.previous_id) if activity.previous_id else None
    following = session.scalar(select(Activity).where(Activity.previous_id == activity.id)) if activity.id else None
    ctx.update(
        activity=activity,
        days=weekly[0] if weekly else [],
        interval=weekly[1] if weekly else 1,
        custom_rule=activity.rrule if activity.rrule and weekly is None else "",
        templates=tpls,
        errors=errors or {},
        form=form or {},
        rule_text=textit.rrule_text(activity.rrule, activity.start_time, activity.end_time) if activity.rrule else "",
        persons={p.id: p for p in session.scalars(select(Person))},
        started=is_started(activity, today),
        variable_place=activity.kind in VARIABLE_PLACE_KINDS,
        is_past=activity.until_date is not None and activity.until_date < today,
        previous=previous,
        following=following,
        today=today,
    )
    return ctx


@router.get("/attivita/nuova")
def activity_new(request: Request, child: int | None = None, me: Person = Depends(auth.current_admin),
                 session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    activity = Activity(child_id=child, title="", kind=ActivityKind.sport, rrule="", dtstart_date=now.date(),
                        start_time=time(17, 0), end_time=time(18, 0), active=True)
    return render(request, "admin/activity_form.html", _activity_ctx(me, session, activity, now))


@router.get("/attivita/{aid}")
def activity_edit(request: Request, aid: int, me: Person = Depends(auth.current_admin),
                  session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    activity = session.get(Activity, aid) or _not_found()
    return render(request, "admin/activity_form.html", _activity_ctx(me, session, activity, now))


SCHEDULE_FIELDS = ("child_id", "title", "kind", "place_id", "rrule", "start_time", "end_time")


@router.post("/attivita/{aid}")
@router.post("/attivita/nuova")
async def activity_save(request: Request, aid: int | None = None, me: Person = Depends(auth.current_admin),
                        session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    today = now.date()
    raw = await request.form()
    f = _form(raw)
    activity = session.get(Activity, aid) if aid else Activity()
    if activity is None:
        _not_found()
    errors: dict[str, str] = {}
    is_new = activity.id is None
    is_past = activity.until_date is not None and activity.until_date < today
    started = is_started(activity, today) and not is_past

    child_id = _int_or_none(f.get("child_id"))
    if child_id is None or session.get(Person, child_id) is None:
        errors["child_id"] = "Scegli il bambino."
    title = f.get("title", "")
    if not title:
        errors["title"] = "Dai un nome all'attività (es. Calcio)."
    kind = f.get("kind", ActivityKind.other)
    if kind not in KIND_LABELS:
        kind = ActivityKind.other
    start = _parse_time(f.get("start_time", ""))
    end = _parse_time(f.get("end_time", ""))
    if start is None or end is None:
        errors["time"] = "Indica orario di inizio e fine."
    elif end <= start:
        errors["time"] = "La fine deve essere dopo l'inizio."
    dtstart = activity.dtstart_date if started else (_date_or_none(f.get("dtstart_date")) or today)
    until = _date_or_none(f.get("until_date"))
    effective = _date_or_none(f.get("effective_from")) or today if started else dtstart
    if started:
        if effective < today:
            errors["effective_from"] = "Le modifiche possono valere da oggi in poi."
        elif until is not None and effective > until:
            errors["effective_from"] = "La data è dopo la fine dell'attività."
    if until is not None and until < (effective - timedelta(days=1) if started else dtstart):
        errors["until_date"] = "La data di fine è prima dell'inizio."

    custom = f.get("custom_rule", "").upper().removeprefix("RRULE:")
    if custom:
        try:
            rrulestr(custom, dtstart=datetime.combine(dtstart, start or time()))
            rrule = custom
        except (ValueError, TypeError):
            errors["rule"] = "Regola RRULE non valida."
            rrule = ""
    else:
        days = sorted({int(d) for d in raw.getlist("days") if str(d).isdigit() and 0 <= int(d) <= 6})
        if not days:
            errors["rule"] = "Scegli almeno un giorno della settimana."
        rrule = textit.build_weekly(days, 2 if f.get("biweekly") == "on" else 1) if days else ""

    if errors:
        activity_view = activity if activity.id else Activity(
            child_id=child_id, title=title, kind=kind, rrule=rrule, dtstart_date=dtstart, until_date=until,
            start_time=start or time(17, 0), end_time=end or time(18, 0), active=True)
        ctx = _activity_ctx(me, session, activity_view, now, errors=errors, form=f)
        return render(request, "admin/activity_form.html", ctx, status_code=422)

    # Pranzo e pomeriggio: il luogo si decide giorno per giorno, l'attività non ne ha uno fisso
    place_id = None if kind in VARIABLE_PLACE_KINDS else _int_or_none(f.get("place_id"))
    values = {"child_id": child_id, "title": title, "kind": kind, "place_id": place_id,
              "rrule": rrule, "start_time": start, "end_time": end}
    target = activity
    if started and effective > activity.dtstart_date and any(getattr(activity, k) != v for k, v in values.items()):
        # Cambia la "forma" dell'attività: nuova versione da `effective`, il passato resta com'era
        target, _mapping = split_activity(session, activity, effective,
                                          keep_alignment=values["rrule"] == activity.rrule)
    for k, v in values.items():
        setattr(target, k, v)
    if target is not activity or not started:
        target.dtstart_date = target.dtstart_date if target is not activity else dtstart
    target.until_date = until
    target.notes = f.get("notes") or None
    if not started:
        target.active = f.get("active") == "on" if not is_new else True
    if is_new:
        session.add(target)
        session.flush()
        if f.get("create_tasks") == "on":
            for spec in typical_tasks(kind, start, end):
                session.add(TaskTemplate(activity_id=target.id, **spec))
    session.commit()
    return see_other(f"/admin/attivita/{target.id}")


@router.post("/attivita/{aid}/termina")
async def activity_end(request: Request, aid: int, me: Person = Depends(auth.current_admin),
                       session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    activity = session.get(Activity, aid) or _not_found()
    f = _form(await request.form())
    day = _date_or_none(f.get("end_from")) or now.date()
    if day <= activity.dtstart_date:
        ctx = _activity_ctx(me, session, activity, now,
                            errors={"end_from": "L'attività inizia quel giorno: per toglierla del tutto usa Elimina."})
        return render(request, "admin/activity_form.html", ctx, status_code=422)
    end_activity(session, activity, day)
    session.commit()
    return see_other("/admin/settimana-tipo")


@router.post("/attivita/{aid}/elimina")
def activity_delete(aid: int, session: Session = Depends(get_session)):
    """Elimina l'attività con tutte le sue versioni (anche dal passato): serve per gli errori."""
    activity = session.get(Activity, aid) or _not_found()
    chain = [activity]
    while chain[-1].previous_id:
        prev = session.get(Activity, chain[-1].previous_id)
        if prev is None:
            break
        chain.append(prev)
    nxt = session.scalar(select(Activity).where(Activity.previous_id == activity.id))
    while nxt is not None:
        chain.append(nxt)
        nxt = session.scalar(select(Activity).where(Activity.previous_id == nxt.id))
    for a in chain:
        session.delete(a)  # compiti, regole ed eccezioni vanno via in cascata
    session.commit()
    return see_other("/admin/settimana-tipo")


def _parse_template_form(f: dict) -> tuple[dict, dict[str, str]]:
    errors = {}
    type_ = f.get("type", "")
    if type_ not in TYPE_LABELS:
        errors["type"] = "Scegli il tipo di compito."
    t = _parse_time(f.get("time", ""))
    if t is None:
        errors["time"] = "Orario non valido."
    until = _parse_time(f.get("until_time", ""))
    if type_ == TaskType.stay and (until is None or (t and until <= t)):
        errors["until_time"] = "Per \"stare con\" serve l'orario di fine, dopo l'inizio."
    values = {
        "type": type_,
        "time": t,
        "until_time": until if type_ == TaskType.stay else None,
        "what_to_bring": f.get("what_to_bring") or None,
        "place_override_id": _int_or_none(f.get("place_override_id")),
        "then_place_id": _int_or_none(f.get("then_place_id")) if type_ == TaskType.pickup else None,
    }
    return values, errors


def _version_for_change(session: Session, activity: Activity, today: date) -> tuple[Activity, dict]:
    """Se l'attività è già iniziata, le modifiche ai compiti vanno su una nuova versione da oggi."""
    if is_started(activity, today) and not (activity.until_date and activity.until_date < today):
        return split_activity(session, activity, today)
    return activity, {}


@router.post("/attivita/{aid}/compiti/nuovo")
async def template_create(request: Request, aid: int, me: Person = Depends(auth.current_admin),
                          session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    activity = session.get(Activity, aid) or _not_found()
    f = _form(await request.form())
    values, errors = _parse_template_form(f)
    if errors:
        ctx = _activity_ctx(me, session, activity, now, errors={"new_task": errors}, form=f)
        return render(request, "admin/activity_form.html", ctx, status_code=422)
    activity, _ = _version_for_change(session, activity, now.date())
    tpl = TaskTemplate(activity_id=activity.id, **values)
    session.add(tpl)
    session.commit()
    return see_other(f"/admin/attivita/{activity.id}#compito-{tpl.id}")


@router.post("/compiti/{tid}")
async def template_save(request: Request, tid: int, me: Person = Depends(auth.current_admin),
                        session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    today = now.date()
    tpl = session.get(TaskTemplate, tid) or _not_found()
    activity = session.get(Activity, tpl.activity_id)
    f = _form(await request.form())
    values, errors = _parse_template_form(f)
    if errors:
        ctx = _activity_ctx(me, session, activity, now, errors={f"task_{tid}": errors}, form=f)
        return render(request, "admin/activity_form.html", ctx, status_code=422)
    if any(getattr(tpl, k) != v for k, v in values.items()):
        new_activity, mapping = _version_for_change(session, activity, today)
        if mapping:
            activity, tpl = new_activity, mapping[tpl.id]
    for k, v in values.items():
        setattr(tpl, k, v)
    session.commit()
    return see_other(f"/admin/attivita/{activity.id}#compito-{tpl.id}")


@router.post("/compiti/{tid}/elimina")
def template_delete(tid: int, session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    tpl = session.get(TaskTemplate, tid) or _not_found()
    activity = session.get(Activity, tpl.activity_id)
    activity, mapping = _version_for_change(session, activity, now.date())
    session.delete(mapping.get(tpl.id, tpl))
    session.commit()
    return see_other(f"/admin/attivita/{activity.id}")


# --- Eventi singoli ------------------------------------------------------------------


@router.get("/eventi")
def events(request: Request, me: Person = Depends(auth.current_admin), session: Session = Depends(get_session),
           now: datetime = Depends(get_now)):
    since = now.date() - timedelta(days=30)
    evs = session.scalars(select(OneOffEvent).where(OneOffEvent.date >= since)
                          .order_by(OneOffEvent.date, OneOffEvent.start_time)).all()
    tasks = session.scalars(select(OneOffTask).where(OneOffTask.one_off_event_id.in_([e.id for e in evs]))).all()
    ctx = base_ctx(me, "settimana")
    ctx.update(_lists(session), events=evs, today=now.date(),
               tasks_by_event={e.id: [t for t in tasks if t.one_off_event_id == e.id] for e in evs},
               persons={p.id: p for p in session.scalars(select(Person))})
    return render(request, "admin/events.html", ctx)


def _event_ctx(me, session, event, errors=None, form=None) -> dict:
    ctx = base_ctx(me, "settimana")
    ctx.update(_lists(session), event=event, errors=errors or {}, form=form or {},
               week_of=(event.date - timedelta(days=event.date.weekday())).isoformat(),
               tasks=session.scalars(select(OneOffTask).where(OneOffTask.one_off_event_id == event.id)
                                     .order_by(OneOffTask.time)).all() if event.id else [])
    return ctx


@router.get("/evento/nuovo")
def event_new(request: Request, child: int | None = None, day: str | None = None,
              me: Person = Depends(auth.current_admin), session: Session = Depends(get_session),
              now: datetime = Depends(get_now)):
    event = OneOffEvent(child_id=child, title="", kind=ActivityKind.medical, date=_date_or_none(day) or now.date(),
                        start_time=time(17, 0))
    return render(request, "admin/event_form.html", _event_ctx(me, session, event))


@router.get("/evento/{eid}")
def event_edit(request: Request, eid: int, me: Person = Depends(auth.current_admin),
               session: Session = Depends(get_session)):
    event = session.get(OneOffEvent, eid) or _not_found()
    return render(request, "admin/event_form.html", _event_ctx(me, session, event))


def _task_errors(f: dict, prefix: str = "") -> dict[str, str]:
    errors = {}
    type_ = f.get(prefix + "type", "")
    t = _parse_time(f.get(prefix + "time", ""))
    if type_ not in TYPE_LABELS:
        errors["type"] = "Scegli il tipo di compito."
    if t is None:
        errors["time"] = "Orario non valido."
    until = _parse_time(f.get(prefix + "until_time", ""))
    if type_ == TaskType.stay and (until is None or (t and until <= t)):
        errors["until_time"] = "Serve l'orario di fine."
    return errors


def _fill_one_off_task(task: OneOffTask, f: dict, prefix: str = "") -> None:
    task.type = f[prefix + "type"]
    task.time = _parse_time(f[prefix + "time"])
    until = _parse_time(f.get(prefix + "until_time", ""))
    task.until_time = until if task.type == TaskType.stay else None
    assignee = f.get(prefix + "assignee_id", "")
    task.assignee_id = _int_or_none(assignee)
    task.what_to_bring = f.get(prefix + "what_to_bring") or None
    task.then_place_id = _int_or_none(f.get(prefix + "then_place_id")) if task.type == TaskType.pickup else None


@router.post("/evento/{eid}")
@router.post("/evento/nuovo")
async def event_save(request: Request, eid: int | None = None, me: Person = Depends(auth.current_admin),
                     session: Session = Depends(get_session)):
    f = _form(await request.form())
    event = session.get(OneOffEvent, eid) if eid else OneOffEvent()
    if event is None:
        _not_found()
    errors: dict[str, str] = {}
    child_id = _int_or_none(f.get("child_id"))
    if child_id is None or session.get(Person, child_id) is None:
        errors["child_id"] = "Scegli il bambino."
    if not f.get("title"):
        errors["title"] = "Scrivi cos'è (es. Visita pediatra)."
    day = _date_or_none(f.get("date"))
    if day is None:
        errors["date"] = "Data non valida."
    start = _parse_time(f.get("start_time", ""))
    if start is None:
        errors["start_time"] = "Orario non valido."
    end = _parse_time(f.get("end_time", ""))
    if end is not None and start is not None and end <= start:
        errors["end_time"] = "La fine deve essere dopo l'inizio."
    first_task = event.id is None and f.get("task_type")
    if first_task and not f.get("task_time") and start is not None:
        total = max(0, start.hour * 60 + start.minute - 15)  # di default 15 minuti prima
        f["task_time"] = f"{total // 60:02d}:{total % 60:02d}"
    if first_task:
        errors.update({f"task_{k}": v for k, v in _task_errors(f, "task_").items()})
    if errors:
        view = event if event.id else OneOffEvent(child_id=child_id, title=f.get("title", ""),
                                                  kind=f.get("kind", ActivityKind.other), date=day or date.today(),
                                                  start_time=start or time(17, 0))
        return render(request, "admin/event_form.html", _event_ctx(me, session, view, errors, f), status_code=422)

    event.child_id = child_id
    event.title = f["title"]
    event.kind = f.get("kind") if f.get("kind") in KIND_LABELS else ActivityKind.other
    event.place_id = _int_or_none(f.get("place_id"))
    event.date = day
    event.start_time = start
    event.end_time = end
    event.notes = f.get("notes") or None
    if event.id is None:
        session.add(event)
        session.flush()
    if first_task:
        task = OneOffTask(one_off_event_id=event.id)
        _fill_one_off_task(task, f, "task_")
        session.add(task)
    session.commit()
    return see_other(f"/admin/evento/{event.id}")


@router.post("/evento/{eid}/elimina")
def event_delete(eid: int, session: Session = Depends(get_session)):
    event = session.get(OneOffEvent, eid) or _not_found()
    monday = event.date - timedelta(days=event.date.weekday())
    session.delete(event)
    session.commit()
    return see_other(f"/admin?w={monday.isoformat()}")


@router.post("/evento/{eid}/compiti/nuovo")
async def event_task_create(request: Request, eid: int, me: Person = Depends(auth.current_admin),
                            session: Session = Depends(get_session)):
    event = session.get(OneOffEvent, eid) or _not_found()
    f = _form(await request.form())
    errors = _task_errors(f)
    if errors:
        ctx = _event_ctx(me, session, event, {"new_task": errors}, f)
        return render(request, "admin/event_form.html", ctx, status_code=422)
    task = OneOffTask(one_off_event_id=eid)
    _fill_one_off_task(task, f)
    session.add(task)
    session.commit()
    return see_other(f"/admin/evento/{eid}")


@router.post("/evento-compito/{tid}")
async def event_task_save(request: Request, tid: int, me: Person = Depends(auth.current_admin),
                          session: Session = Depends(get_session)):
    task = session.get(OneOffTask, tid) or _not_found()
    f = _form(await request.form())
    errors = _task_errors(f)
    if errors:
        event = session.get(OneOffEvent, task.one_off_event_id)
        ctx = _event_ctx(me, session, event, {f"task_{tid}": errors}, f)
        return render(request, "admin/event_form.html", ctx, status_code=422)
    _fill_one_off_task(task, f)
    session.commit()
    return see_other(f"/admin/evento/{task.one_off_event_id}")


@router.post("/evento-compito/{tid}/elimina")
def event_task_delete(tid: int, session: Session = Depends(get_session)):
    task = session.get(OneOffTask, tid) or _not_found()
    eid = task.one_off_event_id
    session.delete(task)
    session.commit()
    return see_other(f"/admin/evento/{eid}")


# --- Calendario scolastico -----------------------------------------------------------


def _closures_ctx(me, session, now, errors=None, form=None, editing=None) -> dict:
    closures = session.scalars(select(Closure).order_by(Closure.date_from)).all()
    ctx = base_ctx(me, "calendario")
    ctx.update(_lists(session),
               upcoming=[c for c in closures if c.date_to >= now.date()],
               past=[c for c in closures if c.date_to < now.date()],
               persons={p.id: p for p in session.scalars(select(Person))},
               errors=errors or {}, form=form or {}, editing=editing, today=now.date())
    return ctx


@router.get("/calendario")
def closures(request: Request, me: Person = Depends(auth.current_admin), session: Session = Depends(get_session),
             now: datetime = Depends(get_now)):
    return render(request, "admin/closures.html", _closures_ctx(me, session, now))


@router.get("/calendario/{cid}")
def closure_edit(request: Request, cid: int, me: Person = Depends(auth.current_admin),
                 session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    closure = session.get(Closure, cid) or _not_found()
    return render(request, "admin/closures.html", _closures_ctx(me, session, now, editing=closure))


@router.post("/calendario/{cid}")
@router.post("/calendario/nuova")
async def closure_save(request: Request, cid: int | None = None, me: Person = Depends(auth.current_admin),
                       session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    f = _form(await request.form())
    closure = session.get(Closure, cid) if cid else Closure()
    if closure is None:
        _not_found()
    errors = {}
    d_from = _date_or_none(f.get("date_from"))
    d_to = _date_or_none(f.get("date_to")) or d_from
    if not f.get("label"):
        errors["label"] = "Scrivi cosa è (es. Vacanze di Natale)."
    if d_from is None:
        errors["date_from"] = "Data di inizio non valida."
    elif d_to < d_from:
        errors["date_to"] = "La fine è prima dell'inizio."
    if errors:
        ctx = _closures_ctx(me, session, now, errors, f, editing=closure if closure.id else None)
        return render(request, "admin/closures.html", ctx, status_code=422)
    closure.label = f["label"]
    closure.date_from = d_from
    closure.date_to = d_to
    closure.scope = ClosureScope.all if f.get("scope") == ClosureScope.all else ClosureScope.school_only
    closure.child_id = _int_or_none(f.get("child_id"))
    if closure.id is None:
        session.add(closure)
    session.commit()
    return see_other("/admin/calendario")


@router.post("/calendario/{cid}/elimina")
def closure_delete(cid: int, session: Session = Depends(get_session)):
    closure = session.get(Closure, cid) or _not_found()
    session.delete(closure)
    session.commit()
    return see_other("/admin/calendario")


@router.post("/calendario-import")
async def closures_import_preview(request: Request, me: Person = Depends(auth.current_admin),
                                  session: Session = Depends(get_session), now: datetime = Depends(get_now)):
    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, UploadFile) and not hasattr(upload, "read"):
        raise HTTPException(400, "Nessun file")
    data = await upload.read()
    try:
        candidates = parse_closures(data)
    except ValueError as exc:
        ctx = _closures_ctx(me, session, now, errors={"import": str(exc)})
        return render(request, "admin/closures.html", ctx, status_code=422)
    existing = {(c.label, c.date_from, c.date_to) for c in session.scalars(select(Closure))}
    ctx = base_ctx(me, "calendario")
    ctx.update(_lists(session), candidates=[
        {"c": c, "dup": (c.label, c.date_from, c.date_to) in existing, "past": c.date_to < now.date()}
        for c in candidates
    ])
    return render(request, "admin/closures_import.html", ctx)


@router.post("/calendario-import/conferma")
async def closures_import_confirm(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    picked = set(form.getlist("pick"))
    scope = ClosureScope.all if form.get("scope") == ClosureScope.all else ClosureScope.school_only
    child_id = _int_or_none(str(form.get("child_id", "")))
    existing = {(c.label, c.date_from, c.date_to) for c in session.scalars(select(Closure))}
    for i in picked:
        label = str(form.get(f"label_{i}", "")).strip()[:120]
        d_from = _date_or_none(str(form.get(f"from_{i}", "")))
        d_to = _date_or_none(str(form.get(f"to_{i}", "")))
        if not label or d_from is None or d_to is None or d_to < d_from or (label, d_from, d_to) in existing:
            continue
        session.add(Closure(label=label, date_from=d_from, date_to=d_to, scope=scope, child_id=child_id))
        existing.add((label, d_from, d_to))
    session.commit()
    return see_other("/admin/calendario")
