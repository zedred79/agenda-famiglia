from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app import textit
from app.agenda import build_agenda, load_agenda_data
from app.ics import parse_closures
from app.models import (
    Activity, Closure, OneOffEvent, OneOffTask, Override, OverrideKind, TaskTemplate,
)
from app.services import set_override

ROME = ZoneInfo("Europe/Rome")
TUE = date(2026, 10, 6)  # "oggi" nei test
THU = date(2026, 10, 8)


def agenda(session, start, end):
    return build_agenda(load_agenda_data(session), start, end, now=datetime(2026, 10, 6, 12, tzinfo=ROME))


def who(tasks, tpl_id, day):
    t = next((t for t in tasks if t.template_id == tpl_id and t.date == day), None)
    return t.assignee.name if t and t.assignee else None


# --- testi ---------------------------------------------------------------------------


def test_rrule_text():
    assert textit.rrule_text("FREQ=WEEKLY;BYDAY=TU,TH", time(17), time(18)) == "Martedì e giovedì, 17:00–18:00"
    assert textit.rrule_text("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR") == "Dal lunedì al venerdì"
    assert textit.rrule_text("FREQ=WEEKLY;BYDAY=WE") == "Mercoledì"
    assert textit.rrule_text("FREQ=WEEKLY;BYDAY=WE;INTERVAL=2") == "Ogni due settimane: mercoledì"
    assert textit.rrule_text("FREQ=MONTHLY;BYMONTHDAY=1") == "Ricorrenza personalizzata"
    assert textit.parse_weekly("FREQ=WEEKLY;BYDAY=TU,TH") == ([1, 3], 1)
    assert textit.build_weekly([3, 1]) == "FREQ=WEEKLY;BYDAY=TU,TH"


# --- settimana tipo ------------------------------------------------------------------


def test_plan_page(logged, family):
    html = logged.get("/admin/settimana-tipo").text
    assert "Impegni fissi" in html
    assert "Martedì e giovedì, 17:00–18:00" in html
    assert "Dal lunedì al venerdì, 08:15–12:30" in html
    assert "lo decidi ogni settimana" in html
    assert "Nonna" not in html  # nessun assegnatario fisso


def test_create_activity_with_typical_tasks(logged, session, family):
    r = logged.post("/admin/attivita/nuova", data={
        "csrf": logged.csrf, "child_id": str(family["sara"].id), "title": "Nuoto", "kind": "sport",
        "place_id": str(family["piscina"].id), "days": ["0", "2"], "start_time": "17:00", "end_time": "18:00",
        "dtstart_date": "2026-10-01", "create_tasks": "on"}, follow_redirects=False)
    assert r.status_code == 303
    act = session.scalar(select(Activity).where(Activity.title == "Nuoto"))
    assert act.rrule == "FREQ=WEEKLY;BYDAY=MO,WE"
    tpls = sorted(session.scalars(select(TaskTemplate).where(TaskTemplate.activity_id == act.id)), key=lambda t: t.time)
    assert [(t.type, t.time) for t in tpls] == [("dropoff", time(16, 45)), ("pickup", time(18, 0))]
    page = logged.get(r.headers["location"]).text
    assert "Lunedì e mercoledì, 17:00–18:00" in page
    assert "Giorni diversi dal solito" not in page and "Di solito lo fa" not in page
    assert "lo decidi ogni settimana" in page


def test_activity_validation(logged, family):
    base = {"csrf": logged.csrf, "child_id": str(family["marco"].id), "title": "Judo", "kind": "sport",
            "start_time": "17:00", "end_time": "18:00", "dtstart_date": "2026-10-01"}
    r = logged.post("/admin/attivita/nuova", data=base)
    assert r.status_code == 422 and "almeno un giorno" in r.text
    r = logged.post("/admin/attivita/nuova", data={**base, "days": ["1"], "end_time": "16:00"})
    assert r.status_code == 422 and "dopo l" in r.text
    r = logged.post("/admin/attivita/nuova", data={**base, "custom_rule": "FREQ=BOH"})
    assert r.status_code == 422 and "RRULE non valida" in r.text


def test_custom_rrule(logged, session, family):
    r = logged.post("/admin/attivita/nuova", data={
        "csrf": logged.csrf, "child_id": str(family["marco"].id), "title": "Scout", "kind": "other",
        "custom_rule": "FREQ=MONTHLY;BYDAY=1SA", "start_time": "15:00", "end_time": "18:00",
        "dtstart_date": "2026-10-01"}, follow_redirects=False)
    assert r.status_code == 303
    act = session.scalar(select(Activity).where(Activity.title == "Scout"))
    assert act.rrule == "FREQ=MONTHLY;BYDAY=1SA"


def tpl_form(logged, tpl, **extra):
    """Come il form vero: rimanda tutti i campi del compito, più le modifiche in `extra`."""
    data = {"csrf": logged.csrf, "type": tpl.type, "time": tpl.time.strftime("%H:%M"),
            "until_time": tpl.until_time.strftime("%H:%M") if tpl.until_time else "",
            "what_to_bring": tpl.what_to_bring or "", "place_override_id": str(tpl.place_override_id or ""),
            "then_place_id": str(tpl.then_place_id or "")}
    data.update(extra)
    return data


def test_template_change_keeps_week_assignments(logged, session, family):
    tpl = family["t_calcio_in"]
    r = logged.post(f"/admin/compiti/{tpl.id}", data=tpl_form(logged, tpl, time="16:30"), follow_redirects=False)
    assert r.status_code == 303
    tasks = agenda(session, date(2026, 9, 29), date(2026, 10, 15))
    # Nuova versione da oggi: le assegnazioni già decise la seguono, il passato resta com'era
    assert who(tasks, tpl.id, date(2026, 10, 1)) == "Nonna Anna"
    thu = next(t for t in tasks if t.activity_title == "Calcio" and t.type == "dropoff" and t.date == THU)
    assert thu.template_id != tpl.id and thu.time == time(16, 30) and thu.assignee.name == "Nonna Anna"


def test_template_fields_and_validation(logged, session, family):
    tpl = family["t_calcio_out"]
    r = logged.post(f"/admin/compiti/{tpl.id}", data=tpl_form(logged, tpl, type="stay", until_time=""))
    assert r.status_code == 422 and "serve l" in r.text
    r = logged.post(f"/admin/compiti/{tpl.id}", data=tpl_form(
        logged, tpl, time="18:10", what_to_bring="merenda",
        then_place_id=str(family["scuola"].id)), follow_redirects=False)
    # Attività già iniziata: la modifica va su una nuova versione da oggi
    new_act = session.scalar(select(Activity).where(Activity.previous_id == family["calcio"].id))
    assert r.headers["location"].startswith(f"/admin/attivita/{new_act.id}")
    new_tpl = session.scalar(select(TaskTemplate).where(TaskTemplate.activity_id == new_act.id,
                                                        TaskTemplate.type == "pickup"))
    assert new_tpl.time == time(18, 10) and new_tpl.what_to_bring == "merenda"
    assert new_tpl.then_place_id == family["scuola"].id
    session.refresh(tpl)
    assert tpl.time == time(18, 15)  # la versione vecchia resta per il passato


def test_add_and_delete_template(logged, session, family):
    act = family["calcio"]
    r = logged.post(f"/admin/attivita/{act.id}/compiti/nuovo", data={
        "csrf": logged.csrf, "type": "accompany", "time": "16:50"}, follow_redirects=False)
    assert r.status_code == 303
    new = session.scalar(select(TaskTemplate).where(TaskTemplate.type == "accompany"))
    assert new.time == time(16, 50)
    logged.post(f"/admin/compiti/{new.id}/elimina", data={"csrf": logged.csrf})
    assert session.get(TaskTemplate, new.id) is None


def test_delete_activity_cascades(logged, session, family):
    set_override(session, family["t_calcio_in"].id, THU, OverrideKind.cancel)
    session.commit()
    logged.post(f"/admin/attivita/{family['calcio'].id}/elimina", data={"csrf": logged.csrf})
    session.expire_all()
    assert session.scalar(select(Activity).where(Activity.title == "Calcio")) is None
    assert session.scalars(select(Override)).all() == []
    assert not [t for t in agenda(session, TUE, THU) if t.activity_title == "Calcio"]


# --- eventi singoli ------------------------------------------------------------------


def test_event_create_edit_delete(logged, session, family):
    r = logged.post("/admin/evento/nuovo", data={
        "csrf": logged.csrf, "child_id": str(family["marco"].id), "title": "Visita pediatra", "kind": "medical",
        "place_id": str(family["scuola"].id), "date": "2026-10-07", "start_time": "17:30",
        "task_type": "accompany", "task_time": "17:10", "task_assignee_id": str(family["mamma"].id)},
        follow_redirects=False)
    assert r.status_code == 303
    ev = session.scalar(select(OneOffEvent))
    task = session.scalar(select(OneOffTask))
    assert task.assignee_id == family["mamma"].id and task.time == time(17, 10)
    week = logged.get("/admin").text
    assert "Visita pediatra" in week and f"/admin/evento/{ev.id}" in week
    assert "Accompagna Marco a visita pediatra" in logged.get(f"/p/{family['mamma'].access_token}/domani").text

    logged.post(f"/admin/evento-compito/{task.id}", data={"csrf": logged.csrf, "type": "accompany",
                                                         "time": "17:00", "assignee_id": "none"})
    session.refresh(task)
    assert task.assignee_id is None and task.time == time(17, 0)
    assert "1 compito da assegnare" in logged.get("/admin").text

    logged.post(f"/admin/evento/{ev.id}/compiti/nuovo", data={"csrf": logged.csrf, "type": "pickup",
                                                             "time": "18:30", "assignee_id": str(family["papa"].id)})
    assert len(session.scalars(select(OneOffTask)).all()) == 2
    assert "Eventi singoli" in logged.get("/admin/eventi").text
    logged.post(f"/admin/evento/{ev.id}/elimina", data={"csrf": logged.csrf})
    assert session.scalars(select(OneOffEvent)).all() == []
    assert session.scalars(select(OneOffTask)).all() == []


def test_event_validation(logged, family):
    r = logged.post("/admin/evento/nuovo", data={"csrf": logged.csrf, "child_id": "", "title": "",
                                                 "date": "2026-10-07", "start_time": "17:30",
                                                 "task_type": "accompany", "task_time": ""})
    assert r.status_code == 422
    assert "Scegli il bambino" in r.text and "Scrivi cos" in r.text


def test_event_first_task_defaults_to_15_minutes_before(logged, session, family):
    logged.post("/admin/evento/nuovo", data={"csrf": logged.csrf, "child_id": str(family["marco"].id),
                                             "title": "Torneo", "kind": "sport", "date": "2026-10-10",
                                             "start_time": "09:00", "task_type": "accompany", "task_time": ""})
    assert session.scalar(select(OneOffTask)).time == time(8, 45)


# --- calendario scolastico -----------------------------------------------------------


def test_school_closure_keeps_sport(logged, session, family):
    r = logged.post("/admin/calendario/nuova", data={"csrf": logged.csrf, "label": "Ponte", "date_from": "2026-10-06",
                                                    "date_to": "2026-10-08", "scope": "school_only", "child_id": ""},
                    follow_redirects=False)
    assert r.status_code == 303
    tasks = agenda(session, TUE, THU)
    assert not [t for t in tasks if t.activity_title == "Scuola"]
    assert [t for t in tasks if t.activity_title == "Calcio"]
    html = logged.get("/admin/calendario").text
    assert "Ponte" in html and "in corso" in html


def test_closure_edit_validation_delete(logged, session, family):
    r = logged.post("/admin/calendario/nuova", data={"csrf": logged.csrf, "label": "Gita", "date_from": "2026-10-10",
                                                    "date_to": "2026-10-09"})
    assert r.status_code == 422 and "prima dell" in r.text
    logged.post("/admin/calendario/nuova", data={"csrf": logged.csrf, "label": "Gita", "date_from": "2026-10-10",
                                                "date_to": "", "scope": "all", "child_id": str(family["marco"].id)})
    c = session.scalar(select(Closure))
    assert c.date_to == date(2026, 10, 10) and c.scope == "all" and c.child_id == family["marco"].id
    logged.post(f"/admin/calendario/{c.id}", data={"csrf": logged.csrf, "label": "Gita al mare",
                                                   "date_from": "2026-10-10", "date_to": "2026-10-11"})
    session.refresh(c)
    assert c.label == "Gita al mare" and c.child_id is None
    logged.post(f"/admin/calendario/{c.id}/elimina", data={"csrf": logged.csrf})
    assert session.scalars(select(Closure)).all() == []


ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Regione//Calendario scolastico//IT
BEGIN:VEVENT
UID:1
DTSTART;VALUE=DATE:20261223
DTEND;VALUE=DATE:20270107
SUMMARY:Vacanze di Natale
END:VEVENT
BEGIN:VEVENT
UID:2
DTSTART;VALUE=DATE:20261208
SUMMARY:Immacolata
END:VEVENT
BEGIN:VEVENT
UID:3
DTSTART:20260601T080000Z
DTEND:20260601T120000Z
SUMMARY:Festa passata
END:VEVENT
END:VCALENDAR
"""


def test_parse_closures():
    items = parse_closures(ICS)
    assert [(c.label, c.date_from, c.date_to) for c in items] == [
        ("Festa passata", date(2026, 6, 1), date(2026, 6, 1)),
        ("Immacolata", date(2026, 12, 8), date(2026, 12, 8)),
        ("Vacanze di Natale", date(2026, 12, 23), date(2027, 1, 6)),
    ]


def test_ics_import_flow(logged, session, family):
    session.add(Closure(label="Immacolata", date_from=date(2026, 12, 8), date_to=date(2026, 12, 8), scope="all"))
    session.commit()
    r = logged.post("/admin/calendario-import", data={"csrf": logged.csrf},
                    files={"file": ("calendario.ics", ICS, "text/calendar")})
    assert r.status_code == 200
    assert "Vacanze di Natale" in r.text and "già presente" in r.text and "già passata" in r.text
    r = logged.post("/admin/calendario-import/conferma", data={
        "csrf": logged.csrf, "scope": "school_only", "child_id": "", "pick": ["1", "2"],
        "label_1": "Immacolata", "from_1": "2026-12-08", "to_1": "2026-12-08",
        "label_2": "Vacanze di Natale", "from_2": "2026-12-23", "to_2": "2027-01-06"}, follow_redirects=False)
    assert r.status_code == 303
    labels = sorted(c.label for c in session.scalars(select(Closure)))
    assert labels == ["Immacolata", "Vacanze di Natale"]  # nessun doppione


def test_ics_import_invalid(logged, family):
    r = logged.post("/admin/calendario-import", data={"csrf": logged.csrf},
                    files={"file": ("x.ics", b"non un calendario", "text/calendar")})
    assert r.status_code == 422 and "non sembra un calendario" in r.text
