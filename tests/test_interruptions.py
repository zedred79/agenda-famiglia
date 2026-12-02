"""Eventi singoli che interrompono pomeriggio e pranzo; modifiche di una sola data."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.agenda import build_agenda, find_conflicts, load_agenda_data
from app.helper_view import person_items
from app.models import Activity, ActivityKind, OneOffEvent, OneOffTask, Override, TaskType
from tests.conftest import add_tpl, assign_all, place_all

ROME = ZoneInfo("Europe/Rome")
MON = date(2026, 10, 5)
THU = date(2026, 10, 8)
NOW = datetime(2026, 10, 4, 12, 0, tzinfo=ROME)


def agenda(session, include_cancelled=False):
    return build_agenda(load_agenda_data(session), MON, MON + timedelta(days=6), now=NOW,
                        include_cancelled=include_cancelled)


@pytest.fixture
def afternoon(session, family):
    """Pomeriggio di Marco tutti i giorni dalle 15 alle 19, con la nonna, dai nonni."""
    act = Activity(child_id=family["marco"].id, title="Pomeriggio", kind=ActivityKind.afternoon,
                   rrule="FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", dtstart_date=date(2026, 9, 14),
                   start_time=time(15, 0), end_time=time(19, 0))
    session.add(act)
    session.flush()
    tpl = add_tpl(session, activity_id=act.id, type=TaskType.stay, time=time(15, 0), until_time=time(19, 0))
    assign_all(session, tpl, family["nonna"])
    place_all(session, act, family["piscina"])
    return tpl


def event(session, family, start, end, day=THU, child="marco", tasks=()):
    ev = OneOffEvent(child_id=family[child].id, title="Dentista", kind=ActivityKind.medical, date=day,
                     start_time=start, end_time=end)
    session.add(ev)
    session.flush()
    for kw in tasks:
        session.add(OneOffTask(one_off_event_id=ev.id, **kw))
    session.flush()
    return ev


def stay(tasks, tpl, day=THU):
    return next((t for t in tasks if t.template_id == tpl.id and t.date == day), None)


def test_event_in_the_middle_pauses_afternoon(session, family, afternoon):
    event(session, family, time(16, 0), time(17, 0))
    tasks = agenda(session)
    t = stay(tasks, afternoon)
    assert (t.time, t.until_time) == (time(15, 0), time(19, 0))
    assert (t.pause_from, t.pause_to) == (time(16, 0), time(17, 0))
    assert t.interrupted_by == "Dentista"
    other = stay(tasks, afternoon, date(2026, 10, 7))
    assert other.pause_from is None and other.interrupted_by is None  # gli altri giorni restano uguali


def test_event_tasks_widen_the_pause(session, family, afternoon):
    event(session, family, time(16, 0), time(17, 0),
          tasks=[{"type": TaskType.accompany, "time": time(15, 45), "assignee_id": family["mamma"].id}])
    t = stay(agenda(session), afternoon)
    assert (t.pause_from, t.pause_to) == (time(15, 45), time(17, 0))


def test_event_at_start_or_end_moves_the_afternoon(session, family, afternoon):
    event(session, family, time(14, 30), time(16, 0))
    event(session, family, time(18, 0), time(19, 30), day=date(2026, 10, 9))
    tasks = agenda(session)
    t = stay(tasks, afternoon)
    assert (t.time, t.until_time, t.pause_from) == (time(16, 0), time(19, 0), None)
    assert t.starts_at.time() == time(16, 0)
    fri = stay(tasks, afternoon, date(2026, 10, 9))
    assert (fri.time, fri.until_time) == (time(15, 0), time(18, 0))


def test_event_covering_all_afternoon(session, family, afternoon):
    event(session, family, time(14, 0), time(20, 0))
    assert stay(agenda(session), afternoon) is None
    t = stay(agenda(session, include_cancelled=True), afternoon)
    assert t.cancelled and not t.is_gap


def test_event_of_other_child_does_not_touch(session, family, afternoon):
    event(session, family, time(16, 0), time(17, 0), child="sara")
    assert stay(agenda(session), afternoon).pause_from is None


def test_event_without_end_counts_one_hour(session, family, afternoon):
    event(session, family, time(16, 0), None)
    assert stay(agenda(session), afternoon).pause_to == time(17, 0)


def test_pause_frees_the_person_for_other_tasks(session, family, afternoon):
    """Durante la pausa la nonna può portare Sara in piscina senza conflitto."""
    event(session, family, time(16, 0), time(17, 30))
    nuoto = Activity(child_id=family["sara"].id, title="Nuoto", kind=ActivityKind.sport,
                     place_id=family["campo"].id, rrule="FREQ=WEEKLY;BYDAY=TH", dtstart_date=date(2026, 9, 14),
                     start_time=time(16, 45), end_time=time(17, 45))
    session.add(nuoto)
    session.flush()
    assign_all(session, add_tpl(session, activity_id=nuoto.id, type=TaskType.dropoff, time=time(16, 30)),
               family["nonna"])
    tasks = [t for t in agenda(session) if t.date == THU]
    assert not [c for c in find_conflicts(tasks) if c.person.id == family["nonna"].id
                and "Nuoto" in (c.first.activity_title, c.second.activity_title)]


def test_helper_sees_the_pause(session, family, afternoon):
    event(session, family, time(16, 0), time(17, 0))
    items = [i for i in person_items(agenda(session), family["nonna"]) if i.date == THU]
    assert any(i.change == "Pausa 16:00–17:00: Dentista" for i in items)


# --- modifica di una sola data -------------------------------------------------------


def url(tpl, day=THU):
    return f"/admin/compito/{tpl.id}/{day.isoformat()}"


def test_change_end_only_for_that_date(logged, session, family, afternoon):
    r = logged.post(url(afternoon), data={"csrf": logged.csrf, "assignee": str(family["nonna"].id),
                                          "where": str(family["piscina"].id), "time": "15:00",
                                          "until_time": "18:00", "action": "save"}, follow_redirects=False)
    assert r.status_code == 303
    ov = session.scalar(select(Override))
    assert ov.new_until_time == time(18, 0) and ov.new_time is None
    tasks = agenda(session)
    assert stay(tasks, afternoon).until_time == time(18, 0)
    assert stay(tasks, afternoon, date(2026, 10, 7)).until_time == time(19, 0)
    assert "Fine cambiata" in logged.get("/admin?w=2026-10-05").text


def test_end_before_start_is_rejected(logged, family, afternoon):
    r = logged.post(url(afternoon), data={"csrf": logged.csrf, "assignee": "none", "where": "none",
                                          "time": "15:00", "until_time": "14:00", "action": "save"})
    assert r.status_code == 422 and "La fine deve essere dopo l&#39;inizio." in r.text


def test_edit_page_shows_usual_times_and_interruption(logged, session, family, afternoon):
    event(session, family, time(14, 0), time(16, 0))
    html = logged.get(url(afternoon)).text
    assert 'name="time" value="15:00"' in html  # l'orario del giorno, non quello spostato dall'evento
    assert 'name="until_time" value="19:00"' in html
    assert "Inizia alle 16:00, prima c&#39;è Dentista" in html
