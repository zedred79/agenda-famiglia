"""Dati pronti per il pannello admin: griglia della settimana e disponibilità delle persone."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app import textit
from app.agenda import (
    AgendaData,
    ResolvedTask,
    build_agenda,
    find_conflicts,
    find_gaps,
    gap_between,
    week_bounds,
    would_conflict,
    workload,
)
from app.models import Activity, ActivityKind, Person, PersonKind, Place, TaskType

ROW_ORDER = {
    ActivityKind.school: 0, ActivityKind.meal: 2, ActivityKind.afternoon: 3,
    ActivityKind.sport: 4, ActivityKind.medical: 5, ActivityKind.other: 6,
}
TYPE_LABEL = {TaskType.dropoff: "andata", TaskType.pickup: "ritiro", TaskType.meal: "pranzo",
              TaskType.stay: "pomeriggio", TaskType.accompany: "accompagnamento"}
# Un altro compito dello stesso bambino a ridosso: "Già con Marco" o "Anche: porta Marco a rugby alle 17:30"
SAME_CHILD_WINDOW = timedelta(minutes=30)
# Dopo questi compiti il bambino resta con chi li ha fatti (dopo averlo portato, no)
KEEPS_CHILD = {TaskType.pickup, TaskType.meal, TaskType.stay, TaskType.accompany}


def row_key(kind: str, title: str, type_: str) -> tuple:
    if kind == ActivityKind.school:
        return (0, 0 if type_ == TaskType.dropoff else 1 if type_ == TaskType.pickup else 2, type_)
    return (ROW_ORDER.get(kind, 6), 0, title.lower())


def row_label(kind: str, title: str, type_: str) -> str:
    if kind == ActivityKind.school:
        return f"{title} · {TYPE_LABEL.get(type_, type_)}"
    return title


def task_title(t: ResolvedTask) -> str:
    """Titolo del compito per l'admin: "Andata a calcio", "Ritiro da scuola"."""
    dest = textit.destination(t.activity_title, t.activity_kind)
    match t.type:
        case TaskType.dropoff:
            return f"Andata a {dest}"
        case TaskType.pickup:
            return f"Ritiro da {dest}"
        case TaskType.meal:
            return "Pranzo"
        case TaskType.stay:
            return f"Pomeriggio, fino alle {textit.short_hour(t.until_time)}" if t.until_time else "Pomeriggio"
        case TaskType.accompany:
            return f"Accompagnamento a {dest}"
    return t.activity_title


def time_label(t: ResolvedTask) -> str:
    if t.type == TaskType.meal:
        return ""
    if t.type == TaskType.stay and t.until_time:
        return f"fino {textit.hhmm(t.until_time)}"
    if t.activity_kind == ActivityKind.school:
        return textit.hhmm(t.time)
    arrow = "←" if t.type == TaskType.pickup else "→"
    return f"{arrow} {textit.hhmm(t.time)}"


def exception_text(t: ResolvedTask) -> str | None:
    if t.interrupted_by is not None:
        return textit.interruption(t)
    if not t.is_exception:
        return None
    if t.cancelled:
        return "Annullato per questa data"
    if t.time != t.usual_time:
        return f"Orario cambiato · di solito alle {textit.hhmm(t.usual_time)}"
    if t.until_time != t.usual_until and t.usual_until is not None:
        return f"Fine cambiata · di solito fino alle {textit.hhmm(t.usual_until)}"
    return "Con nota"


@dataclass
class Cell:
    tasks: list[ResolvedTask] = field(default_factory=list)
    conflict: bool = False
    exception: str | None = None
    variable_place: bool = False  # pranzo e pomeriggio: il luogo del giorno si mostra nella cella
    place: Place | None = None
    canteen: bool = False

    @property
    def missing_place(self) -> bool:
        return self.variable_place and self.place is None and not self.canteen and any(
            not t.cancelled for t in self.tasks)


@dataclass
class Row:
    key: tuple
    label: str
    cells: dict[date, Cell] = field(default_factory=lambda: defaultdict(Cell))


@dataclass
class ChildBlock:
    child: Person
    subtitle: str | None
    rows: list[Row]


@dataclass
class Pill:
    count: int
    days: list[date]

    @property
    def day_suffix(self) -> str:
        return f" · {textit.WEEKDAYS[self.days[0].weekday()]}" if len(self.days) == 1 else ""


@dataclass
class WeekGrid:
    start: date
    days: list[date]
    blocks: list[ChildBlock]
    gaps: Pill
    places: Pill  # pranzi e pomeriggi senza luogo deciso
    conflicts: Pill
    exceptions: int
    events: list[dict]
    load: list[tuple[Person, int]]
    assigned: int  # compiti già decisi (persona o mensa)
    total: int


def build_week_grid(data: AgendaData, tasks: list[ResolvedTask], start: date, min_minutes: int) -> WeekGrid:
    end = start + timedelta(days=6)
    week = [start + timedelta(days=i) for i in range(7)]
    recurring = [t for t in tasks if t.template_id is not None]
    conflicts = find_conflicts(tasks, min_minutes)
    conflict_keys = {c.first.key for c in conflicts} | {c.second.key for c in conflicts}
    gaps = find_gaps(tasks)

    activities: dict[int, list[Activity]] = defaultdict(list)
    for a in data.activities:
        # Solo le versioni che coprono questa settimana danno le righe della griglia
        if a.active and a.dtstart_date <= end and (a.until_date is None or a.until_date >= start):
            activities[a.child_id].append(a)
    templates_by_activity = defaultdict(list)
    for tpl in data.templates:
        templates_by_activity[tpl.activity_id].append(tpl)
    places = {p.id: p for p in data.places}

    children = sorted((p for p in data.persons if p.kind == PersonKind.child and p.active), key=lambda p: p.id)
    blocks = []
    for child in children:
        rows: dict[tuple, Row] = {}
        school_place = None
        for a in activities[child.id]:
            if a.kind == ActivityKind.school and a.place_id and school_place is None:
                school_place = places.get(a.place_id)
            for tpl in templates_by_activity[a.id]:
                k = row_key(a.kind, a.title, tpl.type)
                rows.setdefault(k, Row(k, row_label(a.kind, a.title, tpl.type)))
        for t in recurring:
            if t.child.id != child.id:
                continue
            k = row_key(t.activity_kind, t.activity_title, t.type)
            row = rows.setdefault(k, Row(k, row_label(t.activity_kind, t.activity_title, t.type)))
            cell = row.cells[t.date]
            cell.tasks.append(t)
            cell.conflict = cell.conflict or t.key in conflict_keys
            cell.exception = cell.exception or exception_text(t)
            if t.variable_place:
                cell.variable_place = True
                cell.place = cell.place or t.place
                cell.canteen = cell.canteen or t.canteen
        if rows:
            blocks.append(ChildBlock(child, school_place.name if school_place else None,
                                     sorted(rows.values(), key=lambda r: r.key)))

    # Sabato e domenica solo se hanno compiti
    busy = {t.date for t in tasks if not t.cancelled}
    days = [d for d in week if d.weekday() < 5 or d in busy]

    events = []
    event_tasks = defaultdict(list)
    for t in tasks:
        if t.one_off_task_id is not None:
            event_tasks[(t.date, t.activity_title, t.child.id)].append(t)
    for ev in sorted((e for e in data.events if start <= e.date <= end), key=lambda e: (e.date, e.start_time)):
        ts = event_tasks.get((ev.date, ev.title, ev.child_id), [])
        who = textit.join_names(list(dict.fromkeys(t.assignee.short_label for t in ts if t.assignee)))
        events.append({
            "event": ev,
            "day": f"{textit.WEEKDAYS_SHORT[ev.date.weekday()].capitalize()} {ev.date.day}",
            "time": textit.hhmm(ev.start_time),
            "child": next((p for p in data.persons if p.id == ev.child_id), None),
            "who": who or "da assegnare",
            "gap": any(t.is_gap for t in ts),
        })

    missing = {(t.activity_id, t.date) for t in tasks if t.missing_place}

    counts = workload(tasks)
    adults = sorted((p for p in data.persons if p.kind == PersonKind.adult and p.active), key=lambda p: p.id)
    load = [(p, counts.get(p.id, 0)) for p in adults if counts.get(p.id, 0) or p.role != "none"]

    return WeekGrid(
        start=start,
        days=days,
        blocks=blocks,
        gaps=Pill(len(gaps), sorted({t.date for t in gaps})),
        places=Pill(len(missing), sorted({d for _a, d in missing})),
        conflicts=Pill(len(conflicts), sorted({c.first.date for c in conflicts})),
        exceptions=sum(1 for t in tasks if t.is_exception),
        events=events,
        load=load,
        assigned=sum(1 for t in tasks if not t.cancelled and not t.needs_decision),
        total=sum(1 for t in tasks if not t.cancelled),
    )


def next_gap(tasks: list[ResolvedTask], after: ResolvedTask) -> ResolvedTask | None:
    """Il prossimo compito ricorrente con qualcosa da decidere (chi o dove), in ordine di giorno e ora."""
    gaps = [t for t in tasks if t.needs_decision and t.template_id is not None and t.key != after.key]
    later = [t for t in gaps if t.starts_at > after.starts_at]
    return min(later or gaps, key=lambda t: t.starts_at, default=None)


@dataclass
class Availability:
    person: Person
    state: str  # free | with | busy
    text: str


def availability(day_tasks: list[ResolvedTask], target: ResolvedTask, people: list[Person],
                 min_minutes: int) -> list[Availability]:
    """Per ogni adulto: libero, già con lo stesso bambino, oppure occupato (con orario)."""
    out = []
    for p in people:
        mine = [t for t in day_tasks
                if t.assignee is not None and t.assignee.id == p.id and t.key != target.key and not t.cancelled]
        busy = [t for t in mine if would_conflict(t, target, min_minutes)]
        if busy:
            b = busy[0]
            span = (f"{textit.hhmm(b.time)}–{textit.hhmm(b.until_time)}" if b.until_time
                    else f"alle {textit.hhmm(b.time)}")
            out.append(Availability(p, "busy", f"Occupato {span}"))
            continue
        near = sorted((t for t in mine if t.child.id == target.child.id
                       and gap_between(t, target) <= SAME_CHILD_WINDOW), key=lambda t: gap_between(t, target))
        # "Già con" solo se fino a quel momento il bambino è davvero con lui
        if any(t.type in KEEPS_CHILD and t.spans[-1][1] <= target.starts_at for t in near):
            out.append(Availability(p, "with", f"Già con {textit.kid_name(target.child)}"))
        elif near:
            t = near[0]
            what = textit.action(t.type, [textit.kid_name(t.child)], t.activity_title, t.activity_kind,
                                 t.until_time, whom=None)
            out.append(Availability(p, "with", f"Anche: {what[:1].lower()}{what[1:]} alle {textit.hhmm(t.time)}"))
        else:
            out.append(Availability(p, "free", "Disponibile"))
    return out


def initials(name: str) -> str:
    parts = [w for w in name.replace("(", " ").split() if w[:1].isalpha()]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return name[:2].capitalize()



# --- Organizza la settimana: lista giorno per giorno -----------------------------------

def role_label(t: ResolvedTask) -> str:
    """Chi fa cosa, con l'orario: "Chi porta · 08:00", "Chi pranza con Sara · 12:30"."""
    name = textit.kid_name(t.child)
    at = textit.hhmm(t.time)
    match t.type:
        case TaskType.dropoff:
            return f"Chi porta · {at}"
        case TaskType.pickup:
            return f"Chi {'riprende' if t.variable_place else 'ritira'} · {at}"
        case TaskType.meal:
            return f"Chi pranza con {name} · {at}"
        case TaskType.stay:
            until = f"–{textit.hhmm(t.until_time)}" if t.until_time else ""
            pause = (f" (pausa {textit.hhmm(t.pause_from)}–{textit.hhmm(t.pause_to)})"
                     if t.pause_from is not None else "")
            return f"Chi sta con {name} · {at}{until}{pause}"
        case TaskType.accompany:
            return f"Chi accompagna · {at}"
    return f"{t.activity_title} · {at}"


@dataclass
class PlanRow:
    task: ResolvedTask
    field: str  # nome del campo del form
    label: str
    options: list[Availability]


@dataclass
class PlanActivity:
    title: str
    kind: str
    child: Person
    span: str  # "8:15–12:30"
    starts: tuple
    place: Place | None
    place_field: str | None  # solo per pranzo e pomeriggio
    canteen: bool
    is_meal: bool
    rows: list[PlanRow] = field(default_factory=list)
    event_id: int | None = None
    activity_id: int | None = None
    date: date | None = None

    @property
    def skipped(self) -> bool:
        """Annullata per quel giorno ("Non c'è questa volta"): tutti i compiti non servono."""
        return bool(self.rows) and all(r.task.cancelled and r.task.interrupted_by is None for r in self.rows)


@dataclass
class PlanDay:
    date: date
    activities: list[PlanActivity]

    @property
    def open(self) -> int:
        return sum(1 for a in self.activities for r in a.rows if r.task.needs_decision)


def build_plan_days(data: AgendaData, tasks: list[ResolvedTask], start: date, people: list[Person],
                    min_minutes: int) -> list[PlanDay]:
    """La settimana come lista di giorni; ogni giorno le attività dei bambini con i loro compiti."""
    activities = {a.id: a for a in data.activities}
    events = {e.id: e for e in data.events}
    one_off_event = {ot.id: ot.one_off_event_id for ot in data.one_off_tasks}
    by_day: dict[date, list[ResolvedTask]] = defaultdict(list)
    for t in tasks:
        by_day[t.date].append(t)

    days = []
    for i in range(7):
        d = start + timedelta(days=i)
        day_tasks = by_day.get(d, [])
        groups: dict[tuple, PlanActivity] = {}
        for t in day_tasks:
            if t.template_id is not None:
                a = activities[t.activity_id]
                key = ("a", a.id)
                if key not in groups:
                    groups[key] = PlanActivity(
                        title=a.title, kind=a.kind, child=t.child,
                        span=f"{textit.hhmm(a.start_time)}–{textit.hhmm(a.end_time)}", starts=(a.start_time,),
                        place=None if t.variable_place else t.place,
                        place_field=f"p_{a.id}_{d.isoformat()}" if t.variable_place else None,
                        canteen=t.canteen, is_meal=a.kind == ActivityKind.meal, activity_id=a.id, date=d)
                g = groups[key]
                if t.variable_place and t.place is not None and t.type != TaskType.pickup:
                    g.place = t.place
                field_name = f"a_{t.template_id}_{d.isoformat()}"
            else:
                ev = events[one_off_event[t.one_off_task_id]]
                key = ("e", ev.id)
                if key not in groups:
                    span = textit.hhmm(ev.start_time) + (f"–{textit.hhmm(ev.end_time)}" if ev.end_time else "")
                    groups[key] = PlanActivity(
                        title=ev.title, kind=ev.kind, child=t.child, span=span, starts=(ev.start_time,),
                        place=t.place, place_field=None, canteen=False, is_meal=False, event_id=ev.id)
                field_name = f"o_{t.one_off_task_id}"
            groups[key].rows.append(PlanRow(t, field_name, role_label(t),
                                            availability(day_tasks, t, people, min_minutes)))
        acts = sorted(groups.values(), key=lambda g: (g.starts, g.child.id, g.title))
        for g in acts:
            g.rows.sort(key=lambda r: r.task.starts_at)
        days.append(PlanDay(d, acts))
    return days


@dataclass
class DraftAlert:
    start: date
    this_week: bool

    @property
    def title(self) -> str:
        return textit.week_range(self.start, self.start + timedelta(days=6))


def draft_alert(data: AgendaData, now: datetime, tz) -> DraftAlert | None:
    """Settimana con impegni ancora in bozza che chi aiuta dovrebbe già vedere: quella in corso
    oppure, dal venerdì, la prossima."""
    this_monday = week_bounds(now.date())[0]
    weeks = [this_monday] + ([this_monday + timedelta(days=7)] if now.weekday() >= 4 else [])
    for start in weeks:
        if start in data.published_weeks:
            continue
        if build_agenda(data, max(start, now.date()), start + timedelta(days=6), now=now, tz=tz):
            return DraftAlert(start, start == this_monday)
    return None
