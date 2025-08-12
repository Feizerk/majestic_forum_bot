import asyncio
import logging
import os
import re
import sqlite3
from datetime import datetime, timezone
import aiohttp
from aiogram import Bot, Dispatcher
from aiogram.types import Message
from aiogram.filters import Command

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

BOT_TOKEN = os.getenv("BOT_TOKEN")
FORUM_URL = os.getenv("FORUM_URL", "https://example.com/complaints")

if not BOT_TOKEN:
    raise SystemExit("Error: BOT_TOKEN not set in environment variables")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

conn = sqlite3.connect("bot.db", check_same_thread=False)
c = conn.cursor()
c.execute('''CREATE TABLE IF NOT EXISTS users (
    chat_id INTEGER PRIMARY KEY,
    search_id TEXT,
    start_time TEXT
)''')
c.execute('''CREATE TABLE IF NOT EXISTS sent_reports (
    chat_id INTEGER,
    link TEXT,
    PRIMARY KEY (chat_id, link)
)''')
conn.commit()

monitoring_tasks = {}

async def fetch_html(url):
    headers = {"User-Agent": "MajesticForumBot/1.0 (+https://example.com)"}
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url) as resp:
            return await resp.text()

async def parse_forum(chat_id, search_id):
    logging.info("Запущен мониторинг для chat_id=%s id=%s", chat_id, search_id)
    while True:
        try:
            html = await fetch_html(FORUM_URL)
            # Подстройте регулярки под ваш форум. Здесь пример: ссылки вида /complaint/1234 или абсолютные
            links = re.findall(r'href="(/complaint/\d+)"', html)
            abs_links = re.findall(r'href="(https?://[^"]+/complaint/\d+)"', html)
            full_links = []
            base = re.match(r'(https?://[^/]+)', FORUM_URL)
            base_url = base.group(1) if base else "https://example.com"
            for l in links:
                full_links.append(base_url + l)
            full_links.extend(abs_links)
            seen = set()
            for full_link in full_links:
                if full_link in seen:
                    continue
                seen.add(full_link)
                post_html = await fetch_html(full_link)
                if search_id in post_html:
                    c.execute("SELECT 1 FROM sent_reports WHERE chat_id=? AND link=?", (chat_id, full_link))
                    if c.fetchone():
                        continue
                    try:
                        c.execute("INSERT INTO sent_reports (chat_id, link) VALUES (?, ?)", (chat_id, full_link))
                        c.execute("UPDATE users SET start_time=? WHERE chat_id=?", (datetime.now(timezone.utc).isoformat(), chat_id))
                        conn.commit()
                    except Exception as e:
                        logging.exception("DB write error: %s", e)
                    # Примитивный парсинг имени/описания — адаптируйте под структуру форума
                    m_name = re.search(r'Имя нарушителя[::]\s*(.+)', post_html)
                    m_desc = re.search(r'Описание[::]\s*([\s\S]{1,300})', post_html)
                    name = m_name.group(1).strip() if m_name else "Неизвестно"
                    desc = m_desc.group(1).strip() if m_desc else "(нет описания)"
                    text = (
                        f"Имя нарушителя: {name}\n"
                        f"ID нарушителя: {search_id}\n"
                        f"Ссылка: {full_link}\n"
                        f"Описание: {desc}"
                    )
                    await bot.send_message(chat_id, text)
                    logging.info("Отправлено сообщение chat_id=%s link=%s", chat_id, full_link)
            await asyncio.sleep(30)
        except Exception as e:
            logging.exception("Ошибка мониторинга: %s", e)
            await asyncio.sleep(30)

@dp.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer("Привет! Я бот MajesticForum.\nКоманды:\n/searchid 12345 — начать поиск (ровно 5 цифр)\n/time — показать время с запуска мониторинга\n/stop — остановить мониторинг\n/help — список команд")

@dp.message(Command("help"))
async def cmd_help(message: Message):
    await cmd_start(message)

@dp.message(Command("searchid"))
async def cmd_searchid(message: Message):
    args = message.text.strip().split()
    if len(args) != 2 or not re.fullmatch(r"\d{5}", args[1]):
        await message.answer("Нужно: /searchid 12345 (ровно 5 цифр)")
        return
    search_id = args[1]
    chat_id = message.chat.id
    c.execute("INSERT OR REPLACE INTO users (chat_id, search_id, start_time) VALUES (?, ?, ?)",
              (chat_id, search_id, datetime.now(timezone.utc).isoformat()))
    conn.commit()
    if chat_id in monitoring_tasks:
        monitoring_tasks[chat_id].cancel()
    monitoring_tasks[chat_id] = asyncio.create_task(parse_forum(chat_id, search_id))
    await message.answer(f"Поиск запущен для ID {search_id}")

@dp.message(Command("time"))
async def cmd_time(message: Message):
    c.execute("SELECT start_time FROM users WHERE chat_id=?", (message.chat.id,))
    row = c.fetchone()
    if not row or not row[0]:
        await message.answer("Поиск не запущен.")
        return
    start_time = datetime.fromisoformat(row[0])
    delta = datetime.now(timezone.utc) - start_time
    days = delta.days
    hours, remainder = divmod(delta.seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    await message.answer(f"Время поиска: {days}d {hours}h {minutes}m {seconds}s")

@dp.message(Command("stop"))
async def cmd_stop(message: Message):
    chat_id = message.chat.id
    if chat_id in monitoring_tasks:
        monitoring_tasks[chat_id].cancel()
        del monitoring_tasks[chat_id]
    c.execute("DELETE FROM users WHERE chat_id=?", (chat_id,))
    conn.commit()
    await message.answer("Поиск остановлен.")

async def main():
    logging.info("Запуск бота...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
