"""Comandi di servizio: python -m app.cli <comando>."""

import argparse
import base64
import getpass
import sys
from datetime import date, datetime, time, timedelta

from sqlalchemy import select

from app.agenda import build_agenda, load_agenda_data
from app.auth import make_admin
from app.db import SessionLocal
from app.models import (
    Activity,
    ActivityKind,
    Person,
    PersonKind,
    Place,
    Role,
    TaskTemplate,
    TaskType,
    WeekPlan,
)
from app.services import set_assignment, set_day_place


def cmd_create_admin(args: argparse.Namespace) -> None:
    password = args.password or getpass.getpass("Password: ")
    if len(password) < 10:
        sys.exit("La password deve avere almeno 10 caratteri.")
    with SessionLocal() as s:
        person = make_admin(s, args.name, args.email, password, args.phone)
        print(f"Admin pronto: {person.name} <{person.email}>")


def cmd_gen_vapid(_args: argparse.Namespace) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_numbers().private_value.to_bytes(32, "big")
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()  # noqa: E731
    print(f"VAPID_PUBLIC_KEY={b64(public)}")
    print(f"VAPID_PRIVATE_KEY={b64(private)}")


def cmd_seed(args: argparse.Namespace) -> None:
    """Famiglia di esempio: 2 bambini, 4 adulti, scuola + calcio + nuoto."""
    with SessionLocal() as s:
        if s.scalar(select(Person).limit(1)) is not None and not args.force:
            sys.exit("Il database contiene già dati (usa --force per aggiungere comunque).")

        marco = Person(name="Marco", short_label="MARCO", kind=PersonKind.child, color_hex="#FCE4D6")
        sara = Person(name="Sara", short_label="SARA", kind=PersonKind.child, color_hex="#DDEBF7")
        mamma = Person(name="Mamma", short_label="Mamma", color_hex="#C2410C", role=Role.admin, phone="+393330000001")
        papa = Person(name="Papà", short_label="Papà", color_hex="#1D4ED8", role=Role.admin, phone="+393330000002")
        nonna = Person(name="Nonna Anna", short_label="Nonna", color_hex="#7E22CE", role=Role.helper)
        laura = Person(name="Laura", short_label="Laura", color_hex="#0F766E", role=Role.helper)

        scuola_r = Place(name="Scuola Rodari", address="Via Roma 12")
        scuola_g = Place(name="Scuola Collodi", address="Via Manzoni 15")
        campo = Place(name="Campo sportivo", address="Via dei Tigli 4")
        piscina = Place(name="Piscina comunale", address="Viale dello Sport 2")
        casa_nonna = Place(name="Casa della nonna", address="Via Verdi 3")
        casa = Place(name="Casa", address="Via Garibaldi 8")
        s.add_all([marco, sara, mamma, papa, nonna, laura, scuola_r, scuola_g, campo, piscina, casa_nonna, casa])
        s.flush()
        marco.home_place_id = casa.id
        sara.home_place_id = casa.id

        today = date.today()
        start = today - timedelta(days=today.weekday() + 14)
        weekdays = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"

        def activity(child, title, kind, place, rrule, t0, t1):
            a = Activity(child_id=child.id, title=title, kind=kind, place_id=place.id if place else None,
                         rrule=rrule, dtstart_date=start, start_time=t0, end_time=t1)
            s.add(a)
            s.flush()
            return a

        # Chi ha fatto cosa nelle settimane passate: {compito: {giorno della settimana o None: persona}}
        who_did: dict[int, dict[int | None, object]] = {}
        # Dove si sono fatti pranzo e pomeriggio: {attività: {giorno della settimana o None: luogo o "mensa"}}
        where_was: dict[int, dict[int | None, object]] = {}

        def task(act, type_, t, who=None, until=None, bring=None, place=None, then=None):
            tpl = TaskTemplate(activity_id=act.id, type=type_, time=t, until_time=until, what_to_bring=bring,
                               place_override_id=place.id if place else None,
                               then_place_id=then.id if then else None)
            s.add(tpl)
            s.flush()
            who_did[tpl.id] = {None: who}
            return tpl

        # Marco
        a = activity(marco, "Scuola", ActivityKind.school, scuola_r, weekdays, time(8, 15), time(12, 30))
        task(a, TaskType.dropoff, time(8, 0), papa)
        pick = task(a, TaskType.pickup, time(12, 30), nonna)  # poi al pranzo del giorno
        who_did[pick.id][2] = mamma

        # Pranzo e pomeriggio dalla nonna, il mercoledì a casa con la mamma
        a = activity(marco, "Pranzo", ActivityKind.meal, None, weekdays, time(12, 45), time(13, 30))
        where_was[a.id] = {None: casa_nonna, 2: casa}
        meal = task(a, TaskType.meal, time(12, 45), nonna)
        who_did[meal.id][2] = mamma

        a = activity(marco, "Pomeriggio", ActivityKind.afternoon, None, weekdays, time(13, 30), time(16, 30))
        where_was[a.id] = {None: casa_nonna, 2: casa, 4: None}  # venerdì da decidere
        stay = task(a, TaskType.stay, time(13, 30), nonna, until=time(16, 30))
        who_did[stay.id][2] = mamma
        who_did[stay.id][4] = None

        a = activity(marco, "Calcio", ActivityKind.sport, campo, "FREQ=WEEKLY;BYDAY=TU,TH", time(17, 0), time(18, 0))
        task(a, TaskType.dropoff, time(16, 45), nonna, bring="borsa del calcio e borraccia")
        task(a, TaskType.pickup, time(18, 15), mamma)

        # Sara: tempo pieno con mensa
        a = activity(sara, "Scuola", ActivityKind.school, scuola_g, weekdays, time(8, 30), time(16, 10))
        task(a, TaskType.dropoff, time(8, 25), papa)
        task(a, TaskType.pickup, time(16, 10), laura)

        a = activity(sara, "Pranzo", ActivityKind.meal, None, weekdays, time(12, 30), time(13, 30))
        where_was[a.id] = {None: "mensa"}
        task(a, TaskType.meal, time(12, 30))

        a = activity(sara, "Nuoto", ActivityKind.sport, piscina, "FREQ=WEEKLY;BYDAY=WE", time(17, 0), time(18, 0))
        task(a, TaskType.dropoff, time(16, 45), laura, bring="costume, cuffia e accappatoio")
        task(a, TaskType.pickup, time(18, 0), papa)

        # Settimane passate e quella in corso già decise e pubblicate; la prossima è da pianificare
        s.flush()
        this_monday = today - timedelta(days=today.weekday())
        end = this_monday + timedelta(days=6)
        for t in build_agenda(load_agenda_data(s), start, end):
            plan = where_was.get(t.activity_id, {})
            where = plan.get(t.date.weekday(), plan.get(None))
            if where is not None:
                set_day_place(s, t.activity_id, t.date, None if where == "mensa" else where.id,
                              canteen=where == "mensa")
        for t in build_agenda(load_agenda_data(s), start, end):
            plan = who_did.get(t.template_id, {})
            who = plan.get(t.date.weekday(), plan.get(None))
            if who is not None:
                set_assignment(s, t.template_id, t.date, who.id)
        monday = start
        while monday <= this_monday:
            s.add(WeekPlan(week_start=monday, published_at=datetime.now()))
            monday += timedelta(days=7)

        s.commit()
        print("Dati di esempio caricati. Per entrare in /admin:")
        print("  python -m app.cli create-admin --email mamma@example.it --name Mamma")
        print("Link personali:")
        for p in (mamma, papa, nonna, laura):
            print(f"  {p.name:10} /p/{p.access_token}")


def cmd_backup(args: argparse.Namespace) -> None:
    from app.backup import make_backup

    path = make_backup(keep=args.keep)
    print(f"Backup creato: {path}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("create-admin", help="crea o promuove un genitore ad admin")
    p.add_argument("--email", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--phone")
    p.add_argument("--password", help="se omessa viene chiesta")
    p.set_defaults(func=cmd_create_admin)

    p = sub.add_parser("gen-vapid", help="genera le chiavi VAPID per le notifiche push")
    p.set_defaults(func=cmd_gen_vapid)

    p = sub.add_parser("seed", help="carica una famiglia di esempio")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_seed)

    p = sub.add_parser("backup", help="copia il database in /data/backups con rotazione")
    p.add_argument("--keep", type=int, default=None, help="quanti backup tenere (default BACKUP_KEEP=14)")
    p.set_defaults(func=cmd_backup)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
