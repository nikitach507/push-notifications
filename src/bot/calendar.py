"""Inline calendar and time picker for date selection."""

import calendar
from datetime import date, timedelta

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from src.utils.helpers import now_local

MONTH_NAMES = [
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
]
MONTH_NAMES_GEN = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]
WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
WEEKDAYS_FULL = [
    "понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье",
]

IGNORE = "calendar:ignore"
MINUTE_STEPS = (0, 15, 30, 45)


def _ignore(text: str = " ") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=IGNORE)


def _day_cb(d: date) -> str:
    return f"calendar:day:{d.year}:{d.month}:{d.day}"


def format_day_title(d: date) -> str:
    """E.g. "пятница, 12 декабря 2026"."""
    return f"{WEEKDAYS_FULL[d.weekday()]}, {d.day} {MONTH_NAMES_GEN[d.month - 1]} {d.year}"


def calendar_prompt(title: str) -> str:
    """Message text shown above the calendar."""
    today = now_local().date()
    return f"{title}\n\nСегодня: <b>{format_day_title(today)}</b>"


def is_before_current_month(year: int, month: int) -> bool:
    today = now_local().date()
    return (year, month) < (today.year, today.month)


def get_calendar_keyboard(year: int, month: int) -> InlineKeyboardMarkup:
    """Calendar for one month: today is highlighted, past days are not clickable."""
    today = now_local().date()
    keyboard: list[list[InlineKeyboardButton]] = []

    # Navigation: ◀️ Месяц Год ▶️ (no way back past the current month)
    prev_year, prev_month = (year - 1, 12) if month == 1 else (year, month - 1)
    next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
    on_current_month = (year, month) == (today.year, today.month)
    keyboard.append([
        _ignore() if on_current_month else InlineKeyboardButton(
            text="◀️", callback_data=f"calendar:nav:{prev_year}:{prev_month}"
        ),
        _ignore(f"{MONTH_NAMES[month - 1]} {year}"),
        InlineKeyboardButton(text="▶️", callback_data=f"calendar:nav:{next_year}:{next_month}"),
    ])

    keyboard.append([_ignore(day) for day in WEEKDAYS])

    for week in calendar.monthcalendar(year, month):
        row = []
        for day in week:
            if day == 0:
                row.append(_ignore())
                continue
            d = date(year, month, day)
            if d < today:
                row.append(_ignore("·"))
            elif d == today:
                row.append(InlineKeyboardButton(
                    text=f"[{day}]", callback_data=_day_cb(d), style="primary"
                ))
            else:
                row.append(InlineKeyboardButton(text=str(day), callback_data=_day_cb(d)))
        keyboard.append(row)

    keyboard.append([
        InlineKeyboardButton(text="Сегодня", callback_data=_day_cb(today)),
        InlineKeyboardButton(text="Завтра", callback_data=_day_cb(today + timedelta(days=1))),
        InlineKeyboardButton(text="+неделя", callback_data=_day_cb(today + timedelta(days=7))),
    ])
    keyboard.append([
        InlineKeyboardButton(text="❌ Отмена", callback_data="calendar:cancel", style="danger")
    ])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def _back_row(d: date) -> list[InlineKeyboardButton]:
    return [
        InlineKeyboardButton(text="◀️ К календарю", callback_data=f"calendar:nav:{d.year}:{d.month}"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="calendar:cancel", style="danger"),
    ]


def time_prompt(d: date) -> str:
    """Message text shown above the hour/minute pickers."""
    return (
        f"📅 <b>{format_day_title(d)}</b>\n\n"
        "⏰ Выберите час или просто напишите время, например <code>14:45</code>"
    )


def get_hours_keyboard(d: date) -> InlineKeyboardMarkup:
    """Hour picker (4 x 6). Hours that already passed today are not clickable."""
    now = now_local()
    keyboard = []
    for start in range(0, 24, 4):
        row = []
        for hour in range(start, start + 4):
            if d == now.date() and hour < now.hour:
                row.append(_ignore("·"))
            else:
                row.append(InlineKeyboardButton(
                    text=f"{hour:02d}:00",
                    callback_data=f"calendar:hour:{d.year}:{d.month}:{d.day}:{hour}",
                ))
        keyboard.append(row)
    keyboard.append(_back_row(d))
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_minutes_keyboard(d: date, hour: int) -> InlineKeyboardMarkup:
    """Minute picker for the chosen hour: :00 :15 :30 :45."""
    now = now_local()
    row = []
    for minute in MINUTE_STEPS:
        if d == now.date() and (hour, minute) <= (now.hour, now.minute):
            row.append(_ignore("·"))
        else:
            row.append(InlineKeyboardButton(
                text=f"{hour:02d}:{minute:02d}",
                callback_data=f"calendar:time:{d.year}:{d.month}:{d.day}:{hour}:{minute}",
            ))
    return InlineKeyboardMarkup(inline_keyboard=[
        row,
        [InlineKeyboardButton(text="◀️ Другой час", callback_data=_day_cb(d))],
        _back_row(d),
    ])
