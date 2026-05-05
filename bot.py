
#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Telegram bot with:
- Main menu and helper menus
- AI mode with text + photo support
- Subscription sales flow
- Support ticket system
- Admin panel /admin
- Bot on/off switch

Notes:
- AI uses OpenAI Responses API if OPENAI_API_KEY is set, or OpenRouter if OPENROUTER_API_KEY is set.
- Telegram custom emoji from a specific set cannot be extracted from the t.me/addemoji page in code here;
  to keep the bot functional and clean, the texts use polished Telegram-friendly formatting and regular emoji.
  If you export the custom emoji document IDs later, you can wire them into CUSTOM_EMOJI_IDS below.
"""

from __future__ import annotations

import asyncio
import base64
import html
import logging
import math
import os
import random
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, Sequence

from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

try:
    from openai import AsyncOpenAI
except Exception:  # pragma: no cover
    AsyncOpenAI = None  # type: ignore


BOT_TOKEN = "8621884329:AAG-C95sUXhjjKk5CdtvAvoeXpWiIf1mnaA"
ADMIN_IDS = {8256340679}
ADMIN_CHAT_ID = 8256340679
OPENAI_API_KEY = ""
OPENROUTER_API_KEY = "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"
OPENAI_MODEL = "gpt-4.1-mini"
OPENROUTER_MODEL = "openai/gpt-4.1-mini"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_SITE_URL = ""
OPENROUTER_APP_NAME = ""

DB_PATH = os.getenv("DB_PATH", "bot.db")
SUPPORT_GIFT_USERNAME = os.getenv("SUPPORT_GIFT_USERNAME", "@DanixLegend").strip()
BOT_USERNAME = os.getenv("BOT_USERNAME", "").strip()
MEDIA_DIR = Path(os.getenv("MEDIA_DIR", "media"))
MEDIA_DIR.mkdir(parents=True, exist_ok=True)

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is not set. Export BOT_TOKEN before starting the bot.")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("bot")

MONTHS_RU = [
    "Января", "Февраля", "Марта", "Апреля", "Мая", "Июня",
    "Июля", "Августа", "Сентября", "Октября", "Ноября", "Декабря"
]

# Telegram Bot API 9.4 supports premium emoji in messages and on buttons.
CUSTOM_EMOJI_IDS = {
    "spark": "5285430309720966085",
    "ok": "5310169226856644648",
    "accent": "5310076249404621168",
    "danger": "5285032475490273112",
}

def tg_emoji(name: str) -> str:
    emoji_id = CUSTOM_EMOJI_IDS.get(name)
    return f'<tg-emoji emoji-id="{emoji_id}"></tg-emoji>' if emoji_id else ''

def ce(name: str, fallback: str) -> str:
    return tg_emoji(name) or fallback

def now() -> datetime:
    return datetime.now()


def fmt_dt(dt: datetime) -> str:
    return f"{dt.day} {MONTHS_RU[dt.month - 1]} {dt.year} год, {dt:%H:%M:%S}"


def esc(v: object) -> str:
    return html.escape("" if v is None else str(v))


def random_bot_id() -> str:
    return str(random.randint(1, 999999))


def ticket_id() -> str:
    return str(random.randint(100000, 999999)) if random.random() < 0.5 else str(random.randint(1, 999999))


def calc_price(days: int) -> int:
    base = days * 5
    if days >= 100:
        return math.ceil(base * 0.85)
    if days >= 10:
        return math.ceil(base * 0.90)
    return base


def sub_label(days: int) -> str:
    if days == 1:
        return "1 день"
    if days == 7:
        return "1 неделя"
    if days == 30:
        return "1 месяц"
    if days == 365:
        return "1 год"
    return f"{days} дней"


class DB:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.init()

    def init(self):
        c = self.conn.cursor()
        c.execute("""
            CREATE TABLE IF NOT EXISTS users(
                telegram_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                bot_id TEXT UNIQUE,
                is_banned INTEGER DEFAULT 0,
                created_at TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS bot_state(
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions(
                telegram_id INTEGER PRIMARY KEY,
                active_until TEXT,
                updated_at TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS orders(
                order_id TEXT PRIMARY KEY,
                telegram_id INTEGER,
                days INTEGER,
                price INTEGER,
                status TEXT,
                created_at TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS tickets(
                ticket_id TEXT PRIMARY KEY,
                telegram_id INTEGER,
                username TEXT,
                bot_id TEXT,
                created_at TEXT,
                problem TEXT,
                description TEXT,
                status TEXT,
                admin_reply TEXT,
                admin_reply_at TEXT,
                handled_by INTEGER
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS promos(
                code TEXT PRIMARY KEY,
                days INTEGER,
                uses_left INTEGER,
                created_by INTEGER,
                created_at TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS referrals(
                referred_id INTEGER PRIMARY KEY,
                referrer_id INTEGER,
                created_at TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS referral_rewards(
                telegram_id INTEGER PRIMARY KEY,
                rewarded_count INTEGER DEFAULT 0,
                updated_at TEXT
            )
        """)
        # Backward-compatible column for old databases.
        try:
            c.execute("ALTER TABLE users ADD COLUMN referrer_id INTEGER")
        except Exception:
            pass
        self.conn.commit()
        if self.get_state("bot_enabled") is None:
            self.set_state("bot_enabled", "1")

    def get_state(self, key: str) -> Optional[str]:
        cur = self.conn.cursor()
        cur.execute("SELECT value FROM bot_state WHERE key=?", (key,))
        row = cur.fetchone()
        return row["value"] if row else None

    def set_state(self, key: str, value: str):
        cur = self.conn.cursor()
        cur.execute("""
            INSERT INTO bot_state(key, value) VALUES(?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, (key, value))
        self.conn.commit()

    def bot_enabled(self) -> bool:
        return self.get_state("bot_enabled") == "1"

    def set_bot_enabled(self, enabled: bool):
        self.set_state("bot_enabled", "1" if enabled else "0")

    def ensure_user(self, u, referrer_id: Optional[int] = None) -> str:
        cur = self.conn.cursor()
        cur.execute("SELECT bot_id FROM users WHERE telegram_id=?", (u.id,))
        row = cur.fetchone()
        if row:
            cur.execute(
                "UPDATE users SET username=?, full_name=? WHERE telegram_id=?",
                (u.username or "", u.full_name or "", u.id),
            )
            self.conn.commit()
            return row["bot_id"]

        bot_id = random_bot_id()
        while self.get_user_by_bot_id(bot_id):
            bot_id = random_bot_id()
        cur.execute(
            "INSERT INTO users(telegram_id, username, full_name, bot_id, created_at, referrer_id) VALUES(?,?,?,?,?,?)",
            (u.id, u.username or "", u.full_name or "", bot_id, now().isoformat(), referrer_id),
        )
        self.conn.commit()
        return bot_id

    def get_user(self, telegram_id: int):
        cur = self.conn.cursor()
        cur.execute("SELECT * FROM users WHERE telegram_id=?", (telegram_id,))
        return cur.fetchone()

    def get_user_by_bot_id(self, bot_id: str):
        cur = self.conn.cursor()
        cur.execute("SELECT * FROM users WHERE bot_id=?", (bot_id,))
        return cur.fetchone()

    def ban_user(self, telegram_id: int, banned: bool = True):
        cur = self.conn.cursor()
        cur.execute("UPDATE users SET is_banned=? WHERE telegram_id=?", (1 if banned else 0, telegram_id))
        self.conn.commit()

    def is_banned(self, telegram_id: int) -> bool:
        row = self.get_user(telegram_id)
        return bool(row and row["is_banned"] == 1)

    def get_subscription(self, telegram_id: int):
        cur = self.conn.cursor()
        cur.execute("SELECT * FROM subscriptions WHERE telegram_id=?", (telegram_id,))
        return cur.fetchone()

    def set_subscription_days(self, telegram_id: int, days: int):
        current = self.get_subscription(telegram_id)
        base = now()
        if current and current["active_until"]:
            try:
                end = datetime.fromisoformat(current["active_until"])
                if end > base:
                    base = end
            except Exception:
                pass
        active_until = base + timedelta(days=days)
        cur = self.conn.cursor()
        cur.execute("""
            INSERT INTO subscriptions(telegram_id, active_until, updated_at)
            VALUES(?,?,?)
            ON CONFLICT(telegram_id) DO UPDATE SET
                active_until=excluded.active_until,
                updated_at=excluded.updated_at
        """, (telegram_id, active_until.isoformat(), now().isoformat()))
        self.conn.commit()
        return active_until

    def remove_subscription(self, telegram_id: int):
        cur = self.conn.cursor()
        cur.execute("DELETE FROM subscriptions WHERE telegram_id=?", (telegram_id,))
        self.conn.commit()

    def create_order(self, telegram_id: int, days: int, price: int) -> str:
        order = str(random.randint(100000, 999999))
        cur = self.conn.cursor()
        cur.execute(
            "INSERT INTO orders(order_id, telegram_id, days, price, status, created_at) VALUES(?,?,?,?,?,?)",
            (order, telegram_id, days, price, "pending", now().isoformat()),
        )
        self.conn.commit()
        return order

    def get_order(self, order_id: str):
        cur = self.conn.cursor()
        cur.execute("SELECT * FROM orders WHERE order_id=?", (order_id,))
        return cur.fetchone()

    def set_order_status(self, order_id: str, status: str):
        cur = self.conn.cursor()
        cur.execute("UPDATE orders SET status=? WHERE order_id=?", (status, order_id))
        self.conn.commit()

    def create_ticket(self, telegram_id: int, username: str, bot_id: str, problem: str, description: str) -> str:
        tid = ticket_id()
        while self.get_ticket(tid):
            tid = ticket_id()
        cur = self.conn.cursor()
        cur.execute("""
            INSERT INTO tickets(ticket_id, telegram_id, username, bot_id, created_at, problem, description, status, admin_reply, admin_reply_at, handled_by)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
        """, (tid, telegram_id, username, bot_id, now().isoformat(), problem, description, "open", None, None, None))
        self.conn.commit()
        return tid

    def get_ticket(self, tid: str):
        cur = self.conn.cursor()
        cur.execute("SELECT * FROM tickets WHERE ticket_id=?", (tid,))
        return cur.fetchone()

    def set_ticket_status(self, tid: str, status: str, handled_by: Optional[int] = None):
        cur = self.conn.cursor()
        cur.execute("UPDATE tickets SET status=?, handled_by=? WHERE ticket_id=?", (status, handled_by, tid))
        self.conn.commit()

    def set_ticket_reply(self, tid: str, reply: str, admin_id: int):
        cur = self.conn.cursor()
        cur.execute("""
            UPDATE tickets
            SET status=?, admin_reply=?, admin_reply_at=?, handled_by=?
            WHERE ticket_id=?
        """, ("replied", reply, now().isoformat(), admin_id, tid))
        self.conn.commit()

    def create_promo(self, code: str, days: int, uses: int, admin_id: int):
        cur = self.conn.cursor()
        cur.execute(
            "INSERT INTO promos(code, days, uses_left, created_by, created_at) VALUES(?,?,?,?,?)",
            (code.upper(), days, uses, admin_id, now().isoformat()),
        )
        self.conn.commit()

    def get_promo(self, code: str):
        cur = self.conn.cursor()
        cur.execute("SELECT * FROM promos WHERE code=?", (code.upper(),))
        return cur.fetchone()

    def redeem_promo(self, code: str, telegram_id: int) -> Optional[int]:
        promo = self.get_promo(code)
        if not promo or promo["uses_left"] <= 0:
            return None
        cur = self.conn.cursor()
        cur.execute("UPDATE promos SET uses_left = uses_left - 1 WHERE code=?", (code.upper(),))
        self.conn.commit()
        days = int(promo["days"])
        self.set_subscription_days(telegram_id, days)
        return days


    def add_referral(self, referrer_id: int, referred_id: int) -> bool:
        if referrer_id == referred_id:
            return False
        if self.get_user(referrer_id) is None or self.get_user(referred_id) is None:
            return False
        cur = self.conn.cursor()
        cur.execute("SELECT 1 FROM referrals WHERE referred_id=?", (referred_id,))
        if cur.fetchone():
            return False
        cur.execute(
            "INSERT INTO referrals(referred_id, referrer_id, created_at) VALUES(?,?,?)",
            (referred_id, referrer_id, now().isoformat()),
        )
        cur.execute("UPDATE users SET referrer_id=? WHERE telegram_id=? AND referrer_id IS NULL", (referrer_id, referred_id))
        self.conn.commit()
        return True

    def referral_count(self, referrer_id: int) -> int:
        cur = self.conn.cursor()
        cur.execute("SELECT COUNT(*) AS c FROM referrals WHERE referrer_id=?", (referrer_id,))
        return int(cur.fetchone()["c"])

    def rewarded_referral_steps(self, referrer_id: int) -> int:
        cur = self.conn.cursor()
        cur.execute("SELECT rewarded_count FROM referral_rewards WHERE telegram_id=?", (referrer_id,))
        row = cur.fetchone()
        return int(row["rewarded_count"]) if row else 0

    def reward_referrer_if_needed(self, referrer_id: int) -> int:
        count = self.referral_count(referrer_id)
        expected = count // 5
        rewarded = self.rewarded_referral_steps(referrer_id)
        pending = max(0, expected - rewarded)
        if pending <= 0:
            return 0
        for _ in range(pending):
            self.set_subscription_days(referrer_id, 1)
        cur = self.conn.cursor()
        cur.execute(
            "INSERT INTO referral_rewards(telegram_id, rewarded_count, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(telegram_id) DO UPDATE SET rewarded_count=excluded.rewarded_count, updated_at=excluded.updated_at",
            (referrer_id, expected, now().isoformat()),
        )
        self.conn.commit()
        return pending
db = DB(DB_PATH)


class UserStates(StatesGroup):
    ai = State()
    support_description = State()
    custom_days = State()
    promo_input = State()
    admin_reply = State()
    admin_broadcast = State()
    admin_set_days = State()
    admin_set_user = State()
    promo_redeem = State()


def admin_ids_all() -> set[int]:
    return set(ADMIN_IDS)

def is_admin(user_id: int) -> bool:
    return user_id in admin_ids_all()


def kbd_main() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"Помощник {tg_emoji('ok')}", callback_data="menu:assistant", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text=f"Нейросеть {tg_emoji('accent')}", callback_data="menu:ai", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["accent"])
    kb.button(text=f"Подписка {tg_emoji('spark')}", callback_data="menu:sub", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["spark"])
    kb.button(text=f"Рефералы {tg_emoji('ok')}", callback_data="menu:ref", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text=f"Поддержка {tg_emoji('danger')}", callback_data="menu:support", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["danger"])
    kb.adjust(2, 2, 1)
    return kb.as_markup()

def kbd_back_main() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"В меню {tg_emoji('spark')}", callback_data="menu:main", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["spark"])
    return kb.as_markup()

def kbd_assistant() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"Ответ за меня {tg_emoji('ok')}", callback_data="assistant:reply", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text=f"Цели {tg_emoji('spark')}", callback_data="assistant:goals", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["spark"])
    kb.button(text=f"План дня {tg_emoji('accent')}", callback_data="assistant:plan", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["accent"])
    kb.button(text=f"Текст {tg_emoji('ok')}", callback_data="assistant:text", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text=f"Ситуация {tg_emoji('danger')}", callback_data="assistant:case", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["danger"])
    kb.button(text=f"Прогресс {tg_emoji('spark')}", callback_data="assistant:progress", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["spark"])
    kb.button(text=f"В меню {tg_emoji('accent')}", callback_data="menu:main", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["accent"])
    kb.adjust(2, 2, 2, 1)
    return kb.as_markup()

def kbd_subscriptions() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"1 день {tg_emoji('ok')}", callback_data="sub:pre:1", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text=f"Неделя {tg_emoji('accent')}", callback_data="sub:pre:7", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["accent"])
    kb.button(text=f"Месяц {tg_emoji('spark')}", callback_data="sub:pre:30", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["spark"])
    kb.button(text=f"Год {tg_emoji('danger')}", callback_data="sub:pre:365", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["danger"])
    kb.button(text=f"Промокод {tg_emoji('ok')}", callback_data="sub:promo", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text="Написать свое количество", callback_data="sub:custom", style="primary")
    kb.button(text=f"В меню {tg_emoji('spark')}", callback_data="menu:main", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["spark"])
    kb.adjust(2, 2, 1, 1)
    return kb.as_markup()

def kbd_custom_days(current: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    for d in "123456789":
        kb.button(text=d, callback_data=f"sub:digit:{d}")
    kb.button(text="0", callback_data="sub:digit:0")
    kb.button(text="⌫", callback_data="sub:back", style="primary")
    kb.button(text="🧹 Очистить", callback_data="sub:clear", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["danger"])
    kb.button(text=f"Готово {tg_emoji('ok')}", callback_data="sub:done", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text=f"Отмена {tg_emoji('spark')}", callback_data="menu:sub", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["spark"])
    kb.adjust(3, 3, 3, 2)
    return kb.as_markup()

def kbd_sub_confirm(order_id: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"Подтвердить {tg_emoji('ok')}", callback_data=f"sub:confirm:{order_id}", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text=f"Назад {tg_emoji('spark')}", callback_data="menu:sub", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["spark"])
    kb.adjust(1, 1)
    return kb.as_markup()

def kbd_support() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"Оплата {tg_emoji('spark')}", callback_data="support:problem:Оплата", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["spark"])
    kb.button(text=f"Подписка {tg_emoji('ok')}", callback_data="support:problem:Подписка", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text=f"Нейросеть {tg_emoji('accent')}", callback_data="support:problem:Нейросеть", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["accent"])
    kb.button(text=f"Ошибка {tg_emoji('danger')}", callback_data="support:problem:Ошибка", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["danger"])
    kb.button(text="Написать свою", callback_data="support:custom", style="primary")
    kb.button(text=f"В меню {tg_emoji('spark')}", callback_data="menu:main", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["spark"])
    kb.adjust(2, 2, 1, 1)
    return kb.as_markup()

def kbd_ticket_admin(tid: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"Ответить {tg_emoji('accent')}", callback_data=f"ticket:reply:{tid}", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["accent"])
    kb.button(text=f"Принять {tg_emoji('ok')}", callback_data=f"ticket:accept:{tid}", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text=f"Отклонить {tg_emoji('danger')}", callback_data=f"ticket:reject:{tid}", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["danger"])
    kb.adjust(3)
    return kb.as_markup()

def kbd_order_admin(order_id: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"Выдать подписку {tg_emoji('ok')}", callback_data=f"order:grant:{order_id}", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text=f"Изъять подписку {tg_emoji('danger')}", callback_data=f"order:deny:{order_id}", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["danger"])
    kb.adjust(1, 1)
    return kb.as_markup()

def kbd_admin_main() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()
    kb.button(text=f"Выдача подписки {tg_emoji('ok')}", callback_data="admin:grant_sub", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text=f"Изъятие подписки {tg_emoji('danger')}", callback_data="admin:remove_sub", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["danger"])
    kb.button(text=f"Блокировка {tg_emoji('danger')}", callback_data="admin:ban", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["danger"])
    kb.button(text=f"Разблокировка {tg_emoji('ok')}", callback_data="admin:unban", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.button(text=f"Промокод {tg_emoji('accent')}", callback_data="admin:promo", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["accent"])
    kb.button(text=f"Рассылка {tg_emoji('spark')}", callback_data="admin:broadcast", style="primary", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["spark"])
    kb.button(text=f"Выключить бота {tg_emoji('danger')}", callback_data="admin:bot_off", style="danger", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["danger"])
    kb.button(text=f"Включить бота {tg_emoji('ok')}", callback_data="admin:bot_on", style="success", icon_custom_emoji_id=CUSTOM_EMOJI_IDS["ok"])
    kb.adjust(2, 2, 2, 2)
    return kb.as_markup()

def menu_text(title: str, body: str) -> str:
    return f"<b>{title}</b>\n\n{body}"

def main_menu_text(bot_id: str, active_until: Optional[str]) -> str:
    sub_block = "Подписка не активна."
    if active_until:
        try:
            sub_block = f"Подписка активна до: <b>{fmt_dt(datetime.fromisoformat(active_until))}</b>"
        except Exception:
            pass
    body = (
        "Это центр управления ботом: здесь открывается помощник, нейросеть, подписка и поддержка. "
        "Всё сделано в одном экране, чтобы не терять время на лишние переходы. Нажми нужный раздел и продолжай работу без путаницы.\n\n"
        f"Твой ID в боте: <code>{esc(bot_id)}</code>\n"
        f"{sub_block}\n\n"
        "Цветные кнопки и премиум-эмодзи добавлены для более живого интерфейса."
    )
    return menu_text(f"Главное меню {tg_emoji('spark')}", body)

def assistant_text() -> str:
    body = (
        "Этот раздел собран для быстрых действий без сложных настроек. Здесь можно попросить помочь с ответом, "
        "получить план дня, набросать текст, разобрать ситуацию или посмотреть прогресс. Формулировки короткие, "
        "кнопки понятные, а логика ведёт пользователя по шагам без лишнего шума.\n\n"
        "Под рукой остаются быстрые сценарии: ответ, план, текст, разбор и прогресс."
    )
    return menu_text(f"Помощник {tg_emoji('ok')}", body)

def ai_intro_text() -> str:
    body = (
        "После нажатия кнопки напиши, что нужно сделать, или отправь фото. Бот сам поймёт следующий шаг: "
        "объяснит тему, решит задачу, распознает текст на снимке, разберёт тест или сформулирует ответ. "
        "Режим держится открытым, поэтому можно присылать несколько сообщений подряд.\n\n"
        "Примеры: «реши это», «объясни», «переведи», «что написано на фото?»."
    )
    return menu_text(f"Нейросеть {tg_emoji('accent')}", body)

def sub_intro_text() -> str:
    body = (
        "Выбирай готовый срок или введи свой. Один день стоит 5⭐️, от 10 дней действует скидка -10%, "
        "а от 100 дней — -15%. После выбора бот покажет цену, срок и кнопку подтверждения. Затем администратор "
        "проверяет перевод и вручную выдаёт доступ на нужный срок.\n\n"
        "Готовые периоды уже настроены, а свой срок можно собрать цифрами без лишнего ввода."
    )
    return menu_text(f"Подписка {tg_emoji('spark')}", body)

def support_intro_text() -> str:
    body = (
        "Здесь создаётся тикет с номером, временем и деталями обращения. Сначала выбери популярную проблему "
        "или напиши свою, затем опиши ситуацию. Администрация получит аккуратно оформленное сообщение, "
        "сможет ответить, принять обращение или отклонить его.\n\n"
        "Каждое обращение получает свой номер и уходит в админ-панель в читаемом виде."
    )
    return menu_text(f"Поддержка {tg_emoji('danger')}", body)

def referral_intro_text(bot_id: str, count: int) -> str:
    next_reward_in = 5 - (count % 5) if count % 5 != 0 else 5
    link = f"https://t.me/{BOT_USERNAME or 'YourBotUsername'}?start=ref_{bot_id}"
    body = (
        "Приглашай людей по своей ссылке и получай бонусы автоматически. Каждый новый приглашённый пользователь "
        "приближает следующий подарок: за каждые 5 человек бот добавляет 24 часа подписки. Это удобно, если ты "
        "хочешь продлевать доступ без лишних платежей и видеть рост своей сети прямо внутри бота.\n\n"
        f"Твой код: <code>{esc(bot_id)}</code>\n"
        f"Приглашено: <b>{count}</b>\n"
        f"До следующего бонуса осталось: <b>{next_reward_in}</b>\n"
        f"Ссылка: <code>{esc(link)}</code>"
    )
    return menu_text(f"Рефералы {tg_emoji('ok')}", body)

def admin_intro_text() -> str:
    body = (
        "Панель открывает полный набор управления: выдача и изъятие подписки, блокировка и разблокировка, "
        "создание промокодов на подписку, массовая рассылка и переключатель состояния бота. Если бот выключен, "
        "обычные меню не работают, но админ-панель остаётся доступной только для администраторов.\n\n"
        "Красные кнопки — опасные действия, зелёные — подтверждение, синие — навигация."
    )
    return menu_text(f"Админ-панель {tg_emoji('danger')}", body)

def format_order_text(order, username: str, bot_id: str) -> str:
    return menu_text(
        "Заявка на подписку",
        (
            f"Пользователь: @{esc(username) if username else 'без username'}\n"
            f"Telegram ID: <code>{order['telegram_id']}</code>\n"
            f"ID в боте: <code>{esc(bot_id)}</code>\n"
            f"Время заявки: <b>{fmt_dt(datetime.fromisoformat(order['created_at']))}</b>\n\n"
            f"Период: <b>{esc(sub_label(int(order['days'])))}</b>\n"
            f"Стоимость: <b>{order['price']}⭐</b>\n"
            f"Номер заявки: <code>{order['order_id']}</code>\n\n"
            f"Проверка вручную. После подтверждения админ выдаёт подписку пользователю."
        ),
    )

def format_ticket_text(ticket) -> str:
    return menu_text(
        "Новый тикет",
        (
            f"Тикет: <code>{ticket['ticket_id']}</code>\n"
            f"Пользователь: @{esc(ticket['username']) if ticket['username'] else 'без username'}\n"
            f"Telegram ID: <code>{ticket['telegram_id']}</code>\n"
            f"ID в боте: <code>{ticket['bot_id']}</code>\n"
            f"Время жалобы: <b>{fmt_dt(datetime.fromisoformat(ticket['created_at']))}</b>\n\n"
            f"Проблема: <b>{esc(ticket['problem'])}</b>\n"
            f"Описание:\n{esc(ticket['description'])}"
        ),
    )

def build_ai_client():
    if not AsyncOpenAI:
        return None

    api_key = OPENAI_API_KEY or OPENROUTER_API_KEY
    if not api_key:
        return None

    default_headers = {}
    if OPENROUTER_SITE_URL:
        default_headers["HTTP-Referer"] = OPENROUTER_SITE_URL
    if OPENROUTER_APP_NAME:
        default_headers["X-OpenRouter-Title"] = OPENROUTER_APP_NAME

    kwargs = {"api_key": api_key}
    if OPENROUTER_API_KEY and not OPENAI_API_KEY:
        kwargs["base_url"] = OPENROUTER_BASE_URL
        if default_headers:
            kwargs["default_headers"] = default_headers
    elif default_headers:
        # Safe to pass through if the SDK version supports it.
        kwargs["default_headers"] = default_headers
    return AsyncOpenAI(**kwargs)


openai_client = build_ai_client()

async def ai_answer(text: str, image_path: Optional[str] = None) -> str:
    if not openai_client:
        raise RuntimeError("OpenAI/OpenRouter API key is not configured")
    content = [{"type": "input_text", "text": text}]
    if image_path:
        with open(image_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("utf-8")
        content.append({
            "type": "input_image",
            "image_url": f"data:image/jpeg;base64,{b64}",
        })
    response = await openai_client.responses.create(
        model=OPENROUTER_MODEL if OPENROUTER_API_KEY and not OPENAI_API_KEY else OPENAI_MODEL,
        input=[{
            "role": "user",
            "content": content,
        }],
    )
    return response.output_text.strip()

router = Router()


@router.message(CommandStart())
async def start(message: Message, command: CommandObject):
    if db.is_banned(message.from_user.id):
        await message.answer("Доступ ограничен.")
        return
    if not db.bot_enabled() and not is_admin(message.from_user.id):
        await message.answer("Бот сейчас выключен. Администрация может управлять им через /admin.")
        return

    referral_referrer = None
    args = (command.args or "").strip()
    if args:
        ref_code = args[4:] if args.startswith("ref_") else args
        ref_user = db.get_user_by_bot_id(ref_code)
        if ref_user and int(ref_user["telegram_id"]) != message.from_user.id:
            referral_referrer = int(ref_user["telegram_id"])

    bot_id = db.ensure_user(message.from_user, referrer_id=referral_referrer)
    if referral_referrer and db.add_referral(referral_referrer, message.from_user.id):
        rewards = db.reward_referrer_if_needed(referral_referrer)
        if rewards > 0:
            try:
                await message.bot.send_message(
                    referral_referrer,
                    menu_text(
                        "Реферальный бонус",
                        f"Тебе начислено <b>{rewards}</b> суток подписки за приглашения. Бонус выдан автоматически после набора каждых 5 человек."
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
    sub = db.get_subscription(message.from_user.id)
    active_until = sub["active_until"] if sub else None
    await message.answer(
        main_menu_text(bot_id, active_until),
        reply_markup=kbd_main(),
        parse_mode=ParseMode.HTML,
    )

@router.message(Command("admin"))
async def admin_cmd(message: Message):
    if not is_admin(message.from_user.id):
        return
    bot_id = db.ensure_user(message.from_user)
    await message.answer(admin_intro_text(), reply_markup=kbd_admin_main(), parse_mode=ParseMode.HTML)

@router.message(Command("help"))
async def help_cmd(message: Message):
    await message.answer("Открой главное меню и выбери раздел.", reply_markup=kbd_main())

@router.callback_query(F.data == "menu:main")
async def menu_main(cb: CallbackQuery, state: FSMContext):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    await state.clear()
    bot_id = db.ensure_user(cb.from_user)
    sub = db.get_subscription(cb.from_user.id)
    active_until = sub["active_until"] if sub else None
    await cb.message.edit_text(main_menu_text(bot_id, active_until), reply_markup=kbd_main(), parse_mode=ParseMode.HTML)
    await cb.answer()

@router.callback_query(F.data == "menu:assistant")
async def menu_assistant(cb: CallbackQuery):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    await cb.message.edit_text(assistant_text(), reply_markup=kbd_assistant(), parse_mode=ParseMode.HTML)
    await cb.answer()

@router.callback_query(F.data == "menu:ai")
async def menu_ai(cb: CallbackQuery, state: FSMContext):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    await state.set_state(UserStates.ai)
    await cb.message.edit_text(ai_intro_text(), reply_markup=kbd_back_main(), parse_mode=ParseMode.HTML)
    await cb.answer()

@router.callback_query(F.data == "menu:sub")
async def menu_sub(cb: CallbackQuery):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    await cb.message.edit_text(sub_intro_text(), reply_markup=kbd_subscriptions(), parse_mode=ParseMode.HTML)
    await cb.answer()

@router.callback_query(F.data == "menu:support")
async def menu_support(cb: CallbackQuery, state: FSMContext):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    await state.clear()
    await cb.message.edit_text(support_intro_text(), reply_markup=kbd_support(), parse_mode=ParseMode.HTML)
    await cb.answer()


@router.callback_query(F.data == "menu:ref")
async def menu_ref(cb: CallbackQuery):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    bot_id = db.ensure_user(cb.from_user)
    count = db.referral_count(cb.from_user.id)
    await cb.message.edit_text(
        referral_intro_text(bot_id, count),
        reply_markup=kbd_back_main(),
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()
@router.callback_query(F.data.startswith("assistant:"))
async def assistant_cb(cb: CallbackQuery):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    mapping = {
        "reply": "Отправь сообщение или опиши ситуацию, и я помогу сформулировать ответ.",
        "goals": "Здесь можно подключить цели и прогресс, чтобы бот следил за движением к результату.",
        "plan": "Здесь можно генерировать план дня и подстраивать его под ритм пользователя.",
        "text": "Здесь можно создавать сообщения, посты и короткие тексты под нужный стиль.",
        "case": "Здесь можно разбирать сложные ситуации и давать понятную схему действий.",
        "progress": "Здесь можно показывать серию дней, активность и достижения.",
    }
    key = cb.data.split(":", 1)[1]
    await cb.message.answer(mapping.get(key, "Раздел скоро будет доступен."))
    await cb.answer()

@router.message(UserStates.ai, F.text)
async def ai_text(message: Message):
    if db.is_banned(message.from_user.id):
        return
    if not db.bot_enabled() and not is_admin(message.from_user.id):
        return
    bot_id = db.ensure_user(message.from_user)
    answer = await ai_answer(message.text.strip())
    await message.answer(
        menu_text("Ответ нейросети", f"{answer}\n\nID в боте: <code>{bot_id}</code>"),
        reply_markup=kbd_back_main(),
        parse_mode=ParseMode.HTML,
    )

@router.message(UserStates.ai, F.photo)
async def ai_photo(message: Message, bot: Bot):
    if db.is_banned(message.from_user.id):
        return
    if not db.bot_enabled() and not is_admin(message.from_user.id):
        return
    db.ensure_user(message.from_user)
    photo = message.photo[-1]
    file = await bot.get_file(photo.file_id)
    with tempfile.NamedTemporaryFile(delete=False, suffix=".jpg", dir=str(MEDIA_DIR)) as tmp:
        await bot.download_file(file.file_path, destination=tmp.name)
        path = tmp.name
    prompt = message.caption.strip() if message.caption else "Реши это"
    answer = await ai_answer(prompt, image_path=path)
    await message.answer(
        menu_text("Ответ по фото", answer),
        reply_markup=kbd_back_main(),
        parse_mode=ParseMode.HTML,
    )

@router.callback_query(F.data.startswith("sub:pre:"))
async def sub_pre(cb: CallbackQuery):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    days = int(cb.data.split(":")[-1])
    price = calc_price(days)
    order_id = db.create_order(cb.from_user.id, days, price)
    user = cb.from_user
    user_row = db.get_user(user.id)
    bot_id = user_row["bot_id"] if user_row else db.ensure_user(user)
    text = menu_text(
        "Подписка к оплате",
        (
            f"Период: <b>{esc(sub_label(days))}</b>\n"
            f"Стоимость: <b>{price}⭐</b>\n"
            f"Цена за 1 день: <b>5⭐</b>\n"
            f"Скидка после 10 дней: <b>-10%</b>\n"
            f"Скидка после 100 дней: <b>-15%</b>\n\n"
            f"Номер заявки: <code>{order_id}</code>\n"
            f"Твой ID в боте: <code>{bot_id}</code>\n\n"
            f"Сначала отправь звезды или подарок на {esc(SUPPORT_GIFT_USERNAME)}, "
            f"потом нажми «Подтвердить». Администратор проверит перевод вручную и выдаст доступ."
        ),
    )
    await cb.message.edit_text(text, reply_markup=kbd_sub_confirm(order_id), parse_mode=ParseMode.HTML)
    await cb.answer()

@router.callback_query(F.data == "sub:custom")
async def sub_custom(cb: CallbackQuery, state: FSMContext):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    await state.set_state(UserStates.custom_days)
    await state.update_data(digits="")
    await cb.message.edit_text(
        menu_text(
            "Свое количество дней",
            "Напиши свое количество дней подписки с помощью кнопок ниже. Когда число будет готово, нажми «Готово». "
            "После расчета бот покажет цену, срок и кнопку подтверждения. Цена считается автоматически: 5⭐ за 1 день, "
            "а скидки применяются в зависимости от выбранного срока."
        ),
        reply_markup=kbd_custom_days(""),
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()

@router.callback_query(F.data == "sub:promo")
async def sub_promo(cb: CallbackQuery, state: FSMContext):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    await state.set_state(UserStates.promo_redeem)
    await cb.message.edit_text(
        menu_text(
            "Промокод",
            "Отправь промокод следующим сообщением. Если код активен, бот добавит дни подписки автоматически. "
            "Промокоды создаются администрацией и могут иметь ограниченное число использований."
        ),
        reply_markup=kbd_back_main(),
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()

@router.callback_query(UserStates.custom_days, F.data.startswith("sub:digit:"))
async def sub_digit(cb: CallbackQuery, state: FSMContext):
    digit = cb.data.split(":")[-1]
    data = await state.get_data()
    digits = str(data.get("digits", "")) + digit
    await state.update_data(digits=digits)
    await cb.message.edit_text(
        menu_text("Свое количество дней", f"Текущее значение: <b>{esc(digits)}</b>\n\nНажми «Готово», когда закончишь."),
        reply_markup=kbd_custom_days(digits),
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()

@router.callback_query(UserStates.custom_days, F.data == "sub:back")
async def sub_back(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    digits = str(data.get("digits", ""))[:-1]
    await state.update_data(digits=digits)
    await cb.message.edit_text(
        menu_text("Свое количество дней", f"Текущее значение: <b>{esc(digits or '—')}</b>\n\nНажми «Готово», когда закончишь."),
        reply_markup=kbd_custom_days(digits),
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()

@router.callback_query(UserStates.custom_days, F.data == "sub:clear")
async def sub_clear(cb: CallbackQuery, state: FSMContext):
    await state.update_data(digits="")
    await cb.message.edit_text(
        menu_text("Свое количество дней", "Текущее значение: <b>—</b>\n\nНажми цифры и затем «Готово»."),
        reply_markup=kbd_custom_days(""),
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()

@router.callback_query(UserStates.custom_days, F.data == "sub:done")
async def sub_done(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    digits = str(data.get("digits", "")).lstrip("0")
    if not digits:
        await cb.answer("Сначала введи число", show_alert=True)
        return
    days = int(digits)
    if days <= 0:
        await cb.answer("Некорректное число", show_alert=True)
        return
    await state.clear()
    price = calc_price(days)
    order_id = db.create_order(cb.from_user.id, days, price)
    user_row = db.get_user(cb.from_user.id)
    bot_id = user_row["bot_id"] if user_row else db.ensure_user(cb.from_user)
    text = menu_text(
        "Подписка к оплате",
        (
            f"Период: <b>{days} дней</b>\n"
            f"Стоимость: <b>{price}⭐</b>\n"
            f"Цена за 1 день: <b>5⭐</b>\n"
            f"Скидка после 10 дней: <b>-10%</b>\n"
            f"Скидка после 100 дней: <b>-15%</b>\n\n"
            f"Номер заявки: <code>{order_id}</code>\n"
            f"Твой ID в боте: <code>{bot_id}</code>\n\n"
            f"После отправки звезд/подарка на {esc(SUPPORT_GIFT_USERNAME)} нажми «Подтвердить»."
        ),
    )
    await cb.message.edit_text(text, reply_markup=kbd_sub_confirm(order_id), parse_mode=ParseMode.HTML)
    await cb.answer()

@router.callback_query(F.data.startswith("sub:confirm:"))
async def sub_confirm(cb: CallbackQuery):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    order_id = cb.data.split(":")[-1]
    order = db.get_order(order_id)
    if not order:
        await cb.answer("Заявка не найдена", show_alert=True)
        return
    user = cb.from_user
    user_row = db.get_user(user.id)
    bot_id = user_row["bot_id"] if user_row else db.ensure_user(user)
    text = format_order_text(order, user.username or "", bot_id)
    await send_to_admins(cb.bot, text, reply_markup=kbd_order_admin(order_id))
    await cb.message.edit_text(
        menu_text(
            "Заявка отправлена",
            "Администрация получила заявку на проверку. После подтверждения переводов подписка будет выдана вручную."
        ),
        reply_markup=kbd_back_main(),
        parse_mode=ParseMode.HTML,
    )
    db.set_order_status(order_id, "waiting_admin")
    await cb.answer("Отправлено")

@router.callback_query(F.data.startswith("order:"))
async def order_admin(cb: CallbackQuery):
    if not is_admin(cb.from_user.id):
        await cb.answer("Недостаточно прав", show_alert=True)
        return
    _, action, order_id = cb.data.split(":", 2)
    order = db.get_order(order_id)
    if not order:
        await cb.answer("Заявка не найдена", show_alert=True)
        return
    user_id = int(order["telegram_id"])
    days = int(order["days"])
    price = int(order["price"])
    if action == "grant":
        active_until = db.set_subscription_days(user_id, days)
        db.set_order_status(order_id, "approved")
        await cb.bot.send_message(
            user_id,
            menu_text(
                "Подписка выдана",
                f"Срок: <b>{esc(sub_label(days))}</b>\n"
                f"Действует до: <b>{fmt_dt(active_until)}</b>\n\n"
                "Подписка активирована после проверки администратором. Спасибо за оплату."
            ),
            parse_mode=ParseMode.HTML,
        )
        await cb.message.edit_text(cb.message.text + "\n\n✅ Подписка выдана пользователю.", parse_mode=ParseMode.HTML)
        await cb.answer("Готово")
        return
    if action == "deny":
        db.set_order_status(order_id, "rejected")
        await cb.bot.send_message(
            user_id,
            menu_text(
                "Оплата не подтверждена",
                "Администрация не подтвердила заявку. Если это ошибка, напиши в поддержку и приложи детали."
            ),
            parse_mode=ParseMode.HTML,
        )
        await cb.message.edit_text(cb.message.text + "\n\n❌ Заявка отклонена.", parse_mode=ParseMode.HTML)
        await cb.answer("Отклонено")
        return

@router.callback_query(F.data.startswith("support:problem:"))
async def support_problem(cb: CallbackQuery, state: FSMContext):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    problem = cb.data.split(":", 2)[2]
    await state.set_state(UserStates.support_description)
    await state.update_data(problem=problem)
    await cb.message.edit_text(
        menu_text(
            "Описание проблемы",
            f"Выбрано: <b>{esc(problem)}</b>\n\nТеперь подробно опиши, что случилось. "
            "Чем точнее описание, тем быстрее администрация поймёт ситуацию."
        ),
        reply_markup=kbd_back_main(),
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()

@router.callback_query(F.data == "support:custom")
async def support_custom(cb: CallbackQuery, state: FSMContext):
    if db.is_banned(cb.from_user.id):
        await cb.answer()
        return
    if not db.bot_enabled() and not is_admin(cb.from_user.id):
        await cb.answer("Бот выключен", show_alert=True)
        return
    await state.set_state(UserStates.support_description)
    await state.update_data(problem="Своя проблема")
    await cb.message.edit_text(
        menu_text(
            "Своя проблема",
            "Напиши короткое название проблемы в следующем сообщении, а затем развернутое описание. "
            "Это нужно, чтобы тикет пришёл администрации в аккуратном виде и с понятной категорией."
        ),
        reply_markup=kbd_back_main(),
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()

@router.message(UserStates.support_description, F.text)
async def support_desc(message: Message, state: FSMContext):
    if db.is_banned(message.from_user.id):
        return
    if not db.bot_enabled() and not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    problem = str(data.get("problem", "Своя проблема"))
    bot_id = db.ensure_user(message.from_user)
    tid = db.create_ticket(message.from_user.id, message.from_user.username or "", bot_id, problem, message.text.strip())
    ticket = db.get_ticket(tid)
    await send_to_admins(message.bot, format_ticket_text(ticket), reply_markup=kbd_ticket_admin(tid))
    await state.clear()
    await message.answer(
        menu_text(
            "Тикет создан",
            f"Номер тикета: <code>{tid}</code>\n\n"
            "Мы отправили обращение администрации. Ожидай ответ в чате, если администратор ответит через кнопку."
        ),
        reply_markup=kbd_main(),
        parse_mode=ParseMode.HTML,
    )

@router.callback_query(F.data.startswith("ticket:"))
async def ticket_admin(cb: CallbackQuery, state: FSMContext):
    if not is_admin(cb.from_user.id):
        await cb.answer("Недостаточно прав", show_alert=True)
        return
    _, action, tid = cb.data.split(":", 2)
    ticket = db.get_ticket(tid)
    if not ticket:
        await cb.answer("Тикет не найден", show_alert=True)
        return
    if action == "reply":
        await state.set_state(UserStates.admin_reply)
        await state.update_data(ticket_id=tid, user_id=int(ticket["telegram_id"]))
        await cb.message.reply(f"Напиши ответ для тикета <code>{tid}</code> следующим сообщением.", parse_mode=ParseMode.HTML)
        await cb.answer("Жду ответ")
        return
    if action == "accept":
        db.set_ticket_status(tid, "accepted", handled_by=cb.from_user.id)
        await cb.bot.send_message(
            int(ticket["telegram_id"]),
            menu_text("Тикет принят", "Администрация увидела обращение и взяла его в работу."),
            parse_mode=ParseMode.HTML,
        )
        await cb.message.edit_text(cb.message.text + "\n\n✅ Принято.", parse_mode=ParseMode.HTML)
        await cb.answer("Принято")
        return
    if action == "reject":
        db.set_ticket_status(tid, "rejected", handled_by=cb.from_user.id)
        await cb.bot.send_message(
            int(ticket["telegram_id"]),
            menu_text("Тикет отклонён", "Администрация отклонила обращение."),
            parse_mode=ParseMode.HTML,
        )
        await cb.message.edit_text(cb.message.text + "\n\n❌ Отклонено.", parse_mode=ParseMode.HTML)
        await cb.answer("Отклонено")
        return

@router.message(UserStates.admin_reply, F.text)
async def admin_reply_send(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    tid = str(data["ticket_id"])
    user_id = int(data["user_id"])
    reply = message.text.strip()
    db.set_ticket_reply(tid, reply, message.from_user.id)
    await message.bot.send_message(
        user_id,
        menu_text("Пришел ответ от администрации", f"{reply}\n\nВремя ответа: <b>{fmt_dt(now())}</b>"),
        parse_mode=ParseMode.HTML,
    )
    await state.clear()
    await message.answer(f"Ответ по тикету <code>{tid}</code> отправлен.", parse_mode=ParseMode.HTML)

@router.message(UserStates.promo_redeem, F.text)
async def promo_redeem(message: Message, state: FSMContext):
    if db.is_banned(message.from_user.id):
        return
    if not db.bot_enabled() and not is_admin(message.from_user.id):
        return
    code = message.text.strip().upper()
    days = db.redeem_promo(code, message.from_user.id)
    if not days:
        await message.answer(menu_text("Промокод", "Код не найден или уже закончились его использования."), reply_markup=kbd_main(), parse_mode=ParseMode.HTML)
        return
    sub = db.get_subscription(message.from_user.id)
    until = datetime.fromisoformat(sub["active_until"]) if sub and sub["active_until"] else now()
    await state.clear()
    await message.answer(
        menu_text(
            "Промокод активирован",
            f"Начислено: <b>{days}</b> дней\n"
            f"Подписка действует до: <b>{fmt_dt(until)}</b>\n\n"
            "Спасибо. Код применён успешно."
        ),
        reply_markup=kbd_main(),
        parse_mode=ParseMode.HTML,
    )

@router.message(Command("admin"))
async def admin_panel(message: Message):
    if not is_admin(message.from_user.id):
        return
    db.ensure_user(message.from_user)
    await message.answer(admin_intro_text(), reply_markup=kbd_admin_main(), parse_mode=ParseMode.HTML)

@router.callback_query(F.data.startswith("admin:"))
async def admin_cb(cb: CallbackQuery, state: FSMContext):
    if not is_admin(cb.from_user.id):
        await cb.answer("Недостаточно прав", show_alert=True)
        return
    action = cb.data.split(":", 1)[1]
    if action == "grant_sub":
        await state.set_state(UserStates.admin_set_user)
        await state.update_data(admin_action="grant_sub")
        await cb.message.answer("Отправь Telegram ID пользователя для выдачи подписки.")
    elif action == "remove_sub":
        await state.set_state(UserStates.admin_set_user)
        await state.update_data(admin_action="remove_sub")
        await cb.message.answer("Отправь Telegram ID пользователя для изъятия подписки.")
    elif action == "ban":
        await state.set_state(UserStates.admin_set_user)
        await state.update_data(admin_action="ban")
        await cb.message.answer("Отправь Telegram ID пользователя для блокировки.")
    elif action == "unban":
        await state.set_state(UserStates.admin_set_user)
        await state.update_data(admin_action="unban")
        await cb.message.answer("Отправь Telegram ID пользователя для разблокировки.")
    elif action == "promo":
        await state.set_state(UserStates.admin_set_days)
        await state.update_data(admin_action="promo_days")
        await cb.message.answer("Отправь количество дней для промокода.")
    elif action == "broadcast":
        await state.set_state(UserStates.admin_broadcast)
        await cb.message.answer("Отправь текст рассылки.")
    elif action == "bot_off":
        db.set_bot_enabled(False)
        await cb.message.edit_text(admin_intro_text() + "\n\nБот выключен.", reply_markup=kbd_admin_main(), parse_mode=ParseMode.HTML)
        await cb.answer("Выключено")
    elif action == "bot_on":
        db.set_bot_enabled(True)
        await cb.message.edit_text(admin_intro_text() + "\n\nБот включён.", reply_markup=kbd_admin_main(), parse_mode=ParseMode.HTML)
        await cb.answer("Включено")

@router.message(UserStates.admin_set_user, F.text)
async def admin_user_target(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    action = data.get("admin_action")
    target = message.text.strip()
    if not target.isdigit():
        await message.answer("Нужен числовой Telegram ID.")
        return
    target_id = int(target)
    user = db.get_user(target_id)
    if action == "grant_sub":
        await state.set_state(UserStates.admin_set_days)
        await state.update_data(admin_action="grant_sub_days", target_id=target_id)
        await message.answer("Отправь количество дней для подписки.")
    elif action == "remove_sub":
        db.remove_subscription(target_id)
        await state.clear()
        await message.answer(f"Подписка пользователя <code>{target_id}</code> удалена.", parse_mode=ParseMode.HTML)
    elif action == "ban":
        db.ban_user(target_id, True)
        await state.clear()
        await message.answer(f"Пользователь <code>{target_id}</code> заблокирован.", parse_mode=ParseMode.HTML)
    elif action == "unban":
        db.ban_user(target_id, False)
        await state.clear()
        await message.answer(f"Пользователь <code>{target_id}</code> разблокирован.", parse_mode=ParseMode.HTML)

@router.message(UserStates.admin_set_days, F.text)
async def admin_days_handler(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    action = data.get("admin_action")
    if action == "promo_days":
        if not message.text.strip().isdigit():
            await message.answer("Нужны только цифры.")
            return
        await state.update_data(days=int(message.text.strip()))
        await state.set_state(UserStates.promo_input)
        await message.answer("Отправь промокод латиницей или цифрами.")
        return
    if action == "grant_sub_days":
        if not message.text.strip().isdigit():
            await message.answer("Нужны только цифры.")
            return
        target_id = int(data["target_id"])
        days = int(message.text.strip())
        until = db.set_subscription_days(target_id, days)
        await state.clear()
        await message.answer(
            f"Подписка выдана пользователю <code>{target_id}</code> до <b>{fmt_dt(until)}</b>.",
            parse_mode=ParseMode.HTML,
        )

@router.message(UserStates.promo_input, F.text)
async def admin_promo_create(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    days = int(data["days"])
    code = message.text.strip().upper()
    db.create_promo(code, days, uses=1, admin_id=message.from_user.id)
    await state.clear()
    await message.answer(f"Промокод <code>{code}</code> создан на <b>{days}</b> дней.", parse_mode=ParseMode.HTML)

@router.message(UserStates.admin_broadcast, F.text)
async def admin_broadcast(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    text = message.text.strip()
    cur = db.conn.cursor()
    cur.execute("SELECT telegram_id FROM users WHERE is_banned=0")
    ids = [row["telegram_id"] for row in cur.fetchall()]
    sent = 0
    for uid in ids:
        if not db.bot_enabled() and uid not in ADMIN_IDS:
            continue
        try:
            await message.bot.send_message(uid, menu_text("Рассылка", text), parse_mode=ParseMode.HTML)
            sent += 1
        except Exception:
            pass
    await state.clear()
    await message.answer(f"Рассылка завершена. Отправлено: {sent}")

@router.message()
async def fallback(message: Message):
    if db.is_banned(message.from_user.id):
        return
    if not db.bot_enabled() and not is_admin(message.from_user.id):
        await message.answer("Бот выключен. Админ-панель доступна только администраторам.")
        return
    await message.answer("Открой главное меню.", reply_markup=kbd_main())

async def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is required")
    if not ADMIN_IDS:
        logger.warning("ADMIN_IDS is empty. /admin will be unavailable.")
    bot = Bot(BOT_TOKEN, parse_mode=ParseMode.HTML)
    me = await bot.get_me()
    global BOT_USERNAME
    BOT_USERNAME = BOT_USERNAME or me.username or ""
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
