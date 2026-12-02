"""Primo avvio: creare il primo admin dal browser, solo dalla rete di casa e solo una volta."""

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import is_local_address
from app.models import Person
from tests.conftest import csrf_from


def lan_client(client, host="192.168.1.20"):
    return TestClient(client.app, client=(host, 50000))


def test_local_address():
    assert is_local_address("192.168.1.5") and is_local_address("10.0.0.2") and is_local_address("127.0.0.1")
    assert is_local_address("172.18.0.3")
    assert not is_local_address("8.8.8.8") and not is_local_address("testclient") and not is_local_address(None)


def test_first_run_redirects_to_setup(client, session):
    r = client.get("/admin", follow_redirects=True)
    assert r.url.path == "/admin/benvenuto"


def test_setup_from_lan_creates_admin_and_logs_in(client, session):
    lan = lan_client(client)
    page = lan.get("/admin/benvenuto")
    assert "Crea il primo accesso" in page.text
    r = lan.post("/admin/benvenuto", data={"csrf": csrf_from(page.text), "name": "Mamma", "email": "Mamma@Example.it",
                                           "phone": "+39 333", "password": "password-lunga-1",
                                           "password2": "password-lunga-1"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/persone"
    mamma = session.scalar(select(Person).where(Person.name == "Mamma"))
    assert mamma.role == "admin" and mamma.email == "mamma@example.it" and mamma.phone == "+39 333"
    assert lan.get("/admin/persone").status_code == 200  # già dentro
    # Dopo il primo admin la pagina non c'è più
    assert lan.get("/admin/benvenuto", follow_redirects=False).headers["location"] == "/admin/login"
    r = lan.post("/admin/benvenuto", data={"name": "Intruso", "email": "x@x.it", "password": "password-lunga-2",
                                           "password2": "password-lunga-2"}, follow_redirects=False)
    assert r.headers["location"] == "/admin/login"
    assert session.scalar(select(Person).where(Person.name == "Intruso")) is None


def test_setup_validation(client, session):
    lan = lan_client(client)
    token = csrf_from(lan.get("/admin/benvenuto").text)
    r = lan.post("/admin/benvenuto", data={"csrf": token, "name": "", "email": "boh", "password": "corta",
                                           "password2": "corta"})
    assert r.status_code == 422
    assert "Scrivi il tuo nome" in r.text and "email valida" in r.text and "almeno 10" in r.text
    token = csrf_from(r.text)
    r = lan.post("/admin/benvenuto", data={"csrf": token, "name": "Mamma", "email": "m@x.it",
                                           "password": "password-lunga-1", "password2": "password-diversa"})
    assert r.status_code == 422 and "non coincidono" in r.text


def test_setup_blocked_from_internet(client, session):
    web = lan_client(client, "8.8.8.8")
    page = web.get("/admin/benvenuto")
    assert "dalla rete di casa" in page.text and 'name="password"' not in page.text
    token = web.cookies.get("agenda_login_csrf")  # nessun modulo nella pagina: il token è solo nel cookie
    r = web.post("/admin/benvenuto", data={"csrf": token, "name": "X", "email": "x@x.it",
                                           "password": "password-lunga-1", "password2": "password-lunga-1"})
    assert r.status_code == 403
    assert session.scalars(select(Person)).all() == []


def test_setup_requires_csrf(client, session):
    lan = lan_client(client)
    lan.get("/admin/benvenuto")
    r = lan.post("/admin/benvenuto", data={"csrf": "falso", "name": "Mamma", "email": "m@x.it",
                                           "password": "password-lunga-1", "password2": "password-lunga-1"},
                 follow_redirects=False)
    assert r.headers["location"] == "/admin/benvenuto"
    assert session.scalars(select(Person)).all() == []


def test_seeded_parents_without_password_still_need_setup(client, session, family):
    """I dati di esempio hanno Mamma e Papà admin ma senza password: il primo avvio la imposta."""
    lan = lan_client(client)
    page = lan.get("/admin/benvenuto")
    lan.post("/admin/benvenuto", data={"csrf": csrf_from(page.text), "name": "Mamma", "email": "mamma@x.it",
                                       "password": "password-lunga-1", "password2": "password-lunga-1"})
    assert family["mamma"].email == "mamma@x.it" and family["mamma"].password_hash
    assert len(session.scalars(select(Person).where(Person.name == "Mamma")).all()) == 1
