"""Motore dell'agenda: attività fisse + assegnazioni della settimana + imprevisti → compiti risolti.

Logica pura: `build_agenda` lavora su un'istantanea dei dati (`AgendaData`) e non
tocca il database. `load_agenda_data` è l'unico punto che legge dal DB.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Activity,
    ActivityDay,
    ActivityKind,
    Assignment,
    Closure,
    ClosureScope,
    OneOffEvent,
    OneOffTask,
    Override,
    OverrideKind,
    Person,
    Place,
    TaskTemplate,
    TaskType,
    VARIABLE_PLACE_KINDS,
    WeekPlan,
)

DEFAULT_TZ = ZoneInfo("Europe/Rome")

# Per un compito puntuale (non "stay") lo stato resta "now" per questo intervallo
NOW_WINDOW = timedelta(minutes=15)

# Tipi di activity sospesi da una chiusura "school_only": la scuola e i pranzi e
# pomeriggi che le girano attorno; sport, visite e altro restano.
SCHOOL_ONLY_KINDS = {ActivityKind.school, ActivityKind.meal, ActivityKind.afternoon}

# Un ritiro porta il bambino al pranzo/pomeriggio di quel giorno se inizia entro questo intervallo
THEN_WINDOW = timedelta(minutes=60)

# Evento singolo senza orario di fine: per far posto nel pomeriggio si conta questa durata
EVENT_DEFAULT_LENGTH = timedelta(minutes=60)


@dataclass
class AgendaData:
    persons: list[Person] = field(default_factory=list)
    places: list[Place] = field(default_factory=list)
    activities: list[Activity] = field(default_factory=list)
    templates: list[TaskTemplate] = field(default_factory=list)
    assignments: list[Assignment] = field(default_factory=list)
    activity_days: list[ActivityDay] = field(default_factory=list)
    overrides: list[Override] = field(default_factory=list)
    events: list[OneOffEvent] = field(default_factory=list)
    one_off_tasks: list[OneOffTask] = field(default_factory=list)
    closures: list[Closure] = field(default_factory=list)
    published_weeks: set[date] = field(default_factory=set)  # lunedì delle settimane pubblicate


@dataclass
class ResolvedTask:
    key: str
    date: date
    time: time
    until_time: time | None
    type: str
    child: Person
    activity_title: str
    activity_kind: str
    place: Place | None
    assignee: Person | None
    what_to_bring: str | None
    note: str | None
    is_exception: bool  # imprevisto della data: orario cambiato, nota, annullato
    usual_time: time
    status: str  # future | now | done
    starts_at: datetime
    ends_at: datetime
    template_id: int | None = None
    one_off_task_id: int | None = None
    then_place: Place | None = None  # dopo un ritiro: dove portare il bambino
    cancelled: bool = False  # solo con include_cancelled=True
    canteen: bool = False  # pranzo in mensa: scelta esplicita, non un buco
    published: bool = True  # la settimana è stata pubblicata (altrimenti è una bozza)
    activity_id: int | None = None
    variable_place: bool = False  # pranzo e pomeriggio: il luogo si decide giorno per giorno
    usual_until: time | None = None
    # Un evento singolo dello stesso bambino (dentista…) interrompe il compito: pausa nel mezzo,
    # inizio o fine spostati, oppure compito che non serve se l'evento lo copre tutto
    interrupted_by: str | None = None
    pause_from: time | None = None
    pause_to: time | None = None

    @property
    def is_active(self) -> bool:
        return not self.cancelled

    @property
    def is_canteen(self) -> bool:
        return self.canteen and self.assignee is None

    @property
    def is_gap(self) -> bool:
        return self.assignee is None and not self.canteen and not self.cancelled

    @property
    def missing_place(self) -> bool:
        return self.variable_place and self.place is None and not self.canteen and not self.cancelled

    @property
    def needs_decision(self) -> bool:
        """Manca qualcosa da decidere: chi lo fa oppure dove."""
        return self.is_gap or self.missing_place

    @property
    def spans(self) -> list[tuple[datetime, datetime]]:
        """Intervalli in cui chi fa il compito è impegnato (due, se c'è una pausa)."""
        end = self.ends_at if self.until_time is not None and self.until_time > self.time else self.starts_at
        if self.pause_from is None or self.pause_to is None:
            return [(self.starts_at, end)]
        tz = self.starts_at.tzinfo
        return [(self.starts_at, datetime.combine(self.date, self.pause_from, tzinfo=tz)),
                (datetime.combine(self.date, self.pause_to, tzinfo=tz), end)]


@dataclass
class Conflict:
    person: Person
    first: ResolvedTask
    second: ResolvedTask


def load_agenda_data(session: Session) -> AgendaData:
    return AgendaData(
        persons=list(session.scalars(select(Person))),
        places=list(session.scalars(select(Place))),
        activities=list(session.scalars(select(Activity).where(Activity.active.is_(True)))),
        templates=list(session.scalars(select(TaskTemplate))),
        assignments=list(session.scalars(select(Assignment))),
        activity_days=list(session.scalars(select(ActivityDay))),
        overrides=list(session.scalars(select(Override))),
        events=list(session.scalars(select(OneOffEvent))),
        one_off_tasks=list(session.scalars(select(OneOffTask))),
        closures=list(session.scalars(select(Closure))),
        published_weeks=set(session.scalars(select(WeekPlan.week_start))),
    )


def _occurrences(activity: Activity, date_from: date, date_to: date) -> list[date]:
    # Ricorrenze in ora locale "da parete": 16:45 resta 16:45 anche dopo il cambio d'ora
    start = datetime.combine(activity.dtstart_date, activity.start_time)
    rule = rrulestr(activity.rrule, dtstart=start)
    last = date_to if activity.until_date is None else min(date_to, activity.until_date)
    if last < date_from:
        return []
    window_from = datetime.combine(date_from, time.min)
    window_to = datetime.combine(last, time.max)
    return [dt.date() for dt in rule.between(window_from, window_to, inc=True)]


def _is_closed(activity: Activity, day: date, closures: list[Closure]) -> bool:
    for c in closures:
        if not (c.date_from <= day <= c.date_to):
            continue
        if c.child_id is not None and c.child_id != activity.child_id:
            continue
        if c.scope == ClosureScope.all or activity.kind in SCHOOL_ONLY_KINDS:
            return True
    return False


def _status(starts_at: datetime, ends_at: datetime, now: datetime) -> str:
    if now < starts_at:
        return "future"
    if now < ends_at:
        return "now"
    return "done"


def _bounds(day: date, start: time, until: time | None, tz: ZoneInfo) -> tuple[datetime, datetime]:
    starts_at = datetime.combine(day, start, tzinfo=tz)
    if until is not None and until > start:
        ends_at = datetime.combine(day, until, tzinfo=tz)
    else:
        ends_at = starts_at + NOW_WINDOW
    return starts_at, ends_at


def build_agenda(
    data: AgendaData,
    date_from: date,
    date_to: date,
    now: datetime | None = None,
    tz: ZoneInfo = DEFAULT_TZ,
    include_cancelled: bool = False,
    drafts: bool = True,
) -> list[ResolvedTask]:
    """Compiti risolti nell'intervallo. Con `include_cancelled` restituisce anche quelli
    annullati per una data (marcati `cancelled`), utile alla griglia admin.

    Con `drafts=False` (vista di chi aiuta, notifiche, feed) le decisioni delle settimane non
    ancora pubblicate (persone, luoghi del giorno, mensa) non contano.

    Pranzo e pomeriggio prendono il luogo dal giorno (`ActivityDay`); con la mensa il pranzo resta
    un solo compito "Mensa" e gli altri compiti di quel pranzo non servono.
    """
    now = now.astimezone(tz) if now is not None else datetime.now(tz)
    persons = {p.id: p for p in data.persons}
    places = {p.id: p for p in data.places}

    templates_by_activity: dict[int, list[TaskTemplate]] = defaultdict(list)
    for t in data.templates:
        templates_by_activity[t.activity_id].append(t)
    assignments = {(a.task_template_id, a.date): a for a in data.assignments}
    overrides = {(o.task_template_id, o.date): o for o in data.overrides}
    activity_days = {(d.activity_id, d.date): d for d in data.activity_days}

    tasks: list[ResolvedTask] = []
    implicit_then: set[str] = set()  # ritiri senza "poi" esplicito: lo decide il luogo del giorno

    def published(day: date) -> bool:
        return week_bounds(day)[0] in data.published_weeks

    for activity in data.activities:
        if not activity.active:
            continue
        child = persons[activity.child_id]
        for day in _occurrences(activity, date_from, date_to):
            if _is_closed(activity, day, data.closures):
                continue
            visible = drafts or published(day)
            variable = activity.kind in VARIABLE_PLACE_KINDS
            act_day = activity_days.get((activity.id, day)) if visible and variable else None
            canteen = bool(act_day and act_day.canteen and activity.kind == ActivityKind.meal)
            for tpl in templates_by_activity[activity.id]:
                if canteen and tpl.type != TaskType.meal:
                    continue  # mangia a scuola: niente da portare o riprendere
                asg = assignments.get((tpl.id, day)) if visible and not canteen else None
                ov = overrides.get((tpl.id, day))
                cancelled = ov is not None and ov.kind == OverrideKind.cancel
                if cancelled and not include_cancelled:
                    continue

                assignee_id = asg.assignee_id if asg else None
                start = tpl.time
                until = tpl.until_time
                note = None
                if ov is not None and not cancelled:
                    if ov.new_time is not None:
                        start = ov.new_time
                    if ov.new_until_time is not None:
                        until = ov.new_until_time
                    note = ov.note

                if variable:
                    place_id = None if canteen else tpl.place_override_id or (act_day.place_id if act_day else None)
                else:
                    place_id = tpl.place_override_id or activity.place_id
                if tpl.type == TaskType.pickup and not tpl.then_place_id:
                    implicit_then.add(f"{tpl.id}:{day.isoformat()}")
                starts_at, ends_at = _bounds(day, start, until, tz)
                tasks.append(ResolvedTask(
                    key=f"{tpl.id}:{day.isoformat()}",
                    date=day,
                    time=start,
                    until_time=until,
                    type=tpl.type,
                    child=child,
                    activity_title=activity.title,
                    activity_kind=activity.kind,
                    place=places.get(place_id) if place_id else None,
                    assignee=persons.get(assignee_id) if assignee_id else None,
                    what_to_bring=tpl.what_to_bring,
                    note=note,
                    is_exception=ov is not None,
                    usual_time=tpl.time,
                    status=_status(starts_at, ends_at, now),
                    starts_at=starts_at,
                    ends_at=ends_at,
                    template_id=tpl.id,
                    then_place=_then_place(tpl.type, tpl.then_place_id, child, places),
                    cancelled=cancelled,
                    canteen=canteen,
                    published=published(day),
                    activity_id=activity.id,
                    variable_place=variable,
                    usual_until=tpl.until_time,
                ))

    events = {e.id: e for e in data.events if date_from <= e.date <= date_to}
    for ot in data.one_off_tasks:
        event = events.get(ot.one_off_event_id)
        if event is None:
            continue
        starts_at, ends_at = _bounds(event.date, ot.time, ot.until_time, tz)
        visible = drafts or published(event.date)
        assignee = persons.get(ot.assignee_id) if ot.assignee_id and visible else None
        tasks.append(ResolvedTask(
            key=f"oneoff:{ot.id}",
            date=event.date,
            time=ot.time,
            until_time=ot.until_time,
            type=ot.type,
            child=persons[event.child_id],
            activity_title=event.title,
            activity_kind=event.kind,
            place=places.get(event.place_id) if event.place_id else None,
            assignee=assignee,
            what_to_bring=ot.what_to_bring,
            note=event.notes,
            is_exception=False,
            usual_time=ot.time,
            status=_status(starts_at, ends_at, now),
            starts_at=starts_at,
            ends_at=ends_at,
            one_off_task_id=ot.id,
            then_place=_then_place(ot.type, ot.then_place_id, persons[event.child_id], places),
            published=published(event.date),
        ))

    tasks = _make_room_for_events(tasks, events, data.one_off_tasks, now, tz, include_cancelled)
    tasks.sort(key=lambda t: (t.starts_at, t.child.name, t.key))
    return _follow_to_next_place(tasks, implicit_then)


def _event_window(event: OneOffEvent, event_tasks: list[OneOffTask]) -> tuple[time, time]:
    """Da quando a quando il bambino è impegnato con l'evento, compresi accompagnamento e ritiro."""
    end = event.end_time
    if end is None or end <= event.start_time:
        end = min(datetime.combine(event.date, event.start_time) + EVENT_DEFAULT_LENGTH,
                  datetime.combine(event.date, time.max)).time()
    starts = [event.start_time] + [ot.time for ot in event_tasks]
    ends = [end] + [ot.until_time or ot.time for ot in event_tasks]
    return min(starts), max(ends)


def _make_room_for_events(tasks: list[ResolvedTask], events: dict[int, OneOffEvent], one_off_tasks: list[OneOffTask],
                          now: datetime, tz: ZoneInfo, include_cancelled: bool) -> list[ResolvedTask]:
    """Un evento singolo (dentista dalle 16 alle 17) interrompe il pomeriggio o il pranzo dello stesso
    bambino invece di andarci in conflitto: il pomeriggio 15–19 diventa 15–16 e 17–19."""
    windows: dict[tuple[int, date], list[tuple[time, time, str]]] = defaultdict(list)
    for ev in events.values():
        start, end = _event_window(ev, [ot for ot in one_off_tasks if ot.one_off_event_id == ev.id])
        windows[(ev.child_id, ev.date)].append((start, end, ev.title))
    if not windows:
        return tasks

    out = []
    for t in tasks:
        if (t.template_id is None or t.cancelled or t.until_time is None or t.until_time <= t.time
                or t.type not in (TaskType.stay, TaskType.meal)):
            out.append(t)
            continue
        for w_from, w_to, title in sorted(windows.get((t.child.id, t.date), [])):
            if w_from >= t.until_time or w_to <= t.time:
                continue  # non si toccano
            t.interrupted_by = title
            if w_from <= t.time and w_to >= t.until_time:
                t.cancelled = True  # l'evento copre tutto il compito: oggi non serve
                break
            if w_from <= t.time:
                t.time = w_to
            elif w_to >= t.until_time:
                t.until_time = w_from
            elif t.pause_from is None:
                t.pause_from, t.pause_to = w_from, w_to
            else:
                t.pause_from, t.pause_to = min(t.pause_from, w_from), max(t.pause_to, w_to)
        if t.interrupted_by is not None and not t.cancelled:
            if t.pause_from is not None and (t.pause_from <= t.time or t.pause_to >= t.until_time):
                # un altro evento ha già spostato l'inizio o la fine: la pausa tocca il bordo
                if t.pause_from <= t.time:
                    t.time = max(t.time, t.pause_to)
                else:
                    t.until_time = min(t.until_time, t.pause_from)
                t.pause_from = t.pause_to = None
            t.starts_at, t.ends_at = _bounds(t.date, t.time, t.until_time, tz)
            t.status = _status(t.starts_at, t.ends_at, now)
        if t.cancelled and not include_cancelled:
            continue
        out.append(t)
    return out


def _follow_to_next_place(tasks: list[ResolvedTask], implicit: set[str]) -> list[ResolvedTask]:
    """Dopo un ritiro il bambino va al pranzo o al pomeriggio di quel giorno, se iniziano subito dopo
    ("Ritira Marco a scuola · Poi: Casa dei nonni"); altrimenti a casa.

    Se il pomeriggio è nello stesso posto del ritiro (pranzo e pomeriggio dai nonni) il bambino
    non si sposta: il ritiro non serve e chi resta con lui ha già il compito del pomeriggio."""
    useless: set[str] = set()
    for t in tasks:
        if t.key not in implicit or t.cancelled:
            continue
        nxt = next((n for n in tasks
                    if n.child.id == t.child.id and n.date == t.date and n.variable_place and not n.cancelled
                    and n.type in (TaskType.meal, TaskType.stay) and n.activity_id != t.activity_id
                    and t.starts_at <= n.starts_at <= t.starts_at + THEN_WINDOW), None)
        if nxt is None or nxt.place is None:
            continue
        if nxt.type == TaskType.stay and t.place is not None and t.place.id == nxt.place.id:
            useless.add(t.key)
        else:
            t.then_place = nxt.place
    return [t for t in tasks if t.key not in useless]


# --- Controlli calcolati sull'agenda -------------------------------------------------


def _then_place(type_: str, then_place_id: int | None, child: Person, places: dict[int, Place]) -> Place | None:
    if type_ != TaskType.pickup:
        return None
    place_id = then_place_id or child.home_place_id
    return places.get(place_id) if place_id else None


def find_gaps(tasks: list[ResolvedTask]) -> list[ResolvedTask]:
    return [t for t in tasks if t.is_gap]


def _different_places(a: ResolvedTask, b: ResolvedTask) -> bool:
    return a.place is not None and b.place is not None and a.place.id != b.place.id


def gap_between(a: ResolvedTask, b: ResolvedTask) -> timedelta:
    """Distanza tra due compiti (zero o negativa se si sovrappongono), tenendo conto delle pause."""
    return min(max(sb - ea, sa - eb) for sa, ea in a.spans for sb, eb in b.spans)


def find_conflicts(tasks: list[ResolvedTask], min_minutes: int = 20) -> list[Conflict]:
    """Stessa persona, stesso giorno, luoghi diversi a meno di `min_minutes`
    (intervalli sovrapposti compresi, quindi anche gli stay che coprono un altro compito).

    Due compiti dello stesso bambino non sono mai in conflitto: chi li fa si sposta
    con lui (es. "ritira Marco a scuola alle 12:30" e "pranzo con Marco alle 12:45",
    oppure "sta con te fino alle 17" e "portalo a calcio alle 16:45").
    """
    by_person: dict[tuple[int, date], list[ResolvedTask]] = defaultdict(list)
    for t in tasks:
        if t.assignee is not None and not t.cancelled:
            by_person[(t.assignee.id, t.date)].append(t)

    conflicts: list[Conflict] = []
    for items in by_person.values():
        items.sort(key=lambda t: t.starts_at)
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                if would_conflict(a, b, min_minutes):
                    conflicts.append(Conflict(person=a.assignee, first=a, second=b))
    return conflicts


def would_conflict(a: ResolvedTask, b: ResolvedTask, min_minutes: int = 20) -> bool:
    """Se la stessa persona facesse sia `a` sia `b`, sarebbe un conflitto?"""
    if a.date != b.date or a.child.id == b.child.id or not _different_places(a, b):
        return False
    return gap_between(a, b) < timedelta(minutes=min_minutes)


def workload(tasks: list[ResolvedTask]) -> Counter[int]:
    """Numero di compiti per persona (id) nell'intervallo."""
    return Counter(t.assignee.id for t in tasks if t.assignee is not None and not t.cancelled)


def week_bounds(day: date) -> tuple[date, date]:
    monday = day - timedelta(days=day.weekday())
    return monday, monday + timedelta(days=6)
