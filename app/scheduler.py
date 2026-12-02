"""Scheduler nello stesso processo: ogni minuto un giro di notifiche, ogni notte un backup."""

from __future__ import annotations

import logging
from datetime import datetime

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import get_settings
from app.db import SessionLocal
from app.notify import tick

log = logging.getLogger("agenda.scheduler")


def run_once() -> None:
    now = datetime.now(get_settings().zone)
    try:
        with SessionLocal() as session:
            result = tick(session, now)
        if result.lead or result.evening or result.gap:
            log.info("Notifiche inviate: %s", result)
    except Exception:  # un giro andato male non deve fermare i successivi
        log.exception("Giro dello scheduler fallito")


def run_backup() -> None:
    try:
        from app.backup import make_backup

        make_backup()
    except Exception:
        log.exception("Backup notturno fallito")


def start() -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone=get_settings().zone)
    # Al secondo 5 di ogni minuto; un solo giro alla volta, i giri persi non si accumulano
    scheduler.add_job(run_once, CronTrigger(second=5), id="notifiche", max_instances=1, coalesce=True,
                      misfire_grace_time=50)
    if get_settings().database_url.startswith("sqlite:///"):
        scheduler.add_job(run_backup, CronTrigger(hour=3, minute=15), id="backup", max_instances=1, coalesce=True,
                          misfire_grace_time=3600)
    scheduler.start()
    log.info("Scheduler avviato")
    return scheduler
