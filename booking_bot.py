import asyncio
import logging
import os
import re
from datetime import datetime

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup
from dotenv import load_dotenv

load_dotenv()
BOT_TOKEN = os.getenv("BOOKING_BOT_TOKEN")

DB_PATH = "booking.db"
dp = Dispatcher()

SERVICES = {
    "1": "Консультация (60 мин, бесплатно)",
    "2": "Разбор кода (90 мин, 2000 ₽)",
    "3": "Настройка бота (120 мин, 5000 ₽)",
}

TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
DATE_RE = re.compile(r"^(\d{1,2})[./-](\d{1,2})(?:[./-](\d{4}))?$")

TIME_SLOTS = ["10:00", "11:00", "12:00", "14:00", "15:00", "16:00", "17:00", "18:00"]

sessions: dict[int, dict] = {}


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """CREATE TABLE IF NOT EXISTS bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                service TEXT,
                date TEXT,
                time TEXT,
                created_at TEXT
            )"""
        )
        await db.commit()


def services_keyboard():
    buttons = [
        [KeyboardButton(text=f"{k} — {v.split(' (')[0]}")]
        for k, v in SERVICES.items()
    ]
    buttons.append([KeyboardButton(text="Отмена")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True, one_time_keyboard=True)


def time_keyboard():
    buttons = [[KeyboardButton(text=t) for t in TIME_SLOTS[i:i + 4]] for i in range(0, len(TIME_SLOTS), 4)]
    buttons.append([KeyboardButton(text="Отмена")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True, one_time_keyboard=True)


def confirm_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="✅ Записать"), KeyboardButton(text="❌ Отмена")]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def parse_date(text: str):
    m = DATE_RE.match(text.strip())
    if not m:
        return None
    day, month, year = m.groups()
    day, month = int(day), int(month)
    if not 1 <= day <= 31 or not 1 <= month <= 12:
        return None
    year = int(year) if year else datetime.now().year
    if year < datetime.now().year:
        year = datetime.now().year + 1
    try:
        datetime(year, month, day)
    except ValueError:
        return None
    return f"{day:02d}.{month:02d}.{year}"


def parse_time(text: str):
    m = TIME_RE.match(text.strip())
    if not m:
        return None
    return f"{int(m.group(1)):02d}:{m.group(2)}"


async def is_slot_taken(date: str, time: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM bookings WHERE date = ? AND time = ?",
            (date, time),
        )
        (count,) = await cursor.fetchone()
        return count > 0


@dp.message(CommandStart())
async def start(message: Message):
    sessions.pop(message.from_user.id, None)
    await message.answer(
        "Привет! Я бот записи.\n\n"
        "Запишусь на одну из услуг за 4 шага:\n"
        "1. Выберешь услугу\n"
        "2. Напишешь дату (например, 05.01)\n"
        "3. Выберешь время\n"
        "4. Подтвердишь запись\n\n"
        "Команды: /start — начать заново, /my — мои записи",
        reply_markup=services_keyboard(),
    )
    sessions[message.from_user.id] = {"step": "service"}


@dp.message(Command("cancel"))
async def cancel(message: Message):
    sessions.pop(message.from_user.id, None)
    await message.answer("Отменил запись. Начать заново — /start", reply_markup=None)


@dp.message(F.text)
async def handle(message: Message):
    user_id = message.from_user.id
    text = message.text.strip()
    sess = sessions.get(user_id)

    if not sess:
        await message.answer("Начнём: /start")
        return

    if text in ("Отмена", "❌ Отмена"):
        sessions.pop(user_id, None)
        await message.answer("Отменил запись. Начать заново — /start", reply_markup=None)
        return

    if sess["step"] == "service":
        key = text.split("—")[0].strip()
        if key not in SERVICES:
            await message.answer("Выбери услугу кнопкой ниже или напиши номер 1, 2 или 3.")
            return
        sess["service"] = SERVICES[key]
        sess["step"] = "date"
        await message.answer(
            f"Услуга: {sess['service']}\n\n"
            "Напиши дату в формате ДД.ММ (например, 05.01). "
            "Год подставлю автоматически.",
            reply_markup=None,
        )
        return

    if sess["step"] == "date":
        parsed = parse_date(text)
        if not parsed:
            await message.answer("Не понял дату. Пример: 05.01 или 05.01.2027")
            return
        sess["date"] = parsed
        sess["step"] = "time"
        await message.answer(
            f"Дата: {parsed}\n\nТеперь выбери время:",
            reply_markup=time_keyboard(),
        )
        return

    if sess["step"] == "time":
        parsed = parse_time(text)
        if not parsed:
            await message.answer(
                "Выбери время кнопкой или напиши в формате ЧЧ:ММ (например, 15:00)."
            )
            return
        if await is_slot_taken(sess["date"], parsed):
            await message.answer(
                f"На {sess['date']} {parsed} уже занято. Выбери другое время."
            )
            return
        sess["time"] = parsed
        sess["step"] = "confirm"
        await message.answer(
            f"Проверь запись:\n"
            f"• Услуга: {sess['service']}\n"
            f"• Дата: {sess['date']}\n"
            f"• Время: {sess['time']}\n\n"
            "Записать?",
            reply_markup=confirm_keyboard(),
        )
        return

    if sess["step"] == "confirm":
        if text in ("✅ Записать", "Да", "yes", "ок", "записывай"):
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "INSERT INTO bookings (user_id, username, service, date, time, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        user_id,
                        message.from_user.username or "",
                        sess["service"],
                        sess["date"],
                        sess["time"],
                        datetime.now().strftime("%Y-%m-%d %H:%M"),
                    ),
                )
                await db.commit()
            sessions.pop(user_id, None)
            await message.answer(
                f"Записал!\n\n"
                f"• {sess['service']}\n"
                f"• {sess['date']} в {sess['time']}\n\n"
                "Скоро с тобой свяжутся. Начать новую запись — /start",
                reply_markup=None,
            )
        else:
            await message.answer(
                "Нажми «✅ Записать», чтобы завершить, или «❌ Отмена»."
            )
        return


@dp.message(Command("my"))
async def my_bookings(message: Message):
    user_id = message.from_user.id
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT service, date, time FROM bookings WHERE user_id = ? ORDER BY id DESC LIMIT 10",
            (user_id,),
        )
        rows = await cursor.fetchall()
    if not rows:
        await message.answer("У тебя пока нет записей. Начать: /start")
        return
    lines = [f"• {s} — {d} в {t}" for s, d, t in rows]
    await message.answer("Твои записи:\n" + "\n".join(lines))


async def main():
    logging.basicConfig(level=logging.INFO)
    if not BOT_TOKEN:
        raise SystemExit("Нет BOOKING_BOT_TOKEN в .env")
    await init_db()
    bot = Bot(token=BOT_TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())