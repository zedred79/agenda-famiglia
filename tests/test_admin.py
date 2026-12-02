from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.admin_view import availability
from app.agenda import build_agenda, load_agenda_data
from app.models import (
    Activity, ActivityDay, ActivityKind, Assignment, Override, OverrideKind, Person, Place, PushSubscription,
    TaskTemplate, TaskType, WeekPlan,
)
from tests.conftest import ADMIN_PASSWORD, add_tpl, assign_all, csrf_from, place_all

ROME = ZoneInfo("Europe/Rome")
TUE = date(2026, 10, 6)
THU = date(2026, 10, 8)


def task_url(family, tpl, day):
    return f"/admin/compito/{family[tpl].id}/{day.isoformat()}"


# --- accesso -------------------------------------------------------------------------


def test_admin_requires_login(client, admin):
    r = client.get("/admin", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/admin/login?next=/admin"


def test_htmx_request_without_login_gets_hx_redirect(client, admin):
    r = client.get("/admin/promemoria", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 401
    assert r.headers["hx-redirect"].startswith("/admin/login")


def test_login_wrong_password_and_rate_limit(client, admin):
    token = csrf_from(client.get("/admin/login").text)
    for _ in range(5):
        r = client.post("/admin/login", data={"email": "mamma@example.it", "password": "sbagliata",
                                              "csrf": token}, follow_redirects=False)
        assert r.status_code == 401
        assert "non corretti" in r.text
    r = client.post("/admin/login", data={"email": "mamma@example.it", "password": ADMIN_PASSWORD,
                                          "csrf": token}, follow_redirects=False)
    assert r.status_code == 429


def test_login_requires_login_csrf(client, admin):
    client.get("/admin/login")
    r = client.post("/admin/login", data={"email": "mamma@example.it", "password": ADMIN_PASSWORD,
                                          "csrf": "falso"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"
    assert "agenda_session" not in client.cookies


def test_helper_cannot_login(client, session, family, admin):
    from app import auth

    family["nonna"].email = "nonna@example.it"
    family["nonna"].password_hash = auth.hash_password(ADMIN_PASSWORD)
    session.flush()
    token = csrf_from(client.get("/admin/login").text)
    r = client.post("/admin/login", data={"email": "nonna@example.it", "password": ADMIN_PASSWORD, "csrf": token},
                    follow_redirects=False)
    assert r.status_code == 401


def test_session_cookie_flags(client, admin):
    token = csrf_from(client.get("/admin/login").text)
    r = client.post("/admin/login", data={"email": "MAMMA@example.it", "password": ADMIN_PASSWORD, "csrf": token},
                    follow_redirects=False)
    cookie = r.headers["set-cookie"]
    assert "agenda_session=" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie


def test_post_without_csrf_is_rejected(logged, family):
    r = logged.post(task_url(family, "t_calcio_in", THU), data={"assignee": str(family["papa"].id)})
    assert r.status_code == 403


def test_logout(logged):
    r = logged.post("/admin/logout", data={"csrf": logged.csrf}, follow_redirects=False)
    assert r.status_code == 303
    assert logged.get("/admin", follow_redirects=False).status_code == 303


def test_password_change_invalidates_old_sessions(logged, session, admin):
    from app import auth

    admin.password_hash = auth.hash_password("un'altra-password-lunga")
    session.flush()
    assert logged.get("/admin", follow_redirects=False).status_code == 303


# --- settimana -----------------------------------------------------------------------


def test_week_grid(logged, family):
    html = logged.get("/admin").text
    assert "5 – 11 ottobre" in html
    assert "MARCO" in html
    assert "Scuola · andata" in html and "Scuola · ritiro" in html
    assert "Calcio" in html and "Pranzo" in html
    assert "Mensa" in html
    assert "→ 16:45" in html and "← 18:15" in html
    assert "Mar 6 · oggi" in html
    assert "Tutto assegnato" in html
    assert "Promemoria attivi per 0 persone su 3" in html
    assert "Compiti nella settimana" in html
    assert "Sab 10" not in html  # weekend senza compiti nascosto


def test_week_navigation(logged, family):
    html = logged.get("/admin?w=2026-10-14").text
    assert "12 – 18 ottobre" in html
    assert "Torna a oggi" in html


def test_week_shows_gaps_and_conflicts(logged, session, family):
    assign_all(session, family["t_calcio_out"], None)
    nuoto = Activity(child_id=family["sara"].id, title="Nuoto", kind=ActivityKind.sport,
                     place_id=family["piscina"].id, rrule="FREQ=WEEKLY;BYDAY=TU",
                     dtstart_date=date(2026, 9, 1), start_time=time(12, 45), end_time=time(13, 45))
    session.add(nuoto)
    session.flush()
    assign_all(session, add_tpl(session, activity_id=nuoto.id, type=TaskType.dropoff, time=time(12, 40)), family["nonna"])
    session.flush()
    html = logged.get("/admin").text
    assert "2 compiti da assegnare" in html
    assert "Da assegnare" in html
    assert "1 conflitto · martedì" in html
    assert "Conflitto" in html


def test_reminders_status(logged, session, family):
    session.add(PushSubscription(person_id=family["nonna"].id, endpoint="https://p/1", p256dh="k", auth="a"))
    session.flush()
    assert "Promemoria attivi per 1 persona su 3" in logged.get("/admin").text
    r = logged.get("/admin/promemoria", headers={"HX-Request": "true"})
    assert "<html" not in r.text
    assert "Nonna" in r.text and "Attivi" in r.text


# --- modifica compito ----------------------------------------------------------------


def test_task_edit_page(logged, family):
    html = logged.get(task_url(family, "t_calcio_in", THU)).text
    assert "Modifica compito" in html
    assert "Andata a calcio" in html
    assert "Giovedì 8 ottobre · 16:45" in html
    assert "Chi lo fa?" in html
    assert "Da decidere" in html and "Mensa" not in html  # la mensa solo per il pranzo
    assert "Solo questa volta" not in html and "Da ora in poi" not in html
    assert "Avvisa subito" in html  # settimana pubblicata
    assert "<html" in html


def _day(session, activity, day):
    return session.scalar(select(ActivityDay).where(ActivityDay.activity_id == activity.id, ActivityDay.date == day))


def test_lunch_place_chosen_day_by_day(logged, session, family):
    url = task_url(family, "t_pranzo", THU)
    html = logged.get(url).text
    assert "Dove, giovedì?" in html and "pranza a scuola" in html and "Piscina" in html
    assert 'id="who" hidden' in html  # in mensa non serve nessuno
    # Giovedì a casa dei nonni, nuovo luogo creato al volo, con la nonna
    logged.post(url, data={"csrf": logged.csrf, "where": "new", "new_place_name": "Casa nonna",
                           "new_place_address": "Via Verdi 3", "assignee": str(family["nonna"].id),
                           "time": "12:30", "action": "save"})
    nonna_casa = session.scalar(select(Place).where(Place.name == "Casa nonna"))
    act_day = _day(session, family["pranzo"], THU)
    assert act_day.place_id == nonna_casa.id and not act_day.canteen
    html = logged.get("/admin").text
    assert html.count("Mensa") == 4 and "Casa nonna" in html
    # Il ritiro da scuola porta direttamente dai nonni
    family["t_pranzo"].time = time(12, 45)
    session.flush()
    assert "Poi: Casa nonna, Via Verdi 3" in logged.get(task_url(family, "t_pick", THU)).text
    # Da decidere: il pranzo segnala che manca il luogo
    logged.post(url, data={"csrf": logged.csrf, "where": "none", "assignee": str(family["nonna"].id),
                           "time": "12:45", "action": "save"})
    assert _day(session, family["pranzo"], THU) is None
    html = logged.get("/admin").text
    assert "1 luogo da decidere · giovedì" in html and "Dove?" in html
    # E di nuovo mensa: nessuno da assegnare
    logged.post(url, data={"csrf": logged.csrf, "where": "canteen", "assignee": str(family["nonna"].id),
                           "time": "12:45", "action": "save"})
    assert _day(session, family["pranzo"], THU).canteen
    assert "Tutto assegnato" in logged.get("/admin").text


def test_task_edit_partial_for_htmx(logged, family):
    html = logged.get(task_url(family, "t_calcio_in", THU), headers={"HX-Request": "true"}).text
    assert "<html" not in html
    assert 'role="dialog"' in html


def test_task_not_on_that_date(logged, family):
    assert logged.get(task_url(family, "t_calcio_in", date(2026, 10, 7))).status_code == 404


def _asg(session, tpl, day):
    return session.scalar(select(Assignment).where(Assignment.task_template_id == tpl.id, Assignment.date == day))


def test_save_assigns_only_that_date(logged, session, family):
    r = logged.post(task_url(family, "t_calcio_in", THU),
                    data={"csrf": logged.csrf, "assignee": str(family["papa"].id), "time": "16:45",
                          "notify": "1", "action": "save"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin?w=2026-10-05"
    assert _asg(session, family["t_calcio_in"], THU).assignee_id == family["papa"].id
    assert _asg(session, family["t_calcio_in"], TUE).assignee_id == family["nonna"].id
    assert session.scalars(select(Override)).all() == []  # non è un imprevisto
    helper = logged.get(f"/p/{family['papa'].access_token}/settimana").text
    assert "Porta Marco a calcio" in helper and "Cambiato" not in helper


def test_save_nobody_leaves_a_gap(logged, session, family):
    logged.post(task_url(family, "t_calcio_in", THU),
                data={"csrf": logged.csrf, "assignee": "none", "time": "16:45", "action": "save"})
    assert _asg(session, family["t_calcio_in"], THU) is None
    assert "1 compito da assegnare · giovedì" in logged.get("/admin").text


def test_save_time_change_only(logged, session, family):
    logged.post(task_url(family, "t_calcio_in", THU),
                data={"csrf": logged.csrf, "assignee": str(family["nonna"].id), "scope": "once",
                      "time": "16:30", "action": "save"})
    ov = session.scalar(select(Override))
    assert ov.kind == OverrideKind.time_change and ov.new_time == time(16, 30)


def test_save_and_go_to_next_gap(logged, session, family):
    nxt = date(2026, 10, 26)  # settimana ancora da decidere
    r = logged.post(f"/admin/compito/{family['t_drop'].id}/{nxt.isoformat()}",
                    data={"csrf": logged.csrf, "assignee": str(family["papa"].id), "time": "08:00",
                          "action": "save_next"}, follow_redirects=False)
    assert r.status_code == 303
    # Il prossimo da decidere è il ritiro delle 12:30 dello stesso lunedì
    assert r.headers["location"] == ("/admin?w=2026-10-26&apri=/admin/compito/"
                                     f"{family['t_pick'].id}/2026-10-26")
    html = logged.get(r.headers["location"]).text
    assert f'hx-get="/admin/compito/{family["t_pick"].id}/2026-10-26"' in html
    # Il pulsante compare anche quando l'unico buco rimasto è in un altro giorno
    for tpl in ("t_drop", "t_pick", "t_calcio_in", "t_calcio_out"):
        assign_all(session, family[tpl], family["papa"], nxt, nxt + timedelta(days=6))
    place_all(session, family["pranzo"], "mensa", nxt, nxt + timedelta(days=6))
    assign_all(session, family["t_pick"], None, date(2026, 10, 30), date(2026, 10, 30))
    html = logged.get(f"/admin/compito/{family['t_drop'].id}/2026-10-26").text
    assert "Salva e vai al prossimo da decidere" in html
    assign_all(session, family["t_pick"], family["papa"], date(2026, 10, 30), date(2026, 10, 30))
    assert "Salva e vai al prossimo" not in logged.get(f"/admin/compito/{family['t_drop'].id}/2026-10-26").text


def test_draft_week_copy_and_publish(logged, session, family, clock):
    clock["now"] = datetime(2026, 10, 25, 19, 0, tzinfo=ROME)  # domenica sera: si pianifica la prossima
    html = logged.get("/admin?w=2026-10-26").text
    assert "Bozza" in html and "Chi aiuta non la vede" in html and "decisi 0 compiti su 19" in html
    assert "Copia settimana scorsa" in html and "Pubblica e avvisa" in html
    nonna = family["nonna"].access_token
    r = logged.post("/admin/settimana/2026-10-26/copia", data={"csrf": logged.csrf}, follow_redirects=False)
    assert r.status_code == 303
    html = logged.get(r.headers["location"]).text
    assert "Copiati dalla settimana scorsa: 14 compiti e 5 luoghi." in html and "Tutto assegnato" in html
    # Chi aiuta non vede ancora niente
    week = logged.get(f"/p/{nonna}/settimana?w=2026-10-26").text
    assert "non è ancora deciso" in week and "Porta Marco a calcio" not in week
    logged.post("/admin/settimana/2026-10-26/pubblica", data={"csrf": logged.csrf})
    assert session.get(WeekPlan, date(2026, 10, 26)) is not None
    assert "Pubblicata" in logged.get("/admin?w=2026-10-26").text
    week = logged.get(f"/p/{nonna}/settimana?w=2026-10-26").text
    assert "non è ancora deciso" not in week and "Porta Marco a calcio" in week


def test_current_week_reminds_to_plan_next(logged, session, family):
    session.delete(session.get(WeekPlan, date(2026, 10, 12)))
    session.flush()
    html = logged.get("/admin").text
    assert "Settimana prossima da pianificare" in html
    assert "Pubblicata" in html  # la settimana in corso


def test_cancel_and_restore(logged, session, family):
    url = task_url(family, "t_calcio_in", THU)
    logged.post(url, data={"csrf": logged.csrf, "action": "cancel_task"})
    assert session.scalar(select(Override)).kind == OverrideKind.cancel
    assert "Annullato" in logged.get("/admin").text
    nonna_week = logged.get(f"/p/{family['nonna'].access_token}/settimana").text
    assert nonna_week.count("Porta Marco a calcio") == 1  # resta solo martedì
    logged.post(url, data={"csrf": logged.csrf, "action": "restore"})
    assert session.scalars(select(Override)).all() == []


def test_assign_new_person(logged, session, family):
    url = task_url(family, "t_calcio_in", THU)
    r = logged.post(url, data={"csrf": logged.csrf, "assignee": "new", "new_name": "", "scope": "once",
                               "time": "16:45", "action": "save"})
    assert r.status_code == 422 and "Scrivi il nome" in r.text
    logged.post(url, data={"csrf": logged.csrf, "assignee": "new", "new_name": "Zia Carla",
                           "new_phone": "333 1234567", "time": "16:45", "action": "save"})
    zia = session.scalar(select(Person).where(Person.name == "Zia Carla"))
    assert zia.role == "helper" and zia.phone == "333 1234567"
    assert _asg(session, family["t_calcio_in"], THU).assignee_id == zia.id


def test_availability(session, family):
    nuoto = Activity(child_id=family["sara"].id, title="Nuoto", kind=ActivityKind.sport,
                     place_id=family["piscina"].id, rrule="FREQ=WEEKLY;BYDAY=TU",
                     dtstart_date=date(2026, 9, 1), start_time=time(16, 30), end_time=time(17, 30))
    session.add(nuoto)
    session.flush()
    assign_all(session, add_tpl(session, activity_id=nuoto.id, type=TaskType.stay, time=time(16, 15), until_time=time(17, 30)), family["papa"])
    session.flush()
    tasks = build_agenda(load_agenda_data(session), TUE, TUE, now=datetime(2026, 10, 6, tzinfo=ROME))
    target = next(t for t in tasks if t.template_id == family["t_calcio_in"].id)
    people = [family["mamma"], family["papa"], family["nonna"]]
    av = {a.person.name: (a.state, a.text) for a in availability(tasks, target, people, 20)}
    assert av["Mamma"] == ("free", "Disponibile")
    assert av["Papà"] == ("busy", "Occupato 16:15–17:30")
    # La nonna ritira Marco alle 12:30: molto prima, quindi libera
    assert av["Nonna Anna"] == ("free", "Disponibile")


def test_availability_already_with_child(session, family):
    casa = Place(name="Casa nonna", address="Via Verdi 3")
    session.add(casa)
    session.flush()
    pom = Activity(child_id=family["marco"].id, title="Pomeriggio", kind=ActivityKind.afternoon, place_id=casa.id,
                   rrule="FREQ=WEEKLY;BYDAY=TU", dtstart_date=date(2026, 9, 1),
                   start_time=time(13, 0), end_time=time(16, 30))
    session.add(pom)
    session.flush()
    assign_all(session, add_tpl(session, activity_id=pom.id, type=TaskType.stay, time=time(13, 0), until_time=time(16, 30)), family["mamma"])
    session.flush()
    tasks = build_agenda(load_agenda_data(session), TUE, TUE, now=datetime(2026, 10, 6, tzinfo=ROME))
    target = next(t for t in tasks if t.template_id == family["t_calcio_in"].id)
    av = {a.person.name: a.text for a in availability(tasks, target, [family["mamma"]], 20)}
    assert av["Mamma"] == "Già con Marco"


def test_availability_near_but_not_with_child(session, family):
    """Il bambino è dai nonni fino alle 17:45: chi lo porta a calcio alle 17:30 non è "già con" lui
    quando c'è da riprenderlo, e viceversa."""
    pom = Activity(child_id=family["marco"].id, title="Pomeriggio", kind=ActivityKind.afternoon,
                   rrule="FREQ=WEEKLY;BYDAY=TU", dtstart_date=date(2026, 9, 1),
                   start_time=time(14, 0), end_time=time(17, 45))
    session.add(pom)
    session.flush()
    stay = add_tpl(session, activity_id=pom.id, type=TaskType.stay, time=time(14, 0), until_time=time(17, 45))
    back = add_tpl(session, activity_id=pom.id, type=TaskType.pickup, time=time(17, 45))
    assign_all(session, stay, family["nonna"])
    assign_all(session, back, family["papa"])
    family["t_calcio_in"].time = time(17, 30)
    assign_all(session, family["t_calcio_in"], family["papa"])
    session.flush()
    tasks = build_agenda(load_agenda_data(session), TUE, TUE, now=datetime(2026, 10, 6, tzinfo=ROME))
    people = [family["papa"], family["nonna"]]
    pickup = next(t for t in tasks if t.template_id == back.id)
    av = {a.person.name: a.text for a in availability(tasks, pickup, people, 20)}
    assert av["Papà"] == "Anche: porta Marco a calcio alle 17:30"
    assert av["Nonna Anna"] == "Già con Marco"  # sta con lui fino alle 17:45
    dropoff = next(t for t in tasks if t.template_id == family["t_calcio_in"].id)
    av = {a.person.name: a.text for a in availability(tasks, dropoff, people, 20)}
    assert av["Papà"] == "Anche: ritira Marco da pomeriggio alle 17:45"


# --- persone e luoghi ----------------------------------------------------------------


def test_people_page(logged, family):
    html = logged.get("/admin/persone").text
    assert "Persone e luoghi" in html
    assert family["nonna"].access_token in html
    assert "Mostra QR" in html and "Rigenera link" in html
    assert "Campo sportivo" in html


def test_create_and_edit_person(logged, session, family):
    r = logged.post("/admin/persone/nuova", data={"csrf": logged.csrf, "kind": "adult", "name": "Nonno Piero",
                                                  "short_label": "Nonno", "color_hex": "#1d4ed8", "role": "helper",
                                                  "phone": "+39 333", "notify_lead_minutes": "45",
                                                  "notify_evening_time": "19:30", "active": "on"},
                    follow_redirects=False)
    assert r.status_code == 303
    p = session.scalar(select(Person).where(Person.name == "Nonno Piero"))
    assert p.color_hex == "#1D4ED8" and p.notify_lead_minutes == 45 and p.notify_evening_time == time(19, 30)
    assert p.access_token and len(p.access_token) >= 43
    r = logged.post(f"/admin/persone/{p.id}", data={"csrf": logged.csrf, "kind": "adult", "name": "Nonno Piero",
                                                    "color_hex": "#1D4ED8", "role": "helper",
                                                    "notify_lead_minutes": "30", "active": ""},
                    follow_redirects=False)
    assert r.status_code == 303
    session.refresh(p)
    assert p.active is False
    assert logged.get(f"/p/{p.access_token}").status_code == 404


def test_person_validation(logged, admin, family):
    r = logged.post("/admin/persone/nuova", data={"csrf": logged.csrf, "kind": "adult", "name": "Papà 2",
                                                  "color_hex": "#123456", "role": "admin", "active": "on"})
    assert r.status_code == 422
    assert "Per un genitore admin serve" in r.text
    r = logged.post(f"/admin/persone/{admin.id}", data={"csrf": logged.csrf, "kind": "adult", "name": "Mamma",
                                                       "color_hex": "#123456", "role": "helper", "active": "on",
                                                       "email": "mamma@example.it"})
    assert r.status_code == 422 and "togliere a te stesso" in r.text


def test_child_home_and_then_place_in_helper(logged, session, family):
    casa = Place(name="Casa", address="Via Garibaldi 8")
    session.add(casa)
    session.flush()
    r = logged.post(f"/admin/persone/{family['marco'].id}",
                    data={"csrf": logged.csrf, "kind": "child", "name": "Marco", "short_label": "MARCO",
                          "color_hex": "#FCE4D6", "home_place_id": str(casa.id), "active": "on"},
                    follow_redirects=False)
    assert r.status_code == 303
    html = logged.get(f"/p/{family['mamma'].access_token}/domani").text  # mercoledì: niente; giovedì sì
    week = logged.get(f"/p/{family['mamma'].access_token}").text
    assert "Ritira Marco da calcio" in week
    assert "Poi: Casa, Via Garibaldi 8" in week
    assert html


def test_regenerate_token(logged, session, family):
    nonna = family["nonna"]
    old = nonna.access_token
    session.add(PushSubscription(person_id=nonna.id, endpoint="https://p/1", p256dh="k", auth="a"))
    session.flush()
    logged.post(f"/admin/persone/{nonna.id}/token", data={"csrf": logged.csrf})
    session.refresh(nonna)
    assert nonna.access_token != old
    assert logged.get(f"/p/{old}").status_code == 404
    assert session.scalars(select(PushSubscription)).all() == []


def test_qr_code(logged, family):
    r = logged.get(f"/admin/persone/{family['nonna'].id}/qr.svg")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in r.text


def test_places_crud(logged, session, family):
    r = logged.post("/admin/luoghi/nuovo", data={"csrf": logged.csrf, "name": "Palestra", "address": "Via Po 1",
                                                 "maps_url": "http://non-sicuro"})
    assert r.status_code == 422 and "https://" in r.text
    r = logged.post("/admin/luoghi/nuovo", data={"csrf": logged.csrf, "name": "Palestra", "address": "Via Po 1",
                                                 "maps_url": "https://maps.app.goo.gl/abc"}, follow_redirects=False)
    assert r.status_code == 303
    pal = session.scalar(select(Place).where(Place.name == "Palestra"))
    assert pal.maps_url == "https://maps.app.goo.gl/abc"
    edit = logged.get(f"/admin/luoghi/{pal.id}").text
    assert "Prova il percorso" in edit and "https://maps.app.goo.gl/abc" in edit
    # Luogo usato: non si elimina
    assert logged.post(f"/admin/luoghi/{family['campo'].id}/elimina", data={"csrf": logged.csrf}).status_code == 409
    r = logged.post(f"/admin/luoghi/{pal.id}/elimina", data={"csrf": logged.csrf}, follow_redirects=False)
    assert r.status_code == 303
    assert session.get(Place, pal.id) is None
