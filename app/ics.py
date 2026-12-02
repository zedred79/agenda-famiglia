"""Calendari ICS: feed personale dei compiti e import delle chiusure scolastiche."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from icalendar import Calendar, Event

MAX_ICS_BYTES = 1_000_000


@dataclass
class ClosureCandidate:
    label: str
    date_from: date
    date_to: date  # incluso


def _as_date(value) -> date:
    return value.date() if isinstance(value, datetime) else value


def parse_closures(data: bytes) -> list[ClosureCandidate]:
    """Eventi del file ICS come chiusure (giorni interi; DTEND esclusivo per gli eventi "tutto il giorno")."""
    if len(data) > MAX_ICS_BYTES:
        raise ValueError("Il file è troppo grande (massimo 1 MB).")
    try:
        cal = Calendar.from_ical(data)
    except Exception as exc:  # icalendar solleva tipi diversi a seconda del difetto
        raise ValueError("Il file non sembra un calendario ICS valido.") from exc

    out: list[ClosureCandidate] = []
    for ev in cal.walk("VEVENT"):
        start = ev.get("DTSTART")
        if start is None:
            continue
        start_val = start.dt
        d_from = _as_date(start_val)
        end = ev.get("DTEND")
        if end is not None:
            end_val = end.dt
            d_to = _as_date(end_val)
            # Per gli eventi "tutto il giorno" DTEND è il giorno dopo l'ultimo
            if not isinstance(end_val, datetime) and d_to > d_from:
                d_to -= timedelta(days=1)
        elif ev.get("DURATION") is not None:
            d_to = _as_date(start_val + ev.get("DURATION").dt)
            if not isinstance(start_val, datetime) and d_to > d_from:
                d_to -= timedelta(days=1)
        else:
            d_to = d_from
        label = str(ev.get("SUMMARY") or "Chiusura").strip()[:120]
        out.append(ClosureCandidate(label, d_from, max(d_from, d_to)))
    out.sort(key=lambda c: (c.date_from, c.label))
    return out


def person_feed(person_name: str, items: list, now: datetime, base_url: str) -> bytes:
    """Feed ICS dei compiti di una persona (`items`: HelperItem). Orari in UTC: massima compatibilità."""
    cal = Calendar()
    cal.add("prodid", "-//Agenda Famiglia//IT")
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("x-wr-calname", f"Agenda Famiglia · {person_name}")
    cal.add("x-published-ttl", "PT1H")
    stamp = now.astimezone(UTC)
    for item in items:
        ev = Event()
        ev.add("uid", f"{item.first.key}@agenda-famiglia")
        ev.add("dtstamp", stamp)
        ev.add("summary", item.text)
        start = item.starts_at.astimezone(UTC)
        if item.until_time:  # anche per "pranzo e pomeriggio" uniti vale la fine del pomeriggio
            end = datetime.combine(item.date, item.until_time, tzinfo=item.starts_at.tzinfo).astimezone(UTC)
        else:
            end = start + timedelta(minutes=15)
        ev.add("dtstart", start)
        ev.add("dtend", max(end, start + timedelta(minutes=5)))
        if item.place_line:
            ev.add("location", item.place_line)
        lines = []
        if item.then_line:
            lines.append(f"Poi: {item.then_line}")
        if item.what_to_bring:
            lines.append(f"Portare: {item.what_to_bring}")
        lines += item.notes
        if item.change:
            lines.append(item.change)
        if lines:
            ev.add("description", "\n".join(lines))
        ev.add("url", base_url)
        cal.add_component(ev)
    return cal.to_ical()
