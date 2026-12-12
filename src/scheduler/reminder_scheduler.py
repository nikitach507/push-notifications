"""Reminder scheduler for sending notifications."""

import logging
from datetime import timedelta
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from src.bot.keyboards import get_due_keyboard, get_reminder_action_keyboard
from src.database.database import db_manager
from src.database.models import Event, EventStatus, Reminder
from src.services.recurrence import recurrence_label, spawn_next_occurrence
from src.utils.helpers import format_datetime, format_time_remaining, now_local

logger = logging.getLogger(__name__)

# Follow-up message if the user did not react to the "time has come" message
NUDGE_AFTER = timedelta(hours=2)
# Mark the event as missed if there is still no reaction this long after the nudge
MISSED_AFTER_NUDGE = timedelta(hours=22)
# Archived events are deleted after this period
ARCHIVE_RETENTION = timedelta(days=30)


def _event_body(event: Event) -> str:
    text = f"📝 <b>{escape(event.title)}</b>\n📅 {format_datetime(event.event_date)}"
    if event.description:
        text += f"\n📄 {escape(event.description)}"
    return text


class ReminderScheduler:
    """Sends reminders and keeps event statuses up to date."""

    def __init__(self, bot: Bot) -> None:
        self.bot = bot
        self.scheduler = AsyncIOScheduler()

    async def tick(self) -> None:
        """Run all periodic steps; one failing step does not block the others."""
        for step in (
            self.send_advance_reminders,
            self.send_due_notifications,
            self.send_nudges,
            self.mark_missed,
            self.cleanup_archive,
        ):
            try:
                await step()
            except Exception:
                logger.exception("Scheduler step %s failed", step.__name__)

    async def _send(self, chat_id: int, text: str, markup) -> bool:
        try:
            await self.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML", reply_markup=markup)
            return True
        except TelegramForbiddenError:
            logger.warning("User %s blocked the bot", chat_id)
            return True  # do not retry forever
        except Exception:
            logger.exception("Failed to send message to %s", chat_id)
            return False

    async def send_advance_reminders(self) -> None:
        """Reminders N minutes/hours/days before the event."""
        now = now_local()
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(Reminder)
                .where(Reminder.is_sent == False, Reminder.remind_at <= now)  # noqa: E712
                .options(selectinload(Reminder.event).selectinload(Event.user))
            )
            for reminder in result.scalars().all():
                event = reminder.event
                # Not relevant any more: the event is archived or already started
                # (e.g. the bot was asleep); the "time has come" message covers it.
                if event.status != EventStatus.ACTIVE or event.event_date <= now:
                    reminder.is_sent = True
                    continue

                text = f"🔔 <b>Напоминание!</b> {format_time_remaining(event.event_date)}\n\n{_event_body(event)}"
                if await self._send(event.user.telegram_id, text, get_reminder_action_keyboard(event.id)):
                    reminder.is_sent = True
                    logger.info("Sent reminder %s for event %s", reminder.id, event.id)

    async def send_due_notifications(self) -> None:
        """Message at the moment of the event."""
        now = now_local()
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(Event)
                .where(
                    Event.status == EventStatus.ACTIVE,
                    Event.due_notified_at.is_(None),
                    Event.event_date <= now,
                )
                .options(selectinload(Event.user))
            )
            for event in result.scalars().all():
                text = f"⏰ <b>Время пришло!</b>\n\n{_event_body(event)}"
                # Continue the series right away, independent of the user's answer
                recurrence = event.recurrence
                next_event = await spawn_next_occurrence(session, event)
                if next_event:
                    text += (
                        f"\n\n🔁 {recurrence_label(recurrence, next_event.event_date).capitalize()}, "
                        f"следующее: {format_datetime(next_event.event_date)}"
                    )
                text += "\n\nКак прошло?"
                if await self._send(event.user.telegram_id, text, get_due_keyboard(event.id)):
                    event.due_notified_at = now
                    logger.info("Sent due notification for event %s", event.id)

    async def send_nudges(self) -> None:
        """One follow-up if the user ignored the "time has come" message."""
        now = now_local()
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(Event)
                .where(
                    Event.status == EventStatus.ACTIVE,
                    Event.nudge_sent_at.is_(None),
                    Event.due_notified_at <= now - NUDGE_AFTER,
                )
                .options(selectinload(Event.user))
            )
            for event in result.scalars().all():
                text = (
                    "👀 <b>Вы не отметили событие</b>\n\n"
                    f"{_event_body(event)}\n\n"
                    "Если не ответить, завтра оно уйдёт в архив как пропущенное."
                )
                if await self._send(event.user.telegram_id, text, get_due_keyboard(event.id)):
                    event.nudge_sent_at = now
                    logger.info("Sent nudge for event %s", event.id)

    async def mark_missed(self) -> None:
        """Archive events that were ignored even after the follow-up."""
        now = now_local()
        async with db_manager.get_session() as session:
            result = await session.execute(
                select(Event).where(
                    Event.status == EventStatus.ACTIVE,
                    Event.nudge_sent_at <= now - MISSED_AFTER_NUDGE,
                )
            )
            for event in result.scalars().all():
                event.status = EventStatus.MISSED
                event.completed_at = now
                logger.info("Event %s marked as missed", event.id)

    async def cleanup_archive(self) -> None:
        """Delete archived events older than ARCHIVE_RETENTION."""
        async with db_manager.get_session() as session:
            result = await session.execute(
                delete(Event).where(
                    Event.status.in_(EventStatus.ARCHIVED),
                    Event.completed_at <= now_local() - ARCHIVE_RETENTION,
                )
            )
            if result.rowcount:
                logger.info("Deleted %s old archived events", result.rowcount)

    def start(self) -> None:
        """Start the scheduler (runs every minute)."""
        self.scheduler.add_job(
            self.tick,
            trigger=IntervalTrigger(minutes=1),
            id="check_reminders",
            replace_existing=True,
        )
        self.scheduler.start()
        logger.info("Reminder scheduler started")

    def shutdown(self) -> None:
        """Shutdown the scheduler."""
        self.scheduler.shutdown()
        logger.info("Reminder scheduler stopped")
