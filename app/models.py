import secrets
from datetime import date as Day, datetime, time as TimeOfDay
from enum import StrEnum

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Text, Time, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class PersonKind(StrEnum):
    child = "child"
    adult = "adult"


class Role(StrEnum):
    admin = "admin"
    helper = "helper"
    none = "none"


class ActivityKind(StrEnum):
    school = "school"
    sport = "sport"
    meal = "meal"
    afternoon = "afternoon"
    medical = "medical"
    other = "other"


# Attività il cui luogo si decide giorno per giorno (a casa, dai nonni…)
VARIABLE_PLACE_KINDS = {ActivityKind.meal, ActivityKind.afternoon}


class TaskType(StrEnum):
    dropoff = "dropoff"
    pickup = "pickup"
    meal = "meal"
    stay = "stay"
    accompany = "accompany"


class OverrideKind(StrEnum):
    """Imprevisti di una data: annullato, oppure orario cambiato / nota."""
    cancel = "cancel"
    time_change = "time_change"


class ClosureScope(StrEnum):
    all = "all"
    school_only = "school_only"


class NotificationKind(StrEnum):
    evening = "evening"
    lead = "lead"
    change = "change"
    gap = "gap"
    week = "week"


def new_token() -> str:
    return secrets.token_urlsafe(32)


class Person(Base):
    __tablename__ = "person"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    short_label: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(10), default=PersonKind.adult)
    color_hex: Mapped[str] = mapped_column(String(7), default="#55595F")
    emoji: Mapped[str | None] = mapped_column(String(8))
    phone: Mapped[str | None] = mapped_column(String(30))
    role: Mapped[str] = mapped_column(String(10), default=Role.none)
    email: Mapped[str | None] = mapped_column(String(200), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(200))
    access_token: Mapped[str] = mapped_column(String(64), unique=True, default=new_token)
    notify_lead_minutes: Mapped[int] = mapped_column(Integer, default=30)
    notify_evening_time: Mapped[TimeOfDay] = mapped_column(Time, default=TimeOfDay(20, 0))
    home_place_id: Mapped[int | None] = mapped_column(ForeignKey("place.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Place(Base):
    __tablename__ = "place"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    address: Mapped[str] = mapped_column(String(250), default="")
    maps_url: Mapped[str | None] = mapped_column(String(500))
    notes: Mapped[str | None] = mapped_column(Text)


class Activity(Base):
    __tablename__ = "activity"

    id: Mapped[int] = mapped_column(primary_key=True)
    child_id: Mapped[int] = mapped_column(ForeignKey("person.id"))
    title: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(12), default=ActivityKind.other)
    place_id: Mapped[int | None] = mapped_column(ForeignKey("place.id"))
    rrule: Mapped[str] = mapped_column(String(250))
    dtstart_date: Mapped[Day] = mapped_column(Date)
    until_date: Mapped[Day | None] = mapped_column(Date)
    start_time: Mapped[TimeOfDay] = mapped_column(Time)
    end_time: Mapped[TimeOfDay] = mapped_column(Time)
    notes: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Versione precedente della stessa attività (modifiche "da una data in poi")
    previous_id: Mapped[int | None] = mapped_column(ForeignKey("activity.id", ondelete="SET NULL"))


class TaskTemplate(Base):
    __tablename__ = "task_template"

    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("activity.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(12))
    time: Mapped[TimeOfDay] = mapped_column(Time)
    until_time: Mapped[TimeOfDay | None] = mapped_column(Time)
    what_to_bring: Mapped[str | None] = mapped_column(String(250))
    place_override_id: Mapped[int | None] = mapped_column(ForeignKey("place.id"))
    # Solo per i ritiri: dove portare il bambino dopo (None = a casa sua)
    then_place_id: Mapped[int | None] = mapped_column(ForeignKey("place.id"))


class Assignment(Base):
    """Chi fa un compito in una data: si decide settimana per settimana."""

    __tablename__ = "assignment"
    __table_args__ = (UniqueConstraint("task_template_id", "date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    task_template_id: Mapped[int] = mapped_column(ForeignKey("task_template.id", ondelete="CASCADE"))
    date: Mapped[Day] = mapped_column(Date)
    assignee_id: Mapped[int | None] = mapped_column(ForeignKey("person.id"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("person.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class ActivityDay(Base):
    """Dove si fa un'attività a luogo variabile (pranzo, pomeriggio) in una data, oppure mensa."""

    __tablename__ = "activity_day"
    __table_args__ = (UniqueConstraint("activity_id", "date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("activity.id", ondelete="CASCADE"))
    date: Mapped[Day] = mapped_column(Date)
    place_id: Mapped[int | None] = mapped_column(ForeignKey("place.id"))
    canteen: Mapped[bool] = mapped_column(Boolean, default=False)  # solo pranzo: mangia a scuola


class WeekPlan(Base):
    """Settimana pubblicata: prima di allora le assegnazioni sono una bozza visibile solo ai genitori."""

    __tablename__ = "week_plan"

    week_start: Mapped[Day] = mapped_column(Date, primary_key=True)  # lunedì
    published_at: Mapped[datetime] = mapped_column(DateTime)
    published_by: Mapped[int | None] = mapped_column(ForeignKey("person.id"))


class Override(Base):
    __tablename__ = "override"
    __table_args__ = (UniqueConstraint("task_template_id", "date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    task_template_id: Mapped[int] = mapped_column(ForeignKey("task_template.id", ondelete="CASCADE"))
    date: Mapped[Day] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(12))
    new_time: Mapped[TimeOfDay | None] = mapped_column(Time)
    new_until_time: Mapped[TimeOfDay | None] = mapped_column(Time)  # fine diversa solo per quella data
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("person.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class OneOffEvent(Base):
    __tablename__ = "one_off_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    child_id: Mapped[int] = mapped_column(ForeignKey("person.id"))
    title: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(12), default=ActivityKind.other)
    place_id: Mapped[int | None] = mapped_column(ForeignKey("place.id"))
    date: Mapped[Day] = mapped_column(Date)
    start_time: Mapped[TimeOfDay] = mapped_column(Time)
    end_time: Mapped[TimeOfDay | None] = mapped_column(Time)
    notes: Mapped[str | None] = mapped_column(Text)


class OneOffTask(Base):
    __tablename__ = "one_off_task"

    id: Mapped[int] = mapped_column(primary_key=True)
    one_off_event_id: Mapped[int] = mapped_column(ForeignKey("one_off_event.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(12))
    time: Mapped[TimeOfDay] = mapped_column(Time)
    until_time: Mapped[TimeOfDay | None] = mapped_column(Time)
    assignee_id: Mapped[int | None] = mapped_column(ForeignKey("person.id"))
    what_to_bring: Mapped[str | None] = mapped_column(String(250))
    then_place_id: Mapped[int | None] = mapped_column(ForeignKey("place.id"))


class Closure(Base):
    __tablename__ = "closure"

    id: Mapped[int] = mapped_column(primary_key=True)
    date_from: Mapped[Day] = mapped_column(Date)
    date_to: Mapped[Day] = mapped_column(Date)  # incluso
    label: Mapped[str] = mapped_column(String(120))
    scope: Mapped[str] = mapped_column(String(12), default=ClosureScope.school_only)
    child_id: Mapped[int | None] = mapped_column(ForeignKey("person.id"))


class PushSubscription(Base):
    __tablename__ = "push_subscription"

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"))
    endpoint: Mapped[str] = mapped_column(String(1000), unique=True)
    p256dh: Mapped[str] = mapped_column(String(200))
    auth: Mapped[str] = mapped_column(String(100))
    user_agent: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime)
    failing_since: Mapped[datetime | None] = mapped_column(DateTime)


class NotificationLog(Base):
    __tablename__ = "notification_log"
    __table_args__ = (UniqueConstraint("person_id", "kind", "task_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("person.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(10))
    task_key: Mapped[str] = mapped_column(String(80))
    sent_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
