"""Fase 6: feed ICS, endpoint e-ink, API JSON, backup."""

import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from icalendar import Calendar

from app.config import get_settings
from app.models import OverrideKind
from app.services import set_override
from tests.conftest import assign_all, publish

ROME = ZoneInfo("Europe/Rome")
UTC = ZoneInfo("UTC")


@pytest.fixture
def keys():
    s = get_settings()
    old = (s.eink_key, s.api_key)
    s.eink_key, s.api_key = "chiave-eink", "chiave-api"
    yield s
    s.eink_key, s.api_key = old


# --- feed ICS ------------------------------------------------------------------------


def feed(client, person):
    r = client.get(f"/p/{person.access_token}/calendar.ics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/calendar")
    return Calendar.from_ical(r.content)


def events(cal):
    return {(e.get("summary"), e.get("dtstart").dt) for e in cal.walk("VEVENT")}


def test_feed_contents(client, session, family):
    set_override(session, family["t_calcio_in"].id, date(2026, 10, 8), OverrideKind.time_change,
                 note="Portare anche la merenda")
    session.commit()
    cal = feed(client, family["nonna"])
    assert "Nonna Anna" in str(cal.get("x-wr-calname"))
    ev = {(e.get("summary"), e.get("dtstart").dt): e for e in cal.walk("VEVENT")}
    start = datetime(2026, 10, 6, 14, 45, tzinfo=UTC)  # 16:45 ora legale
    e = ev[("Porta Marco a calcio", start)]
    assert str(e.get("location")) == "Campo sportivo, Via dei Tigli 4"
    assert "Portare: borsa e borraccia" in str(e.get("description"))
    assert str(e.get("uid")) == f"{family['t_calcio_in'].id}:2026-10-06@agenda-famiglia"
    assert e.get("dtend").dt - e.get("dtstart").dt == timedelta(minutes=15)
    thu = ev[("Porta Marco a calcio", datetime(2026, 10, 8, 14, 45, tzinfo=UTC))]
    assert "merenda" in str(thu.get("description"))


def test_feed_range_and_dst(client, session, family):
    # La settimana dopo il cambio d'ora decisa e pubblicata
    assign_all(session, family["t_calcio_in"], family["nonna"], date(2026, 10, 26), date(2026, 11, 1))
    publish(session, date(2026, 10, 26), date(2026, 11, 1))
    starts = sorted(d for s, d in events(feed(client, family["nonna"])) if s == "Porta Marco a calcio")
    assert starts[0] == datetime(2026, 9, 22, 14, 45, tzinfo=UTC)  # 14 giorni indietro
    assert starts[-1] <= datetime(2026, 12, 5, 23, 59, tzinfo=UTC)  # 60 giorni avanti
    assert datetime(2026, 10, 27, 15, 45, tzinfo=UTC) in starts  # ora solare: 16:45 = 15:45Z


def test_feed_only_own_tasks_and_bad_token(client, family):
    summaries = {s for s, _ in events(feed(client, family["nonna"]))}
    assert "Porta Marco a scuola" not in summaries  # è di papà
    assert client.get("/p/sbagliato/calendar.ics").status_code == 404


def test_week_page_shows_feed_link(client, family):
    html = client.get(f"/p/{family['nonna'].access_token}/settimana").text
    assert f"/p/{family['nonna'].access_token}/calendar.ics" in html


# --- e-ink ---------------------------------------------------------------------------


def test_eink_requires_key(client, family, keys):
    assert client.get("/api/eink/today").status_code == 404
    assert client.get("/api/eink/today?key=sbagliata").status_code == 404
    keys.eink_key = ""
    assert client.get("/api/eink/today?key=").status_code == 404  # disattivato


def test_eink_today(client, session, family, keys):
    assign_all(session, family["t_calcio_out"], None)
    r = client.get("/api/eink/today?key=chiave-eink")
    assert r.status_code == 200
    data = r.json()
    assert data["date"] == "2026-10-06" and data["day"] == "Martedì 6 ottobre"
    marco = next(c for c in data["children"] if c["name"] == "Marco")
    assert [(t["time"], t["title"], t["who"]) for t in marco["tasks"]] == [
        ("08:00", "Andata a scuola", "Papà"),
        ("12:30", "Ritiro da scuola", "Nonna"),
        ("12:30", "Pranzo", "Mensa"),
        ("16:45", "Andata a calcio", "Nonna"),
        ("18:15", "Ritiro da calcio", "Da assegnare"),
    ]
    assert data["gaps"] == 1
    assert marco["tasks"][0]["status"] == "done"


# --- API JSON ------------------------------------------------------------------------


def test_personal_agenda_api(client, family):
    r = client.get(f"/api/p/{family['nonna'].access_token}/agenda?days=3")
    assert r.status_code == 200
    data = r.json()
    assert data["person"] == "Nonna Anna" and data["days"] == 3
    assert [(i["date"], i["time"], i["text"]) for i in data["items"]][:2] == [
        ("2026-10-06", "12:30", "Ritira Marco a scuola"), ("2026-10-06", "16:45", "Porta Marco a calcio")]
    assert client.get(f"/api/p/{family['nonna'].access_token}/agenda?days=999").json()["days"] == 60
    r = client.get("/api/p/sbagliato/agenda")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")


def test_week_api_auth(client, family, keys):
    r = client.get("/api/week")
    assert r.status_code == 401 and "chiave API" in r.json()["detail"]
    assert client.get("/api/week", headers={"X-Api-Key": "no"}).status_code == 401
    r = client.get("/api/week", headers={"X-Api-Key": "chiave-api"})
    assert r.status_code == 200
    data = r.json()
    assert data["from"] == "2026-10-05" and data["to"] == "2026-10-11"
    assert {t["activity"] for t in data["tasks"]} == {"Scuola", "Calcio", "Pranzo"}
    assert data["load"]["Nonna Anna"] == 7
    assert client.get("/api/week?date=2026-10-14&key=chiave-api").json()["from"] == "2026-10-12"
    assert client.get("/api/week?date=boh&key=chiave-api").status_code == 422


def test_week_api_with_admin_session(logged, family):
    assert logged.get("/api/week").status_code == 200


# --- backup --------------------------------------------------------------------------


def test_backup_and_rotation(tmp_path):
    from app.backup import make_backup

    db = tmp_path / "agenda.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (x)")
    con.execute("INSERT INTO t VALUES (42)")
    con.commit()
    con.close()
    out = tmp_path / "backups"
    made = [make_backup(db, out, keep=2, now=datetime(2026, 10, d, 3, 15, tzinfo=ROME)) for d in (1, 2, 3)]
    files = sorted(p.name for p in out.glob("*.db"))
    assert files == ["agenda-20261002-031500.db", "agenda-20261003-031500.db"]
    assert not list(out.glob("*.tmp"))
    assert sqlite3.connect(made[-1]).execute("SELECT x FROM t").fetchone() == (42,)


def test_backup_needs_file_database():
    from app.backup import database_path

    with pytest.raises(RuntimeError):
        database_path()  # nei test il database è in memoria
