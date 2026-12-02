"""Dati pronti per la vista helper: compiti di una persona, raggruppati e con testi."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from urllib.parse import quote_plus

from app import textit
from app.agenda import ResolvedTask
from app.models import Person, Place, TaskType

# Un pranzo e uno "stay" dello stesso bambino entro questo intervallo diventano
# un'unica riga "Pranzo e pomeriggio con X, fino alle 17"
MEAL_STAY_JOIN = timedelta(minutes=90)

# A parità di orario: prima si ritira, poi si pranza, poi si resta insieme
TYPE_ORDER = {TaskType.pickup: 0, TaskType.dropoff: 1, TaskType.accompany: 2, TaskType.meal: 3, TaskType.stay: 4}


@dataclass
class HelperItem:
    tasks: list[ResolvedTask]
    text: str
    children: list[Person]
    place: Place | None
    until_time: time | None
    what_to_bring: str | None
    notes: list[str] = field(default_factory=list)
    change: str | None = None
    then_place: Place | None = None
    you_text: str = ""  # seconda persona, per le notifiche
    who: Person | None = None  # solo nel riepilogo di tutti: chi lo fa

    @property
    def first(self) -> ResolvedTask:
        return self.tasks[0]

    @property
    def kid_color(self) -> str:
        """Colore del bambino (il primo, se sono più d'uno) per il segno a lato della scheda."""
        return self.children[0].color_hex if self.children else "#55595F"

    @property
    def date(self) -> date:
        return self.first.date

    @property
    def time(self) -> time:
        return self.first.time

    @property
    def starts_at(self) -> datetime:
        return self.first.starts_at

    @property
    def status(self) -> str:
        states = {t.status for t in self.tasks}
        if len(states) == 1:
            return states.pop()
        return "now"  # gruppo in parte fatto e in parte da fare

    @property
    def is_gap(self) -> bool:
        return any(t.is_gap for t in self.tasks)

    @property
    def is_canteen(self) -> bool:
        return all(t.is_canteen for t in self.tasks)

    @property
    def missing_place(self) -> bool:
        return any(t.missing_place for t in self.tasks)

    @property
    def published(self) -> bool:
        return self.first.published

    @property
    def is_exception(self) -> bool:
        return self.change is not None

    @property
    def maps_url(self) -> str | None:
        return maps_url(self.place)

    @property
    def place_line(self) -> str | None:
        return place_line(self.place)

    @property
    def then_line(self) -> str | None:
        return place_line(self.then_place)


def maps_url(place: Place | None) -> str | None:
    """Link che sul telefono apre Google Maps già in navigazione verso il luogo."""
    if place is None:
        return None
    if place.maps_url:
        return place.maps_url
    target = place.address or place.name
    return f"https://www.google.com/maps/dir/?api=1&destination={quote_plus(target)}"


def place_line(place: Place | None) -> str | None:
    if place is None:
        return None
    if place.address and place.address != place.name:
        return f"{place.name}, {place.address}"
    return place.name


def _change_text(task: ResolvedTask, person: Person) -> str | None:
    if task.cancelled:
        return None
    if task.interrupted_by is not None:
        return textit.interruption(task)
    if task.is_exception and task.time != task.usual_time:
        return f"Cambiato: di solito alle {textit.hhmm(task.usual_time)}"
    if task.is_exception and task.usual_until is not None and task.until_time != task.usual_until:
        return f"Cambiato: di solito fino alle {textit.hhmm(task.usual_until)}"
    return None


def _same_slot(a: ResolvedTask, b: ResolvedTask) -> bool:
    """Stesso compito per più bambini: "Ritira Marco e Sara a scuola"."""
    return (
        a.date == b.date and a.time == b.time and a.type == b.type
        and a.until_time == b.until_time
        and (a.place.id if a.place else None) == (b.place.id if b.place else None)
        and a.activity_kind == b.activity_kind
        and (a.then_place.id if a.then_place else None) == (b.then_place.id if b.then_place else None)
        and textit.destination(a.activity_title, a.activity_kind)
        == textit.destination(b.activity_title, b.activity_kind)
    )


def _merge_text(a: list[str]) -> str | None:
    values = [v for v in dict.fromkeys(a) if v]
    return ", ".join(values) if values else None


def _make_item(group: list[ResolvedTask], person: Person | None, whom: str | None = "te") -> HelperItem:
    first = group[0]
    children = list({t.child.id: t.child for t in group}.values())
    text = textit.action(first.type, [textit.kid_name(c) for c in children], first.activity_title,
                         first.activity_kind, first.until_time, whom)
    changes = [c for c in (_change_text(t, person) for t in group) if c]
    return HelperItem(
        tasks=group,
        text=text,
        children=children,
        place=first.place,
        until_time=first.until_time,
        what_to_bring=_merge_text([t.what_to_bring for t in group]),
        notes=[n for n in dict.fromkeys(t.note for t in group) if n],
        change=changes[0] if changes else None,
        then_place=first.then_place,
        you_text=textit.you_action(first.type, [textit.kid_name(c) for c in children], first.activity_title,
                                   first.activity_kind, first.until_time),
    )


def _join_meal_stay(items: list[HelperItem]) -> list[HelperItem]:
    out: list[HelperItem] = []
    for item in items:
        prev = out[-1] if out else None
        if (
            prev is not None
            and prev.first.type == TaskType.meal
            and item.first.type == TaskType.stay
            and prev.date == item.date
            and [c.id for c in prev.children] == [c.id for c in item.children]
            and timedelta(0) <= item.starts_at - prev.starts_at <= MEAL_STAY_JOIN
            and item.until_time is not None
        ):
            kids = textit.join_names([textit.kid_name(c) for c in item.children])
            prev.tasks.extend(item.tasks)
            prev.text = f"Pranzo e pomeriggio con {kids}, fino alle {textit.short_hour(item.until_time)}"
            prev.you_text = f"pranzo e pomeriggio con {kids}, fino alle {textit.short_hour(item.until_time)}"
            prev.until_time = item.until_time
            prev.what_to_bring = _merge_text([prev.what_to_bring, item.what_to_bring])
            prev.notes += [n for n in item.notes if n not in prev.notes]
            prev.change = prev.change or item.change
            continue
        out.append(item)
    return out


def _same_kids(a: HelperItem, b: HelperItem) -> bool:
    return a.date == b.date and {c.id for c in a.children} == {c.id for c in b.children}


def _own_pickups(items: list[HelperItem]) -> list[HelperItem]:
    """Ritiro dal pranzo o dal pomeriggio fatto da chi è già con il bambino: non va a prenderlo.

    Se poi lo porta lui da qualche parte (a rugby, al pomeriggio) basta il compito che segue;
    se deve solo spostarlo, il ritiro diventa "Porta Sara a Casa Bianchi"; altrimenti non serve."""
    out: list[HelperItem] = []
    for item in items:
        first = item.first
        with_kid = first.type == TaskType.pickup and first.activity_id is not None and any(
            _same_kids(s, item) and s.first.type in (TaskType.meal, TaskType.stay)
            and any(t.activity_id == first.activity_id for t in s.tasks)
            for s in items
        )
        if not with_kid:
            out.append(item)
            continue
        goes_on = any(
            n is not item and _same_kids(n, item) and n.first.type != TaskType.pickup
            and timedelta(0) <= n.starts_at - item.starts_at <= MEAL_STAY_JOIN
            for n in items
        )
        moves = item.then_place is not None and (item.place is None or item.then_place.id != item.place.id)
        if goes_on or not moves:
            continue
        kids = textit.join_names([textit.kid_name(c) for c in item.children])
        item.text = f"Porta {kids} a {item.then_place.name}"
        item.you_text = f"porta {kids} a {item.then_place.name}"
        item.place, item.then_place = item.then_place, None
        out.append(item)
    return out


def _sort_key(item: HelperItem):
    return item.starts_at, TYPE_ORDER.get(item.first.type, 9), item.text


def _grouped(tasks: list[ResolvedTask], person: Person | None, whom: str | None = "te") -> list[HelperItem]:
    groups: list[list[ResolvedTask]] = []
    for t in tasks:
        for g in groups:
            if _same_slot(g[0], t):
                g.append(t)
                break
        else:
            groups.append([t])
    items = [_make_item(g, person, whom) for g in groups]
    items.sort(key=_sort_key)
    return _join_meal_stay(_own_pickups(items))


def person_items(tasks: list[ResolvedTask], person: Person) -> list[HelperItem]:
    """Compiti di `person`, già ordinati, raggruppati per riga da mostrare."""
    mine = [t for t in tasks if t.assignee is not None and t.assignee.id == person.id and not t.cancelled]
    return _grouped(mine, person)


def everyone_items(tasks: list[ResolvedTask]) -> list[HelperItem]:
    """Riepilogo di tutti: righe di ogni persona (con `who`), pranzi in mensa e compiti senza nessuno,
    in ordine di orario."""
    by_who: dict[object, list[ResolvedTask]] = {}
    for t in tasks:
        if t.cancelled:
            continue
        key = t.assignee.id if t.assignee is not None else ("mensa" if t.is_canteen else None)
        by_who.setdefault(key, []).append(t)
    items: list[HelperItem] = []
    for group in by_who.values():
        who = group[0].assignee
        part = _grouped(group, who, textit.kid_name(who) if who is not None else None)
        for item in part:
            item.who = who
            if item.is_canteen:
                item.text = f"{textit.join_names([textit.kid_name(c) for c in item.children])} pranza in mensa"
        items += part
    items.sort(key=_sort_key)
    return items


@dataclass
class DayView:
    date: date
    items: list[HelperItem]

    @property
    def next(self) -> HelperItem | None:
        return next((i for i in self.items if i.status != "done"), None)

    @property
    def later(self) -> list[HelperItem]:
        nxt = self.next
        return [i for i in self.items if i.status != "done" and i is not nxt]

    @property
    def done(self) -> list[HelperItem]:
        return [i for i in self.items if i.status == "done"]


def by_day(items: list[HelperItem], start: date, end: date) -> list[DayView]:
    days = []
    d = start
    while d <= end:
        days.append(DayView(d, [i for i in items if i.date == d]))
        d += timedelta(days=1)
    return days
