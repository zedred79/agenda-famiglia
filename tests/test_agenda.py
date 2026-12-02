from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.agenda import build_agenda, find_conflicts, find_gaps, load_agenda_data, workload
from app.models import (
    Activity,
    ActivityKind,
    Closure,
    ClosureScope,
    OneOffEvent,
    OneOffTask,
    OverrideKind,
    Person,
    PersonKind,
    Place,
    TaskTemplate,
    TaskType,
)
from sqlalchemy import select

from app.models import Assignment
from app.services import (
    copy_previous_week, publish_week, set_assignment, set_day_place, set_override, split_activity,
)
from tests.conftest import add_tpl, assign_all, place_all

ROME = ZoneInfo("Europe/Rome")
MON = date(2026, 10, 5)  # lunedì
NOW = datetime(2026, 10, 4, 12, 0, tzinfo=ROME)  # domenica prima della settimana di test


def agenda(session, start=MON, end=None, now=NOW):
    return build_agenda(load_agenda_data(session), start, end or start + timedelta(days=6), now=now)


def on(tasks, tpl, day):
    return next((t for t in tasks if t.template_id == tpl.id and t.date == day), None)


# --- ricorrenze ----------------------------------------------------------------------


def test_weekly_recurrence(session, family):
    tasks = agenda(session)
    calcio = [t for t in tasks if t.activity_title == "Calcio"]
    assert sorted({t.date for t in calcio}) == [date(2026, 10, 6), date(2026, 10, 8)]
    assert len(calcio) == 4  # andata + ritorno, due giorni
    school = [t for t in tasks if t.activity_title == "Scuola"]
    assert len(school) == 10  # 5 giorni × 2 compiti
    assert all(t.date.weekday() < 5 for t in school)


def test_resolved_task_fields(session, family):
    t = on(agenda(session), family["t_calcio_in"], date(2026, 10, 6))
    assert t.key == f"{family['t_calcio_in'].id}:2026-10-06"
    assert t.child.name == "Marco"
    assert t.place.address == "Via dei Tigli 4"
    assert t.assignee.name == "Nonna Anna"
    assert t.what_to_bring == "borsa e borraccia"
    assert t.status == "future"
    assert not t.is_exception


def test_until_date_and_dtstart(session, family):
    family["calcio"].until_date = date(2026, 10, 6)
    family["school"].dtstart_date = date(2026, 10, 7)
    tasks = agenda(session)
    assert {t.date for t in tasks if t.activity_title == "Calcio"} == {date(2026, 10, 6)}
    assert min(t.date for t in tasks if t.activity_title == "Scuola") == date(2026, 10, 7)


def test_inactive_activity_ignored(session, family):
    family["calcio"].active = False
    assert not [t for t in agenda(session) if t.activity_title == "Calcio"]


def test_status_future_now_done(session, family):
    day = date(2026, 10, 6)
    now = datetime(2026, 10, 6, 16, 50, tzinfo=ROME)
    tasks = agenda(session, now=now)
    assert on(tasks, family["t_pick"], day).status == "done"
    assert on(tasks, family["t_calcio_in"], day).status == "now"
    assert on(tasks, family["t_calcio_out"], day).status == "future"


# --- chiusure ------------------------------------------------------------------------


def test_closure_school_only_keeps_sport(session, family):
    session.add(Closure(date_from=date(2026, 10, 6), date_to=date(2026, 10, 7),
                        label="Ponte", scope=ClosureScope.school_only))
    tasks = agenda(session)
    days = lambda title: {t.date for t in tasks if t.activity_title == title}  # noqa: E731
    assert date(2026, 10, 6) not in days("Scuola")
    assert date(2026, 10, 7) not in days("Scuola")
    assert date(2026, 10, 6) not in days("Pranzo")
    assert date(2026, 10, 6) in days("Calcio")
    assert date(2026, 10, 8) in days("Scuola")


def test_closure_all_suspends_everything(session, family):
    session.add(Closure(date_from=date(2026, 10, 6), date_to=date(2026, 10, 6),
                        label="Gita", scope=ClosureScope.all))
    assert not [t for t in agenda(session) if t.date == date(2026, 10, 6)]


def test_closure_for_one_child_only(session, family):
    other = Person(name="Sara2", short_label="G", kind=PersonKind.child)
    session.add(other)
    session.flush()
    session.add(Closure(date_from=MON, date_to=MON + timedelta(days=6), label="Malattia",
                        scope=ClosureScope.all, child_id=other.id))
    assert len([t for t in agenda(session) if t.activity_title == "Scuola"]) == 10


# --- assegnatari ---------------------------------------------------------------------


def test_assignment_is_per_date(session, family):
    tpl, day = family["t_calcio_in"], date(2026, 10, 8)
    set_assignment(session, tpl.id, day, family["papa"].id)
    tasks = agenda(session)
    t = on(tasks, tpl, day)
    assert t.assignee.name == "Papà"
    assert not t.is_exception  # decidere chi lo fa non è un imprevisto
    # Il martedì non cambia
    assert on(tasks, tpl, date(2026, 10, 6)).assignee.name == "Nonna Anna"


def test_without_assignment_task_is_a_gap(session, family):
    # Fuori dalle settimane già decise nessuno è assegnato: niente assegnatario fisso
    tasks = agenda(session, start=date(2026, 10, 26))
    assert tasks and all(t.assignee is None and t.is_gap for t in tasks)


def test_draft_week_hidden_from_helpers(session, family):
    nxt = date(2026, 10, 26)
    set_assignment(session, family["t_drop"].id, nxt, family["papa"].id)
    ev = OneOffEvent(child_id=family["marco"].id, title="Pediatra", kind=ActivityKind.medical, date=nxt,
                     start_time=time(15, 0))
    session.add(ev)
    session.flush()
    session.add(OneOffTask(one_off_event_id=ev.id, type=TaskType.accompany, time=time(14, 40),
                           assignee_id=family["mamma"].id))
    session.flush()
    data = load_agenda_data(session)
    admin_view = build_agenda(data, nxt, nxt, now=NOW)
    helper_view = build_agenda(data, nxt, nxt, now=NOW, drafts=False)
    assert {t.assignee.name for t in admin_view if t.assignee} == {"Papà", "Mamma"}
    assert all(not t.published for t in admin_view)
    assert [t for t in helper_view if t.assignee] == []
    # Pubblicata: compare anche a chi aiuta
    publish_week(session, nxt, NOW)
    helper_view = build_agenda(load_agenda_data(session), nxt, nxt, now=NOW, drafts=False)
    assert {t.assignee.name for t in helper_view if t.assignee} == {"Papà", "Mamma"}


def test_set_assignment_to_nobody_removes_it(session, family):
    set_assignment(session, family["t_pick"].id, MON, None)
    assert session.scalar(select(Assignment).where(Assignment.task_template_id == family["t_pick"].id,
                                                   Assignment.date == MON)) is None
    assert [t.date for t in find_gaps(agenda(session))] == [MON]


# --- copia della settimana scorsa ----------------------------------------------------


NEXT = date(2026, 10, 26)


def test_copy_previous_week_fills_only_gaps(session, family):
    set_assignment(session, family["t_drop"].id, NEXT, family["mamma"].id)  # già deciso: resta
    n = copy_previous_week(session, NEXT, today=date(2026, 10, 25))
    tasks = agenda(session, start=NEXT)
    assert on(tasks, family["t_drop"], NEXT).assignee.name == "Mamma"
    assert on(tasks, family["t_drop"], NEXT + timedelta(days=1)).assignee.name == "Papà"
    assert on(tasks, family["t_calcio_in"], NEXT + timedelta(days=1)).assignee.name == "Nonna Anna"
    assert on(tasks, family["t_pranzo"], NEXT).is_canteen  # anche la mensa si copia
    assert find_gaps(tasks) == [] and not [t for t in tasks if t.missing_place]
    assert n == (13, 5)  # 13 compiti (uno era già deciso) e 5 pranzi


def test_copy_previous_week_skips_past_days_and_inactive_people(session, family):
    family["nonna"].active = False
    copy_previous_week(session, NEXT, today=NEXT + timedelta(days=2))  # è già mercoledì
    tasks = agenda(session, start=NEXT)
    assert on(tasks, family["t_drop"], NEXT).assignee is None  # lunedì passato
    assert on(tasks, family["t_drop"], NEXT + timedelta(days=2)).assignee.name == "Papà"
    assert on(tasks, family["t_calcio_in"], NEXT + timedelta(days=3)).assignee is None  # la nonna non c'è più


def test_copy_previous_week_across_activity_versions(session, family):
    # Da lunedì 26 il calcio ha una nuova versione (nuovi compiti): si copia per bambino, attività e tipo
    new, mapping = split_activity(session, family["calcio"], NEXT)
    copy_previous_week(session, NEXT, today=date(2026, 10, 25))
    t = on(agenda(session, start=NEXT), mapping[family["t_calcio_in"].id], NEXT + timedelta(days=1))
    assert t.assignee.name == "Nonna Anna"


def test_override_cancel(session, family):
    day = date(2026, 10, 8)
    set_override(session, family["t_calcio_in"].id, day, OverrideKind.cancel)
    tasks = agenda(session)
    assert on(tasks, family["t_calcio_in"], day) is None
    assert on(tasks, family["t_calcio_out"], day) is not None


def test_override_time_change(session, family):
    day = date(2026, 10, 8)
    set_override(session, family["t_calcio_in"].id, day, OverrideKind.time_change, new_time=time(16, 30))
    t = on(agenda(session), family["t_calcio_in"], day)
    assert t.time == time(16, 30)
    assert t.assignee.name == "Nonna Anna"
    assert t.is_exception


# --- eventi singoli ------------------------------------------------------------------


def test_one_off_event(session, family):
    ev = OneOffEvent(child_id=family["marco"].id, title="Pediatra", kind=ActivityKind.medical,
                     place_id=family["scuola"].id, date=date(2026, 10, 7), start_time=time(15, 0))
    session.add(ev)
    session.flush()
    ot = OneOffTask(one_off_event_id=ev.id, type=TaskType.accompany, time=time(14, 40),
                    assignee_id=family["mamma"].id, what_to_bring="tessera sanitaria")
    session.add(ot)
    session.flush()
    tasks = agenda(session)
    t = next(t for t in tasks if t.key == f"oneoff:{ot.id}")
    assert t.date == date(2026, 10, 7)
    assert t.activity_title == "Pediatra"
    assert t.assignee.name == "Mamma"
    assert t.what_to_bring == "tessera sanitaria"
    # Fuori intervallo non compare
    assert not [t for t in agenda(session, start=date(2026, 10, 12)) if t.key.startswith("oneoff:")]


def test_one_off_event_survives_closure(session, family):
    session.add(Closure(date_from=MON, date_to=MON + timedelta(days=6), label="Vacanze",
                        scope=ClosureScope.all))
    ev = OneOffEvent(child_id=family["marco"].id, title="Torneo", kind=ActivityKind.sport,
                     date=date(2026, 10, 10), start_time=time(9, 0))
    session.add(ev)
    session.flush()
    session.add(OneOffTask(one_off_event_id=ev.id, type=TaskType.accompany, time=time(8, 30)))
    session.flush()
    assert [t.activity_title for t in agenda(session)] == ["Torneo"]


# --- controlli -----------------------------------------------------------------------


def test_gap_detected_and_canteen_is_not_a_gap(session, family):
    assign_all(session, family["t_calcio_out"], None)
    tasks = agenda(session)
    gaps = find_gaps(tasks)
    assert {t.date for t in gaps} == {date(2026, 10, 6), date(2026, 10, 8)}
    assert all(t.template_id == family["t_calcio_out"].id for t in gaps)
    pranzo = on(tasks, family["t_pranzo"], MON)
    assert pranzo.is_canteen and not pranzo.is_gap


def test_meal_without_canteen_needs_place_and_person(session, family):
    place_all(session, family["pranzo"], None)
    pranzo = on(agenda(session), family["t_pranzo"], MON)
    assert pranzo.is_gap and pranzo.missing_place and not pranzo.is_canteen
    set_day_place(session, family["pranzo"].id, MON, family["piscina"].id)
    pranzo = on(agenda(session), family["t_pranzo"], MON)
    assert pranzo.place.name == "Piscina" and not pranzo.missing_place and pranzo.is_gap


def test_canteen_day_drops_other_lunch_tasks(session, family):
    riprende = add_tpl(session, activity_id=family["pranzo"].id, type=TaskType.pickup, time=time(13, 30))
    tasks = agenda(session)
    assert on(tasks, riprende, MON) is None  # in mensa non c'è nessuno da riprendere
    assert on(tasks, family["t_pranzo"], MON).is_canteen
    set_day_place(session, family["pranzo"].id, MON, family["piscina"].id)
    tasks = agenda(session)
    assert on(tasks, riprende, MON).is_gap and on(tasks, riprende, MON).place.name == "Piscina"


def test_pickup_follows_to_the_day_lunch_place(session, family):
    casa = Place(name="Casa nonna", address="Via Verdi 3")
    session.add(casa)
    session.flush()
    set_day_place(session, family["pranzo"].id, MON, casa.id)
    family["t_pranzo"].time = time(12, 45)
    tasks = agenda(session)
    assert on(tasks, family["t_pick"], MON).then_place.name == "Casa nonna"
    # Martedì mensa: dopo il ritiro si torna a casa (nessuna casa impostata)
    assert on(tasks, family["t_pick"], MON + timedelta(days=1)).then_place is None
    # Un "poi" esplicito vince
    family["t_pick"].then_place_id = family["piscina"].id
    assert on(agenda(session), family["t_pick"], MON).then_place.name == "Piscina"


def test_conflict_detected_different_places(session, family):
    # La nonna ritira Marco a scuola alle 12:30 e deve portare Sara in piscina alle 12:40
    nuoto = Activity(child_id=family["sara"].id, title="Nuoto", kind=ActivityKind.sport,
                     place_id=family["piscina"].id, rrule="FREQ=WEEKLY;BYDAY=TU",
                     dtstart_date=date(2026, 9, 1), start_time=time(12, 45), end_time=time(13, 45))
    session.add(nuoto)
    session.flush()
    assign_all(session, add_tpl(session, activity_id=nuoto.id, type=TaskType.dropoff, time=time(12, 40)), family["nonna"])
    session.flush()
    conflicts = find_conflicts(agenda(session), min_minutes=20)
    assert len(conflicts) == 1
    c = conflicts[0]
    assert c.person.name == "Nonna Anna"
    assert c.first.date == date(2026, 10, 6)
    assert {c.first.activity_title, c.second.activity_title} == {"Scuola", "Nuoto"}
    # Con soglia più bassa il conflitto sparisce
    assert find_conflicts(agenda(session), min_minutes=5) == []


def test_no_conflict_same_place_or_far_apart(session, family):
    tasks = agenda(session)
    # Nonna: ritiro 12:30 a scuola e calcio 16:45 al campo: lontani nel tempo
    assert find_conflicts(tasks) == []


def test_conflict_stay_overlapping_other_child(session, family):
    casa = Place(name="Casa nonna", address="Via Verdi 3")
    session.add(casa)
    session.flush()
    pomeriggio = Activity(child_id=family["sara"].id, title="Pomeriggio", kind=ActivityKind.afternoon,
                          place_id=casa.id, rrule="FREQ=WEEKLY;BYDAY=TU",
                          dtstart_date=date(2026, 9, 1), start_time=time(14, 0), end_time=time(18, 0))
    session.add(pomeriggio)
    session.flush()
    assign_all(session, add_tpl(session, activity_id=pomeriggio.id, type=TaskType.stay, time=time(14, 0),
                             until_time=time(18, 0)), family["nonna"])
    session.flush()
    place_all(session, pomeriggio, casa)
    conflicts = find_conflicts(agenda(session))
    # Martedì: la nonna sta con Sara fino alle 18 ma alle 16:45 porta Marco a calcio
    assert len(conflicts) == 1
    assert {conflicts[0].first.type, conflicts[0].second.type} == {"stay", "dropoff"}


def test_stay_with_same_child_is_not_conflict(session, family):
    casa = Place(name="Casa nonna", address="Via Verdi 3")
    session.add(casa)
    session.flush()
    pomeriggio = Activity(child_id=family["marco"].id, title="Pomeriggio", kind=ActivityKind.afternoon,
                          place_id=casa.id, rrule="FREQ=WEEKLY;BYDAY=TU",
                          dtstart_date=date(2026, 9, 1), start_time=time(13, 0), end_time=time(17, 0))
    session.add(pomeriggio)
    session.flush()
    assign_all(session, add_tpl(session, activity_id=pomeriggio.id, type=TaskType.stay, time=time(13, 0),
                             until_time=time(17, 0)), family["nonna"])
    session.flush()
    assert find_conflicts(agenda(session)) == []


def test_same_child_chain_is_not_conflict(session, family):
    # Ritiro a scuola alle 12:30 e subito dopo calcio: stesso bambino, la nonna è con lui
    family["t_calcio_in"].time = time(12, 40)
    assert find_conflicts(agenda(session)) == []


def test_workload(session, family):
    load = workload(agenda(session))
    assert load[family["papa"].id] == 5
    assert load[family["nonna"].id] == 7  # 5 ritiri + 2 calcio
    assert load[family["mamma"].id] == 2


# --- ora legale ----------------------------------------------------------------------


def test_dst_end_keeps_wall_clock_time(session, family):
    # L'ora legale finisce domenica 25 ottobre 2026
    tasks = agenda(session, start=date(2026, 10, 19), end=date(2026, 11, 1))
    calcio = [t for t in tasks if t.template_id == family["t_calcio_in"].id]
    assert [t.date for t in calcio] == [date(2026, 10, 20), date(2026, 10, 22),
                                        date(2026, 10, 27), date(2026, 10, 29)]
    assert all(t.time == time(16, 45) for t in calcio)
    assert all(t.starts_at.hour == 16 and t.starts_at.minute == 45 for t in calcio)
    assert calcio[1].starts_at.utcoffset() == timedelta(hours=2)
    assert calcio[2].starts_at.utcoffset() == timedelta(hours=1)
    # In UTC passano 5 giorni e 1 ora tra giovedì 22 e martedì 27
    utc = ZoneInfo("UTC")
    assert calcio[2].starts_at.astimezone(utc) - calcio[1].starts_at.astimezone(utc) == timedelta(days=5, hours=1)


def test_dst_status_uses_real_instant(session, family):
    # Martedì 27 ottobre alle 15:46 UTC sono le 16:46 a Roma (ora solare): il compito delle 16:45
    # è in corso. Con l'ora legale sarebbero le 17:46 e risulterebbe già fatto.
    now = datetime(2026, 10, 27, 15, 46, tzinfo=ZoneInfo("UTC"))
    tasks = agenda(session, start=date(2026, 10, 26), end=date(2026, 11, 1), now=now)
    assert on(tasks, family["t_calcio_in"], date(2026, 10, 27)).status == "now"
    assert on(tasks, family["t_calcio_out"], date(2026, 10, 27)).status == "future"
