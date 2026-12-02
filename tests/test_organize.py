"""Organizza la settimana: lista giorno per giorno, persone e luoghi di ogni attività."""

import re
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.models import Activity, ActivityDay, ActivityKind, Assignment, OneOffEvent, OneOffTask, Place, TaskType
from tests.conftest import add_tpl, assign_all

ROME = ZoneInfo("Europe/Rome")
NEXT = "2026-10-26"  # settimana ancora da organizzare


def _asg(session, tpl, day):
    a = session.scalar(select(Assignment).where(Assignment.task_template_id == tpl.id, Assignment.date == day))
    return a.assignee_id if a else None


def test_page_lists_every_day_with_its_activities(logged, family):
    html = logged.get(f"/admin/organizza?w={NEXT}").text
    assert "26 ottobre – 1 novembre" in html and "Bozza" in html
    days = re.findall(r'id="giorno-(\d{4}-\d\d-\d\d)"', html)
    assert days == ["2026-10-26", "2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30"]
    # Lunedì: scuola (porta, ritira) e pranzo con il luogo da scegliere
    monday = html.split('id="giorno-2026-10-26"')[1].split('id="giorno-2026-10-27"')[0]
    assert "Scuola" in monday and "Chi porta · 08:00" in monday and "Chi ritira · 12:30" in monday
    assert f'name="a_{family["t_drop"].id}_2026-10-26"' in monday
    assert f'name="p_{family["pranzo"].id}_2026-10-26"' in monday and "Mensa" in monday
    assert "Calcio" not in monday
    tuesday = html.split('id="giorno-2026-10-27"')[1]
    assert "Calcio" in tuesday and "Chi riprende" not in tuesday


def test_save_whole_week_people_and_places(logged, session, family):
    casa = Place(name="Casa nonno Piero", address="Via Po 1")
    session.add(casa)
    session.commit()
    riprende = add_tpl(session, activity_id=family["pranzo"].id, type=TaskType.pickup, time=time(13, 30))
    session.commit()
    mon, tue = date(2026, 10, 26), date(2026, 10, 27)
    data = {
        "csrf": logged.csrf,
        f"a_{family['t_drop'].id}_{mon}": str(family["papa"].id),
        f"a_{family['t_drop'].id}_{tue}": str(family["mamma"].id),
        f"a_{family['t_pick'].id}_{mon}": str(family["nonna"].id),
        f"p_{family['pranzo'].id}_{mon}": str(casa.id),  # lunedì dal nonno
        f"p_{family['pranzo'].id}_{tue}": "canteen",  # martedì mensa
        f"a_{family['t_pranzo'].id}_{mon}": str(family["nonna"].id),
    }
    r = logged.post(f"/admin/organizza?w={NEXT}", data=data, follow_redirects=False)
    assert r.status_code == 303 and "Salvato" in r.headers["location"]
    assert _asg(session, family["t_drop"], mon) == family["papa"].id
    assert _asg(session, family["t_drop"], tue) == family["mamma"].id
    assert _asg(session, family["t_pranzo"], mon) == family["nonna"].id
    lun = session.scalar(select(ActivityDay).where(ActivityDay.date == mon))
    mar = session.scalar(select(ActivityDay).where(ActivityDay.date == tue))
    assert lun.place_id == casa.id and mar.canteen
    html = logged.get(f"/admin/organizza?w={NEXT}").text
    monday = html.split('id="giorno-2026-10-26"')[1].split('id="giorno-2026-10-27"')[0]
    assert "poi Casa nonno Piero" in monday  # il ritiro da scuola porta dal nonno
    assert f'name="a_{riprende.id}_2026-10-26"' in monday  # chi lo riprende dal pranzo
    tuesday = html.split('id="giorno-2026-10-27"')[1].split('id="giorno-2026-10-28"')[0]
    assert "In mensa: nessuno da assegnare" in tuesday and f'name="a_{riprende.id}_2026-10-27"' not in tuesday
    # Rimettere "da decidere" toglie la scelta
    logged.post(f"/admin/organizza?w={NEXT}", data={"csrf": logged.csrf, f"a_{family['t_drop'].id}_{mon}": "none",
                                                     f"p_{family['pranzo'].id}_{mon}": "none"})
    assert _asg(session, family["t_drop"], mon) is None
    assert session.scalar(select(ActivityDay).where(ActivityDay.date == mon)) is None


def test_busy_people_are_marked_in_the_menu(logged, session, family):
    # Martedì papà porta Sara in piscina alle 16:40: per il calcio di Marco alle 16:45 è occupato
    nuoto = Activity(child_id=family["sara"].id, title="Nuoto", kind=ActivityKind.sport,
                     place_id=family["piscina"].id, rrule="FREQ=WEEKLY;BYDAY=TU", dtstart_date=date(2026, 9, 1),
                     start_time=time(17, 0), end_time=time(18, 0))
    session.add(nuoto)
    session.flush()
    assign_all(session, add_tpl(session, activity_id=nuoto.id, type=TaskType.dropoff, time=time(16, 40)),
               family["papa"])
    session.commit()
    html = logged.get("/admin/organizza?w=2026-10-05").text
    tuesday = html.split('id="giorno-2026-10-06"')[1].split('id="giorno-2026-10-07"')[0]
    calcio = tuesday.split("Calcio")[1]
    assert "Papà · occupato alle 16:40" in calcio and "Mamma</option>" in calcio


def test_one_off_event_tasks_are_editable(logged, session, family):
    ev = OneOffEvent(child_id=family["marco"].id, title="Pediatra", date=date(2026, 10, 28), start_time=time(15, 0))
    session.add(ev)
    session.flush()
    ot = OneOffTask(one_off_event_id=ev.id, type=TaskType.accompany, time=time(14, 40))
    session.add(ot)
    session.commit()
    html = logged.get(f"/admin/organizza?w={NEXT}").text
    assert "Pediatra" in html and f'name="o_{ot.id}"' in html
    logged.post(f"/admin/organizza?w={NEXT}", data={"csrf": logged.csrf, f"o_{ot.id}": str(family["mamma"].id)})
    session.refresh(ot)
    assert ot.assignee_id == family["mamma"].id


def test_ignores_fields_outside_the_week_or_invalid(logged, session, family):
    r = logged.post(f"/admin/organizza?w={NEXT}", data={
        "csrf": logged.csrf, f"a_{family['t_drop'].id}_2026-10-05": str(family["papa"].id),
        f"a_{family['t_drop'].id}_2026-10-26": "999", f"p_{family['pranzo'].id}_2026-10-26": "boh"},
        follow_redirects=False)
    assert "Nessuna" in r.headers["location"]
    assert session.scalars(select(ActivityDay).where(ActivityDay.date == date(2026, 10, 26))).all() == []


def test_default_week_on_sunday_is_next_draft(logged, clock):
    clock["now"] = datetime(2026, 10, 25, 19, 0, tzinfo=ROME)
    assert "26 ottobre – 1 novembre" in logged.get("/admin/organizza").text
    clock["now"] = datetime(2026, 10, 20, 9, 0, tzinfo=ROME)
    assert "19 – 25 ottobre" in logged.get("/admin/organizza").text


def test_copy_and_publish_return_to_organize(logged, family, clock):
    clock["now"] = datetime(2026, 10, 25, 19, 0, tzinfo=ROME)
    ref = {"referer": f"http://testserver/admin/organizza?w={NEXT}"}
    r = logged.post(f"/admin/settimana/{NEXT}/copia", data={"csrf": logged.csrf}, headers=ref,
                    follow_redirects=False)
    assert r.headers["location"].startswith(f"/admin/organizza?w={NEXT}")
    r = logged.post(f"/admin/settimana/{NEXT}/pubblica", data={"csrf": logged.csrf}, headers=ref,
                    follow_redirects=False)
    assert r.headers["location"].startswith(f"/admin/organizza?w={NEXT}")
    assert "Pubblicata" in logged.get(r.headers["location"]).text


def test_skip_activity_this_time_and_bring_it_back(logged, session, family):
    from app.models import Override, OverrideKind

    tue = date(2026, 10, 27)
    calcio = family["calcio"]
    ref = f"{calcio.id}_{tue}"
    # Il pulsante salva anche le altre scelte del modulo
    r = logged.post(f"/admin/organizza?w={NEXT}", data={
        "csrf": logged.csrf, "skip": ref, f"a_{family['t_drop'].id}_2026-10-26": str(family["papa"].id)},
        follow_redirects=False)
    loc = r.headers["location"]
    assert "Calcio%20di%20Marco%3A%20non%20c%27%C3%A8%20marted%C3%AC%2027%20ottobre" in loc
    assert loc.endswith("#giorno-2026-10-27")
    assert _asg(session, family["t_drop"], date(2026, 10, 26)) == family["papa"].id
    kinds = {o.task_template_id: o.kind for o in session.scalars(select(Override).where(Override.date == tue))}
    assert kinds == {family["t_calcio_in"].id: OverrideKind.cancel, family["t_calcio_out"].id: OverrideKind.cancel}
    html = logged.get(f"/admin/organizza?w={NEXT}").text
    tuesday = html.split('id="giorno-2026-10-27"')[1].split('id="giorno-2026-10-28"')[0]
    calcio_block = tuesday.split("Calcio")[1]
    assert "Non c’è questa volta: nessuno da assegnare" in calcio_block
    assert f'name="unskip" value="{ref}"' in calcio_block
    assert f'name="a_{family["t_calcio_in"].id}_{tue}"' not in tuesday
    # Il giovedì il calcio resta
    assert f'name="skip" value="{calcio.id}_2026-10-29"' in html

    logged.post(f"/admin/organizza?w={NEXT}", data={"csrf": logged.csrf, "unskip": ref})
    assert session.scalars(select(Override).where(Override.date == tue)).all() == []
    assert f'name="a_{family["t_calcio_in"].id}_{tue}"' in logged.get(f"/admin/organizza?w={NEXT}").text


def test_unskip_keeps_time_changes(logged, session, family):
    from app.models import Override, OverrideKind
    from app.services import set_override

    tue = date(2026, 10, 27)
    set_override(session, family["t_calcio_in"].id, tue, OverrideKind.time_change, new_time=time(16, 30))
    set_override(session, family["t_calcio_out"].id, tue, OverrideKind.cancel)
    session.commit()
    logged.post(f"/admin/organizza?w={NEXT}", data={"csrf": logged.csrf, "unskip": f"{family['calcio'].id}_{tue}"})
    left = session.scalars(select(Override).where(Override.date == tue)).all()
    assert [(o.task_template_id, o.kind) for o in left] == [(family["t_calcio_in"].id, OverrideKind.time_change)]


def test_draft_week_is_flagged_everywhere(logged, session, family, clock):
    clock["now"] = datetime(2026, 10, 26, 9, 0, tzinfo=ROME)  # lunedì, settimana non pubblicata
    assert "Questa settimana è ancora in bozza" in logged.get("/admin/persone").text
    assert "Questa settimana è ancora in bozza" in logged.get("/admin?w=2026-11-02").text
    # In "Organizza" e nella griglia della stessa settimana basta la barra della bozza
    assert 'class="draft-alert"' not in logged.get(f"/admin/organizza?w={NEXT}").text
    assert 'class="draft-alert"' not in logged.get("/admin").text
    # Sulla pagina personale lo vede il genitore, non la nonna
    assert "ancora in bozza" in logged.get(f"/p/{family['mamma'].access_token}").text
    assert "ancora in bozza" not in logged.get(f"/p/{family['nonna'].access_token}").text
    r = logged.post(f"/admin/organizza?w={NEXT}", data={"csrf": logged.csrf}, follow_redirects=False)
    assert "ancora%20in%20bozza" in r.headers["location"]

    logged.post(f"/admin/settimana/{NEXT}/pubblica", data={"csrf": logged.csrf})
    assert "ancora in bozza" not in logged.get("/admin/persone").text
    r = logged.post(f"/admin/organizza?w={NEXT}", data={"csrf": logged.csrf}, follow_redirects=False)
    assert "bozza" not in r.headers["location"]


def test_next_draft_week_flagged_from_friday(logged, clock):
    clock["now"] = datetime(2026, 10, 22, 9, 0, tzinfo=ROME)  # giovedì
    assert "ancora in bozza" not in logged.get("/admin").text
    clock["now"] = datetime(2026, 10, 23, 9, 0, tzinfo=ROME)  # venerdì
    html = logged.get("/admin").text
    assert "La settimana prossima è ancora in bozza" in html and "Settimana prossima da pianificare" not in html
