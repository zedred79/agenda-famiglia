from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.models import Activity, ActivityKind, OverrideKind, PushSubscription, TaskTemplate, TaskType
from app.services import set_assignment, set_override
from tests.conftest import add_tpl, assign_all

ROME = ZoneInfo("Europe/Rome")


def page(client, person, suffix=""):
    return client.get(f"/p/{person.access_token}{suffix}")


def test_healthz_robots_and_headers(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "ok" and "version" in r.json()
    r = client.get("/robots.txt")
    assert "Disallow: /" in r.text
    assert r.headers["x-robots-tag"].startswith("noindex")
    assert r.headers["referrer-policy"] == "no-referrer"


def test_service_worker_served_from_root(client):
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    assert "notificationclick" in r.text


def test_invalid_token_404(client, family):
    r = client.get("/p/non-esiste")
    assert r.status_code == 404
    assert "Link non valido" in r.text


def test_child_has_no_personal_link(client, family):
    assert page(client, family["marco"]).status_code == 404


def test_inactive_person_link_revoked(client, session, family):
    family["nonna"].active = False
    session.flush()
    assert page(client, family["nonna"]).status_code == 404


def test_today_next_card_later_and_done(client, family):
    r = page(client, family["nonna"])
    assert r.status_code == 200
    html = r.text
    assert "Martedì 6 ottobre" in html
    assert "Ciao, Nonna Anna" in html
    assert "Tra 25 minuti" in html
    assert "Porta Marco a calcio" in html
    assert "Via dei Tigli 4" in html
    assert "Portare: borsa e borraccia" in html
    assert "Già fatto" in html and "Ritira Marco a scuola" in html
    assert "Apri il percorso" in html
    assert 'href="tel:+393330000001"' in html and "Chiama mamma" in html
    assert "Chiama papà" in html
    assert 'rel="manifest"' in html


def test_helper_sees_only_own_tasks(client, family):
    html = page(client, family["nonna"]).text
    assert "Porta Marco a scuola" not in html  # lo fa papà
    assert "Ritira Marco da calcio" not in html  # è della mamma


def test_time_change_banner(client, session, family):
    set_override(session, family["t_calcio_in"].id, date(2026, 10, 6), OverrideKind.time_change,
                 new_time=time(16, 30))
    session.flush()
    assert "Cambiato: di solito alle 16:45" in page(client, family["nonna"]).text


def test_reassigned_task_moves_without_banner(client, session, family):
    set_assignment(session, family["t_calcio_in"].id, date(2026, 10, 6), family["mamma"].id)
    session.flush()
    html = page(client, family["mamma"]).text
    assert "Porta Marco a calcio" in html and "Cambiato" not in html
    # Per la nonna il compito sparisce
    assert "Porta Marco a calcio" not in page(client, family["nonna"]).text


def test_draft_week_hidden_and_next_week_link(client, session, family, clock):
    clock["now"] = datetime(2026, 10, 25, 19, 0, tzinfo=ROME)
    set_assignment(session, family["t_calcio_in"].id, date(2026, 10, 27), family["nonna"].id)
    session.flush()
    base = f"/p/{family['nonna'].access_token}"
    html = client.get(f"{base}/settimana").text
    assert f'href="{base}/settimana?w=2026-10-26"' in html
    html = client.get(f"{base}/settimana?w=2026-10-26").text
    assert "La settimana prossima" in html and "non è ancora deciso" in html
    assert "Porta Marco a calcio" not in html
    assert "20261027T154500Z" not in client.get(f"{base}/calendar.ics").text  # neanche nel calendario


def test_admin_does_not_see_call_button_for_self(client, family):
    html = page(client, family["mamma"]).text
    assert "Chiama mamma" not in html
    assert "Chiama papà" in html


def test_tomorrow(client, family):
    html = page(client, family["nonna"], "/domani").text
    assert "Mercoledì 7 ottobre" in html
    assert "Primo impegno" in html
    assert "Ritira Marco a scuola" in html


def test_empty_day_shows_preview(client, clock, family):
    clock["now"] = datetime(2026, 10, 10, 9, 0, tzinfo=ROME)  # sabato
    html = page(client, family["nonna"]).text
    assert "Oggi niente impegni" in html
    assert "Prossimo impegno · Lunedì 12 ottobre" in html


def test_all_done_today(client, clock, family):
    clock["now"] = datetime(2026, 10, 6, 21, 0, tzinfo=ROME)
    html = page(client, family["nonna"]).text
    assert "Per oggi hai finito" in html


def test_week(client, family):
    html = page(client, family["nonna"], "/settimana").text
    assert "La tua settimana" in html
    assert "5 – 11 ottobre" in html
    assert "Weekend libero" in html and "anche domenica 11" in html
    assert "Questa settimana hai <b>5 giorni</b> con i bambini" in html
    assert 'aria-current="date"' in html
    assert "Fatto" in html  # lunedì 5 è passato


def test_week_change_badge(client, session, family):
    set_override(session, family["t_pick"].id, date(2026, 10, 8), OverrideKind.time_change, new_time=time(13, 0))
    session.flush()
    html = page(client, family["nonna"], "/settimana").text
    assert "Cambiato" in html


def test_manifest(client, family):
    token = family["nonna"].access_token
    r = client.get(f"/p/{token}/manifest.webmanifest")
    assert r.status_code == 200
    m = r.json()
    assert m["start_url"] == f"/p/{token}"
    assert m["display"] == "standalone"
    assert m["name"] == "Agenda Famiglia"
    assert {i["sizes"] for i in m["icons"]} >= {"192x192", "512x512"}
    for icon in m["icons"]:
        assert client.get(icon["src"]).status_code == 200


def test_push_subscribe_and_unsubscribe(client, session, family):
    token = family["nonna"].access_token
    body = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "k", "auth": "a"}}
    assert client.post(f"/p/{token}/push/subscribe", json=body).status_code == 201
    # ripetere non duplica
    assert client.post(f"/p/{token}/push/subscribe", json=body).status_code == 201
    subs = session.scalars(select(PushSubscription)).all()
    assert len(subs) == 1 and subs[0].person_id == family["nonna"].id
    r = client.request("DELETE", f"/p/{token}/push/subscribe", json={"endpoint": body["endpoint"]})
    assert r.status_code == 204
    assert session.scalars(select(PushSubscription)).all() == []


def test_push_subscribe_bad_token(client, family):
    body = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "k", "auth": "a"}}
    assert client.post("/p/sbagliato/push/subscribe", json=body).status_code == 404


def test_vapid_public_key(client):
    assert "key" in client.get("/push/vapid-public-key").json()


def test_two_children_same_pickup_are_merged(client, session, family):
    school_g = Activity(child_id=family["sara"].id, title="Scuola", kind=ActivityKind.school,
                        place_id=family["scuola"].id, rrule="FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
                        dtstart_date=date(2026, 9, 14), start_time=time(8, 15), end_time=time(12, 30))
    session.add(school_g)
    session.flush()
    assign_all(session, add_tpl(session, activity_id=school_g.id, type=TaskType.pickup, time=time(12, 30)), family["nonna"])
    session.flush()
    html = page(client, family["nonna"]).text
    assert "Ritira Marco e Sara a scuola" in html


def test_week_tab_on_weekend_opens_next_published_week(client, session, family, clock):
    from app.models import WeekPlan

    session.delete(session.get(WeekPlan, date(2026, 10, 12)))  # settimana in corso non pubblicata
    session.commit()
    clock["now"] = datetime(2026, 10, 17, 11, 0, tzinfo=ROME)  # sabato: la settimana del 12 è finita
    base = f"/p/{family['nonna'].access_token}"
    html = client.get(f"{base}/settimana").text
    assert "La settimana prossima" in html and "Porta Marco a calcio" in html
    assert "non è ancora deciso" not in html
    html = client.get(f"{base}/settimana?w=2026-10-12").text  # si può sempre tornare indietro
    assert "La tua settimana" in html
    # Se la prossima è ancora in bozza resta sulla settimana in corso
    clock["now"] = datetime(2026, 10, 24, 11, 0, tzinfo=ROME)
    assert "La tua settimana" in client.get(f"{base}/settimana").text


def test_every_address_opens_google_maps(client, session, family, clock):
    clock["now"] = datetime(2026, 10, 6, 7, 0, tzinfo=ROME)  # martedì mattina
    family["campo"].maps_url = "https://maps.app.goo.gl/campo"
    session.commit()
    base = f"/p/{family['nonna'].access_token}"
    today = client.get(base).text
    # Prossimo: ritiro a scuola (pulsante); dopo: calcio, con l'indirizzo cliccabile
    assert "Apri il percorso" in today
    assert 'class="map-btn" href="https://maps.app.goo.gl/campo"' in today
    # Il luogo dei compiti successivi è solo il nome: l'indirizzo completo lo usa Google Maps
    later = today.split(">Dopo<")[1].split('id="onboarding"')[0]
    assert "Campo sportivo" in later and "Via dei Tigli" not in later
    week = client.get(f"{base}/settimana").text
    assert 'href="https://maps.app.goo.gl/campo"' in week
    assert 'href="https://www.google.com/maps/dir/?api=1&amp;destination=Via+Roma+1"' in week  # scuola senza link


def test_texts_use_the_short_name_of_the_child(client, session, family):
    family["marco"].name = "Marco Bianchi"
    family["marco"].short_label = "MARCO"
    session.commit()
    html = page(client, family["nonna"]).text
    assert "Porta Marco a calcio" in html and "Bianchi" not in html


def test_install_card_on_personal_page(client, family):
    html = page(client, family["nonna"]).text
    assert 'id="install-card"' in html and "Installa l’app" in html
    assert '<link rel="manifest"' in html


def test_parent_sees_links_to_the_others(client, family):
    html = page(client, family["mamma"]).text
    base = f"/p/{family['mamma'].access_token}"
    assert f'href="{base}/tutti"' in html
    assert f'href="{base}/vedi/{family["nonna"].id}"' in html
    assert f'href="{base}/vedi/{family["papa"].id}"' in html
    assert f'href="{base}/vedi/{family["mamma"].id}"' not in html
    # Dalla scheda Domani si passa al domani degli altri
    assert f'href="{base}/vedi/{family["nonna"].id}/domani"' in page(client, family["mamma"], "/domani").text


def test_helper_cannot_see_the_others(client, family):
    html = page(client, family["nonna"]).text
    assert "/tutti" not in html and "/vedi/" not in html
    assert page(client, family["nonna"], "/tutti").status_code == 404
    assert page(client, family["nonna"], f"/vedi/{family['mamma'].id}").status_code == 404


def test_parent_views_grandma_page(client, family):
    base = f"/p/{family['mamma'].access_token}"
    nonna = family["nonna"].id
    r = client.get(f"{base}/vedi/{nonna}")
    assert r.status_code == 200
    html = r.text
    assert "Stai guardando la pagina di <b>Nonna Anna</b>" in html
    assert "Porta Marco a calcio" in html  # della nonna
    assert "Ritira Marco da calcio" not in html  # della mamma
    assert f'href="{base}/vedi/{nonna}/settimana"' in html  # le schede restano sulla nonna
    assert family["nonna"].access_token not in html  # il link della nonna non compare
    html = client.get(f"{base}/vedi/{nonna}/settimana").text
    assert "La settimana di Nonna" in html and "Nonna ha <b>5 giorni</b>" in html
    assert "calendar.ics" not in html
    assert "Ritira Marco a scuola" in client.get(f"{base}/vedi/{nonna}/domani").text


def test_view_others_rejects_children_and_unknown(client, family):
    base = f"/p/{family['mamma'].access_token}"
    assert client.get(f"{base}/vedi/{family['marco'].id}").status_code == 404
    assert client.get(f"{base}/vedi/{family['mamma'].id}").status_code == 404
    assert client.get(f"{base}/vedi/9999").status_code == 404


def test_everyone_day_in_time_order_with_who(client, session, family):
    set_assignment(session, family["t_calcio_out"].id, date(2026, 10, 6), None)
    session.flush()
    html = page(client, family["papa"], "/tutti").text
    assert "La giornata di tutti" in html and "Martedì 6 ottobre" in html
    order = ["Porta Marco a scuola", "Ritira Marco a scuola", "Marco pranza in mensa",
             "Porta Marco a calcio", "Ritira Marco da calcio"]
    positions = [html.index(t) for t in order]
    assert positions == sorted(positions)
    base = f"/p/{family['papa'].access_token}"
    assert f'href="{base}/vedi/{family["nonna"].id}"' in html
    assert html.count("Nessuno") == 1  # il ritiro da calcio, non la mensa


def test_everyone_navigation_and_drafts(client, family, clock):
    base = f"/p/{family['mamma'].access_token}"
    html = client.get(f"{base}/tutti?d=2026-10-07").text
    assert "Mercoledì 7 ottobre" in html
    assert f'href="{base}/tutti?d=2026-10-06"' in html and f'href="{base}/tutti?d=2026-10-08"' in html
    html = client.get(f"{base}/tutti?d=2026-10-27").text  # settimana non pubblicata
    assert "non è ancora pubblicato" in html and "Nessuno" not in html
    assert client.get(f"{base}/tutti?d=sbagliata").status_code == 200
    r = client.get(f"{base}/tutti?d=2030-01-01", follow_redirects=False)
    assert r.status_code == 303


def test_stay_text_names_who_in_everyone_view():
    from app import textit
    assert textit.action("stay", ["Marco"], "Pomeriggio", "afternoon", time(17, 0), "Nonna") == \
        "Marco sta con Nonna fino alle 17"
    assert textit.action("stay", ["Marco"], "Pomeriggio", "afternoon", time(17, 0), None) == \
        "Con Marco fino alle 17"
