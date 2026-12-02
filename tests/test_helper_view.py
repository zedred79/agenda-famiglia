from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app import textit
from app.agenda import build_agenda, load_agenda_data
from app.helper_view import person_items
from app.models import Activity, ActivityKind, TaskTemplate, TaskType
from tests.conftest import add_tpl, assign_all, place_all

ROME = ZoneInfo("Europe/Rome")


def test_actions_text():
    assert textit.action("dropoff", ["Marco"], "Calcio", "sport") == "Porta Marco a calcio"
    assert textit.action("pickup", ["Marco"], "Calcio", "sport") == "Ritira Marco da calcio"
    assert textit.action("pickup", ["Marco", "Sara"], "Scuola", "school") == "Ritira Marco e Sara a scuola"
    assert textit.action("meal", ["Marco"], "Pranzo", "meal") == "Pranzo con Marco"
    assert textit.action("stay", ["Marco"], "Pomeriggio", "afternoon", time(17, 0)) == "Marco sta con te fino alle 17"
    assert textit.action("stay", ["A", "B"], "Pomeriggio", "afternoon", time(17, 30)) == "A e B stanno con te fino alle 17:30"
    assert textit.action("accompany", ["Marco"], "Pediatra", "medical") == "Accompagna Marco a pediatra"


def test_dates_and_relative():
    assert textit.long_date(date(2026, 10, 1)) == "Giovedì 1 ottobre"
    assert textit.week_range(date(2026, 9, 28), date(2026, 10, 4)) == "28 settembre – 4 ottobre"
    assert textit.week_range(date(2026, 10, 5), date(2026, 10, 11)) == "5 – 11 ottobre"
    now = datetime(2026, 10, 1, 16, 20, tzinfo=ROME)
    at = lambda h, m: datetime(2026, 10, 1, h, m, tzinfo=ROME)  # noqa: E731
    assert textit.relative(at(16, 45), now) == "Tra 25 minuti"
    assert textit.relative(at(16, 21), now) == "Tra 1 minuto"
    assert textit.relative(at(17, 20), now) == "Tra 1 ora"
    assert textit.relative(at(18, 30), now) == "Tra 2 ore e 10 minuti"
    assert textit.relative(at(16, 20), now) == "Adesso"


def test_meal_and_stay_are_joined(session, family):
    casa = family["scuola"]
    pom = Activity(child_id=family["marco"].id, title="Pomeriggio", kind=ActivityKind.afternoon,
                   place_id=casa.id, rrule="FREQ=WEEKLY;BYDAY=MO", dtstart_date=date(2026, 9, 1),
                   start_time=time(13, 30), end_time=time(17, 0))
    session.add(pom)
    session.flush()
    assign_all(session, add_tpl(session, activity_id=pom.id, type=TaskType.stay, time=time(13, 30), until_time=time(17, 0)), family["nonna"])
    assign_all(session, family["t_pranzo"], family["nonna"])
    place_all(session, family["pranzo"], casa)
    place_all(session, pom, casa)
    assign_all(session, family["t_pranzo"], family["nonna"])
    session.flush()
    day = date(2026, 10, 5)
    tasks = build_agenda(load_agenda_data(session), day, day, now=datetime(2026, 10, 4, tzinfo=ROME))
    texts = [i.text for i in person_items(tasks, family["nonna"])]
    assert texts == ["Ritira Marco a scuola", "Pranzo e pomeriggio con Marco, fino alle 17"]


def test_no_pickup_between_lunch_and_afternoon_in_the_same_place(session, family):
    casa = family["scuola"]
    pom = Activity(child_id=family["marco"].id, title="Pomeriggio", kind=ActivityKind.afternoon,
                   rrule="FREQ=WEEKLY;BYDAY=MO", dtstart_date=date(2026, 9, 1),
                   start_time=time(13, 30), end_time=time(17, 0))
    session.add(pom)
    session.flush()
    stay = add_tpl(session, activity_id=pom.id, type=TaskType.stay, time=time(13, 30), until_time=time(17, 0))
    riprende = add_tpl(session, activity_id=family["pranzo"].id, type=TaskType.pickup, time=time(13, 30))
    for tpl in (stay, riprende, family["t_pranzo"]):
        assign_all(session, tpl, family["nonna"])
    place_all(session, family["pranzo"], casa)
    place_all(session, pom, casa)
    day = date(2026, 10, 5)
    now = datetime(2026, 10, 4, tzinfo=ROME)
    tasks = build_agenda(load_agenda_data(session), day, day, now=now)
    assert not [t for t in tasks if t.template_id == riprende.id]  # resta dov'è: niente da riprendere
    texts = [i.text for i in person_items(tasks, family["nonna"])]
    assert texts == ["Ritira Marco a scuola", "Pranzo e pomeriggio con Marco, fino alle 17"]
    # Pranzo a casa con la mamma, poi resta lì con la nonna: nessuno lo riprende, si danno il cambio
    assign_all(session, family["t_pranzo"], family["mamma"])
    tasks = build_agenda(load_agenda_data(session), day, day, now=now)
    assert not [t for t in tasks if t.template_id == riprende.id]
    assert [i.text for i in person_items(tasks, family["mamma"])] == ["Pranzo con Marco"]
    assert [i.text for i in person_items(tasks, family["nonna"])] == ["Ritira Marco a scuola",
                                                                      "Marco sta con te fino alle 17"]
    # Pomeriggio altrove: il ritiro dal pranzo serve e porta al pomeriggio
    place_all(session, pom, family["piscina"])
    tasks = build_agenda(load_agenda_data(session), day, day, now=now)
    pick = next(t for t in tasks if t.template_id == riprende.id)
    assert pick.then_place.name == "Piscina"


def test_no_pickup_by_who_is_already_with_the_child(session, family):
    casa = family["scuola"]
    pom = Activity(child_id=family["marco"].id, title="Pomeriggio", kind=ActivityKind.afternoon,
                   rrule="FREQ=WEEKLY;BYDAY=MO,TU", dtstart_date=date(2026, 9, 1),
                   start_time=time(13, 30), end_time=time(16, 45))
    session.add(pom)
    session.flush()
    stay = add_tpl(session, activity_id=pom.id, type=TaskType.stay, time=time(13, 30), until_time=time(16, 45))
    riprende = add_tpl(session, activity_id=pom.id, type=TaskType.pickup, time=time(16, 45))
    for tpl in (stay, riprende):
        assign_all(session, tpl, family["nonna"])
    place_all(session, pom, casa)
    family["marco"].home_place_id = family["piscina"].id
    session.flush()
    now = datetime(2026, 10, 4, tzinfo=ROME)
    monday, tuesday = date(2026, 10, 5), date(2026, 10, 6)
    tasks = build_agenda(load_agenda_data(session), monday, tuesday, now=now)
    texts = [(i.date, i.text) for i in person_items(tasks, family["nonna"])]
    # Martedì dal pomeriggio lo porta lei a calcio: niente "Ritira Marco da pomeriggio"
    assert [t for d, t in texts if d == tuesday] == ["Ritira Marco a scuola", "Marco sta con te fino alle 16:45",
                                                     "Porta Marco a calcio"]
    # Lunedì deve solo riportarlo a casa
    monday_items = [i for i in person_items(tasks, family["nonna"]) if i.date == monday]
    assert [i.text for i in monday_items] == ["Ritira Marco a scuola", "Marco sta con te fino alle 16:45",
                                              "Porta Marco a Piscina"]
    assert monday_items[-1].place.name == "Piscina" and monday_items[-1].then_place is None
    # Se lo riprende qualcun altro il ritiro resta
    assign_all(session, riprende, family["mamma"])
    tasks = build_agenda(load_agenda_data(session), monday, monday, now=now)
    assert [i.text for i in person_items(tasks, family["mamma"])] == ["Ritira Marco da pomeriggio"]


def test_contrast_of_chip_colors():
    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]

    for color in ["#FCE4D6", "#DDEBF7", "#C2410C", "#1D4ED8", "#7E22CE", "#0F766E"]:
        a, b = sorted([lum(textit.ink(color)), lum(textit.tint(color))])
        assert (b + 0.05) / (a + 0.05) >= 4.5
