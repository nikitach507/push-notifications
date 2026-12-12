"""Helper utilities for the bot."""

import re
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Prague")

MINUTE = 1
HOUR = 60
DAY = 24 * HOUR
WEEK = 7 * DAY


def now_local() -> datetime:
    """Current time in the bot's timezone."""
    return datetime.now(TZ)


def to_local(dt: datetime) -> datetime:
    """Convert a datetime to the bot's timezone (naive values are treated as UTC)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
    return dt.astimezone(TZ)


def plural(n: int, one: str, few: str, many: str) -> str:
    """Pick the Russian plural form for n (1 день, 2 дня, 5 дней)."""
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def format_datetime(dt: datetime) -> str:
    """Format datetime for display, e.g. 12.12.2026 14:30."""
    return to_local(dt).strftime("%d.%m.%Y %H:%M")


def format_offset_short(minutes: int) -> str:
    """Short label for a reminder offset: 15м, 3ч, 2д."""
    if minutes % DAY == 0:
        return f"{minutes // DAY}д"
    if minutes % HOUR == 0:
        return f"{minutes // HOUR}ч"
    if minutes > HOUR:
        return f"{minutes // HOUR}ч{minutes % HOUR}м"
    return f"{minutes}м"


def format_offset(minutes: int) -> str:
    """Human-readable reminder offset: 15 минут, 3 часа, 2 дня."""
    if minutes % DAY == 0:
        d = minutes // DAY
        return f"{d} {plural(d, 'день', 'дня', 'дней')}"
    if minutes % HOUR == 0:
        h = minutes // HOUR
        return f"{h} {plural(h, 'час', 'часа', 'часов')}"
    if minutes > HOUR:
        h, m = divmod(minutes, HOUR)
        return f"{h} ч {m} мин"
    return f"{minutes} {plural(minutes, 'минуту', 'минуты', 'минут')}"


def parse_time_input(text: str) -> tuple[int, int] | None:
    """Parse a time typed by the user.

    Accepts 14:45, 14.45, 14 45, 1445, 945, 9 (whole hour).

    Returns:
        (hour, minute) or None if the text is not a valid time.
    """
    text = text.strip()
    match = re.fullmatch(r"(\d{1,2})[:.\s-](\d{2})", text) or re.fullmatch(
        r"(\d{1,2})(\d{2})", text
    )
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
    elif re.fullmatch(r"\d{1,2}", text):
        hour, minute = int(text), 0
    else:
        return None
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


_OFFSET_UNITS = [
    (r"м|мин|минут[аы]?|m|min", MINUTE),
    (r"ч|час|часа|часов|h", HOUR),
    (r"д|дн|день|дня|дней|d", DAY),
    (r"н|нед|неделя|недели|недель|w", WEEK),
]


def parse_offset_input(text: str) -> int | None:
    """Parse a custom reminder offset like 45м, 6ч, 10 дней, 2н.

    Returns:
        Offset in minutes, or None if the text cannot be parsed.
    """
    text = text.strip().lower()
    for units, factor in _OFFSET_UNITS:
        match = re.fullmatch(rf"(\d{{1,4}})\s*({units})\.?", text)
        if match:
            value = int(match.group(1)) * factor
            return value if value > 0 else None
    return None


def format_time_remaining(event_date: datetime) -> str:
    """Format time remaining until event, e.g. "Осталось 2 часа"."""
    diff = to_local(event_date) - now_local()
    total_minutes = int(diff.total_seconds() // 60)

    if total_minutes < 0:
        return "Событие прошло"
    if diff.days > 0:
        return f"Осталось {diff.days} {plural(diff.days, 'день', 'дня', 'дней')}"
    hours = total_minutes // 60
    if hours > 0:
        return f"Осталось {hours} {plural(hours, 'час', 'часа', 'часов')}"
    if total_minutes > 0:
        return f"Осталось {total_minutes} {plural(total_minutes, 'минута', 'минуты', 'минут')}"
    return "Событие наступает прямо сейчас"
