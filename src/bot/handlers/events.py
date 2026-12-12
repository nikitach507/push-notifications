"""Event handlers for the bot."""

from datetime import date, datetime, timedelta
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.bot.calendar import (
    calendar_prompt,
    get_calendar_keyboard,
    get_hours_keyboard,
    get_minutes_keyboard,
    is_before_current_month,
    time_prompt,
)
from src.bot.keyboards import (
    MENU_CREATE,
    MENU_EVENTS,
    STATUS_ICONS,
    STATUS_NAMES,
    get_archive_keyboard,
    get_confirm_delete_keyboard,
    get_edit_field_keyboard,
    get_event_actions_keyboard,
    get_events_list_keyboard,
    get_main_menu_keyboard,
    get_recurrence_keyboard,
    get_reminder_periods_keyboard,
)
from src.database.database import db_manager
from src.database.models import Event, EventStatus, Reminder, User
from src.services.recurrence import (
    MAX_OFFSET,
    RECURRENCES,
    make_recurrence,
    recurrence_kind,
    recurrence_label,
    spawn_next_occurrence,
)
from src.utils.helpers import (
    TZ,
    format_datetime,
    format_offset,
    now_local,
    parse_offset_input,
    parse_time_input,
    to_local,
)

router = Router()

ARCHIVE_LIMIT = 30


class CreateEventStates(StatesGroup):
    """States for creating an event."""

    waiting_for_title = State()
    waiting_for_description = State()
    waiting_for_date = State()
    choosing_recurrence = State()
    selecting_reminders = State()
    waiting_for_custom_reminder = State()


class EditEventStates(StatesGroup):
    """States for editing an event."""

    waiting_for_title = State()
    waiting_for_description = State()
    waiting_for_date = State()
    choosing_recurrence = State()
    selecting_reminders = State()
    waiting_for_custom_reminder = State()


DATE_STATES = (CreateEventStates.waiting_for_date, EditEventStates.waiting_for_date)
REMINDER_STATES = (CreateEventStates.selecting_reminders, EditEventStates.selecting_reminders)
CUSTOM_REMINDER_STATES = (
    CreateEventStates.waiting_for_custom_reminder,
    EditEventStates.waiting_for_custom_reminder,
)


# --------------------------------------------------------------------------- #
# Database helpers
# --------------------------------------------------------------------------- #


async def get_or_create_user(session: AsyncSession, tg_user) -> User:
    """Return the DB user for a Telegram user, creating it if needed."""
    result = await session.execute(select(User).where(User.telegram_id == tg_user.id))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(
            telegram_id=tg_user.id,
            username=tg_user.username,
            first_name=tg_user.first_name,
            last_name=tg_user.last_name,
        )
        session.add(user)
        await session.flush()
    return user


async def get_user_event(session: AsyncSession, tg_user_id: int, event_id: int) -> Event | None:
    """Return the event only if it belongs to the given Telegram user."""
    result = await session.execute(
        select(Event)
        .join(User, Event.user_id == User.id)
        .where(Event.id == event_id, User.telegram_id == tg_user_id)
    )
    return result.scalar_one_or_none()


async def get_pending_reminders(session: AsyncSession, event_id: int) -> list[Reminder]:
    result = await session.execute(
        select(Reminder)
        .where(Reminder.event_id == event_id, Reminder.is_sent == False)  # noqa: E712
        .order_by(Reminder.remind_at)
    )
    return list(result.scalars().all())


def reminder_offset(event: Event, reminder: Reminder) -> int:
    """Minutes between a reminder and its event."""
    return round((event.event_date - reminder.remind_at).total_seconds() / 60)


async def get_selected_offsets(session: AsyncSession, event: Event) -> set[int]:
    return {reminder_offset(event, r) for r in await get_pending_reminders(session, event.id)}


async def archive_event(session: AsyncSession, event: Event, status: str) -> Event | None:
    """Move the event to the archive.

    Returns:
        The next occurrence if the event was recurring, otherwise None.
    """
    next_event = await spawn_next_occurrence(session, event)
    event.status = status
    event.completed_at = now_local()
    return next_event


def max_offset_for(event: Event) -> int | None:
    kind = recurrence_kind(event.recurrence)
    return MAX_OFFSET[kind] if kind else None


def reactivate(event: Event, new_date: datetime) -> None:
    """Move an event to a new date and make it active again."""
    event.event_date = new_date
    event.status = EventStatus.ACTIVE
    event.completed_at = None
    event.due_notified_at = None
    event.nudge_sent_at = None


# --------------------------------------------------------------------------- #
# Text builders
# --------------------------------------------------------------------------- #


def event_details_text(event: Event, reminders: list[Reminder]) -> str:
    text = f"📝 <b>{escape(event.title)}</b>\n\n📅 {format_datetime(event.event_date)}\n"
    if event.recurrence:
        text += f"🔁 {recurrence_label(event.recurrence, event.event_date).capitalize()}\n"
    if event.status != EventStatus.ACTIVE:
        text += f"{STATUS_ICONS[event.status]} Статус: {STATUS_NAMES[event.status]}\n"
    if event.description:
        text += f"📄 {escape(event.description)}\n"

    if event.status == EventStatus.ACTIVE:
        pending = [r for r in reminders if not r.is_sent]
        if pending:
            text += "\n🔔 <b>Напоминания:</b>\n"
            for r in pending:
                text += f"⏳ за {format_offset(reminder_offset(event, r))} — {format_datetime(r.remind_at)}\n"
        else:
            text += "\n🔔 Напоминаний нет (в момент события сообщение придёт в любом случае)"
    return text


def reminders_picker_text(event: Event, header: str, selected: set[int]) -> str:
    text = (
        f"{header}\n\n"
        f"📝 <b>{escape(event.title)}</b>\n"
        f"📅 {format_datetime(event.event_date)}\n"
        + (f"🔁 {recurrence_label(event.recurrence, event.event_date).capitalize()}\n" if event.recurrence else "")
        + "\n🔔 Когда напомнить? Можно выбрать несколько, повторное нажатие убирает.\n"
        "В момент события сообщение придёт в любом случае."
    )
    if selected:
        text += "\n\nВыбрано: " + ", ".join(f"за {format_offset(o)}" for o in sorted(selected))
    return text


async def safe_edit(callback: CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    """Edit the callback message, ignoring "message is not modified" errors."""
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except TelegramBadRequest as e:
        if "not modified" not in str(e):
            raise


# --------------------------------------------------------------------------- #
# Main menu (works from any state and cancels the current dialog)
# --------------------------------------------------------------------------- #


@router.message(F.text == MENU_CREATE)
async def start_create_event(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(CreateEventStates.waiting_for_title)
    await message.answer(
        "📝 <b>Создание события</b>\n\nВведите название события:",
        parse_mode="HTML",
    )


@router.message(F.text == MENU_EVENTS)
async def show_my_events(message: Message, state: FSMContext) -> None:
    await state.clear()
    text, markup = await build_events_list(message.from_user)
    await message.answer(text, parse_mode="HTML", reply_markup=markup)


# --------------------------------------------------------------------------- #
# Create: title and description
# --------------------------------------------------------------------------- #


@router.message(StateFilter(CreateEventStates.waiting_for_title), F.text)
async def process_event_title(message: Message, state: FSMContext) -> None:
    await state.update_data(title=message.text.strip())
    await state.set_state(CreateEventStates.waiting_for_description)
    await message.answer('📄 Введите описание события (или отправьте "-", чтобы пропустить):')


@router.message(StateFilter(CreateEventStates.waiting_for_description), F.text)
async def process_event_description(message: Message, state: FSMContext) -> None:
    description = None if message.text.strip() == "-" else message.text.strip()
    title = "📅 Выберите дату события:"
    await state.update_data(description=description, calendar_title=title)
    await state.set_state(CreateEventStates.waiting_for_date)

    now = now_local()
    await message.answer(
        calendar_prompt(title),
        parse_mode="HTML",
        reply_markup=get_calendar_keyboard(now.year, now.month),
    )


# --------------------------------------------------------------------------- #
# Calendar and time picker (shared by create and edit)
# --------------------------------------------------------------------------- #


@router.callback_query(F.data == "calendar:ignore")
async def calendar_ignore(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(StateFilter(*DATE_STATES), F.data.startswith("calendar:nav:"))
async def calendar_navigate(callback: CallbackQuery, state: FSMContext) -> None:
    _, _, year, month = callback.data.split(":")
    year, month = int(year), int(month)
    if is_before_current_month(year, month):
        await callback.answer("Прошедшие месяцы недоступны")
        return

    data = await state.get_data()
    await safe_edit(
        callback,
        calendar_prompt(data.get("calendar_title", "📅 Выберите дату:")),
        get_calendar_keyboard(year, month),
    )
    await callback.answer()


@router.callback_query(StateFilter(*DATE_STATES), F.data.startswith("calendar:day:"))
async def calendar_day_selected(callback: CallbackQuery, state: FSMContext) -> None:
    _, _, year, month, day = callback.data.split(":")
    selected = date(int(year), int(month), int(day))
    if selected < now_local().date():
        await callback.answer("Этот день уже прошёл", show_alert=True)
        return

    await state.update_data(selected_date=selected.isoformat())
    await safe_edit(callback, time_prompt(selected), get_hours_keyboard(selected))
    await callback.answer()


@router.callback_query(StateFilter(*DATE_STATES), F.data.startswith("calendar:hour:"))
async def calendar_hour_selected(callback: CallbackQuery, state: FSMContext) -> None:
    _, _, year, month, day, hour = callback.data.split(":")
    selected = date(int(year), int(month), int(day))
    await state.update_data(selected_date=selected.isoformat())
    await safe_edit(callback, time_prompt(selected), get_minutes_keyboard(selected, int(hour)))
    await callback.answer()


@router.callback_query(StateFilter(*DATE_STATES), F.data.startswith("calendar:time:"))
async def calendar_time_selected(callback: CallbackQuery, state: FSMContext) -> None:
    _, _, year, month, day, hour, minute = callback.data.split(":")
    event_date = datetime(int(year), int(month), int(day), int(hour), int(minute), tzinfo=TZ)

    result = await apply_event_date(state, callback.from_user, event_date)
    if isinstance(result, str):
        await callback.answer(result, show_alert=True)
        return
    await safe_edit(callback, *result)
    await callback.answer()


@router.message(StateFilter(*DATE_STATES), F.text)
async def typed_time(message: Message, state: FSMContext) -> None:
    """The user typed a time (e.g. 14:45) instead of pressing a button."""
    data = await state.get_data()
    if "selected_date" not in data:
        await message.answer("Сначала выберите день в календаре выше 👆")
        return

    parsed = parse_time_input(message.text)
    if parsed is None:
        await message.answer(
            "Не понял время 🤔 Напишите, например, <code>14:45</code> или <code>9:30</code>",
            parse_mode="HTML",
        )
        return

    selected = date.fromisoformat(data["selected_date"])
    event_date = datetime(selected.year, selected.month, selected.day, *parsed, tzinfo=TZ)
    result = await apply_event_date(state, message.from_user, event_date)
    if isinstance(result, str):
        await message.answer(result)
        return
    text, markup = result
    await message.answer(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(StateFilter(*DATE_STATES), F.data == "calendar:cancel")
async def calendar_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await safe_edit(callback, "❌ Действие отменено.")
    await callback.answer()


async def apply_event_date(
    state: FSMContext, tg_user, event_date: datetime
) -> tuple[str, InlineKeyboardMarkup] | str:
    """Save the chosen date for the event being created or edited.

    Returns:
        (text, keyboard) for the reminders picker, or an error message.
    """
    if event_date <= now_local():
        return "❌ Это время уже прошло, выберите другое"

    current_state = await state.get_state()
    data = await state.get_data()

    async with db_manager.get_session() as session:
        if current_state == CreateEventStates.waiting_for_date.state:
            user = await get_or_create_user(session, tg_user)
            event = Event(
                user_id=user.id,
                title=data["title"],
                description=data.get("description"),
                event_date=event_date,
                status=EventStatus.ACTIVE,
            )
            session.add(event)
            await session.flush()
            await state.update_data(event_id=event.id, picker_header="✅ <b>Событие создано!</b>")
            await state.set_state(CreateEventStates.choosing_recurrence)
            return (
                f"📝 <b>{escape(event.title)}</b>\n"
                f"📅 {format_datetime(event_date)}\n\n"
                "🔁 Повторять это событие?",
                get_recurrence_keyboard(event_date),
            )
        else:
            event = await get_user_event(session, tg_user.id, data["event_id"])
            if event is None:
                await state.clear()
                return "❌ Событие не найдено"

            # Keep the same offsets for the new date; drop those that would be in the past
            old_date = event.event_date
            now = now_local()
            for reminder in await get_pending_reminders(session, event.id):
                new_remind_at = event_date - (old_date - reminder.remind_at)
                if new_remind_at <= now:
                    await session.delete(reminder)
                else:
                    reminder.remind_at = new_remind_at
            reactivate(event, event_date)
            if event.recurrence:
                # e.g. weekly on Friday -> weekly on the new weekday
                event.recurrence = make_recurrence(recurrence_kind(event.recurrence), event_date)
            await session.flush()
            selected = await get_selected_offsets(session, event)
            header = "✅ <b>Дата обновлена!</b> Напоминания перенесены, можно поправить."
            await state.set_state(EditEventStates.selecting_reminders)

        await state.update_data(event_id=event.id, picker_header=header)
        text = reminders_picker_text(event, header, selected)
        markup = get_reminder_periods_keyboard(event.event_date, selected, max_offset_for(event))

    return text, markup


# --------------------------------------------------------------------------- #
# Recurrence (create: step after the time; edit: menu item)
# --------------------------------------------------------------------------- #


@router.callback_query(
    StateFilter(CreateEventStates.choosing_recurrence, EditEventStates.choosing_recurrence),
    F.data.startswith("recur:"),
)
async def recurrence_chosen(callback: CallbackQuery, state: FSMContext) -> None:
    kind = callback.data.split(":")[1]
    if kind != "none" and kind not in RECURRENCES:
        await callback.answer()
        return

    data = await state.get_data()
    async with db_manager.get_session() as session:
        event = await get_user_event(session, callback.from_user.id, data["event_id"])
        if event is None:
            await state.clear()
            await callback.answer("❌ Событие не найдено", show_alert=True)
            return
        event.recurrence = None if kind == "none" else make_recurrence(kind, event.event_date)

        # Drop reminders that are too far ahead for the new repeat period
        max_offset = max_offset_for(event)
        if max_offset is not None:
            for r in await get_pending_reminders(session, event.id):
                if reminder_offset(event, r) > max_offset:
                    await session.delete(r)

    if await state.get_state() == CreateEventStates.choosing_recurrence.state:
        await state.set_state(CreateEventStates.selecting_reminders)
        rendered = await render_picker(state, callback.from_user.id)
        if rendered:
            await safe_edit(callback, *rendered)
    else:
        await state.clear()
        view = await build_event_view(callback.from_user.id, data["event_id"])
        if view:
            await safe_edit(callback, "✅ Сохранено!\n\n" + view[0], view[1])
    await callback.answer()


# --------------------------------------------------------------------------- #
# Reminders picker (shared by create and edit)
# --------------------------------------------------------------------------- #


async def render_picker(state: FSMContext, tg_user_id: int) -> tuple[str, InlineKeyboardMarkup] | None:
    data = await state.get_data()
    async with db_manager.get_session() as session:
        event = await get_user_event(session, tg_user_id, data["event_id"])
        if event is None:
            return None
        selected = await get_selected_offsets(session, event)
        header = data.get("picker_header", "🔔 <b>Напоминания</b>")
        return (
            reminders_picker_text(event, header, selected),
            get_reminder_periods_keyboard(event.event_date, selected, max_offset_for(event)),
        )


async def toggle_reminder(tg_user_id: int, event_id: int, offset: int, only_add: bool = False) -> str | None:
    """Add or remove the reminder `offset` minutes before the event.

    Returns:
        An error message, or None on success.
    """
    async with db_manager.get_session() as session:
        event = await get_user_event(session, tg_user_id, event_id)
        if event is None:
            return "❌ Событие не найдено"

        existing = [
            r for r in await get_pending_reminders(session, event.id)
            if reminder_offset(event, r) == offset
        ]
        if existing:
            if not only_add:
                for r in existing:
                    await session.delete(r)
            return None

        remind_at = event.event_date - timedelta(minutes=offset)
        if remind_at <= now_local():
            return "❌ Это время уже прошло, выберите меньший интервал"
        session.add(Reminder(event_id=event.id, remind_at=remind_at))
    return None


@router.callback_query(StateFilter(*REMINDER_STATES), F.data.startswith("reminder:toggle:"))
async def reminder_toggle(callback: CallbackQuery, state: FSMContext) -> None:
    offset = int(callback.data.split(":")[-1])
    data = await state.get_data()
    error = await toggle_reminder(callback.from_user.id, data["event_id"], offset)
    if error:
        await callback.answer(error, show_alert=True)
        return

    rendered = await render_picker(state, callback.from_user.id)
    if rendered:
        await safe_edit(callback, *rendered)
    await callback.answer()


@router.callback_query(StateFilter(*REMINDER_STATES), F.data == "reminder:custom")
async def reminder_custom(callback: CallbackQuery, state: FSMContext) -> None:
    if await state.get_state() == CreateEventStates.selecting_reminders.state:
        await state.set_state(CreateEventStates.waiting_for_custom_reminder)
    else:
        await state.set_state(EditEventStates.waiting_for_custom_reminder)
    await safe_edit(
        callback,
        "✏️ Напишите, за сколько напомнить.\n\n"
        "Например: <code>45м</code>, <code>6ч</code>, <code>10д</code>, <code>2н</code>",
        InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="◀️ Назад", callback_data="reminder:back")
        ]]),
    )
    await callback.answer()


@router.callback_query(StateFilter(*CUSTOM_REMINDER_STATES), F.data == "reminder:back")
async def reminder_custom_back(callback: CallbackQuery, state: FSMContext) -> None:
    await back_to_picker_state(state)
    rendered = await render_picker(state, callback.from_user.id)
    if rendered:
        await safe_edit(callback, *rendered)
    await callback.answer()


async def back_to_picker_state(state: FSMContext) -> None:
    if await state.get_state() == CreateEventStates.waiting_for_custom_reminder.state:
        await state.set_state(CreateEventStates.selecting_reminders)
    else:
        await state.set_state(EditEventStates.selecting_reminders)


@router.message(StateFilter(*CUSTOM_REMINDER_STATES), F.text)
async def reminder_custom_input(message: Message, state: FSMContext) -> None:
    offset = parse_offset_input(message.text)
    if offset is None:
        await message.answer(
            "Не понял 🤔 Напишите, например, <code>45м</code>, <code>6ч</code> или <code>10д</code>",
            parse_mode="HTML",
        )
        return

    data = await state.get_data()
    error = await toggle_reminder(message.from_user.id, data["event_id"], offset, only_add=True)
    if error:
        await message.answer(error)
        return

    await back_to_picker_state(state)
    rendered = await render_picker(state, message.from_user.id)
    if rendered:
        await message.answer(rendered[0], parse_mode="HTML", reply_markup=rendered[1])


@router.callback_query(StateFilter(*REMINDER_STATES), F.data == "reminder:done")
async def reminder_done(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()
    async with db_manager.get_session() as session:
        event = await get_user_event(session, callback.from_user.id, data["event_id"])
        if event is None:
            await safe_edit(callback, "❌ Событие не найдено.")
            await callback.answer()
            return
        reminders = await get_pending_reminders(session, event.id)
        text = "✅ <b>Готово!</b>\n\n" + event_details_text(event, reminders)
    await safe_edit(callback, text)
    await callback.answer()


# --------------------------------------------------------------------------- #
# Events list, archive and details
# --------------------------------------------------------------------------- #


async def build_events_list(tg_user) -> tuple[str, InlineKeyboardMarkup]:
    async with db_manager.get_session() as session:
        user = await get_or_create_user(session, tg_user)
        result = await session.execute(
            select(Event)
            .where(Event.user_id == user.id, Event.status == EventStatus.ACTIVE)
            .order_by(Event.event_date)
        )
        events = list(result.scalars().all())
        archived_count = await session.scalar(
            select(func.count(Event.id)).where(
                Event.user_id == user.id, Event.status.in_(EventStatus.ARCHIVED)
            )
        )

    if events:
        text = "📋 <b>Ваши события</b>\n\nНажмите на событие, чтобы открыть его."
    else:
        text = f'📋 Активных событий нет.\n\nСоздайте новое кнопкой «{MENU_CREATE}».'
    return text, get_events_list_keyboard(events, archived_count or 0)


async def build_archive(tg_user) -> tuple[str, InlineKeyboardMarkup]:
    async with db_manager.get_session() as session:
        user = await get_or_create_user(session, tg_user)
        result = await session.execute(
            select(Event)
            .where(Event.user_id == user.id, Event.status.in_(EventStatus.ARCHIVED))
            .order_by(Event.event_date.desc())
            .limit(ARCHIVE_LIMIT)
        )
        events = list(result.scalars().all())

    if events:
        text = (
            "🗂 <b>Архив</b>\n\n"
            "✅ выполнено · ❌ не выполнено · 💤 пропущено\n"
            "Записи удаляются автоматически через 30 дней."
        )
    else:
        text = "🗂 Архив пуст."
    return text, get_archive_keyboard(events)


async def build_event_view(tg_user_id: int, event_id: int) -> tuple[str, InlineKeyboardMarkup] | None:
    async with db_manager.get_session() as session:
        event = await get_user_event(session, tg_user_id, event_id)
        if event is None:
            return None
        reminders = await get_pending_reminders(session, event.id)
        return event_details_text(event, reminders), get_event_actions_keyboard(event)


@router.callback_query(F.data == "events:list")
async def show_events_list(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await safe_edit(callback, *await build_events_list(callback.from_user))
    await callback.answer()


@router.callback_query(F.data == "events:archive")
async def show_archive(callback: CallbackQuery) -> None:
    await safe_edit(callback, *await build_archive(callback.from_user))
    await callback.answer()


@router.callback_query(F.data == "events:archive_clear")
async def clear_archive(callback: CallbackQuery) -> None:
    async with db_manager.get_session() as session:
        user = await get_or_create_user(session, callback.from_user)
        await session.execute(
            delete(Event).where(Event.user_id == user.id, Event.status.in_(EventStatus.ARCHIVED))
        )
    await safe_edit(callback, *await build_archive(callback.from_user))
    await callback.answer("Архив очищен")


@router.callback_query(F.data.startswith("event:view:"))
async def show_event(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    view = await build_event_view(callback.from_user.id, int(callback.data.split(":")[-1]))
    if view is None:
        await callback.answer("❌ Событие не найдено", show_alert=True)
        return
    await safe_edit(callback, *view)
    await callback.answer()


@router.callback_query(F.data.startswith("event:done:"))
async def event_done_from_view(callback: CallbackQuery) -> None:
    event_id = int(callback.data.split(":")[-1])
    async with db_manager.get_session() as session:
        event = await get_user_event(session, callback.from_user.id, event_id)
        if event is None:
            await callback.answer("❌ Событие не найдено", show_alert=True)
            return
        next_event = await archive_event(session, event, EventStatus.DONE)
        next_date_text = format_datetime(next_event.event_date) if next_event else None
    await safe_edit(callback, *await build_events_list(callback.from_user))
    if next_date_text:
        await callback.answer(f"✅ Выполнено! Следующее: {next_date_text}")
    else:
        await callback.answer("✅ Отмечено как выполненное")


@router.callback_query(F.data.startswith("event:delete:"))
async def confirm_delete_event(callback: CallbackQuery) -> None:
    event_id = int(callback.data.split(":")[-1])
    async with db_manager.get_session() as session:
        event = await get_user_event(session, callback.from_user.id, event_id)
    text = "⚠️ Удалить это событие вместе с напоминаниями?"
    if event and event.recurrence:
        text += "\n\n🔁 Это повторяющееся событие — повторы тоже прекратятся."
    await safe_edit(callback, text, get_confirm_delete_keyboard(event_id))
    await callback.answer()


@router.callback_query(F.data.startswith("event:confirm_delete:"))
async def delete_event(callback: CallbackQuery) -> None:
    event_id = int(callback.data.split(":")[-1])
    async with db_manager.get_session() as session:
        event = await get_user_event(session, callback.from_user.id, event_id)
        if event:
            await session.delete(event)
    await safe_edit(callback, *await build_events_list(callback.from_user))
    await callback.answer("🗑 Событие удалено")


# --------------------------------------------------------------------------- #
# Buttons under notifications: done / failed / snooze / ok
# (reminder_action:* is the old callback format, kept for messages already sent)
# --------------------------------------------------------------------------- #


async def finish_notification(callback: CallbackQuery, note: str) -> None:
    """Append a note to the notification message and remove its buttons."""
    original = callback.message.html_text if callback.message.text else ""
    await safe_edit(callback, f"{original}\n\n{note}".strip())


@router.callback_query(F.data.regexp(r"^(ev|reminder_action):(done|fail):\d+$"))
async def notification_done_or_failed(callback: CallbackQuery) -> None:
    _, action, event_id = callback.data.split(":")
    status = EventStatus.DONE if action == "done" else EventStatus.FAILED
    async with db_manager.get_session() as session:
        event = await get_user_event(session, callback.from_user.id, int(event_id))
        if event is None:
            await callback.answer("Событие уже удалено")
            await callback.message.edit_reply_markup(reply_markup=None)
            return
        next_event = await archive_event(session, event, status)
        note = (
            "✅ <b>Выполнено!</b>" if status == EventStatus.DONE else "❌ <b>Не выполнено.</b>"
        ) + " Событие перенесено в архив."
        if next_event:
            note += f"\n🔁 Следующее: {format_datetime(next_event.event_date)}"

    await finish_notification(callback, note)
    await callback.answer()


@router.callback_query(F.data.regexp(r"^ev:snooze:\d+:(\d+|tomorrow)$"))
async def notification_snooze(callback: CallbackQuery) -> None:
    _, _, event_id, amount = callback.data.split(":")
    now = now_local()
    async with db_manager.get_session() as session:
        event = await get_user_event(session, callback.from_user.id, int(event_id))
        if event is None:
            await callback.answer("Событие уже удалено")
            await callback.message.edit_reply_markup(reply_markup=None)
            return

        if amount == "tomorrow":
            # Same time of day as the event, but tomorrow
            event_local = to_local(event.event_date)
            new_date = datetime.combine(
                now.date() + timedelta(days=1), event_local.time(), tzinfo=TZ
            )
        else:
            new_date = now + timedelta(minutes=int(amount))
        new_date = new_date.replace(second=0, microsecond=0)
        reactivate(event, new_date)

    await finish_notification(callback, f"⏰ <b>Отложено</b> до {format_datetime(new_date)}")
    await callback.answer()


@router.callback_query(F.data.regexp(r"^(ev|reminder_action):ack:\d+$"))
async def notification_ack(callback: CallbackQuery) -> None:
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("👌 Принято")


# --------------------------------------------------------------------------- #
# Editing
# --------------------------------------------------------------------------- #


@router.callback_query(F.data.startswith("event:edit:"))
async def start_edit_event(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    event_id = int(callback.data.split(":")[-1])
    async with db_manager.get_session() as session:
        event = await get_user_event(session, callback.from_user.id, event_id)
    if event is None:
        await callback.answer("❌ Событие не найдено", show_alert=True)
        return

    await safe_edit(
        callback,
        f"📝 <b>Редактирование</b>\n\n<b>{escape(event.title)}</b>\n\nЧто изменить?",
        get_edit_field_keyboard(event.id),
    )
    await callback.answer()


@router.callback_query(F.data.regexp(r"^edit:(title|description):\d+$"))
async def edit_text_field(callback: CallbackQuery, state: FSMContext) -> None:
    _, field, event_id = callback.data.split(":")
    async with db_manager.get_session() as session:
        event = await get_user_event(session, callback.from_user.id, int(event_id))
    if event is None:
        await callback.answer("❌ Событие не найдено", show_alert=True)
        return

    await state.update_data(event_id=event.id)
    if field == "title":
        await state.set_state(EditEventStates.waiting_for_title)
        text = (
            f"📝 Текущее название: <b>{escape(event.title)}</b>\n\n"
            "Введите новое название:"
        )
    else:
        await state.set_state(EditEventStates.waiting_for_description)
        current = escape(event.description) if event.description else "(не указано)"
        text = (
            f"📄 Текущее описание: {current}\n\n"
            'Введите новое описание (или "-", чтобы удалить):'
        )
    await safe_edit(callback, text)
    await callback.answer()


@router.message(StateFilter(EditEventStates.waiting_for_title, EditEventStates.waiting_for_description), F.text)
async def process_edit_text_field(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    is_title = await state.get_state() == EditEventStates.waiting_for_title.state
    await state.clear()

    async with db_manager.get_session() as session:
        event = await get_user_event(session, message.from_user.id, data["event_id"])
        if event is None:
            await message.answer("❌ Событие не найдено.")
            return
        value = message.text.strip()
        if is_title:
            event.title = value
        else:
            event.description = None if value == "-" else value

    view = await build_event_view(message.from_user.id, data["event_id"])
    if view:
        await message.answer("✅ Сохранено!\n\n" + view[0], parse_mode="HTML", reply_markup=view[1])


@router.callback_query(F.data.startswith("edit:date:"))
async def edit_field_date(callback: CallbackQuery, state: FSMContext) -> None:
    event_id = int(callback.data.split(":")[-1])
    async with db_manager.get_session() as session:
        event = await get_user_event(session, callback.from_user.id, event_id)
    if event is None:
        await callback.answer("❌ Событие не найдено", show_alert=True)
        return

    title = (
        f"📅 <b>Новая дата</b> для «{escape(event.title)}»\n"
        f"Сейчас: {format_datetime(event.event_date)}"
    )
    await state.clear()
    await state.update_data(event_id=event.id, calendar_title=title)
    await state.set_state(EditEventStates.waiting_for_date)

    now = now_local()
    await safe_edit(callback, calendar_prompt(title), get_calendar_keyboard(now.year, now.month))
    await callback.answer()


@router.callback_query(F.data.startswith("edit:recurrence:"))
async def edit_field_recurrence(callback: CallbackQuery, state: FSMContext) -> None:
    event_id = int(callback.data.split(":")[-1])
    async with db_manager.get_session() as session:
        event = await get_user_event(session, callback.from_user.id, event_id)
    if event is None:
        await callback.answer("❌ Событие не найдено", show_alert=True)
        return

    await state.clear()
    await state.update_data(event_id=event.id)
    await state.set_state(EditEventStates.choosing_recurrence)
    await safe_edit(
        callback,
        f"🔁 <b>Повтор</b> для «{escape(event.title)}»\n"
        f"Сейчас: {recurrence_label(event.recurrence, event.event_date)}",
        get_recurrence_keyboard(event.event_date, back_cb=f"event:edit:{event.id}"),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("edit:reminders:"))
async def edit_field_reminders(callback: CallbackQuery, state: FSMContext) -> None:
    event_id = int(callback.data.split(":")[-1])
    await state.clear()
    await state.update_data(event_id=event_id, picker_header="🔔 <b>Изменение напоминаний</b>")
    await state.set_state(EditEventStates.selecting_reminders)

    rendered = await render_picker(state, callback.from_user.id)
    if rendered is None:
        await state.clear()
        await callback.answer("❌ Событие не найдено", show_alert=True)
        return
    await safe_edit(callback, *rendered)
    await callback.answer()


# --------------------------------------------------------------------------- #
# Fallback for stale buttons (e.g. a calendar from a dialog that was cancelled)
# --------------------------------------------------------------------------- #


@router.callback_query(F.data.startswith(("calendar:", "reminder:", "recur:")))
async def stale_button(callback: CallbackQuery) -> None:
    await callback.answer("Это меню устарело. Начните заново из главного меню.", show_alert=True)


@router.message(StateFilter(None), F.text)
async def unknown_text(message: Message) -> None:
    await message.answer(
        "Не понял 🤔 Воспользуйтесь меню ниже.",
        reply_markup=get_main_menu_keyboard(),
    )
