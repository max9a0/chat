
import os
import asyncio
import sqlite3
import logging
import time

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove
)

TOKEN = os.getenv("BOT_TOKEN")
DB = os.getenv("DB_PATH", "profiles.db")

logging.basicConfig(level=logging.INFO)

dp = Dispatcher(storage=MemoryStorage())

# Временные данные чатов. Переписка не сохраняется.
waiting_users = []
active_matches = {}
match_started_at = {}
consents = set()
revealed_pairs = set()

match_lock = asyncio.Lock()
CHAT_DURATION = 180


class Registration(StatesGroup):
    name = State()
    age = State()
    gender = State()
    preference = State()
    photo = State()


# ---------- БАЗА АНКЕТ ----------

def init_db():
    conn = sqlite3.connect(DB)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS profiles (
            user_id INTEGER PRIMARY KEY,
            name TEXT,
            age INTEGER,
            gender TEXT,
            preference TEXT,
            photo TEXT
        )
    """)
    conn.commit()
    conn.close()


def save_profile(user_id, data):
    conn = sqlite3.connect(DB)
    conn.execute("""
        INSERT OR REPLACE INTO profiles
        (user_id, name, age, gender, preference, photo)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        user_id,
        data["name"],
        data["age"],
        data["gender"],
        data["preference"],
        data.get("photo")
    ))
    conn.commit()
    conn.close()


def get_profile(user_id):
    conn = sqlite3.connect(DB)
    row = conn.execute(
        "SELECT name, age, gender, preference, photo "
        "FROM profiles WHERE user_id = ?",
        (user_id,)
    ).fetchone()
    conn.close()

    if not row:
        return None

    return {
        "name": row[0],
        "age": row[1],
        "gender": row[2],
        "preference": row[3],
        "photo": row[4]
    }


# ---------- КЛАВИАТУРЫ ----------

def main_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔍 Найти собеседника")]
        ],
        resize_keyboard=True
    )


def chat_keyboard(unlocked=False):
    buttons = [
        [KeyboardButton(text="🤝 Обменяться юзернеймами")],
        [KeyboardButton(text="🛑 Завершить чат")]
    ]

    if unlocked:
        buttons.append([
            KeyboardButton(text="⏭ Следующий")
        ])

    return ReplyKeyboardMarkup(
        keyboard=buttons,
        resize_keyboard=True
    )


# ---------- РЕГИСТРАЦИЯ ----------

@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()

    if get_profile(message.from_user.id):
        await message.answer(
            "❤️ Добро пожаловать в ANON DATE!\n\n"
            "Твоя анкета уже готова. Можешь искать собеседника.",
            reply_markup=main_keyboard()
        )
        return

    await message.answer(
        "❤️ Добро пожаловать в ANON DATE!\n\n"
        "Давай создадим твою анкету.\n"
        "Как тебя называть?"
    )
    await state.set_state(Registration.name)


@dp.message(Registration.name)
async def get_name(message: Message, state: FSMContext):
    name = (message.text or "").strip()

    if not name or len(name) > 30:
        await message.answer("Напиши ник длиной до 30 символов.")
        return

    await state.update_data(name=name)
    await message.answer("Сколько тебе лет?")
    await state.set_state(Registration.age)


@dp.message(Registration.age)
async def get_age(message: Message, state: FSMContext):
    if not (message.text or "").isdigit():
        await message.answer("Напиши возраст числом.")
        return

    age = int(message.text)

    if age < 18 or age > 99:
        await message.answer("ANON DATE доступен только с 18 лет.")
        return

    await state.update_data(age=age)

    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="Мужской"),
                KeyboardButton(text="Женский")
            ]
        ],
        resize_keyboard=True
    )

    await message.answer("Укажи свой пол:", reply_markup=keyboard)
    await state.set_state(Registration.gender)


@dp.message(Registration.gender)
async def get_gender(message: Message, state: FSMContext):
    if message.text not in ["Мужской", "Женский"]:
        await message.answer("Выбери один из вариантов.")
        return

    await state.update_data(gender=message.text)

    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="Парней"),
                KeyboardButton(text="Девушек")
            ],
            [KeyboardButton(text="Всех")]
        ],
        resize_keyboard=True
    )

    await message.answer("Кого хочешь найти?", reply_markup=keyboard)
    await state.set_state(Registration.preference)


@dp.message(Registration.preference)
async def get_preference(message: Message, state: FSMContext):
    choices = {
        "Парней": "Мужской",
        "Девушек": "Женский",
        "Всех": "Любой"
    }

    if message.text not in choices:
        await message.answer("Выбери вариант с клавиатуры.")
        return

    await state.update_data(preference=choices[message.text])

    keyboard = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="Пропустить")]],
        resize_keyboard=True
    )

    await message.answer(
        "Отправь фотографию для анкеты или нажми «Пропустить».",
        reply_markup=keyboard
    )
    await state.set_state(Registration.photo)


@dp.message(Registration.photo)
async def get_photo(message: Message, state: FSMContext):
    photo = None

    if message.photo:
        photo = message.photo[-1].file_id
    elif message.text != "Пропустить":
        await message.answer("Отправь фото или нажми «Пропустить».")
        return

    data = await state.get_data()
    data["photo"] = photo

    save_profile(message.from_user.id, data)
    await state.clear()

    await message.answer(
        "🎉 Анкета создана!\n\n"
        f"Ник: {data['name']}\n"
        f"Возраст: {data['age']}\n"
        f"Пол: {data['gender']}\n"
        f"Ищет: {data['preference']}\n\n"
        "Теперь можно искать собеседника ❤️",
        reply_markup=main_keyboard()
    )


# ---------- ПОДБОР СОБЕСЕДНИКОВ ----------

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


async def find_partner(message: Message):
    user_id = message.from_user.id

    if not get_profile(user_id):
        await message.answer("Сначала создай анкету через /start.")
        return

    partner_id = None

    async with match_lock:
        if user_id in active_matches:
            await message.answer("Ты уже общаешься с собеседником.")
            return

        if user_id in waiting_users:
            await message.answer("Ты уже находишься в поиске 🔍")
            return

        for candidate in waiting_users[:]:
            if candidate == user_id:
                continue

            if candidate in active_matches:
                waiting_users.remove(candidate)
                continue

            if compatible(user_id, candidate):
                partner_id = candidate
                waiting_users.remove(candidate)
                break

        if partner_id is None:
            waiting_users.append(user_id)

        else:
            active_matches[user_id] = partner_id
            active_matches[partner_id] = user_id

            now = time.monotonic()
            match_started_at[user_id] = now
            match_started_at[partner_id] = now

            consents.discard(user_id)
            consents.discard(partner_id)

    if partner_id is None:
        await message.answer(
            "🔍 Ищем тебе собеседника...\n"
            "Я сообщу, когда кто-нибудь найдётся.",
            reply_markup=main_keyboard()
        )
        return

    await message.answer(
        "❤️ Собеседник найден! Можете начинать общение.\n\n"
        "Первые 3 минуты кнопка «Следующий» недоступна.",
        reply_markup=chat_keyboard()
    )

    await message.bot.send_message(
        partner_id,
        "❤️ Собеседник найден! Можете начинать общение.\n\n"
        "Первые 3 минуты кнопка «Следующий» недоступна.",
        reply_markup=chat_keyboard()
    )

    asyncio.create_task(unlock_next(user_id, partner_id))


async def unlock_next(user_a, user_b):
    await asyncio.sleep(CHAT_DURATION)

    if (
        active_matches.get(user_a) != user_b
        or active_matches.get(user_b) != user_a
    ):
        return

    bot = dp["bot"]

    try:
        await bot.send_message(
            user_a,
            "⏱ Три минуты прошли. Теперь можешь искать следующего.",
            reply_markup=chat_keyboard(unlocked=True)
        )
        await bot.send_message(
            user_b,
            "⏱ Три минуты прошли. Теперь можешь искать следующего.",
            reply_markup=chat_keyboard(unlocked=True)
        )
    except Exception:
        logging.exception("Не удалось обновить клавиатуру чата")


@dp.message(Command("find"))
@dp.message(F.text == "🔍 Найти собеседника")
async def find_handler(message: Message):
    await find_partner(message)


# ---------- ЗАВЕРШЕНИЕ ЧАТА ----------

async def remove_match(user_id):
    async with match_lock:
        if user_id in waiting_users:
            waiting_users.remove(user_id)

        partner_id = active_matches.pop(user_id, None)

        if partner_id is not None:
            active_matches.pop(partner_id, None)

        match_started_at.pop(user_id, None)
        consents.discard(user_id)

        if partner_id is not None:
            match_started_at.pop(partner_id, None)
            consents.discard(partner_id)

        return partner_id


@dp.message(Command("stop"))
@dp.message(F.text == "🛑 Завершить чат")
async def stop_handler(message: Message):
    partner_id = await remove_match(message.from_user.id)

    await message.answer(
        "Чат завершён. Можешь найти нового собеседника.",
        reply_markup=main_keyboard()
    )

    if partner_id:
        try:
            await message.bot.send_message(
                partner_id,
                "Собеседник завершил чат.",
                reply_markup=main_keyboard()
            )
        except Exception:
            pass


# ---------- СЛЕДУЮЩИЙ СОБЕСЕДНИК ----------

@dp.message(F.text == "⏭ Следующий")
async def next_handler(message: Message):
    user_id = message.from_user.id
    partner_id = active_matches.get(user_id)

    if partner_id is None:
        await message.answer("Сейчас ты не в чате.")
        return

    elapsed = time.monotonic() - match_started_at[user_id]

    if elapsed < CHAT_DURATION:
        remaining = int(CHAT_DURATION - elapsed) + 1
        await message.answer(
            f"Подожди ещё {remaining} сек. ⏳"
        )
        return

    await remove_match(user_id)

    await message.answer(
        "Ты завершил чат. Ищем нового собеседника!",
        reply_markup=main_keyboard()
    )

    try:
        await message.bot.send_message(
            partner_id,
            "Собеседник перешёл к поиску другого человека.",
            reply_markup=main_keyboard()
        )
    except Exception:
        pass

    await find_partner(message)


# ---------- ВЗАИМНЫЙ ОБМЕН ЮЗЕРНЕЙМАМИ ----------

@dp.message(F.text == "🤝 Обменяться юзернеймами")
async def consent_handler(message: Message):
    user_id = message.from_user.id
    partner_id = active_matches.get(user_id)

    if partner_id is None:
        await message.answer("Сейчас ты не в чате.")
        return

    consents.add(user_id)

    if partner_id not in consents:
        await message.answer(
            "Твоё согласие принято ❤️\n"
            "Ждём согласия собеседника."
        )
        return

    pair = tuple(sorted((user_id, partner_id)))

    if pair in revealed_pairs:
        return

    revealed_pairs.add(pair)

    username_a = message.from_user.username

    try:
        partner = await message.bot.get_chat(partner_id)
        username_b = partner.username
    except Exception:
        username_b = None

    if username_b:
        await message.answer(
            f"🎉 Собеседник согласился!\n"
            f"Его Telegram: @{username_b}"
        )
    else:
        await message.answer(
            "🎉 Собеседник согласился, но у него не установлен "
            "публичный Telegram-юзернейм."
        )

    if username_a:
        await message.bot.send_message(
            partner_id,
            f"🎉 Собеседник согласился!\n"
            f"Его Telegram: @{username_a}"
        )
    else:
        await message.bot.send_message(
            partner_id,
            "🎉 Собеседник согласился, но у тебя не установлен "
            "публичный Telegram-юзернейм."
        )


# ---------- АНОНИМНАЯ ПЕРЕДАЧА СООБЩЕНИЙ ----------

@dp.message()
async def relay_message(message: Message):
    user_id = message.from_user.id

    if message.text and message.text.startswith("/"):
        return

    if message.contact or message.location or message.venue:
        await message.answer(
            "Передача контактов и геолокации отключена. "
            "Для знакомства используйте обмен юзернеймами."
        )
        return

    partner_id = active_matches.get(user_id)

    if partner_id is None:
        return

    try:
        await message.bot.copy_message(
            chat_id=partner_id,
            from_chat_id=user_id,
            message_id=message.message_id
        )
    except Exception:
        await message.answer(
            "Не получилось отправить сообщение. Попробуй ещё раз."
        )


# ---------- ЗАПУСК ----------

async def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN")

    init_db()

    bot = Bot(token=TOKEN)
    dp["bot"] = bot

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
