"""Common handlers for the bot."""

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message
from sqlalchemy import select

from src.bot.keyboards import get_main_menu_keyboard
from src.database.database import db_manager
from src.database.models import User

router = Router()


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    """Handle /start command.

    Args:
        message: Incoming message
    """
    async with db_manager.get_session() as session:
        # Check if user exists
        result = await session.execute(
            select(User).where(User.telegram_id == message.from_user.id)
        )
        user = result.scalar_one_or_none()

        # Create user if doesn't exist
        if not user:
            user = User(
                telegram_id=message.from_user.id,
                username=message.from_user.username,
                first_name=message.from_user.first_name,
                last_name=message.from_user.last_name,
            )
            session.add(user)
            await session.commit()

    await message.answer(
        f"Привет, {message.from_user.first_name}!\n\n"
        "Я помогу тебе не забыть о важных событиях.\n\n"
        "Создавай события и настраивай напоминания — я буду присылать уведомления в Telegram, "
        "чтобы ты точно не пропустил важный момент!\n\n"
        "Используй меню ниже для навигации:",
        reply_markup=get_main_menu_keyboard(),
    )


@router.message(Command("help"))
@router.message(lambda message: message.text == "❓ Помощь")
async def cmd_help(message: Message) -> None:
    """Handle /help command.

    Args:
        message: Incoming message
    """
    help_text = (
        "📚 <b>Как пользоваться ботом</b>\n\n"
        "<b>➕ Создать событие</b>\n"
        "Название → описание → дата в календаре → время.\n"
        "Время можно выбрать кнопками (шаг 15 минут) или просто написать, например <code>14:45</code>.\n\n"
        "<b>🔁 Повтор</b>\n"
        "После выбора времени можно сделать событие повторяющимся: каждый день, неделю, месяц или год. "
        "Когда событие наступает, бот сам создаёт следующее с теми же напоминаниями.\n\n"
        "<b>🔔 Напоминания</b>\n"
        "Выберите, за сколько напомнить: от 15 минут до 30 дней, можно несколько. "
        "Показываются только варианты, которые ещё не прошли. "
        "Кнопка «✏️ Своё» — любой интервал: <code>45м</code>, <code>6ч</code>, <code>10д</code>.\n\n"
        "<b>⏰ В момент события</b>\n"
        "Придёт сообщение с кнопками: выполнено, не выполнено или отложить. "
        "Если не ответить, через 2 часа бот напомнит ещё раз, а через сутки событие уйдёт в архив как пропущенное.\n\n"
        "<b>📋 Мои события</b>\n"
        "Активные события — нажмите, чтобы открыть, изменить или удалить.\n"
        "В «🗂 Архив» лежат завершённые события, они удаляются сами через 30 дней."
    )

    await message.answer(help_text, parse_mode="HTML")
