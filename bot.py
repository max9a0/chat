
import asyncio
import html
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
    ReplyKeyboardRemove,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from aiogram.client.default import DefaultBotProperties


# =========================
# НАСТРОЙКИ
# =========================

TOKEN = os.getenv("BOT_TOKEN")
DB_PATH = os.getenv("DB_PATH", "profiles.db")

CHAT_DURATION = 180

logging.basicConfig(level=logging.INFO)

dp = Dispatcher(storage=MemoryStorage())

waiting_users = []
active_matches = {}
match_started_at = {}
timer_tasks = {}
consents = {}
revealed_pairs = set()

match_lock = asyncio.Lock()


# =========================
# КЛАВИАТУРЫ
# =========================

main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="🔎 Найти собеседника")]
    ],
    resize_keyboard=True
)

timer_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="⏳ Таймер")]
    ],
    resize_keyboard=True
)

next_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="⏭ Следующий")]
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
            [
                KeyboardButton(text="Мужской"),
                KeyboardButton(text="Женский")
            ]
        ],
        resize_keyboard=True,
        one_time_keyboard=True
    )


def preference_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="Мужской"),
                KeyboardButton(text="Женский")
            ],
            [KeyboardButton(text="Любой")]
        ],
        resize_keyboard=True,
        one_time_keyboard=True
    )


def exchange_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🤝 Обменяться никами",
                    callback_data="exchange"
                )
            ]
        ]
    )


# =========================
# РЕГИСТРАЦИЯ
# =========================

class Registration(StatesGroup):
    name = State()
    age = State()
    gender = State()
    preference = State()
    photo = State()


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
    """, (
        user_id,
        name,
        age,
        gender,
        preference,
        photo_file_id
    ))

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


def remaining_time(user_id):
    started = match_started_at.get(user_id)

    if started is None:
        return 0

    return max(
        0,
        math.ceil(CHAT_DURATION - (time.monotonic() - started))
    )


def time_words(seconds):
    seconds = max(0, int(seconds))
    minutes, secs = divmod(seconds, 60)

    if minutes and secs:
        return f"{minutes} мин. {secs} сек."
    if minutes:
        return f"{minutes} мин."
    return f"{secs} сек."


# =========================
# ПОКАЗ АНКЕТЫ СОБЕСЕДНИКА
# =========================

async def send_profile_card(bot, recipient_id, profile):
    name = html.escape(profile["name"])
    age = profile["age"]
    gender = html.escape(profile["gender"])

    caption = (
        "👤 <b>Анкета собеседника</b>\n\n"
        f"Имя: {name}\n"
        f"Возраст: {age}\n"
        f"Пол: {gender}"
    )

    photo_file_id = profile.get("photo_file_id")

    if photo_file_id:
        await bot.send_photo(
            chat_id=recipient_id,
            photo=photo_file_id,
            caption=caption
        )
    else:
        await bot.send_message(
            chat_id=recipient_id,
            text=caption
        )


# =========================
# ТАЙМЕР
# =========================

async def countdown(user_a, user_b, started, bot):
    key = pair_key(user_a, user_b)

    await asyncio.sleep(CHAT_DURATION)

    if active_matches.get(user_a) != user_b:
        return

    if active_matches.get(user_b) != user_a:
        return

    if match_started_at.get(user_a) != started:
        return

    for user_id in (user_a, user_b):
        try:
            await bot.send_message(
                user_id,
                "✅ Три минуты прошли! Теперь можно сменить собеседника.",
                reply_markup=next_keyboard
            )
        except Exception:
            logging.exception("Не удалось обновить клавиатуру")

    if timer_tasks.get(key) is asyncio.current_task():
        timer_tasks.pop(key, None)


# =========================
# ПОИСК СОБЕСЕДНИКА
# =========================

async def start_search(user_id, bot):
    if not get_profile(user_id):
        await bot.send_message(
            user_id,
            "Сначала создай анкету командой /start."
        )
        return

    if user_id in active_matches:
        await bot.send_message(
            user_id,
            "Ты уже общаешься с собеседником."
        )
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
                "🔎 Ищем собеседника. Ожидай подключения.",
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
        # Сначала показываем каждому анкету другого участника
        profile_a = get_profile(user_id)
        profile_b = get_profile(partner_id)

        await bot.send_message(
            user_id,
            "🎉 Собеседник найден! Вот его анкета:"
        )
        await send_profile_card(bot, user_id, profile_b)

        await bot.send_message(
            partner_id,
            "🎉 Собеседник найден! Вот его анкета:"
        )
        await send_profile_card(bot, partner_id, profile_a)

        # Затем запускаем общение и показываем нижние кнопки
        await bot.send_message(
            user_id,
            "💬 Можете начинать общение!",
            reply_markup=timer_keyboard
        )

        await bot.send_message(
            partner_id,
            "💬 Можете начинать общение!",
            reply_markup=timer_keyboard
        )

        await bot.send_message(
            user_id,
            "Если оба захотите, можете обменяться Telegram-никами.",
            reply_markup=exchange_keyboard()
        )

        await bot.send_message(
            partner_id,
            "Если оба захотите, можете обменяться Telegram-никами.",
            reply_markup=exchange_keyboard()
        )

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

    consents.pop(key, None)
    revealed_pairs.discard(key)

    task = timer_tasks.pop(key, None)

    if task and task is not asyncio.current_task():
        task.cancel()

    if notify:
        for uid in (user_id, partner_id):
            try:
                await bot.send_message(
                    uid,
                    "Чат завершён. Можешь искать нового собеседника.",
                    reply_markup=main_keyboard
                )
            except Exception:
                logging.exception("Ошибка отправки сообщения о завершении")


# =========================
# СМЕНА СОБЕСЕДНИКА
# =========================

async def next_partner(user_id, bot):
    partner_id = active_matches.get(user_id)

    if partner_id is None:
        await bot.send_message(
            user_id,
            "Ты сейчас не в чате.",
            reply_markup=main_keyboard
        )
        return

    remaining = remaining_time(user_id)

    if remaining > 0:
        await bot.send_message(
            user_id,
            f"⏳ До смены собеседника осталось {time_words(remaining)}.",
            reply_markup=timer_keyboard
        )
        return

    await finish_match(user_id, bot, notify=True)
    await start_search(user_id, bot)


# =========================
# START И РЕГИСТРАЦИЯ
# =========================

@dp.message(Command("start"))
async def start_handler(message: Message, state: FSMContext):
    user_id = message.from_user.id

    if user_id in active_matches:
        await message.answer(
            "Ты уже общаешься. Нажми «⏳ Таймер» внизу."
        )
        return

    await state.clear()

    if get_profile(user_id):
        await message.answer(
            "С возвращением! Можешь искать собеседника.",
            reply_markup=main_keyboard
        )
        return

    # Убираем старую клавиатуру на время регистрации
    await message.answer(
        "Привет! Добро пожаловать в ANON DATE.\n\n"
        "Для регистрации введи своё имя или ник:",
        reply_markup=ReplyKeyboardRemove()
    )

    await state.set_state(Registration.name)


@dp.message(Registration.name)
async def registration_name(message: Message, state: FSMContext):
    name = (message.text or "").strip()

    if not name or len(name) > 30:
        await message.answer("Введи имя длиной от 1 до 30 символов.")
        return

    await state.update_data(name=name)

    await message.answer(
        "Сколько тебе лет? Регистрация доступна только с 18 лет."
    )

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
        "✅ Анкета создана!\n\n"
        "Теперь можешь искать собеседника.",
        reply_markup=main_keyboard
    )


# =========================
# ПОИСК
# =========================

@dp.message(Command("search"))
async def search_command(message: Message, bot: Bot):
    await start_search(message.from_user.id, bot)


@dp.message(F.text == "🔎 Найти собеседника")
async def search_button(message: Message, bot: Bot):
    await start_search(message.from_user.id, bot)


# =========================
# КНОПКА ТАЙМЕРА
# =========================

@dp.message(F.text == "⏳ Таймер")
async def timer_button(message: Message):
    user_id = message.from_user.id

    if user_id not in active_matches:
        await message.answer("Ты сейчас не в чате.")
        return

    remaining = remaining_time(user_id)

    if remaining <= 0:
        await message.answer(
            "✅ Три минуты прошли! Можешь сменить собеседника.",
            reply_markup=next_keyboard
        )
    else:
        await message.answer(
            f"⏳ До смены партнёра осталось {time_words(remaining)}.",
            reply_markup=timer_keyboard
        )


# =========================
# КНОПКА СЛЕДУЮЩЕГО
# =========================

@dp.message(F.text == "⏭ Следующий")
async def next_button(message: Message, bot: Bot):
    await next_partner(message.from_user.id, bot)


@dp.message(Command("next"))
async def next_command(message: Message, bot: Bot):
    await next_partner(message.from_user.id, bot)


# =========================
# ЗАПРЕТ ДОСРОЧНОГО ЗАВЕРШЕНИЯ
# =========================

@dp.message(Command("stop"))
async def stop_command(message: Message):
    user_id = message.from_user.id

    if user_id in active_matches:
        remaining = remaining_time(user_id)

        if remaining > 0:
            await message.answer(
                "Чат нельзя завершить раньше времени. "
                f"Осталось {time_words(remaining)}."
            )
        else:
            await message.answer(
                "Три минуты прошли. Нажми «⏭ Следующий»."
            )
        return

    if user_id in waiting_users:
        waiting_users.remove(user_id)

    await message.answer(
        "Поиск остановлен.",
        reply_markup=main_keyboard
    )


# =========================
# ОБМЕН НИКАМИ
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
            "🤝 Собеседник хочет обменяться никами. "
            "Нажми «Обменяться никами», если согласен."
        )
        return

    revealed_pairs.add(key)

    try:
        chat_a = await bot.get_chat(user_id)
        chat_b = await bot.get_chat(partner_id)

        username_a = (
            f"@{chat_a.username}"
            if chat_a.username
            else "У пользователя нет username"
        )

        username_b = (
            f"@{chat_b.username}"
            if chat_b.username
            else "У пользователя нет username"
        )

        await bot.send_message(
            user_id,
            f"✅ Взаимное согласие получено!\n"
            f"Ник собеседника: {username_b}"
        )

        await bot.send_message(
            partner_id,
            f"✅ Взаимное согласие получено!\n"
            f"Ник собеседника: {username_a}"
        )

    except Exception:
        logging.exception("Ошибка обмена никами")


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

    if message.text in (
        "⏳ Таймер",
        "⏭ Следующий",
        "🔎 Найти собеседника"
    ):
        return

    try:
        await bot.copy_message(
            chat_id=partner_id,
            from_chat_id=message.chat.id,
            message_id=message.message_id
        )
    except Exception:
        logging.exception("Ошибка передачи сообщения")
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
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML
        )
    )

    logging.info("ANON DATE запущен")

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
