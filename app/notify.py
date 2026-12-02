"""Le notifiche: serale (evening), prima di ogni compito (lead), cambiamenti (change), buchi e settimana da
pianificare (gap, agli admin), riepilogo alla pubblicazione della settimana (week).

Chi aiuta vede solo le settimane pubblicate: tutto tranne gli avvisi agli admin usa `drafts=False`.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import push, textit
from app.agenda import ResolvedTask, build_agenda, find_gaps, load_agenda_data, week_bounds
from app.config import get_settings
from app.helper_view import maps_url, person_items, place_line
from app.models import NotificationKind, Person, Role, TaskType

log = logging.getLogger("agenda.notify")

EVENING_WINDOW = timedelta(minutes=15)  # oltre, un riepilogo serale perso non si recupera
MAX_BODY = 230


def _base(person: Person) -> str:
    return f"/p/{person.access_token}"


def _people(session: Session) -> list[Person]:
    return session.scalars(select(Person).where(Person.active.is_(True),
                                                Person.role.in_([Role.admin, Role.helper]))).all()


def _agenda(session: Session, start: date, end: date, now: datetime, drafts: bool = False) -> list[ResolvedTask]:
    return build_agenda(load_agenda_data(session), start, end, now=now, tz=get_settings().zone, drafts=drafts)


def _join(parts: list[str]) -> str:
    body = ""
    for i, part in enumerate(parts):
        candidate = part if not body else f"{body} · {part}"
        if len(candidate) > MAX_BODY:
            return f"{body} · e altri {len(parts) - i}"
        body = candidate
    return body


def _in_window(now: datetime, at) -> bool:
    start = datetime.combine(now.date(), at, tzinfo=now.tzinfo)
    return start <= now < start + EVENING_WINDOW


# --- serale --------------------------------------------------------------------------


def evening_payload(person: Person, tasks: list[ResolvedTask], tomorrow: date) -> push.Payload | None:
    items = [i for i in person_items(tasks, person) if i.date == tomorrow]
    if not items:
        return None
    body = _join([f"{textit.hhmm(i.time)} {i.you_text}" for i in items])
    return push.Payload(title=f"Domani, {textit.WEEKDAYS[tomorrow.weekday()]}", body=body,
                        url=f"{_base(person)}/domani", tag=f"evening:{tomorrow.isoformat()}")


# --- prima del compito ---------------------------------------------------------------


def lead_payload(person: Person, item, now: datetime) -> push.Payload:
    parts = [f"{textit.hhmm(item.time)} {item.you_text}"]
    where = place_line(item.place)
    if where:
        parts.append(where)
    if item.what_to_bring:
        parts.append(f"Portare: {item.what_to_bring}")
    actions = []
    route = maps_url(item.place)
    if route:
        actions.append({"action": "route", "title": "Apri percorso", "url": route})
    actions.append({"action": "day", "title": "Vedi la giornata", "url": _base(person)})
    return push.Payload(title=textit.relative(item.starts_at, now), body=" · ".join(parts), url=_base(person),
                        tag=f"lead:{item.first.key}", actions=actions)


# --- buchi ---------------------------------------------------------------------------


def gap_payload(tasks: list[ResolvedTask], today: date) -> push.Payload | None:
    """Buchi rimasti nella settimana in corso (da oggi in poi): chi lo fa o dove."""
    days = sorted({t.date for t in tasks if t.needs_decision and t.date >= today and t.status != "done"})
    if not days:
        return None
    names = [textit.day_word(d, today) for d in days]
    body = _join([f"Mancano assegnazioni per {textit.join_names(names)}"])
    return push.Payload(title="Compiti da assegnare", body=body,
                        url=f"/admin?w={week_bounds(days[0])[0].isoformat()}", tag=f"gap:{today.isoformat()}")


def plan_payload(tasks: list[ResolvedTask], start: date) -> push.Payload:
    """La domenica sera, se la settimana dopo è ancora in bozza."""
    gaps = len(find_gaps(tasks))
    places = len({(t.activity_id, t.date) for t in tasks if t.missing_place})
    parts = []
    if gaps:
        parts.append(f"{gaps} compit{'o' if gaps == 1 else 'i'} da assegnare")
    if places:
        parts.append(f"{places} luog{'o' if places == 1 else 'hi'} da decidere")
    if parts:
        body = f"{' e '.join(parts)} dal {textit.long_date(start)}."
        body = body[0].upper() + body[1:]
    else:
        body = "È tutto deciso: manca solo la pubblicazione."
    return push.Payload(title="Pianifica la settimana prossima", body=body,
                        url=f"/admin/organizza?w={start.isoformat()}", tag=f"plan:{start.isoformat()}")


# --- giro dello scheduler ------------------------------------------------------------


@dataclass
class TickResult:
    lead: int = 0
    evening: int = 0
    gap: int = 0


def tick(session: Session, now: datetime) -> TickResult:
    """Un giro dello scheduler (ogni minuto): promemoria, riepiloghi serali, avvisi di buchi."""
    result = TickResult()
    if not push.enabled():
        return result
    today, tomorrow = now.date(), now.date() + timedelta(days=1)
    tasks = _agenda(session, today, tomorrow, now)
    for person in _people(session):
        if not push.has_subscription(session, person):
            continue
        # Prima di ogni compito
        if person.notify_lead_minutes > 0:
            lead = timedelta(minutes=person.notify_lead_minutes)
            for item in person_items(tasks, person):
                if item.status == "future" and item.starts_at - lead <= now < item.starts_at:
                    if push.claim(session, person, NotificationKind.lead, item.first.key):
                        push.send_to_person(session, person, lead_payload(person, item, now), now)
                        result.lead += 1
        # Riepilogo serale
        if _in_window(now, person.notify_evening_time):
            payload = evening_payload(person, tasks, tomorrow)
            if payload and push.claim(session, person, NotificationKind.evening, f"evening:{tomorrow.isoformat()}"):
                push.send_to_person(session, person, payload, now)
                result.evening += 1
            if person.role == Role.admin:
                start, end = week_bounds(today)
                gap = gap_payload(_agenda(session, today, end, now, drafts=True), today)
                if gap and push.claim(session, person, NotificationKind.gap, f"gap:{today.isoformat()}"):
                    push.send_to_person(session, person, gap, now)
                    result.gap += 1
                nxt = start + timedelta(days=7)
                if today.weekday() == 6 and nxt not in load_agenda_data(session).published_weeks:
                    plan = plan_payload(_agenda(session, nxt, nxt + timedelta(days=6), now, drafts=True), nxt)
                    if push.claim(session, person, NotificationKind.gap, f"plan:{nxt.isoformat()}"):
                        push.send_to_person(session, person, plan, now)
                        result.gap += 1
    return result


# --- cambiamenti ---------------------------------------------------------------------


Snapshot = dict[tuple, ResolvedTask]


def snapshot(session: Session, now: datetime) -> Snapshot:
    """Compiti di oggi e domani con un'identità stabile anche se cambiano le versioni delle attività."""
    tasks = [t for t in _agenda(session, now.date(), now.date() + timedelta(days=1), now)
             if not t.cancelled and t.status != "done"]
    counter: dict[tuple, int] = defaultdict(int)
    out: Snapshot = {}
    for t in tasks:
        if t.one_off_task_id is not None:
            ident = ("oneoff", t.one_off_task_id)
        else:
            base = (t.date, t.child.id, t.activity_title, t.type)
            ident = (*base, counter[base])
            counter[base] += 1
        out[ident] = t
    return out


@dataclass
class Change:
    person: Person
    task: ResolvedTask
    body: str


def _who(t: ResolvedTask) -> int | None:
    return t.assignee.id if t.assignee else None


def _text(t: ResolvedTask) -> str:
    return textit.you_action(t.type, [textit.kid_name(t.child)], t.activity_title, t.activity_kind, t.until_time)


def _text_you(t: ResolvedTask) -> str:
    """"porti tu Marco a calcio": il "tu" sottolinea che ora tocca a questa persona."""
    text = _text(t)
    if t.type in (TaskType.dropoff, TaskType.pickup, TaskType.accompany):
        verb, rest = text.split(" ", 1)
        return f"{verb} tu {rest}"
    return text


def _where(t: ResolvedTask) -> tuple:
    """Dove avviene il compito; per un ritiro conta anche dove va dopo."""
    return (t.place.id if t.place else None, t.then_place.id if t.then_place else None)


def diff(before: Snapshot, after: Snapshot) -> list[Change]:
    changes: list[Change] = []
    for ident in before.keys() | after.keys():
        b, a = before.get(ident), after.get(ident)
        if b is not None and a is None:
            if b.assignee:
                changes.append(Change(b.assignee, b, f"Annullato: alle {textit.hhmm(b.time)} non {_text(b)}."))
            continue
        if b is None and a is not None:
            if a.assignee:
                changes.append(Change(a.assignee, a, f"Alle {textit.hhmm(a.time)} {_text(a)}."))
            continue
        if _who(b) != _who(a):
            if a.assignee:
                changes.append(Change(a.assignee, a, f"Alle {textit.hhmm(a.time)} {_text_you(a)}. Grazie!"))
            if b.assignee:
                other = f": ci pensa {a.assignee.short_label}" if a.assignee else ""
                changes.append(Change(b.assignee, b, f"Alle {textit.hhmm(b.time)} non {_text(b)}{other}."))
        elif b.time != a.time and a.assignee:
            changes.append(Change(a.assignee, a, f"Nuovo orario: {_text(a)} alle {textit.hhmm(a.time)} "
                                                f"invece delle {textit.hhmm(b.time)}."))
        elif _where(b)[0] != _where(a)[0] and a.assignee:
            where = a.place.name if a.place else "luogo da decidere"
            changes.append(Change(a.assignee, a, f"Cambio di luogo: alle {textit.hhmm(a.time)} {_text(a)} · {where}."))
        elif _where(b)[1] != _where(a)[1] and a.assignee:
            then = a.then_place.name if a.then_place else "a casa"
            changes.append(Change(a.assignee, a, f"Cambio: alle {textit.hhmm(a.time)} {_text(a)}, poi · {then}."))
    return changes


def send_changes(session: Session, before: Snapshot, now: datetime, actor: Person | None = None) -> int:
    """Confronta oggi/domani prima e dopo una modifica e avvisa subito chi è coinvolto."""
    if not push.enabled():
        return 0
    after = snapshot(session, now)
    sent = 0
    stamp = now.strftime("%Y%m%d%H%M%S")
    for ch in diff(before, after):
        person = ch.person
        if actor is not None and person.id == actor.id:
            continue  # chi ha fatto la modifica lo sa già
        if person.role not in (Role.admin, Role.helper) or not person.active:
            continue
        if not push.has_subscription(session, person):
            continue
        day = textit.day_word(ch.task.date, now.date())
        payload = push.Payload(title=f"Cambiamento per {day}", body=ch.body,
                               url=_base(person) + ("" if ch.task.date == now.date() else "/domani"),
                               tag=f"change:{ch.task.key}")
        if push.claim(session, person, NotificationKind.change, f"{ch.task.key}:{stamp}"):
            push.send_to_person(session, person, payload, now)
            sent += 1
    return sent


def week_summary_payload(person: Person, tasks: list[ResolvedTask], start: date) -> push.Payload | None:
    items = [i for i in person_items(tasks, person) if i.status != "done"]
    if not items:
        return None
    end = start + timedelta(days=6)
    body = _join([f"{textit.WEEKDAYS_SHORT[i.date.weekday()]} {textit.hhmm(i.time)} {i.you_text}" for i in items])
    return push.Payload(title=f"La tua settimana · {textit.week_range(start, end)}", body=body,
                        url=f"{_base(person)}/settimana?w={start.isoformat()}", tag=f"week:{start.isoformat()}")


def send_week_summary(session: Session, start: date, now: datetime, actor: Person | None = None) -> int:
    """Alla pubblicazione: a ognuno (tranne chi pubblica) i suoi compiti della settimana."""
    if not push.enabled():
        return 0
    tasks = _agenda(session, start, start + timedelta(days=6), now)
    stamp = now.strftime("%Y%m%d%H%M%S")
    sent = 0
    for person in _people(session):
        if actor is not None and person.id == actor.id:
            continue
        if not push.has_subscription(session, person):
            continue
        payload = week_summary_payload(person, tasks, start)
        if payload and push.claim(session, person, NotificationKind.week, f"week:{start.isoformat()}:{stamp}"):
            push.send_to_person(session, person, payload, now)
            sent += 1
    return sent


def send_test(session: Session, person: Person, now: datetime) -> push.Result:
    payload = push.Payload(title="Prova dei promemoria",
                           body="Se leggi questo messaggio, i promemoria arrivano su questo telefono.",
                           url=_base(person), tag="test")
    return push.send_to_person(session, person, payload, now)
