"""Invio Web Push (VAPID) e manutenzione delle subscription."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import NotificationLog, Person, PushSubscription

log = logging.getLogger("agenda.push")

PUSH_TIMEOUT = 8  # secondi per ogni invio al servizio push
TTL = 6 * 3600  # un promemoria vecchio di ore non serve più


@dataclass
class Payload:
    title: str
    body: str
    url: str
    tag: str | None = None
    actions: list[dict] = field(default_factory=list)  # [{"action", "title", "url"}]

    def to_json(self) -> str:
        return json.dumps({"title": self.title, "body": self.body, "url": self.url, "tag": self.tag,
                           "actions": self.actions}, ensure_ascii=False)


def enabled() -> bool:
    s = get_settings()
    return bool(s.vapid_public_key and s.vapid_private_key)


def _webpush(sub: PushSubscription, data: str) -> None:
    """Separata per poterla sostituire nei test."""
    from pywebpush import webpush

    s = get_settings()
    webpush(
        subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
        data=data,
        vapid_private_key=s.vapid_private_key,
        vapid_claims={"sub": s.vapid_subject},
        ttl=TTL,
        timeout=PUSH_TIMEOUT,
    )


@dataclass
class Result:
    sent: int = 0
    failed: int = 0
    removed: int = 0


def send_to_person(session: Session, person: Person, payload: Payload, now: datetime) -> Result:
    """Invia a tutti i dispositivi della persona; 404/410 eliminano la subscription."""
    from pywebpush import WebPushException

    result = Result()
    if not enabled():
        log.warning("Chiavi VAPID mancanti: notifica per %s non inviata", person.name)
        return result
    data = payload.to_json()
    stamp = now.replace(tzinfo=None)
    for sub in session.scalars(select(PushSubscription).where(PushSubscription.person_id == person.id)).all():
        try:
            _webpush(sub, data)
        except WebPushException as exc:
            status = getattr(exc.response, "status_code", None)
            if status in (404, 410):
                session.delete(sub)
                result.removed += 1
            else:
                sub.failing_since = sub.failing_since or stamp
                result.failed += 1
                log.warning("Push fallita per %s (%s): %s", person.name, status, exc.message)
        except Exception as exc:  # rete, timeout, chiave sbagliata
            sub.failing_since = sub.failing_since or stamp
            result.failed += 1
            log.warning("Push fallita per %s: %r", person.name, exc)
        else:
            sub.last_ok_at = stamp
            sub.failing_since = None
            result.sent += 1
    session.commit()
    return result


def claim(session: Session, person: Person, kind: str, key: str) -> bool:
    """Registra l'invio prima di farlo: True se non era già stato fatto (deduplica).

    I tipi deduplicati (lead, evening, gap) partono solo dallo scheduler, che gira un'istanza alla
    volta: basta controllare prima di scrivere; il vincolo unico resta come rete di sicurezza.
    """
    if already_sent(session, person, kind, key):
        return False
    session.add(NotificationLog(person_id=person.id, kind=kind, task_key=key[:80]))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return False
    return True


def already_sent(session: Session, person: Person, kind: str, key: str) -> bool:
    return session.scalar(select(NotificationLog.id).where(
        NotificationLog.person_id == person.id, NotificationLog.kind == kind, NotificationLog.task_key == key[:80]
    )) is not None


def has_subscription(session: Session, person: Person) -> bool:
    return session.scalar(select(PushSubscription.id).where(PushSubscription.person_id == person.id)) is not None
