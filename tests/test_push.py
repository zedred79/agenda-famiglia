"""Notifiche push: invio, deduplica, i quattro tipi, avvisi di cambiamento, notifica di prova."""

import base64
import json
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app import notify, push
from app.config import get_settings
from app.models import Closure, NotificationLog, PushSubscription
from tests.conftest import assign_all

ROME = ZoneInfo("Europe/Rome")


def at(day, h, m):
    return datetime(2026, 10, day, h, m, tzinfo=ROME)


class FakeResponse:
    def __init__(self, status):
        self.status_code = status
        self.reason = "x"
        self.text = ""
        self.headers = {}


@pytest.fixture
def vapid():
    """Chiavi VAPID vere generate come fa `gen-vapid`."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
    priv = b64(key.private_numbers().private_value.to_bytes(32, "big"))
    pub = b64(key.public_key().public_bytes(serialization.Encoding.X962,
                                            serialization.PublicFormat.UncompressedPoint))
    s = get_settings()
    old = (s.vapid_public_key, s.vapid_private_key)
    s.vapid_public_key, s.vapid_private_key = pub, priv
    yield pub, priv
    s.vapid_public_key, s.vapid_private_key = old


@pytest.fixture
def sent(monkeypatch, vapid):
    """Sostituisce l'invio vero: registra (endpoint, payload)."""
    calls = []

    def fake(sub, data):
        if sub.endpoint.endswith("/gone"):
            from pywebpush import WebPushException
            raise WebPushException("gone", response=FakeResponse(410))
        if sub.endpoint.endswith("/broken"):
            from pywebpush import WebPushException
            raise WebPushException("boom", response=FakeResponse(500))
        calls.append((sub.endpoint, json.loads(data)))

    monkeypatch.setattr(push, "_webpush", fake)
    return calls


def subscribe(session, person, name="phone"):
    sub = PushSubscription(person_id=person.id, endpoint=f"https://push.example/{person.id}/{name}",
                           p256dh="k", auth="a")
    session.add(sub)
    session.commit()
    return sub


def bodies(sent, person=None):
    return [p for e, p in sent if person is None or f"/{person.id}/" in e]


# --- invio ---------------------------------------------------------------------------


def test_real_pywebpush_path_with_generated_keys(session, family, vapid, monkeypatch):
    """Cifratura e firma VAPID vere con le chiavi di gen-vapid; solo la chiamata HTTP è finta."""
    import pywebpush
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    client_key = ec.generate_private_key(ec.SECP256R1())
    p256dh = base64.urlsafe_b64encode(client_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)).rstrip(b"=").decode()
    auth = base64.urlsafe_b64encode(b"0123456789abcdef").rstrip(b"=").decode()
    session.add(PushSubscription(person_id=family["nonna"].id, endpoint="https://fcm.googleapis.com/fcm/send/abc",
                                 p256dh=p256dh, auth=auth))
    session.commit()
    seen = {}

    def fake_post(url, data=None, headers=None, timeout=None, **kw):
        seen.update(url=url, headers=headers, timeout=timeout, size=len(data))
        return FakeResponse(201)

    monkeypatch.setattr(pywebpush.requests, "post", fake_post)
    result = push.send_to_person(session, family["nonna"], push.Payload("Prova", "Ciao", "/"), at(6, 10, 0))
    assert result.sent == 1
    assert seen["url"].startswith("https://fcm.googleapis.com/")
    assert seen["headers"]["authorization"].startswith("vapid t=")
    assert seen["timeout"] == push.PUSH_TIMEOUT
    sub = session.scalar(select(PushSubscription))
    assert sub.last_ok_at is not None and sub.failing_since is None


def test_gone_subscription_removed_and_errors_marked(session, family, sent):
    subscribe(session, family["nonna"], "gone")
    broken = subscribe(session, family["nonna"], "broken")
    ok = subscribe(session, family["nonna"], "ok")
    result = push.send_to_person(session, family["nonna"], push.Payload("t", "b", "/"), at(6, 10, 0))
    assert (result.sent, result.failed, result.removed) == (1, 1, 1)
    endpoints = {s.endpoint for s in session.scalars(select(PushSubscription))}
    assert endpoints == {broken.endpoint, ok.endpoint}
    assert broken.failing_since is not None and ok.failing_since is None


def test_no_vapid_no_send(session, family, monkeypatch):
    monkeypatch.setattr(push, "_webpush", lambda *a: pytest.fail("non doveva inviare"))
    subscribe(session, family["nonna"])
    assert push.send_to_person(session, family["nonna"], push.Payload("t", "b", "/"), at(6, 10, 0)).sent == 0


# --- promemoria prima del compito ----------------------------------------------------


def test_lead_reminder_once(session, family, sent):
    subscribe(session, family["nonna"])
    r = notify.tick(session, at(6, 16, 15))
    assert r.lead == 1
    (payload,) = bodies(sent)
    assert payload["title"] == "Tra 30 minuti"
    assert payload["body"] == ("16:45 porti Marco a calcio · Campo sportivo, Via dei Tigli 4 · "
                               "Portare: borsa e borraccia")
    assert payload["url"] == f"/p/{family['nonna'].access_token}"
    assert [a["action"] for a in payload["actions"]] == ["route", "day"]
    assert "google.com/maps" in payload["actions"][0]["url"]
    # Il giro successivo non lo ripete
    assert notify.tick(session, at(6, 16, 16)).lead == 0
    assert len(sent) == 1


def test_lead_respects_minutes_and_not_after_start(session, family, sent):
    subscribe(session, family["nonna"])
    family["nonna"].notify_lead_minutes = 10
    session.commit()
    assert notify.tick(session, at(6, 16, 20)).lead == 0  # mancano 25 minuti
    assert notify.tick(session, at(6, 16, 36)).lead == 1
    family["nonna"].notify_lead_minutes = 0
    session.commit()
    assert notify.tick(session, at(8, 16, 30)).lead == 0  # disattivato
    family["nonna"].notify_lead_minutes = 30
    session.commit()
    assert notify.tick(session, at(8, 16, 50)).lead == 0  # già iniziato


def test_no_subscription_no_lead(session, family, sent):
    assert notify.tick(session, at(6, 16, 15)).lead == 0
    assert session.scalars(select(NotificationLog)).all() == []


# --- riepilogo serale ----------------------------------------------------------------


def test_evening_summary(session, family, sent):
    subscribe(session, family["nonna"])
    r = notify.tick(session, at(6, 20, 0))  # martedì sera → mercoledì
    assert r.evening == 1
    (payload,) = bodies(sent)
    assert payload["title"] == "Domani, mercoledì"
    assert payload["body"] == "12:30 ritiri Marco a scuola"
    assert payload["url"].endswith("/domani")
    assert notify.tick(session, at(6, 20, 5)).evening == 0  # una sola volta


def test_evening_window_and_empty_day(session, family, sent):
    subscribe(session, family["nonna"])
    assert notify.tick(session, at(6, 19, 59)).evening == 0
    assert notify.tick(session, at(6, 20, 20)).evening == 0  # finestra passata
    assert notify.tick(session, at(9, 20, 0)).evening == 0  # venerdì: sabato è libero


def test_evening_custom_time(session, family, sent):
    subscribe(session, family["nonna"])
    family["nonna"].notify_evening_time = time(19, 30)
    session.commit()
    assert notify.tick(session, at(6, 19, 31)).evening == 1


# --- buchi agli admin ----------------------------------------------------------------


def test_gap_warning_to_admins(session, family, sent):
    assign_all(session, family["t_calcio_out"], None)
    session.commit()
    subscribe(session, family["mamma"])
    subscribe(session, family["nonna"])
    r = notify.tick(session, at(6, 20, 0))
    assert r.gap == 1
    gap = [p for p in bodies(sent, family["mamma"]) if p["title"] == "Compiti da assegnare"]
    assert gap[0]["body"] == "Mancano assegnazioni per giovedì 8"  # solo la settimana in corso
    assert gap[0]["url"] == "/admin?w=2026-10-05"
    assert not [p for p in bodies(sent, family["nonna"]) if p["title"] == "Compiti da assegnare"]
    assert notify.tick(session, at(6, 20, 1)).gap == 0


def test_sunday_reminder_to_plan_next_week(session, family, sent):
    subscribe(session, family["mamma"])
    subscribe(session, family["nonna"])
    session.commit()
    # Domenica 25: la settimana del 26 è ancora in bozza
    notify.tick(session, datetime(2026, 10, 25, 20, 0, tzinfo=ROME))
    (plan,) = [p for p in bodies(sent, family["mamma"]) if p["title"] == "Pianifica la settimana prossima"]
    assert plan["body"] == "19 compiti da assegnare e 5 luoghi da decidere dal Lunedì 26 ottobre."
    assert plan["url"] == "/admin/organizza?w=2026-10-26"
    assert not [p for p in bodies(sent, family["nonna"]) if p["title"] == "Pianifica la settimana prossima"]
    # Il sabato no
    sent.clear()
    notify.tick(session, datetime(2026, 10, 24, 20, 0, tzinfo=ROME))
    assert not [p for p in bodies(sent) if p["title"] == "Pianifica la settimana prossima"]


def test_publish_sends_week_summary(logged, session, family, sent, clock):
    clock["now"] = datetime(2026, 10, 25, 19, 0, tzinfo=ROME)
    subscribe(session, family["nonna"])
    subscribe(session, family["papa"])
    subscribe(session, family["mamma"])
    nxt = "2026-10-26"
    logged.post(f"/admin/settimana/{nxt}/copia", data={"csrf": logged.csrf})
    assert sent == []  # bozza: nessun avviso mentre si decide
    logged.post(f"/admin/compito/{family['t_drop'].id}/{nxt}",
                data={"csrf": logged.csrf, "assignee": str(family["nonna"].id), "time": "08:00", "notify": "1",
                      "action": "save"})
    assert sent == []
    logged.post(f"/admin/settimana/{nxt}/pubblica", data={"csrf": logged.csrf})
    (nonna,) = bodies(sent, family["nonna"])
    assert nonna["title"] == "La tua settimana · 26 ottobre – 1 novembre"
    assert nonna["body"].startswith("lun 08:00 porti Marco a scuola · lun 12:30 ritiri Marco a scuola")
    assert nonna["url"].endswith(f"/settimana?w={nxt}")
    assert len(bodies(sent, family["papa"])) == 1
    assert bodies(sent, family["mamma"]) == []  # chi pubblica non viene avvisato


# --- cambiamenti ---------------------------------------------------------------------


def test_change_once_notifies_new_and_old(logged, session, family, sent, clock):
    subscribe(session, family["nonna"])
    subscribe(session, family["papa"])
    subscribe(session, family["mamma"])
    logged.post(f"/admin/compito/{family['t_calcio_in'].id}/2026-10-06", data={
        "csrf": logged.csrf, "assignee": str(family["papa"].id), "time": "16:45",
        "notify": "1", "action": "save"})
    papa = bodies(sent, family["papa"])
    nonna = bodies(sent, family["nonna"])
    assert papa[0]["title"] == "Cambiamento per oggi"
    assert papa[0]["body"] == "Alle 16:45 porti tu Marco a calcio. Grazie!"
    assert nonna[0]["body"] == "Alle 16:45 non porti Marco a calcio: ci pensa Papà."
    assert bodies(sent, family["mamma"]) == []  # chi modifica non viene avvisato


def test_change_without_checkbox_or_far_away(logged, session, family, sent):
    subscribe(session, family["nonna"])
    subscribe(session, family["papa"])
    url = f"/admin/compito/{family['t_calcio_in'].id}"
    logged.post(f"{url}/2026-10-06", data={"csrf": logged.csrf, "assignee": str(family["papa"].id),
                                           "time": "16:45", "action": "save"})
    logged.post(f"{url}/2026-10-13", data={"csrf": logged.csrf, "assignee": str(family["papa"].id),
                                           "time": "16:45", "notify": "1", "action": "save"})
    assert sent == []


def test_change_tomorrow_and_cancel(logged, session, family, sent, clock):
    clock["now"] = at(7, 18, 0)  # mercoledì: domani è giovedì
    subscribe(session, family["nonna"])
    logged.post(f"/admin/compito/{family['t_calcio_in'].id}/2026-10-08",
                data={"csrf": logged.csrf, "notify": "1", "action": "cancel_task"})
    (payload,) = bodies(sent)
    assert payload["title"] == "Cambiamento per domani"
    assert payload["body"] == "Annullato: alle 16:45 non porti Marco a calcio."
    assert payload["url"].endswith("/domani")


def test_plan_change_sends_new_time(logged, session, family, sent):
    from tests.test_plan import tpl_form

    subscribe(session, family["nonna"])
    tpl = family["t_calcio_in"]
    logged.post(f"/admin/compiti/{tpl.id}", data=tpl_form(logged, tpl, time="16:30"))
    (payload,) = bodies(sent)
    assert payload["body"] == "Nuovo orario: porti Marco a calcio alle 16:30 invece delle 16:45."


def test_closure_today_cancels(logged, session, family, sent):
    subscribe(session, family["nonna"])
    logged.post("/admin/calendario/nuova", data={"csrf": logged.csrf, "label": "Allerta meteo",
                                                "date_from": "2026-10-06", "date_to": "2026-10-06",
                                                "scope": "all", "child_id": ""})
    assert session.scalar(select(Closure)) is not None
    texts = [p["body"] for p in bodies(sent)]
    assert texts == ["Annullato: alle 16:45 non porti Marco a calcio."]  # il ritiro delle 12:30 è passato


def test_diff_new_task_and_stay_text(session, family):
    from app.agenda import ResolvedTask  # noqa: F401  (tipo usato solo per chiarezza)

    before = notify.snapshot(session, at(6, 10, 0))
    assign_all(session, family["t_calcio_in"], family["papa"])
    session.flush()
    after = notify.snapshot(session, at(6, 10, 0))
    texts = {(c.person.name, c.body) for c in notify.diff(before, after)}
    assert ("Papà", "Alle 16:45 porti tu Marco a calcio. Grazie!") in texts


# --- notifica di prova ---------------------------------------------------------------


def test_test_notification_button(logged, session, family, sent):
    r = logged.get("/admin/persone")
    assert "Prima deve attivare i promemoria" in r.text
    subscribe(session, family["nonna"])
    r = logged.post(f"/admin/persone/{family['nonna'].id}/prova", data={"csrf": logged.csrf})
    assert "Notifica di prova inviata a Nonna Anna" in r.text
    assert bodies(sent)[0]["title"] == "Prova dei promemoria"


def test_reminders_page_shows_failing(logged, session, family, sent):
    subscribe(session, family["nonna"], "broken")
    logged.post(f"/admin/persone/{family['nonna'].id}/prova", data={"csrf": logged.csrf})
    html = logged.get("/admin/promemoria").text
    assert "Problema dal" in html


def test_place_change_notifies(logged, session, family, sent, clock):
    from app.models import Place

    clock["now"] = at(6, 9, 0)

    casa = Place(name="Casa nonna", address="Via Verdi 3")
    session.add(casa)
    session.commit()
    subscribe(session, family["nonna"])
    # Oggi (martedì 6) niente mensa: pranzo con la nonna a casa sua, poi cambia idea e si va in piscina
    url = f"/admin/compito/{family['t_pranzo'].id}/2026-10-06"
    form = {"csrf": logged.csrf, "assignee": str(family["nonna"].id), "time": "12:30", "action": "save"}
    logged.post(url, data={**form, "where": str(casa.id)})
    sent.clear()
    logged.post(url, data={**form, "where": str(family["piscina"].id), "notify": "1"})
    assert sorted(p["body"] for p in bodies(sent, family["nonna"])) == [
        "Cambio di luogo: alle 12:30 pranzo con Marco · Piscina.",
        "Cambio: alle 12:30 ritiri Marco a scuola, poi · Piscina."]  # chi lo ritira sa dove portarlo
