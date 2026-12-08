
import asyncio
import logging
import math
import os
import sqlite3
import time

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest


# =========================
# НАСТРОЙКИ
# =========================

TOKEN = os.getenv("BOT_TOKEN")
DB_PATH = os.getenv("DB_PATH", "profiles.db")

CHAT_DURATION = 180
TIMER_UPDATE = 5

logging.basicConfig(level=logging.INFO)

dp = Dispatcher(storage=MemoryStorage())

waiting_users = []
active_matches = {}
match_started_at = {}
timer_messages = {}
timer_tasks = {}
consents = {}
revealed_pairs = set()

match_lock = asyncio.Lock()


# =========================
# РЕГИСТРАЦИЯ
# =========================

class Registration(StatesGroup):
    name = State()
    age = State()
    gender = State()
    preference = State()
    photo = State()


main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="🔎 Найти собеседника")]
    ],
    resize_keyboard=True
)

photo_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="Пропустить фото")]
    ],
    resize_keyboard=True,
    one_time_keyboard=True
)


def gender_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Мужской"), KeyboardButton(text="Женский")]
        ],
        resize_keyboard=True,
        one_time_keyboard=True
    )


def preference_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Мужской"), KeyboardButton(text="Женский")],
            [KeyboardButton(text="Любой")]
        ],
        resize_keyboard=True,
        one_time_keyboard=True
    )


# =========================
# БАЗА ДАННЫХ
# =========================

def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS profiles (
            user_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            age INTEGER NOT NULL,
            gender TEXT NOT NULL,
            preference TEXT NOT NULL,
            photo_file_id TEXT
        )
    """)
    conn.commit()
    conn.close()


def get_profile(user_id):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM profiles WHERE user_id = ?",
        (user_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def save_profile(user_id, name, age, gender, preference, photo_file_id):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        INSERT OR REPLACE INTO profiles
        (user_id, name, age, gender, preference, photo_file_id)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (user_id, name, age, gender, preference, photo_file_id))
    conn.commit()
    conn.close()


# =========================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# =========================

def pair_key(user_a, user_b):
    return frozenset((user_a, user_b))


def compatible(user_a, user_b):
    a = get_profile(user_a)
    b = get_profile(user_b)

    if not a or not b:
        return False

    a_wants_b = (
        a["preference"] == "Любой"
        or a["preference"] == b["gender"]
    )

    b_wants_a = (
        b["preference"] == "Любой"
        or b["preference"] == a["gender"]
    )

    return a_wants_b and b_wants_a


def format_time(seconds):
    seconds = max(0, int(seconds))
    minutes, secs = divmod(seconds, 60)
    return f"{minutes:02d}:{secs:02d}"


def format_time_words(seconds):
    seconds = max(0, int(seconds))
    minutes, secs = divmod(seconds, 60)

    if minutes and secs:
        return f"{minutes} мин. {secs} сек."
    if minutes:
        return f"{minutes} мин."
    return f"{secs} сек."


def chat_keyboard(user_id, partner_id, remaining):
    if remaining > 0:
        timer_button = InlineKeyboardButton(
            text=f"⏳ {format_time(remaining)}",
            callback_data="show_timer"
        )
    else:
        timer_button = InlineKeyboardButton(
            text="⏭ Следующий",
            callback_data="next_partner"
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [timer_button],
            [
                InlineKeyboardButton(
                    text="🤝 Обменяться никами",
                    callback_data="exchange"
                ),
                InlineKeyboardButton(
                    text="🛑 Завершить",
                    callback_data="stop_chat"
                )
            ]
        ]
    )


async def send_timer_card(bot, user_id, partner_id):
    message = await bot.send_message(
        user_id,
        "Вы общаетесь анонимно.\n"
        "Кнопка с таймером показывает, сколько осталось до возможности сменить собеседника.",
        reply_markup=chat_keyboard(user_id, partner_id, CHAT_DURATION)
    )
    timer_messages[user_id] = message.message_id


async def countdown(user_a, user_b, started, bot):
    key = pair_key(user_a, user_b)

    while True:
        if active_matches.get(user_a) != user_b:
            break

        if active_matches.get(user_b) != user_a:
            break

        if match_started_at.get(user_a) != started:
            break

        remaining = max(
            0,
            math.ceil(CHAT_DURATION - (time.monotonic() - started))
        )

        for user_id, partner_id in ((user_a, user_b), (user_b, user_a)):
            message_id = timer_messages.get(user_id)

            if message_id:
                try:
                    await bot.edit_message_reply_markup(
                        chat_id=user_id,
                        message_id=message_id,
                        reply_markup=chat_keyboard(
                            user_id,
                            partner_id,
                            remaining
                        )
                    )
                except TelegramBadRequest:
                    pass
                except Exception:
                    logging.exception("Ошибка обновления таймера")

        if remaining <= 0:
            for user_id in (user_a, user_b):
                message_id = timer_messages.get(user_id)
                if message_id:
                    try:
                        await bot.edit_message_text(
                            chat_id=user_id,
                            message_id=message_id,
                            text="✅ Три минуты прошли! Теперь можно сменить собеседника.",
                            reply_markup=chat_keyboard(
                                user_id,
                                active_matches.get(user_id),
                                0
                            )
                        )
                    except TelegramBadRequest:
                        pass
                    except Exception:
                        logging.exception("Ошибка обновления карточки таймера")
            break

        await asyncio.sleep(min(TIMER_UPDATE, remaining))

    if timer_tasks.get(key) is asyncio.current_task():
        timer_tasks.pop(key, None)


# =========================
# ПОИСК СОБЕСЕДНИКА
# =========================

async def start_search(user_id, bot):
    if get_profile(user_id) is None:
        await bot.send_message(
            user_id,
            "Сначала создай анкету командой /start."
        )
        return

    if user_id in active_matches:
        await bot.send_message(user_id, "Ты уже общаешься с собеседником.")
        return

    async with match_lock:
        if user_id in active_matches:
            return

        if user_id not in waiting_users:
            waiting_users.append(user_id)

        partner_id = None

        for candidate in waiting_users:
            if candidate == user_id:
                continue

            if candidate in active_matches:
                continue

            if compatible(user_id, candidate):
                partner_id = candidate
                break

        if partner_id is None:
            await bot.send_message(
                user_id,
                "🔎 Ищем собеседника. Как только найдём — начнётся чат.",
                reply_markup=main_keyboard
            )
            return

        if user_id in waiting_users:
            waiting_users.remove(user_id)

        if partner_id in waiting_users:
            waiting_users.remove(partner_id)

        active_matches[user_id] = partner_id
        active_matches[partner_id] = user_id

        started = time.monotonic()
        match_started_at[user_id] = started
        match_started_at[partner_id] = started

        key = pair_key(user_id, partner_id)
        consents[key] = set()
        revealed_pairs.discard(key)

    try:
        await bot.send_message(
            user_id,
            "🎉 Собеседник найден! Можете начинать общение."
        )
        await bot.send_message(
            partner_id,
            "🎉 Собеседник найден! Можете начинать общение."
        )

        await send_timer_card(bot, user_id, partner_id)
        await send_timer_card(bot, partner_id, user_id)

        task = asyncio.create_task(
            countdown(user_id, partner_id, started, bot)
        )
        timer_tasks[key] = task

    except Exception:
        logging.exception("Ошибка запуска чата")
        await finish_match(user_id, bot, notify=True)


# =========================
# ЗАВЕРШЕНИЕ ЧАТА
# =========================

async def finish_match(user_id, bot, notify=True):
    partner_id = active_matches.get(user_id)

    if partner_id is None:
        if user_id in waiting_users:
            waiting_users.remove(user_id)
        return

    key = pair_key(user_id, partner_id)

    active_matches.pop(user_id, None)
    active_matches.pop(partner_id, None)

    match_started_at.pop(user_id, None)
    match_started_at.pop(partner_id, None)

    timer_messages.pop(user_id, None)
    timer_messages.pop(partner_id, None)

    consents.pop(key, None)
    revealed_pairs.discard(key)

    task = timer_tasks.pop(key, None)
    if task and task is not asyncio.current_task():
        task.cancel()

    if notify:
        try:
            await bot.send_message(
                user_id,
                "Чат завершён.",
                reply_markup=main_keyboard
            )
        except Exception:
            pass

        try:
            await bot.send_message(
                partner_id,
                "Собеседник завершил чат.",
                reply_markup=main_keyboard
            )
        except Exception:
            pass


# =========================
# КОМАНДА START И РЕГИСТРАЦИЯ
# =========================

@dp.message(Command("start"))
async def start_handler(message: Message, state: FSMContext):
    user_id = message.from_user.id

    await state.clear()

    if get_profile(user_id):
        await message.answer(
            "С возвращением! Можешь искать собеседника.",
            reply_markup=main_keyboard
        )
        return

    await message.answer(
        "Привет! Добро пожаловать в ANON DATE.\n\n"
        "Для регистрации введи своё имя или ник:"
    )
    await state.set_state(Registration.name)


@dp.message(Registration.name)
async def registration_name(message: Message, state: FSMContext):
    name = (message.text or "").strip()

    if not name or len(name) > 30:
        await message.answer("Введи имя длиной от 1 до 30 символов.")
        return

    await state.update_data(name=name)
    await message.answer("Сколько тебе лет? Регистрация доступна только с 18 лет.")
    await state.set_state(Registration.age)


@dp.message(Registration.age)
async def registration_age(message: Message, state: FSMContext):
    try:
        age = int(message.text)
    except (ValueError, TypeError):
        await message.answer("Введи возраст числом.")
        return

    if age < 18:
        await message.answer("Регистрация доступна только с 18 лет.")
        await state.clear()
        return

    if age > 99:
        await message.answer("Проверь возраст и введи ещё раз.")
        return

    await state.update_data(age=age)
    await message.answer(
        "Укажи свой пол:",
        reply_markup=gender_keyboard()
    )
    await state.set_state(Registration.gender)


@dp.message(Registration.gender)
async def registration_gender(message: Message, state: FSMContext):
    if message.text not in ("Мужской", "Женский"):
        await message.answer("Выбери один из предложенных вариантов.")
        return

    await state.update_data(gender=message.text)
    await message.answer(
        "Кого хочешь искать?",
        reply_markup=preference_keyboard()
    )
    await state.set_state(Registration.preference)


@dp.message(Registration.preference)
async def registration_preference(message: Message, state: FSMContext):
    if message.text not in ("Мужской", "Женский", "Любой"):
        await message.answer("Выбери один из предложенных вариантов.")
        return

    await state.update_data(preference=message.text)
    await message.answer(
        "Отправь фотографию для анкеты или нажми «Пропустить фото».",
        reply_markup=photo_keyboard
    )
    await state.set_state(Registration.photo)


@dp.message(Registration.photo)
async def registration_photo(message: Message, state: FSMContext):
    photo_file_id = None

    if message.photo:
        photo_file_id = message.photo[-1].file_id
    elif message.text != "Пропустить фото":
        await message.answer(
            "Отправь фотографию или нажми «Пропустить фото»."
        )
        return

    data = await state.get_data()

    save_profile(
        user_id=message.from_user.id,
        name=data["name"],
        age=data["age"],
        gender=data["gender"],
        preference=data["preference"],
        photo_file_id=photo_file_id
    )

    await state.clear()

    await message.answer(
        "✅ Анкета готова! Теперь можешь искать собеседника.",
        reply_markup=main_keyboard
    )


# =========================
# ПОИСК И КОМАНДЫ
# =========================

@dp.message(Command("search"))
async def search_command(message: Message, bot: Bot):
    await start_search(message.from_user.id, bot)


@dp.message(F.text == "🔎 Найти собеседника")
async def search_button(message: Message, bot: Bot):
    await start_search(message.from_user.id, bot)


@dp.message(Command("stop"))
async def stop_command(message: Message, bot: Bot):
    user_id = message.from_user.id

    if user_id in active_matches:
        await finish_match(user_id, bot, notify=True)
    elif user_id in waiting_users:
        waiting_users.remove(user_id)
        await message.answer(
            "Поиск остановлен.",
            reply_markup=main_keyboard
        )
    else:
        await message.answer("Сейчас ты не в чате и не в поиске.")


# =========================
# INLINE-КНОПКА ТАЙМЕРА
# =========================

@dp.callback_query(F.data == "show_timer")
async def show_timer_callback(callback: CallbackQuery):
    user_id = callback.from_user.id
    partner_id = active_matches.get(user_id)

    if partner_id is None:
        await callback.answer("Ты сейчас не в чате.", show_alert=True)
        return

    started = match_started_at.get(user_id)

    if started is None:
        await callback.answer("Таймер недоступен.", show_alert=True)
        return

    remaining = max(
        0,
        math.ceil(CHAT_DURATION - (time.monotonic() - started))
    )

    if remaining <= 0:
        await callback.answer(
            "Три минуты прошли! Можешь сменить собеседника.",
            show_alert=True
        )
    else:
        await callback.answer(
            f"До смены партнёра осталось {format_time_words(remaining)}",
            show_alert=True
        )


# =========================
# СМЕНА СОБЕСЕДНИКА
# =========================

@dp.callback_query(F.data == "next_partner")
async def next_partner_callback(callback: CallbackQuery, bot: Bot):
    user_id = callback.from_user.id
    partner_id = active_matches.get(user_id)

    if partner_id is None:
        await callback.answer("Ты уже не в чате.", show_alert=True)
        return

    started = match_started_at.get(user_id)

    if started is None:
        await callback.answer("Не удалось проверить таймер.", show_alert=True)
        return

    remaining = math.ceil(
        CHAT_DURATION - (time.monotonic() - started)
    )

    if remaining > 0:
        await callback.answer(
            f"Подожди ещё {format_time_words(remaining)}",
            show_alert=True
        )
        return

    await callback.answer("Ищем нового собеседника...")
    await finish_match(user_id, bot, notify=True)
    await start_search(user_id, bot)


# =========================
# ЗАВЕРШЕНИЕ ЧАТА КНОПКОЙ
# =========================

@dp.callback_query(F.data == "stop_chat")
async def stop_chat_callback(callback: CallbackQuery, bot: Bot):
    user_id = callback.from_user.id

    if user_id not in active_matches:
        await callback.answer("Чат уже завершён.", show_alert=True)
        return

    await callback.answer("Чат завершён.")
    await finish_match(user_id, bot, notify=True)


# =========================
# ОБМЕН TELEGRAM-НИКАМИ
# =========================

@dp.callback_query(F.data == "exchange")
async def exchange_callback(callback: CallbackQuery, bot: Bot):
    user_id = callback.from_user.id
    partner_id = active_matches.get(user_id)

    if partner_id is None:
        await callback.answer("Ты сейчас не в чате.", show_alert=True)
        return

    key = pair_key(user_id, partner_id)

    if key in revealed_pairs:
        await callback.answer("Вы уже обменялись никами.", show_alert=True)
        return

    consents.setdefault(key, set()).add(user_id)

    await callback.answer(
        "Твоё согласие принято. Ждём второго участника.",
        show_alert=True
    )

    if len(consents[key]) < 2:
        await bot.send_message(
            user_id,
            "🤝 Ты согласился обменяться никами. Ждём согласия собеседника."
        )
        await bot.send_message(
            partner_id,
            "🤝 Собеседник хочет обменяться никами. Нажми «Обменяться никами», если согласен."
        )
        return

    revealed_pairs.add(key)

    try:
        chat_a = await bot.get_chat(user_id)
        chat_b = await bot.get_chat(partner_id)

        username_a = (
            f"@{chat_a.username}" if chat_a.username else "У пользователя нет username"
        )
        username_b = (
            f"@{chat_b.username}" if chat_b.username else "У пользователя нет username"
        )

        await bot.send_message(
            user_id,
            f"✅ Взаимное согласие получено!\nНик собеседника: {username_b}"
        )
        await bot.send_message(
            partner_id,
            f"✅ Взаимное согласие получено!\nНик собеседника: {username_a}"
        )

    except Exception:
        logging.exception("Не удалось раскрыть usernames")


# =========================
# АНОНИМНАЯ ПЕРЕДАЧА СООБЩЕНИЙ
# =========================

@dp.message()
async def relay_messages(message: Message, bot: Bot):
    user_id = message.from_user.id

    if message.text and message.text.startswith("/"):
        return

    partner_id = active_matches.get(user_id)

    if partner_id is None:
        return

    if message.contact:
        await message.answer("Передача контактов запрещена.")
        return

    if message.location or message.venue:
        await message.answer("Передача геолокации запрещена.")
        return

    try:
        await bot.copy_message(
            chat_id=partner_id,
            from_chat_id=message.chat.id,
            message_id=message.message_id
        )
    except Exception:
        logging.exception("Не удалось переслать сообщение")
        await message.answer(
            "Не получилось отправить это сообщение. Попробуй другой формат."
        )


# =========================
# ЗАПУСК
# =========================

async def main():
    if not TOKEN:
        raise RuntimeError(
            "Не найдена переменная окружения BOT_TOKEN в Railway."
        )

    init_db()

    bot = Bot(
        token=TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML)
    )

    logging.info("ANON DATE запущен")

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
