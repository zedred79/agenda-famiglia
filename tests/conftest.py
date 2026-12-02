import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ["SCHEDULER_ENABLED"] = "false"
os.environ["VAPID_PUBLIC_KEY"] = ""
os.environ["VAPID_PRIVATE_KEY"] = ""

from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Activity, ActivityKind, Person, PersonKind, Place, Role, TaskTemplate, TaskType, WeekPlan

# Settimane coperte dai test (lunedì 14 settembre – domenica 25 ottobre 2026)
TEST_FROM, TEST_TO = date(2026, 9, 14), date(2026, 10, 25)


def assign_all(session, tpl, who, start=TEST_FROM, end=TEST_TO):
    """Stessa persona (o None = da assegnare) in ogni data del compito nel periodo."""
    from app.agenda import build_agenda, load_agenda_data
    from app.services import set_assignment

    session.flush()
    for t in build_agenda(load_agenda_data(session), start, end, include_cancelled=True):
        if t.template_id == tpl.id:
            set_assignment(session, tpl.id, t.date, who.id if who else None)


def place_all(session, activity, where, start=TEST_FROM, end=TEST_TO):
    """Pranzo o pomeriggio: stesso luogo (o "mensa", o None = da decidere) in ogni data del periodo."""
    from app.agenda import build_agenda, load_agenda_data
    from app.services import set_day_place

    session.flush()
    days = {t.date for t in build_agenda(load_agenda_data(session), start, end, include_cancelled=True)
            if t.activity_id == activity.id}
    for day in days:
        set_day_place(session, activity.id, day, where.id if where not in (None, "mensa") else None,
                      canteen=where == "mensa")


def publish(session, start=TEST_FROM, end=TEST_TO):
    monday = start - timedelta(days=start.weekday())
    while monday <= end:
        if session.get(WeekPlan, monday) is None:
            session.add(WeekPlan(week_start=monday, published_at=datetime(2026, 9, 13, 20, 0)))
        monday += timedelta(days=7)
    session.flush()


@pytest.fixture
def session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _fk(dbapi_conn, _record):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as s:
        yield s
    engine.dispose()


@pytest.fixture
def family(session):
    """Marco: scuola lun–ven + calcio mar/gio. Nonna, mamma, papà."""
    f = {}
    f["marco"] = Person(name="Marco", short_label="MARCO", kind=PersonKind.child, color_hex="#FCE4D6")
    f["sara"] = Person(name="Sara", short_label="SARA", kind=PersonKind.child)
    f["mamma"] = Person(name="Mamma", short_label="Mamma", role=Role.admin, phone="+39 333 0000001")
    f["papa"] = Person(name="Papà", short_label="Papà", role=Role.admin, phone="+393330000002")
    f["nonna"] = Person(name="Nonna Anna", short_label="Nonna", role=Role.helper)
    f["scuola"] = Place(name="Scuola Rodari", address="Via Roma 1")
    f["campo"] = Place(name="Campo sportivo", address="Via dei Tigli 4")
    f["piscina"] = Place(name="Piscina", address="Via del Mare 2")
    session.add_all(f.values())
    session.flush()

    f["school"] = Activity(
        child_id=f["marco"].id, title="Scuola", kind=ActivityKind.school, place_id=f["scuola"].id,
        rrule="FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", dtstart_date=date(2026, 9, 14),
        start_time=time(8, 15), end_time=time(12, 30),
    )
    f["calcio"] = Activity(
        child_id=f["marco"].id, title="Calcio", kind=ActivityKind.sport, place_id=f["campo"].id,
        rrule="FREQ=WEEKLY;BYDAY=TU,TH", dtstart_date=date(2026, 9, 15),
        start_time=time(17, 0), end_time=time(18, 0),
    )
    f["pranzo"] = Activity(
        child_id=f["marco"].id, title="Pranzo", kind=ActivityKind.meal,
        rrule="FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", dtstart_date=date(2026, 9, 14),
        start_time=time(12, 30), end_time=time(13, 30),
    )
    session.add_all([f["school"], f["calcio"], f["pranzo"]])
    session.flush()

    f["t_drop"] = TaskTemplate(activity_id=f["school"].id, type=TaskType.dropoff, time=time(8, 0))
    f["t_pick"] = TaskTemplate(activity_id=f["school"].id, type=TaskType.pickup, time=time(12, 30))
    f["t_calcio_in"] = TaskTemplate(activity_id=f["calcio"].id, type=TaskType.dropoff, time=time(16, 45),
                                    what_to_bring="borsa e borraccia")
    f["t_calcio_out"] = TaskTemplate(activity_id=f["calcio"].id, type=TaskType.pickup, time=time(18, 15))
    f["t_pranzo"] = TaskTemplate(activity_id=f["pranzo"].id, type=TaskType.meal, time=time(12, 30))
    session.add_all([f["t_drop"], f["t_pick"], f["t_calcio_in"], f["t_calcio_out"], f["t_pranzo"]])
    session.flush()

    # Settimane già decise e pubblicate: papà accompagna, nonna ritira e porta a calcio, mamma riprende
    assign_all(session, f["t_drop"], f["papa"])
    assign_all(session, f["t_pick"], f["nonna"])
    assign_all(session, f["t_calcio_in"], f["nonna"])
    assign_all(session, f["t_calcio_out"], f["mamma"])
    place_all(session, f["pranzo"], "mensa")
    publish(session)
    return f


@pytest.fixture
def clock():
    """Orologio dell'app nei test: modificare `clock["now"]`."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return {"now": datetime(2026, 10, 6, 16, 20, tzinfo=ZoneInfo("Europe/Rome"))}  # martedì


@pytest.fixture
def client(session, clock):
    from fastapi.testclient import TestClient

    from app.db import get_session
    from app.deps import get_now
    from app.main import app

    def _session():
        yield session

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_now] = lambda: clock["now"]
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


ADMIN_PASSWORD = "password-di-prova-1"


@pytest.fixture
def admin(session, family):
    """La mamma diventa admin con email e password."""
    from app import auth

    auth._failures.clear()
    family["mamma"].email = "mamma@example.it"
    family["mamma"].password_hash = auth.hash_password(ADMIN_PASSWORD)
    session.flush()
    return family["mamma"]


def csrf_from(html: str) -> str:
    import re

    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


@pytest.fixture
def logged(client, admin):
    """Client con sessione admin; `logged.csrf` è il token per le form."""
    r = client.get("/admin/login")
    token = csrf_from(r.text)
    r = client.post("/admin/login", data={"email": "mamma@example.it", "password": ADMIN_PASSWORD,
                                          "csrf": token, "next": "/admin"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    client.csrf = csrf_from(client.get("/admin").text)
    return client


def add_tpl(session, **kwargs) -> TaskTemplate:
    tpl = TaskTemplate(**kwargs)
    session.add(tpl)
    session.flush()
    return tpl
