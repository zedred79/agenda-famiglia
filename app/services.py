"""Operazioni di scrittura: assegnazioni della settimana, imprevisti di una data, attività fisse."""

from datetime import date, datetime, time, timedelta

from dateutil.rrule import rrulestr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agenda import ResolvedTask, build_agenda, load_agenda_data
from app.models import (
    Activity,
    ActivityDay,
    ActivityKind,
    Assignment,
    Override,
    OverrideKind,
    TaskTemplate,
    TaskType,
    WeekPlan,
)


def set_override(
    session: Session,
    task_template_id: int,
    day: date,
    kind: OverrideKind,
    new_time: time | None = None,
    note: str | None = None,
    created_by: int | None = None,
    new_until_time: time | None = None,
) -> Override:
    """Crea o sostituisce l'imprevisto di un compito per un giorno (annullato, orario, nota)."""
    ov = session.scalar(
        select(Override).where(Override.task_template_id == task_template_id, Override.date == day)
    )
    if ov is None:
        ov = Override(task_template_id=task_template_id, date=day)
        session.add(ov)
    ov.kind = kind
    ov.new_time = new_time
    ov.new_until_time = new_until_time
    ov.note = note
    ov.created_by = created_by
    session.flush()
    return ov


def clear_override(session: Session, task_template_id: int, day: date) -> None:
    ov = session.scalar(
        select(Override).where(Override.task_template_id == task_template_id, Override.date == day)
    )
    if ov is not None:
        session.delete(ov)
        session.flush()


def set_assignment(
    session: Session,
    task_template_id: int,
    day: date,
    assignee_id: int | None,
    created_by: int | None = None,
) -> Assignment | None:
    """Chi fa il compito in quella data. Nessuna persona = da assegnare (riga tolta)."""
    asg = session.scalar(
        select(Assignment).where(Assignment.task_template_id == task_template_id, Assignment.date == day)
    )
    if assignee_id is None:
        if asg is not None:
            session.delete(asg)
            session.flush()
        return None
    if asg is None:
        asg = Assignment(task_template_id=task_template_id, date=day)
        session.add(asg)
    asg.assignee_id = assignee_id
    asg.created_by = created_by
    session.flush()
    return asg


def set_day_place(session: Session, activity_id: int, day: date, place_id: int | None,
                  canteen: bool = False) -> ActivityDay | None:
    """Dove si fa il pranzo o il pomeriggio in quella data, oppure mensa. Niente = da decidere (riga tolta)."""
    act_day = session.scalar(select(ActivityDay).where(ActivityDay.activity_id == activity_id,
                                                       ActivityDay.date == day))
    if place_id is None and not canteen:
        if act_day is not None:
            session.delete(act_day)
            session.flush()
        return None
    if act_day is None:
        act_day = ActivityDay(activity_id=activity_id, date=day)
        session.add(act_day)
    act_day.place_id = None if canteen else place_id
    act_day.canteen = canteen
    session.flush()
    return act_day


# --- Pianificazione della settimana --------------------------------------------------


def _slot(t: ResolvedTask) -> tuple:
    """Lo "stesso" compito in un'altra settimana, anche se nel frattempo l'attività ha cambiato versione."""
    return (t.child.id, t.activity_title, t.type, t.date.weekday())


def copy_previous_week(session: Session, start: date, today: date,
                       created_by: int | None = None) -> tuple[int, int]:
    """Riempie quello che manca nella settimana di `start` con le scelte di sette giorni prima: prima i
    luoghi del giorno (e la mensa), poi chi fa i compiti ancora da assegnare.

    Non tocca quello che è già deciso né i giorni passati; salta chi nel frattempo non è più attivo.
    Restituisce (assegnazioni create, luoghi copiati).
    """
    end = start + timedelta(days=6)
    data = load_agenda_data(session)
    activities = {a.id: a for a in data.activities}

    def day_slot(activity_id: int, day: date) -> tuple | None:
        a = activities.get(activity_id)
        return (a.child_id, a.title, day.weekday()) if a else None

    prev_days = {(d.activity_id, d.date + timedelta(days=7)): d for d in data.activity_days
                 if start - timedelta(days=7) <= d.date <= end - timedelta(days=7)}
    prev_by_slot = {day_slot(d.activity_id, d.date): d for d in prev_days.values()}
    have_days = {(d.activity_id, d.date) for d in data.activity_days}
    places = 0
    occurrences = {(t.activity_id, t.date) for t in build_agenda(data, start, end)
                   if t.variable_place and t.date >= today}
    for activity_id, day in sorted(occurrences, key=lambda o: (o[1], o[0])):
        if (activity_id, day) in have_days:
            continue
        src = prev_days.get((activity_id, day)) or prev_by_slot.get(day_slot(activity_id, day))
        if src is not None:
            set_day_place(session, activity_id, day, src.place_id, canteen=src.canteen)
            places += 1

    data = load_agenda_data(session)
    previous = build_agenda(data, start - timedelta(days=7), end - timedelta(days=7))
    by_template = {(t.template_id, t.date + timedelta(days=7)): t for t in previous if t.template_id}
    by_slot: dict[tuple, ResolvedTask] = {}
    for t in previous:
        if t.template_id:
            by_slot.setdefault(_slot(t), t)

    copied = 0
    for t in build_agenda(data, start, end):
        if t.template_id is None or not t.is_gap or t.date < today:
            continue
        src = by_template.get((t.template_id, t.date)) or by_slot.get(_slot(t))
        if src is not None and src.assignee is not None and src.assignee.active:
            set_assignment(session, t.template_id, t.date, src.assignee.id, created_by=created_by)
            copied += 1
    return copied, places


def publish_week(session: Session, start: date, now: datetime, published_by: int | None = None) -> WeekPlan:
    plan = session.get(WeekPlan, start)
    if plan is None:
        plan = WeekPlan(week_start=start, published_at=now.replace(tzinfo=None), published_by=published_by)
        session.add(plan)
        session.flush()
    return plan


def typical_tasks(kind: str, start: time, end: time) -> list[dict]:
    """Compiti proposti alla creazione di un'attività."""
    def minus(t: time, minutes: int) -> time:
        total = max(0, t.hour * 60 + t.minute - minutes)
        return time(total // 60, total % 60)
    match kind:
        case ActivityKind.school:
            return [{"type": TaskType.dropoff, "time": minus(start, 15)}, {"type": TaskType.pickup, "time": end}]
        case ActivityKind.sport | ActivityKind.medical | ActivityKind.other:
            return [{"type": TaskType.dropoff, "time": minus(start, 15)}, {"type": TaskType.pickup, "time": end}]
        case ActivityKind.meal:
            # Chi lo porta a pranzo è chi lo ritira prima (es. da scuola): qui chi pranza con lui e chi lo riprende
            return [{"type": TaskType.meal, "time": start}, {"type": TaskType.pickup, "time": end}]
        case ActivityKind.afternoon:
            return [{"type": TaskType.stay, "time": start, "until_time": end}, {"type": TaskType.pickup, "time": end}]
    return []


# --- Versioni delle attività ---------------------------------------------------------

ACTIVITY_FIELDS = ("child_id", "title", "kind", "place_id", "rrule", "start_time", "end_time", "notes", "active")
TEMPLATE_FIELDS = ("type", "time", "until_time", "what_to_bring", "place_override_id", "then_place_id")


def is_started(activity: Activity, day: date) -> bool:
    """L'attività ha già occorrenze prima di `day` (quindi cambiarla in loco riscriverebbe il passato)."""
    return activity.id is not None and activity.dtstart_date < day


def _aligned_start(activity: Activity, day: date) -> date:
    """Primo giorno della nuova versione: `day`, ma per le regole "ogni N settimane" si salta
    alla prossima occorrenza così l'alternanza delle settimane non cambia."""
    if "INTERVAL=" not in activity.rrule.upper():
        return day
    rule = rrulestr(activity.rrule, dtstart=datetime.combine(activity.dtstart_date, activity.start_time))
    nxt = rule.after(datetime.combine(day, time.min), inc=True)
    return nxt.date() if nxt else day


def split_activity(session: Session, activity: Activity, day: date, keep_alignment: bool = True
                   ) -> tuple[Activity, dict[int, TaskTemplate]]:
    """Chiude `activity` il giorno prima di `day` e ne crea una copia valida da `day`.

    Compiti, assegnazioni, luoghi del giorno e imprevisti da `day` in poi passano alla nuova
    versione; il passato resta legato alla vecchia. Restituisce la nuova attività e la mappa
    {id vecchio compito: nuovo compito}.
    """
    start = _aligned_start(activity, day) if keep_alignment else day
    new = Activity(**{f: getattr(activity, f) for f in ACTIVITY_FIELDS},
                   dtstart_date=start, until_date=activity.until_date, previous_id=activity.id)
    session.add(new)
    session.flush()
    activity.until_date = day - timedelta(days=1)

    mapping: dict[int, TaskTemplate] = {}
    for tpl in session.scalars(select(TaskTemplate).where(TaskTemplate.activity_id == activity.id)).all():
        copy = TaskTemplate(activity_id=new.id, **{f: getattr(tpl, f) for f in TEMPLATE_FIELDS})
        session.add(copy)
        session.flush()
        mapping[tpl.id] = copy
        for asg in session.scalars(select(Assignment).where(Assignment.task_template_id == tpl.id,
                                                            Assignment.date >= day)).all():
            asg.task_template_id = copy.id
        for ov in session.scalars(select(Override).where(Override.task_template_id == tpl.id,
                                                         Override.date >= day)).all():
            ov.task_template_id = copy.id
    for act_day in session.scalars(select(ActivityDay).where(ActivityDay.activity_id == activity.id,
                                                             ActivityDay.date >= day)).all():
        act_day.activity_id = new.id
    session.flush()
    return new, mapping


def end_activity(session: Session, activity: Activity, day: date) -> None:
    """Termina l'attività: l'ultimo giorno è quello prima di `day`; assegnazioni e imprevisti successivi spariscono."""
    activity.until_date = day - timedelta(days=1)
    tpl_ids = select(TaskTemplate.id).where(TaskTemplate.activity_id == activity.id)
    session.query(Override).filter(Override.task_template_id.in_(tpl_ids), Override.date >= day).delete()
    session.query(Assignment).filter(Assignment.task_template_id.in_(tpl_ids), Assignment.date >= day).delete()
    session.query(ActivityDay).filter(ActivityDay.activity_id == activity.id, ActivityDay.date >= day).delete()
    session.flush()


def current_version(session: Session, activity: Activity) -> Activity:
    """L'ultima versione della catena a cui appartiene `activity`."""
    current = activity
    while True:
        nxt = session.scalar(select(Activity).where(Activity.previous_id == current.id))
        if nxt is None:
            return current
        current = nxt
