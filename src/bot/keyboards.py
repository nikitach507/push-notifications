"""Keyboard layouts for the bot."""

from datetime import datetime, timedelta

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from src.database.models import Event, EventStatus
from src.services.recurrence import DAILY, MONTHLY, WEEKLY, YEARLY, recurrence_label
from src.utils.helpers import DAY, HOUR, format_offset_short, now_local, to_local

# Reminder offsets offered as buttons, in minutes before the event
REMINDER_OFFSETS = [
    15, 30, 1 * HOUR, 2 * HOUR,
    3 * HOUR, 5 * HOUR, 9 * HOUR, 12 * HOUR,
    1 * DAY, 2 * DAY, 3 * DAY, 4 * DAY,
    5 * DAY, 7 * DAY, 14 * DAY, 30 * DAY,
]

STATUS_ICONS = {
    EventStatus.ACTIVE: "⏳",
    EventStatus.DONE: "✅",
    EventStatus.FAILED: "❌",
    EventStatus.MISSED: "💤",
}
STATUS_NAMES = {
    EventStatus.ACTIVE: "активно",
    EventStatus.DONE: "выполнено",
    EventStatus.FAILED: "не выполнено",
    EventStatus.MISSED: "пропущено",
}

MENU_CREATE = "➕ Создать событие"
MENU_EVENTS = "📋 Мои события"
MENU_HELP = "❓ Помощь"


def _btn(text: str, data: str, style: str | None = None) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data, style=style)


def get_main_menu_keyboard() -> ReplyKeyboardMarkup:
    """Main menu keyboard."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=MENU_CREATE)],
            [KeyboardButton(text=MENU_EVENTS)],
            [KeyboardButton(text=MENU_HELP)],
        ],
        resize_keyboard=True,
    )


def get_recurrence_keyboard(event_date: datetime, back_cb: str | None = None) -> InlineKeyboardMarkup:
    """Recurrence choice for an event."""
    def opt(kind: str) -> InlineKeyboardButton:
        label = recurrence_label(kind, event_date)
        return _btn(label[0].upper() + label[1:], f"recur:{kind}")

    keyboard = [
        [_btn("Не повторять", "recur:none", "primary")],
        [opt(DAILY)],
        [opt(WEEKLY)],
        [opt(MONTHLY)],
        [opt(YEARLY)],
    ]
    if back_cb:
        keyboard.append([_btn("◀️ Назад", back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_reminder_periods_keyboard(
    event_date: datetime, selected: set[int], max_offset: int | None = None
) -> InlineKeyboardMarkup:
    """Reminder offsets picker.

    Only offsets that still lie in the future (and, for recurring events, are
    shorter than the repeat period) are shown. Selected offsets are marked
    with ✅ and pressing them again removes the reminder.
    """
    now = now_local()
    event_date = to_local(event_date)
    offsets = sorted(
        o for o in set(REMINDER_OFFSETS) | selected
        if event_date - timedelta(minutes=o) > now
        and (max_offset is None or o <= max_offset or o in selected)
    )

    buttons = []
    for offset in offsets:
        label = format_offset_short(offset)
        if offset in selected:
            buttons.append(_btn(f"✅{label}", f"reminder:toggle:{offset}", "success"))
        else:
            buttons.append(_btn(label, f"reminder:toggle:{offset}"))

    keyboard = [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
    keyboard.append([
        _btn("✏️ Своё", "reminder:custom"),
        _btn("✅ Готово", "reminder:done", "primary"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_reminder_action_keyboard(event_id: int) -> InlineKeyboardMarkup:
    """Buttons under an advance reminder ("через 2 часа ...")."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        _btn("✅ Выполнено", f"ev:done:{event_id}", "success"),
        _btn("👌 Ок", f"ev:ack:{event_id}"),
    ]])


def get_due_keyboard(event_id: int) -> InlineKeyboardMarkup:
    """Buttons under the "time has come" message."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            _btn("✅ Выполнено", f"ev:done:{event_id}", "success"),
            _btn("❌ Не выполнено", f"ev:fail:{event_id}", "danger"),
        ],
        [
            _btn("⏰ +15м", f"ev:snooze:{event_id}:15"),
            _btn("+1ч", f"ev:snooze:{event_id}:60"),
            _btn("Завтра", f"ev:snooze:{event_id}:tomorrow"),
        ],
    ])


def _event_button_text(event: Event) -> str:
    date_text = to_local(event.event_date).strftime("%d.%m %H:%M")
    title = event.title if len(event.title) <= 40 else event.title[:39] + "…"
    if event.status == EventStatus.ACTIVE:
        return f"{'🔁 ' if event.recurrence else ''}{date_text} · {title}"
    return f"{STATUS_ICONS.get(event.status, '')} {date_text} · {title}"


def get_events_list_keyboard(events: list[Event], archived_count: int) -> InlineKeyboardMarkup:
    """List of active events as buttons plus an archive button."""
    keyboard = [[_btn(_event_button_text(e), f"event:view:{e.id}")] for e in events]
    keyboard.append([_btn(f"🗂 Архив ({archived_count})", "events:archive")])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_archive_keyboard(events: list[Event]) -> InlineKeyboardMarkup:
    """Archived events as buttons."""
    keyboard = [[_btn(_event_button_text(e), f"event:view:{e.id}")] for e in events]
    if events:
        keyboard.append([_btn("🧹 Очистить архив", "events:archive_clear", "danger")])
    keyboard.append([_btn("◀️ Назад", "events:list")])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_event_actions_keyboard(event: Event) -> InlineKeyboardMarkup:
    """Actions on the event details screen."""
    keyboard = []
    if event.status == EventStatus.ACTIVE:
        keyboard.append([_btn("✅ Выполнено", f"event:done:{event.id}", "success")])
        keyboard.append([_btn("📝 Редактировать", f"event:edit:{event.id}")])
        back = "events:list"
    else:
        keyboard.append([_btn("↩️ Перенести на новую дату", f"edit:date:{event.id}")])
        back = "events:archive"
    keyboard.append([_btn("🗑 Удалить", f"event:delete:{event.id}", "danger")])
    keyboard.append([_btn("◀️ Назад", back)])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_confirm_delete_keyboard(event_id: int) -> InlineKeyboardMarkup:
    """Confirmation keyboard for event deletion."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        _btn("✅ Да, удалить", f"event:confirm_delete:{event_id}", "danger"),
        _btn("❌ Отмена", f"event:view:{event_id}"),
    ]])


def get_edit_field_keyboard(event_id: int) -> InlineKeyboardMarkup:
    """Edit field selection keyboard."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [_btn("📝 Название", f"edit:title:{event_id}")],
        [_btn("📄 Описание", f"edit:description:{event_id}")],
        [_btn("📅 Дата и время", f"edit:date:{event_id}")],
        [_btn("🔔 Напоминания", f"edit:reminders:{event_id}")],
        [_btn("🔁 Повтор", f"edit:recurrence:{event_id}")],
        [_btn("◀️ Назад", f"event:view:{event_id}")],
    ])
