
import os
import asyncio
import sqlite3
import logging

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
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
DB = "profiles.db"

logging.basicConfig(level=logging.INFO)


class Registration(StatesGroup):
    name = State()
    age = State()
    gender = State()
    preference = State()
    photo = State()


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


@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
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
            [KeyboardButton(text="Мужской"),
             KeyboardButton(text="Женский")]
        ],
        resize_keyboard=True,
        one_time_keyboard=True
    )

    await message.answer("Укажи свой пол:", reply_markup=keyboard)
    await state.set_state(Registration.gender)


@dp.message(Registration.gender)
async def get_gender(message: Message, state: FSMContext):
    if message.text not in ["Мужской", "Женский"]:
        await message.answer("Выбери один из предложенных вариантов.")
        return

    await state.update_data(gender=message.text)

    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Парней"),
             KeyboardButton(text="Девушек")],
            [KeyboardButton(text="Всех")]
        ],
        resize_keyboard=True,
        one_time_keyboard=True
    )

    await message.answer(
        "Кого хочешь найти?",
        reply_markup=keyboard
    )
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
        resize_keyboard=True,
        one_time_keyboard=True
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
        "🎉 Твоя анкета создана!\n\n"
        f"Ник: {data['name']}\n"
        f"Возраст: {data['age']}\n"
        f"Пол: {data['gender']}\n"
        f"Ищет: {data['preference']}\n\n"
        "Скоро добавим поиск собеседников ❤️",
        reply_markup=ReplyKeyboardRemove()
    )


async def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN")

    init_db()

    bot = Bot(token=TOKEN)
    dp = Dispatcher(storage=MemoryStorage())

    dp.message.register(start, CommandStart())
    dp.message.register(get_name, Registration.name)
    dp.message.register(get_age, Registration.age)
    dp.message.register(get_gender, Registration.gender)
    dp.message.register(get_preference, Registration.preference)
    dp.message.register(get_photo, Registration.photo)

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
