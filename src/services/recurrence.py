"""Recurring events.

A series is a chain of Event rows. Only the latest occurrence carries
`recurrence`; when it occurs (or is finished early) the next occurrence is
created with the same title, description and reminder offsets, and the
recurrence moves to it. The old row becomes a normal one-off event, so it
can be snoozed, marked done or archived without affecting the series.
"""

import calendar
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.models import Event, EventStatus, Reminder
from src.utils.helpers import DAY, now_local, to_local

DAILY = "daily"
WEEKLY = "weekly"
MONTHLY = "monthly"
YEARLY = "yearly"
RECURRENCES = (DAILY, WEEKLY, MONTHLY, YEARLY)

_WEEKDAYS_ACC = [
    "понедельник", "вторник", "среду", "четверг", "пятницу", "субботу", "воскресенье",
]

# Reminders at least this far ahead make no sense for the given period
# (they would land before the previous occurrence)
MAX_OFFSET = {
    DAILY: DAY - 1,
    WEEKLY: 7 * DAY - 1,
    MONTHLY: 28 * DAY - 1,
    YEARLY: None,
}


def make_recurrence(kind: str, event_date: datetime) -> str:
    """Value stored in Event.recurrence.

    For monthly events on the 29th-31st the intended day is kept
    ("monthly:31"), so 31.01 -> 28.02 -> 31.03 does not drift to the 28th.
    """
    if kind not in RECURRENCES:
        raise ValueError(f"Unknown recurrence: {kind}")
    day = to_local(event_date).day
    if kind == MONTHLY and day > 28:
        return f"{MONTHLY}:{day}"
    return kind


def recurrence_kind(recurrence: str | None) -> str | None:
    """"monthly:31" -> "monthly"."""
    return recurrence.split(":")[0] if recurrence else None


def recurrence_label(recurrence: str | None, event_date: datetime | None = None) -> str:
    """Human-readable recurrence, e.g. "каждую неделю (в пятницу)"."""
    kind = recurrence_kind(recurrence)
    if kind is None:
        return "не повторяется"
    if event_date is None:
        return {
            DAILY: "каждый день",
            WEEKLY: "каждую неделю",
            MONTHLY: "каждый месяц",
            YEARLY: "каждый год",
        }[kind]
    d = to_local(event_date)
    day = int(recurrence.split(":")[1]) if ":" in recurrence else d.day
    return {
        DAILY: "каждый день",
        WEEKLY: f"каждую неделю (в {_WEEKDAYS_ACC[d.weekday()]})",
        MONTHLY: f"каждый месяц ({day}-го)",
        YEARLY: f"каждый год ({d.strftime('%d.%m')})",
    }[kind]


def _add_months(dt: datetime, months: int, day: int) -> datetime:
    """The given day N months later, clamped to the month length."""
    month_index = dt.month - 1 + months
    year, month = dt.year + month_index // 12, month_index % 12 + 1
    return dt.replace(year=year, month=month, day=min(day, calendar.monthrange(year, month)[1]))


def next_date(dt: datetime, recurrence: str) -> datetime:
    """The next occurrence after dt, keeping the local wall-clock time."""
    kind = recurrence_kind(recurrence)
    local = to_local(dt)
    naive = local.replace(tzinfo=None)
    if kind == DAILY:
        naive += timedelta(days=1)
    elif kind == WEEKLY:
        naive += timedelta(days=7)
    elif kind == MONTHLY:
        day = int(recurrence.split(":")[1]) if ":" in recurrence else naive.day
        naive = _add_months(naive, 1, day)
    elif kind == YEARLY:
        naive = _add_months(naive, 12, naive.day)
    else:
        raise ValueError(f"Unknown recurrence: {recurrence}")
    # Re-attach the timezone so 09:00 stays 09:00 across DST changes
    return naive.replace(tzinfo=local.tzinfo)


async def spawn_next_occurrence(session: AsyncSession, event: Event) -> Event | None:
    """Create the next occurrence of a recurring event and move the recurrence to it.

    Returns:
        The new event, or None if the event is not recurring.
    """
    recurrence = event.recurrence
    if recurrence is None:
        return None

    now = now_local()
    new_date = next_date(event.event_date, recurrence)
    while new_date <= now:  # skip occurrences that passed while the bot was down
        new_date = next_date(new_date, recurrence)

    result = await session.execute(select(Reminder).where(Reminder.event_id == event.id))
    offsets = {event.event_date - r.remind_at for r in result.scalars().all()}

    new_event = Event(
        user_id=event.user_id,
        title=event.title,
        description=event.description,
        event_date=new_date,
        status=EventStatus.ACTIVE,
        recurrence=recurrence,
    )
    session.add(new_event)
    await session.flush()
    for offset in offsets:
        if new_date - offset > now:
            session.add(Reminder(event_id=new_event.id, remind_at=new_date - offset))

    event.recurrence = None
    return new_event
