"""Le migrazioni devono conservare i dati (su SQLite ricreano le tabelle)."""

import sqlite3

from alembic import command
from alembic.config import Config


def _config(url: str) -> Config:
    cfg = Config("alembic.ini")
    cfg.attributes["url"] = url
    return cfg


def test_upgrade_keeps_data(tmp_path):
    db = tmp_path / "agenda.db"
    url = f"sqlite:///{db}"
    cfg = _config(url)
    command.upgrade(cfg, "0001")

    con = sqlite3.connect(db)
    con.executescript("""
        INSERT INTO person (id, name, short_label, kind, color_hex, role, access_token, notify_lead_minutes,
                            notify_evening_time, active)
            VALUES (1, 'Marco', 'MARCO', 'child', '#FCE4D6', 'none', 't1', 30, '20:00:00', 1),
                   (2, 'Nonna', 'Nonna', 'adult', '#7E22CE', 'helper', 't2', 30, '20:00:00', 1);
        INSERT INTO place (id, name, address) VALUES (1, 'Campo', 'Via dei Tigli 4');
        INSERT INTO activity (id, child_id, title, kind, place_id, rrule, dtstart_date, start_time, end_time, active)
            VALUES (1, 1, 'Calcio', 'sport', 1, 'FREQ=WEEKLY;BYDAY=TU', '2026-09-01', '17:00:00', '18:00:00', 1);
        INSERT INTO task_template (id, activity_id, type, time, default_assignee_id)
            VALUES (1, 1, 'dropoff', '16:45:00', 2);
        INSERT INTO assignment_rule (id, task_template_id, weekday, assignee_id, valid_from)
            VALUES (1, 1, 1, 2, '2026-09-01');
        INSERT INTO override (id, task_template_id, date, kind, assignee_id)
            VALUES (1, 1, '2026-10-06', 'reassign', 2);
        INSERT INTO push_subscription (id, person_id, endpoint, p256dh, auth) VALUES (1, 2, 'https://p/1', 'k', 'a');
    """)
    con.commit()
    con.close()

    command.upgrade(cfg, "head")

    con = sqlite3.connect(db)
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("person", "place", "activity", "task_template", "override", "push_subscription")}
    assert counts == {"person": 2, "place": 1, "activity": 1, "task_template": 1, "override": 0,
                      "push_subscription": 1}
    cols = [r[1] for r in con.execute("PRAGMA table_info(activity)")]
    assert "previous_id" in cols
    # 0004: le regole e gli assegnatari fissi spariscono, la decisione per il 6 ottobre resta
    assert "default_assignee_id" not in [r[1] for r in con.execute("PRAGMA table_info(task_template)")]
    assert con.execute("SELECT name FROM sqlite_master WHERE name = 'assignment_rule'").fetchone() is None
    assert con.execute("SELECT task_template_id, date, assignee_id FROM assignment").fetchall() == [
        (1, "2026-10-06", 2)]
    assert con.execute("SELECT week_start FROM week_plan").fetchall() == [("2026-10-05",)]
    con.close()

    # E anche all'indietro
    command.downgrade(cfg, "0001")
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM task_template").fetchone()[0] == 1
    assert con.execute("SELECT kind, assignee_id FROM override").fetchall() == [("reassign", 2)]
    con.close()
