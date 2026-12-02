"""Testi in italiano: date, orari e frasi dei compiti (più due utilità per i colori)."""

from __future__ import annotations

import colorsys
from datetime import date, datetime, time, timedelta

from app.models import ActivityKind, TaskType

WEEKDAYS = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
WEEKDAYS_SHORT = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]
MONTHS = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio",
          "agosto", "settembre", "ottobre", "novembre", "dicembre"]


def hhmm(t: time) -> str:
    return t.strftime("%H:%M")


def short_hour(t: time) -> str:
    """17:00 → "17", 17:15 → "17:15" (per "fino alle 17")."""
    return str(t.hour) if t.minute == 0 else hhmm(t)


def day_month(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]}"


def long_date(d: date) -> str:
    """"Giovedì 1 ottobre"."""
    return f"{WEEKDAYS[d.weekday()].capitalize()} {day_month(d)}"


def week_range(start: date, end: date) -> str:
    """"28 settembre – 4 ottobre" oppure "5 – 11 ottobre"."""
    if start.month == end.month:
        return f"{start.day} – {day_month(end)}"
    return f"{day_month(start)} – {day_month(end)}"


def kid_name(child) -> str:
    """Nome breve del bambino per i testi: quello del bollino ("Marco"), non il nome completo.
    Il bollino è spesso in maiuscolo ("MARCO"): nei testi diventa "Marco"."""
    label = (child.short_label or child.name).strip()
    return label.title() if label.isupper() else label


def join_names(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " e " + names[-1]


def destination(activity_title: str, activity_kind: str) -> str:
    return "scuola" if activity_kind == ActivityKind.school else activity_title.lower()


def action(type_: str, children: list[str], activity_title: str, activity_kind: str,
           until: time | None = None, whom: str | None = "te") -> str:
    """Verbo + bambino: "Porta Marco a calcio", "Ritira Marco e Sara a scuola".
    `whom`: con chi sta il bambino ("te" nella pagina personale, il nome nel riepilogo, None se nessuno)."""
    kids = join_names(children)
    dest = destination(activity_title, activity_kind)
    match type_:
        case TaskType.dropoff:
            return f"Porta {kids} a {dest}"
        case TaskType.pickup:
            return f"Ritira {kids} {'a' if activity_kind == ActivityKind.school else 'da'} {dest}"
        case TaskType.meal:
            return f"Pranzo con {kids}"
        case TaskType.stay:
            verb = "sta" if len(children) == 1 else "stanno"
            tail = f" fino alle {short_hour(until)}" if until else ""
            if whom is None:
                return f"Con {kids}{tail}"
            return f"{kids} {verb} con {whom}{tail}"
        case TaskType.accompany:
            return f"Accompagna {kids} a {dest}"
    return f"{activity_title} con {kids}"


def interruption(task) -> str:
    """Come un evento singolo cambia un compito: "Pausa 16:00–17:00: Dentista"."""
    what = task.interrupted_by
    if task.cancelled:
        return f"Non serve: c'è {what}"
    if task.pause_from is not None:
        return f"Pausa {hhmm(task.pause_from)}–{hhmm(task.pause_to)}: {what}"
    if task.time != task.usual_time:
        return f"Inizia alle {hhmm(task.time)}, prima c'è {what}"
    return f"Finisce alle {hhmm(task.until_time)}, poi c'è {what}"


def relative(starts_at: datetime, now: datetime) -> str:
    """"Tra 25 minuti", "Tra 1 ora e 10 minuti", "Adesso"."""
    minutes = int((starts_at - now).total_seconds() // 60)
    if minutes <= 0:
        return "Adesso"
    if minutes < 60:
        return f"Tra {minutes} minut{'o' if minutes == 1 else 'i'}"
    h, m = divmod(minutes, 60)
    if h >= 6:
        return f"Alle {hhmm(starts_at.time())}"
    hours = f"{h} or{'a' if h == 1 else 'e'}"
    return f"Tra {hours}" if m == 0 else f"Tra {hours} e {m} minut{'o' if m == 1 else 'i'}"


def days_label(n: int) -> str:
    return f"{n} giorn{'o' if n == 1 else 'i'}"


def tomorrow_of(d: date) -> date:
    return d + timedelta(days=1)


def _hls(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return colorsys.rgb_to_hls(r, g, b)


def _hex(h: float, l: float, s: float) -> str:
    r, g, b = colorsys.hls_to_rgb(h, l, s)
    return "#{:02X}{:02X}{:02X}".format(round(r * 255), round(g * 255), round(b * 255))


def ink(hex_color: str) -> str:
    """Versione scura dello stesso colore, per testo su chip chiare (contrasto AA)."""
    h, _l, s = _hls(hex_color)
    return _hex(h, 0.27, min(1.0, max(s, 0.55)))


def tint(hex_color: str) -> str:
    """Versione chiarissima dello stesso colore, per lo sfondo delle chip persona."""
    h, _l, s = _hls(hex_color)
    return _hex(h, 0.93, min(1.0, max(s, 0.5)))


WEEKDAY_CODES = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]


def parse_weekly(rrule: str) -> tuple[list[int], int] | None:
    """Se la RRULE è settimanale semplice restituisce (giorni 0-6, intervallo), altrimenti None."""
    parts = dict(p.split("=", 1) for p in rrule.upper().split(";") if "=" in p)
    if parts.get("FREQ") != "WEEKLY" or set(parts) - {"FREQ", "BYDAY", "INTERVAL", "WKST"}:
        return None
    try:
        days = sorted(WEEKDAY_CODES.index(d.strip()) for d in parts.get("BYDAY", "").split(",") if d.strip())
        interval = int(parts.get("INTERVAL", "1"))
    except ValueError:
        return None
    return (days, interval) if days else None


def build_weekly(days: list[int], interval: int = 1) -> str:
    rule = "FREQ=WEEKLY;BYDAY=" + ",".join(WEEKDAY_CODES[d] for d in sorted(set(days)))
    return rule + (f";INTERVAL={interval}" if interval > 1 else "")


def days_text(days: list[int]) -> str:
    """[1, 3] → "Martedì e giovedì"; [0..4] → "Dal lunedì al venerdì"."""
    days = sorted(set(days))
    if days == list(range(7)):
        return "Tutti i giorni"
    if len(days) >= 3 and days == list(range(days[0], days[-1] + 1)):
        return f"Dal {WEEKDAYS[days[0]]} {'alla' if days[-1] == 6 else 'al'} {WEEKDAYS[days[-1]]}"
    return join_names([WEEKDAYS[d] for d in days]).capitalize()


def rrule_text(rrule: str, start: time | None = None, end: time | None = None) -> str:
    """"Martedì e giovedì, 17:00–18:00"; per regole non settimanali una descrizione generica."""
    weekly = parse_weekly(rrule)
    if weekly is None:
        text = "Ricorrenza personalizzata"
    else:
        days, interval = weekly
        text = days_text(days)
        if interval == 2:
            text = f"Ogni due settimane: {text[0].lower()}{text[1:]}"
        elif interval > 2:
            text = f"Ogni {interval} settimane: {text[0].lower()}{text[1:]}"
    if start and end:
        text += f", {hhmm(start)}–{hhmm(end)}"
    return text


def you_action(type_: str, children: list[str], activity_title: str, activity_kind: str,
               until: time | None = None) -> str:
    """Seconda persona per le notifiche: "ritiri Marco a scuola", "porti Marco a calcio"."""
    kids = join_names(children)
    dest = destination(activity_title, activity_kind)
    match type_:
        case TaskType.dropoff:
            return f"porti {kids} a {dest}"
        case TaskType.pickup:
            return f"ritiri {kids} {'a' if activity_kind == ActivityKind.school else 'da'} {dest}"
        case TaskType.meal:
            return f"pranzo con {kids}"
        case TaskType.stay:
            verb = "sta" if len(children) == 1 else "stanno"
            tail = f" fino alle {short_hour(until)}" if until else ""
            return f"{kids} {verb} con te{tail}"
        case TaskType.accompany:
            return f"accompagni {kids} a {dest}"
    return f"{activity_title.lower()} con {kids}"


def day_word(day: date, today: date) -> str:
    """"oggi", "domani" oppure "giovedì 8"."""
    if day == today:
        return "oggi"
    if day == today + timedelta(days=1):
        return "domani"
    return f"{WEEKDAYS[day.weekday()]} {day.day}"
