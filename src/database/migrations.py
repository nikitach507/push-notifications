"""Lightweight schema migrations run on startup.

`Base.metadata.create_all` creates missing tables but never adds columns to
existing ones, so new Event columns are added here.
"""

import logging

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger(__name__)

_EVENT_COLUMNS = {
    "status": "VARCHAR(20) NOT NULL DEFAULT 'active'",
    "completed_at": "TIMESTAMP WITH TIME ZONE",
    "due_notified_at": "TIMESTAMP WITH TIME ZONE",
    "nudge_sent_at": "TIMESTAMP WITH TIME ZONE",
    "recurrence": "VARCHAR(20)",
}


async def run_migrations(engine: AsyncEngine) -> None:
    """Add missing Event columns and archive events that already passed."""
    async with engine.begin() as conn:
        existing = await conn.run_sync(
            lambda sync_conn: {c["name"] for c in inspect(sync_conn).get_columns("events")}
        )
        missing = [name for name in _EVENT_COLUMNS if name not in existing]
        if not missing:
            return

        for name in missing:
            logger.info("Migration: adding events.%s", name)
            await conn.execute(text(f"ALTER TABLE events ADD COLUMN {name} {_EVENT_COLUMNS[name]}"))

        if "status" in missing:
            # Events that were already in the past before this feature existed would
            # otherwise all get a "time has come" message at once. Move them to the
            # archive as missed instead.
            result = await conn.execute(
                text(
                    "UPDATE events SET status = 'missed', completed_at = CURRENT_TIMESTAMP, "
                    "due_notified_at = CURRENT_TIMESTAMP, nudge_sent_at = CURRENT_TIMESTAMP "
                    "WHERE event_date <= CURRENT_TIMESTAMP"
                )
            )
            logger.info("Migration: archived %s past events as missed", result.rowcount)
