"""Modificare un'attività già iniziata non deve cambiare il passato."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.agenda import build_agenda, load_agenda_data
from app.models import Activity, ActivityKind, OverrideKind, TaskTemplate, TaskType
from app.services import set_assignment, set_override
from tests.test_plan import tpl_form

ROME = ZoneInfo("Europe/Rome")
TODAY = date(2026, 10, 6)  # martedì, come l'orologio dei test


def tasks(session, start=date(2026, 9, 28), end=date(2026, 10, 25)):
    return build_agenda(load_agenda_data(session), start, end, now=datetime(2026, 10, 6, 12, tzinfo=ROME))


def calcio(ts, type_="dropoff"):
    return [t for t in ts if t.activity_title == "Calcio" and t.type == type_]


def activity_form(logged, family, **extra):
    a = family["calcio"]
    data = {"csrf": logged.csrf, "child_id": str(a.child_id), "title": a.title, "kind": a.kind,
            "place_id": str(a.place_id), "days": ["1", "3"], "start_time": "17:00", "end_time": "18:00"}
    data.update(extra)
    return data


def versions(session):
    return session.scalars(select(Activity).where(Activity.title.in_(["Calcio", "Football"]))
                           .order_by(Activity.dtstart_date)).all()


def test_change_days_keeps_past(logged, session, family):
    r = logged.post(f"/admin/attivita/{family['calcio'].id}", data=activity_form(logged, family, days=["0", "2"]),
                    follow_redirects=False)
    assert r.status_code == 303
    old, new = versions(session)
    assert old.until_date == date(2026, 10, 5)
    assert new.dtstart_date == TODAY and new.previous_id == old.id and new.rrule == "FREQ=WEEKLY;BYDAY=MO,WE"
    assert r.headers["location"] == f"/admin/attivita/{new.id}"
    days = [t.date for t in calcio(tasks(session))]
    assert days == [date(2026, 9, 29), date(2026, 10, 1),  # passato: martedì e giovedì
                    date(2026, 10, 7), date(2026, 10, 12), date(2026, 10, 14), date(2026, 10, 19),
                    date(2026, 10, 21)]
    # Il passato resta deciso; i nuovi giorni sono da decidere settimana per settimana
    past = [t for t in calcio(tasks(session)) if t.date < TODAY]
    assert past and all(t.assignee.name == "Nonna Anna" for t in past)
    assert all(t.is_gap for t in calcio(tasks(session)) if t.date >= TODAY)


def test_planned_change_from_future_date(logged, session, family):
    logged.post(f"/admin/attivita/{family['calcio'].id}",
                data=activity_form(logged, family, days=["0"], effective_from="2026-10-19"))
    days = [t.date for t in calcio(tasks(session))]
    assert date(2026, 10, 13) in days and date(2026, 10, 15) in days
    assert date(2026, 10, 19) in days and date(2026, 10, 20) not in days
    html = logged.get("/admin/settimana-tipo").text
    assert "Dal 19 ottobre: Lunedì, 17:00–18:00" in html


def test_effective_date_cannot_be_in_the_past(logged, family):
    r = logged.post(f"/admin/attivita/{family['calcio'].id}",
                    data=activity_form(logged, family, days=["0"], effective_from="2026-10-01"))
    assert r.status_code == 422 and "da oggi in poi" in r.text


def test_notes_only_edit_in_place(logged, session, family):
    logged.post(f"/admin/attivita/{family['calcio'].id}", data=activity_form(logged, family, notes="Portare la tessera"))
    assert len(versions(session)) == 1
    assert family["calcio"].notes == "Portare la tessera"


def test_second_edit_same_day_does_not_create_more_versions(logged, session, family):
    logged.post(f"/admin/attivita/{family['calcio'].id}", data=activity_form(logged, family, days=["0", "2"]))
    new = versions(session)[-1]
    logged.post(f"/admin/attivita/{new.id}", data=activity_form(logged, family, days=["0", "4"]))
    assert len(versions(session)) == 2
    assert versions(session)[-1].rrule == "FREQ=WEEKLY;BYDAY=MO,FR"


def test_template_time_change_keeps_past_and_moves_future_assignments(logged, session, family):
    tpl = family["t_calcio_in"]
    set_assignment(session, tpl.id, date(2026, 10, 8), family["papa"].id)
    set_assignment(session, tpl.id, date(2026, 10, 1), family["mamma"].id)
    set_override(session, tpl.id, date(2026, 10, 13), OverrideKind.time_change, note="Portare la merenda")
    session.commit()
    logged.post(f"/admin/compiti/{tpl.id}", data=tpl_form(logged, tpl, time="16:30"))
    by_day = {t.date: t for t in calcio(tasks(session))}
    assert by_day[date(2026, 9, 29)].time == time(16, 45)
    assert by_day[date(2026, 10, 1)].time == time(16, 45)
    assert by_day[date(2026, 10, 1)].assignee.name == "Mamma"  # passato invariato
    assert by_day[date(2026, 10, 8)].time == time(16, 30)
    assert by_day[date(2026, 10, 8)].assignee.name == "Papà"  # assegnazione passata alla nuova versione
    assert by_day[date(2026, 10, 13)].assignee.name == "Nonna Anna"
    assert by_day[date(2026, 10, 13)].note == "Portare la merenda"


def test_add_and_remove_task_keep_past(logged, session, family):
    a = family["calcio"]
    logged.post(f"/admin/attivita/{a.id}/compiti/nuovo", data={"csrf": logged.csrf, "type": "accompany",
                                                              "time": "16:55"})
    acc = {t.date for t in calcio(tasks(session), "accompany")}
    assert date(2026, 10, 1) not in acc and date(2026, 10, 8) in acc

    current = versions(session)[-1]
    pickup = session.scalar(select(TaskTemplate).where(TaskTemplate.activity_id == current.id,
                                                       TaskTemplate.type == "pickup"))
    logged.post(f"/admin/compiti/{pickup.id}/elimina", data={"csrf": logged.csrf})
    pickups = {t.date for t in calcio(tasks(session), "pickup")}
    assert date(2026, 10, 1) in pickups and date(2026, 10, 8) not in pickups


def test_biweekly_keeps_its_rhythm(logged, session, family):
    act = Activity(child_id=family["sara"].id, title="Nuoto", kind=ActivityKind.sport,
                   place_id=family["piscina"].id, rrule="FREQ=WEEKLY;BYDAY=WE;INTERVAL=2",
                   dtstart_date=date(2026, 9, 30), start_time=time(17, 0), end_time=time(18, 0))
    session.add(act)
    session.flush()
    tpl = TaskTemplate(activity_id=act.id, type=TaskType.dropoff, time=time(16, 45))
    session.add(tpl)
    session.commit()
    logged.post(f"/admin/compiti/{tpl.id}", data=tpl_form(logged, tpl, time="16:50"))
    nuoto = sorted((t.date, t.time) for t in tasks(session, end=date(2026, 11, 1)) if t.activity_title == "Nuoto")
    assert nuoto == [(date(2026, 9, 30), time(16, 45)), (date(2026, 10, 14), time(16, 50)),
                     (date(2026, 10, 28), time(16, 50))]


def test_end_activity(logged, session, family):
    set_override(session, family["t_calcio_in"].id, date(2026, 10, 15), OverrideKind.cancel)
    session.commit()
    r = logged.post(f"/admin/attivita/{family['calcio'].id}/termina", data={"csrf": logged.csrf,
                                                                          "end_from": "2026-10-13"},
                    follow_redirects=False)
    assert r.status_code == 303
    days = {t.date for t in calcio(tasks(session))}
    assert date(2026, 9, 29) in days and date(2026, 10, 8) in days
    assert not [d for d in days if d >= date(2026, 10, 13)]
    html = logged.get("/admin/settimana-tipo").text
    assert "Calcio" in html  # ancora attiva fino al 12 ottobre


def test_ended_activity_listed_separately(logged, session, family):
    logged.post(f"/admin/attivita/{family['calcio'].id}/termina", data={"csrf": logged.csrf, "end_from": "2026-10-06"})
    html = logged.get("/admin/settimana-tipo").text
    assert "Attività terminate (1)" in html


def test_delete_removes_whole_chain(logged, session, family):
    logged.post(f"/admin/attivita/{family['calcio'].id}", data=activity_form(logged, family, days=["0", "2"]))
    new = versions(session)[-1]
    logged.post(f"/admin/attivita/{new.id}/elimina", data={"csrf": logged.csrf})
    session.expire_all()
    assert versions(session) == []
    assert calcio(tasks(session)) == []


def test_activity_page_links_versions(logged, session, family):
    logged.post(f"/admin/attivita/{family['calcio'].id}", data=activity_form(logged, family, days=["0", "2"]))
    old, new = versions(session)
    html = logged.get(f"/admin/attivita/{new.id}").text
    assert "Versione precedente" in html
    old_html = logged.get(f"/admin/attivita/{old.id}").text
    assert "Versione passata" in old_html and "Versione successiva" in old_html
