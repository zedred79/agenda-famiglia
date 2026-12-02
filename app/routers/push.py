"""Registrazione delle subscription Web Push."""

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session
from app.deps import token_person
from app.models import Person, PushSubscription

router = APIRouter()


class Keys(BaseModel):
    p256dh: str
    auth: str


class SubscriptionIn(BaseModel):
    endpoint: str
    keys: Keys


class Unsubscribe(BaseModel):
    endpoint: str


@router.get("/push/vapid-public-key")
def vapid_public_key():
    return {"key": get_settings().vapid_public_key}


@router.post("/p/{token}/push/subscribe", status_code=201)
def subscribe(body: SubscriptionIn, request: Request, me: Person = Depends(token_person),
              session: Session = Depends(get_session)):
    sub = session.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if sub is None:
        sub = PushSubscription(endpoint=body.endpoint)
        session.add(sub)
    sub.person_id = me.id
    sub.p256dh = body.keys.p256dh
    sub.auth = body.keys.auth
    sub.user_agent = (request.headers.get("user-agent") or "")[:300]
    sub.failing_since = None
    session.commit()
    return {"ok": True}


@router.delete("/p/{token}/push/subscribe", status_code=204)
def unsubscribe(body: Unsubscribe, me: Person = Depends(token_person), session: Session = Depends(get_session)):
    sub = session.scalar(
        select(PushSubscription).where(PushSubscription.endpoint == body.endpoint,
                                       PushSubscription.person_id == me.id)
    )
    if sub is not None:
        session.delete(sub)
        session.commit()
    return Response(status_code=204)
