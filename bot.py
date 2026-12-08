
import asyncio
import sqlite3
import time
import html

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
)
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
import os


TOKEN = os.getenv("BOT_TOKEN")

if not TOKEN:
    raise RuntimeError("Не найдена переменная BOT_TOKEN")


bot = Bot(
    token=TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML)
)

dp = Dispatcher(storage=MemoryStorage())


# ---------------- DATABASE ----------------

conn = sqlite3.connect("profiles.db")
cursor = conn.cursor()

cursor.execute("""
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


def get_profile(user_id):
    cursor.execute(
        "SELECT name, age, gender, preference, photo FROM profiles WHERE user_id = ?",
        (user_id,)
    )
    row = cursor.fetchone()

    if not row:
        return None

    return {
        "name": row[0],
        "age": row[1],
        "gender": row[2],
        "preference": row[3],
        "photo": row[4]
    }


def save_profile(user_id, name, age, gender, preference, photo):
    cursor.execute("""
    INSERT OR REPLACE INTO profiles
    (user_id, name, age, gender, preference, photo)
    VALUES (?, ?, ?, ?, ?, ?)
    """, (user_id, name, age, gender, preference, photo))

    conn.commit()


# ---------------- REGISTRATION ----------------

class Registration(StatesGroup):
    name = State()
    age = State()
    gender = State()
    preference = State()
    photo = State()


# ---------------- KEYBOARDS ----------------

main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="🔎 Найти собеседника")]
    ],
    resize_keyboard=True
)


def chat_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="⏳ Таймер")],
            [KeyboardButton(text="🤝 Обменяться никами")],
            [KeyboardButton(text="🚪 Покинуть чат")]
        ],
        resize_keyboard=True
    )


def next_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="⏭ Следующий")],
            [KeyboardButton(text="🤝 Обменяться никами")],
            [KeyboardButton(text="🚪 Покинуть чат")]
        ],
        resize_keyboard=True
    )


# ---------------- MATCH DATA ----------------

waiting_users = []
active_matches = {}
match_started_at = {}
timer_tasks = {}

consents = {}
revealed_pairs = {}

# user_id -> timestamp окончания блокировки
cooldowns = {}

search_lock = asyncio.Lock()

CHAT_DURATION = 180
LEAVE_COOLDOWN = 180


def pair_key(a, b):
    return tuple(sorted((a, b)))


def get_remaining(user_id):
    started = match_started_at.get(user_id)

    if started is None:
        return 0

    return max(0, CHAT_DURATION - int(time.time() - started))


def get_cooldown_remaining(user_id):
    until = cooldowns.get(user_id, 0)
    remaining = int(until - time.time())

    if remaining <= 0:
        cooldowns.pop(user_id, None)
        return 0

    return remaining


def format_time(seconds):
    minutes = seconds // 60
    secs = seconds % 60
    return f"{minutes}:{secs:02d}"


# ---------------- PROFILE ----------------

async def send_profile_card(bot, recipient_id, profile):
    name = html.escape(str(profile["name"]))
    gender = html.escape(str(profile["gender"]))

    text = (
        f"👤 <b>{name}</b>\n"
        f"🎂 Возраст: {profile['age']}\n"
        f"⚧ Пол: {gender}"
    )

    if profile["photo"]:
        await bot.send_photo(
            recipient_id,
            profile["photo"],
            caption=text
        )
    else:
        await bot.send_message(recipient_id, text)


# ---------------- START ----------------

@dp.message(CommandStart())
async def start_handler(message: Message, state: FSMContext):
    user_id = message.from_user.id

    profile = get_profile(user_id)

    if profile:
        await state.clear()
        await message.answer(
            "С возвращением! 👋",
            reply_markup=main_keyboard
        )
        return

    await state.clear()

    await message.answer(
        "Привет! Давай создадим твою анкету.\n\nКак тебя называть?",
        reply_markup=ReplyKeyboardRemove()
    )

    await state.set_state(Registration.name)


@dp.message(Registration.name)
async def registration_name(message: Message, state: FSMContext):
    name = message.text.strip()

    if len(name) > 30:
        await message.answer("Слишком длинное имя. Максимум 30 символов.")
        return

    await state.update_data(name=name)

    await message.answer("Сколько тебе лет?")

    await state.set_state(Registration.age)


@dp.message(Registration.age)
async def registration_age(message: Message, state: FSMContext):
    if not message.text or not message.text.isdigit():
        await message.answer("Введи возраст числом.")
        return

    age = int(message.text)

    if age < 18 or age > 99:
        await message.answer("Бот предназначен только для пользователей 18+.")
        return

    await state.update_data(age=age)

    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Мужской")],
            [KeyboardButton(text="Женский")]
        ],
        resize_keyboard=True
    )

    await message.answer("Укажи свой пол:", reply_markup=keyboard)

    await state.set_state(Registration.gender)


@dp.message(Registration.gender)
async def registration_gender(message: Message, state: FSMContext):
    if message.text not in ["Мужской", "Женский"]:
        await message.answer("Выбери один из предложенных вариантов.")
        return

    await state.update_data(gender=message.text)

    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Мужской")],
            [KeyboardButton(text="Женский")],
            [KeyboardButton(text="Любой")]
        ],
        resize_keyboard=True
    )

    await message.answer(
        "Кого хочешь найти?",
        reply_markup=keyboard
    )

    await state.set_state(Registration.preference)


@dp.message(Registration.preference)
async def registration_preference(message: Message, state: FSMContext):
    if message.text not in ["Мужской", "Женский", "Любой"]:
        await message.answer("Выбери один из предложенных вариантов.")
        return

    await state.update_data(preference=message.text)

    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Пропустить")]
        ],
        resize_keyboard=True
    )

    await message.answer(
        "Отправь фотографию для анкеты или нажми «Пропустить».",
        reply_markup=keyboard
    )

    await state.set_state(Registration.photo)


@dp.message(Registration.photo)
async def registration_photo(message: Message, state: FSMContext):
    photo = None

    if message.photo:
        photo = message.photo[-1].file_id

    elif message.text != "Пропустить":
        await message.answer(
            "Отправь фотографию или нажми «Пропустить»."
        )
        return

    data = await state.get_data()

    save_profile(
        message.from_user.id,
        data["name"],
        data["age"],
        data["gender"],
        data["preference"],
        photo
    )

    await state.clear()

    await message.answer(
        "✅ Анкета создана!\n\nТеперь можешь искать собеседника.",
        reply_markup=main_keyboard
    )


# ---------------- SEARCH ----------------

def compatible(profile_a, profile_b):
    a_wants = profile_a["preference"]
    b_wants = profile_b["preference"]

    a_gender = profile_a["gender"]
    b_gender = profile_b["gender"]

    a_ok = a_wants == "Любой" or a_wants == b_gender
    b_ok = b_wants == "Любой" or b_wants == a_gender

    return a_ok and b_ok


@dp.message(F.text == "🔎 Найти собеседника")
async def start_search(message: Message):
    user_id = message.from_user.id

    if user_id in active_matches:
        await message.answer("Ты уже общаешься с собеседником.")
        return

    remaining = get_cooldown_remaining(user_id)

    if remaining > 0:
        await message.answer(
            "Никаких тебе грязнулек в ближайшие 3 минуты 😈\n\n"
            f"До окончания блокировки: {format_time(remaining)}"
        )
        return

    profile = get_profile(user_id)

    if not profile:
        await message.answer("Сначала создай анкету через /start.")
        return

    async with search_lock:

        if user_id in active_matches:
            return

        remaining = get_cooldown_remaining(user_id)

        if remaining > 0:
            await message.answer(
                "Никаких тебе грязнулек в ближайшие 3 минуты 😈\n\n"
                f"Осталось ждать: {format_time(remaining)}"
            )
            return

        if user_id in waiting_users:
            await message.answer("Ты уже находишься в поиске.")
            return

        candidate_id = None

        for other_id in waiting_users[:]:
            if other_id == user_id:
                continue

            other_profile = get_profile(other_id)

            if other_profile and compatible(profile, other_profile):
                candidate_id = other_id
                waiting_users.remove(other_id)
                break

        if candidate_id is None:
            waiting_users.append(user_id)

            await message.answer(
                "🔎 Ищем тебе собеседника...\n"
                "Как только найдём — сразу сообщим."
            )
            return

        active_matches[user_id] = candidate_id
        active_matches[candidate_id] = user_id

        started = time.time()

        match_started_at[user_id] = started
        match_started_at[candidate_id] = started

        key = pair_key(user_id, candidate_id)

        consents.pop(key, None)
        revealed_pairs.discard(key)

    await send_profile_card(
        bot,
        user_id,
        get_profile(candidate_id)
    )

    await send_profile_card(
        bot,
        candidate_id,
        get_profile(user_id)
    )

    await bot.send_message(
        user_id,
        "💬 Можете начинать общение!",
        reply_markup=chat_keyboard()
    )

    await bot.send_message(
        candidate_id,
        "💬 Можете начинать общение!",
        reply_markup=chat_keyboard()
    )

    task = asyncio.create_task(
        countdown(user_id, candidate_id)
    )

    timer_tasks[key] = task


# ---------------- TIMER ----------------

async def countdown(user_a, user_b):
    key = pair_key(user_a, user_b)

    await asyncio.sleep(CHAT_DURATION)

    if active_matches.get(user_a) != user_b:
        return

    if active_matches.get(user_b) != user_a:
        return

    try:
        await bot.send_message(
            user_a,
            "⏰ Три минуты прошли! Теперь можешь сменить собеседника.",
            reply_markup=next_keyboard()
        )

        await bot.send_message(
            user_b,
            "⏰ Три минуты прошли! Теперь можешь сменить собеседника.",
            reply_markup=next_keyboard()
        )

    except Exception:
        pass

    timer_tasks.pop(key, None)


@dp.message(F.text == "⏳ Таймер")
async def timer_button(message: Message):
    user_id = message.from_user.id

    if user_id not in active_matches:
        await message.answer("Ты сейчас не в чате.")
        return

    remaining = get_remaining(user_id)

    if remaining > 0:
        await message.answer(
            f"⏳ До смены собеседника: {format_time(remaining)}"
        )
    else:
        await message.answer(
            "⏰ Время вышло! Можешь нажать «Следующий».",
            reply_markup=next_keyboard()
        )


# ---------------- FINISH MATCH ----------------

async def finish_match(user_id, notify_text=None):
    partner_id = active_matches.get(user_id)

    if partner_id is None:
        return None

    key = pair_key(user_id, partner_id)

    active_matches.pop(user_id, None)
    active_matches.pop(partner_id, None)

    match_started_at.pop(user_id, None)
    match_started_at.pop(partner_id, None)

    consents.pop(key, None)
    revealed_pairs.discard(key)

    task = timer_tasks.pop(key, None)

    if task and task != asyncio.current_task():
        task.cancel()

    if notify_text:
        try:
            await bot.send_message(partner_id, notify_text)
        except Exception:
            pass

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
            "Собеседник покинул чат.",
            reply_markup=main_keyboard
        )
    except Exception:
        pass

    return partner_id


# ---------------- NEXT PARTNER ----------------

@dp.message(F.text == "⏭ Следующий")
async def next_partner(message: Message):
    user_id = message.from_user.id

    if user_id not in active_matches:
        await message.answer("Ты сейчас не в чате.")
        return

    remaining = get_remaining(user_id)

    if remaining > 0:
        await message.answer(
            f"Ещё рано! До смены собеседника: {format_time(remaining)}"
        )
        return

    await finish_match(user_id)

    await start_search(
        Message.model_validate({
            "message_id": message.message_id,
            "date": message.date,
            "chat": message.chat.model_dump(),
            "from": message.from_user.model_dump(),
            "text": "🔎 Найти собеседника"
        })
    )


# ---------------- LEAVE WITH COOLDOWN ----------------

@dp.message(F.text == "🚪 Покинуть чат")
async def leave_chat(message: Message):
    user_id = message.from_user.id

    if user_id not in active_matches:
        await message.answer("Ты сейчас не в чате.")
        return

    # Блокируем поиск для того, кто нажал кнопку
    cooldowns[user_id] = time.time() + LEAVE_COOLDOWN

    await finish_match(
        user_id,
        "Собеседник покинул чат. Можешь искать нового."
    )

    await bot.send_message(
        user_id,
        "🚪 Ты покинул чат.\n\n"
        "Никаких тебе грязнулек в ближайшие 3 минуты 😈\n"
        "Поиск временно заблокирован."
    )


# ---------------- EXCHANGE USERNAMES ----------------

async def request_exchange(user_id):
    partner_id = active_matches.get(user_id)

    if partner_id is None:
        await bot.send_message(user_id, "Ты сейчас не в чате.")
        return

    key = pair_key(user_id, partner_id)

    if key in revealed_pairs:
        await bot.send_message(
            user_id,
            "Вы уже обменялись никами."
        )
        return

    votes = consents.setdefault(key, set())

    if user_id in votes:
        await bot.send_message(
            user_id,
            "Твоё согласие уже принято. Ждём собеседника."
        )
        return

    votes.add(user_id)

    if len(votes) < 2:
        await bot.send_message(
            user_id,
            "🤝 Твоё согласие принято! Ждём согласия собеседника."
        )

        await bot.send_message(
            partner_id,
            "🤝 Собеседник хочет обменяться никами!\n"
            "Если согласен — нажми «Обменяться никами» в нижнем меню."
        )

        return

    revealed_pairs.add(key)

    try:
        chat_a = await bot.get_chat(user_id)
        chat_b = await bot.get_chat(partner_id)

        username_a = (
            f"@{chat_a.username}"
            if chat_a.username else "У пользователя нет username"
        )

        username_b = (
            f"@{chat_b.username}"
            if chat_b.username else "У пользователя нет username"
        )

        await bot.send_message(
            user_id,
            f"🤝 Собеседник согласился!\nЕго Telegram: {username_b}"
        )

        await bot.send_message(
            partner_id,
            f"🤝 Собеседник согласился!\nЕго Telegram: {username_a}"
        )

    except Exception:
        await bot.send_message(
            user_id,
            "Не удалось получить username."
        )


@dp.message(F.text == "🤝 Обменяться никами")
async def exchange_button(message: Message):
    await request_exchange(message.from_user.id)


# ---------------- MESSAGE RELAY ----------------

@dp.message()
async def relay_messages(message: Message):
    user_id = message.from_user.id

    if user_id not in active_matches:
        return

    if message.text in [
        "⏳ Таймер",
        "⏭ Следующий",
        "🤝 Обменяться никами",
        "🚪 Покинуть чат",
        "🔎 Найти собеседника"
    ]:
        return

    if message.contact:
        await message.answer(
            "Передача контактов запрещена. Используй обмен никами."
        )
        return

    if message.location or message.venue:
        await message.answer(
            "Передача геолокации запрещена."
        )
        return

    partner_id = active_matches.get(user_id)

    if partner_id is None:
        return

    try:
        await bot.copy_message(
            chat_id=partner_id,
            from_chat_id=message.chat.id,
            message_id=message.message_id
        )

    except TelegramBadRequest:
        await message.answer(
            "Не удалось отправить это сообщение."
        )

    except Exception:
        pass


# ---------------- RUN ----------------

async def main():
    print("ANON DATE BOT STARTED")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
