#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
giftbot.py v4.5 — مراقبة هدايا + نشر في قناة + تحكم كامل بالأسعار
Secrets: SESSION | OWNER | BOT_TOKEN | CHAT_ID | CHANNEL_ID
"""
import asyncio, os, sys, json, time, logging

import aiohttp
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl import functions, types
from telethon.errors import FloodWaitError
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

API_ID    = int(os.getenv("API_ID", "2040"))
API_HASH  = os.getenv("API_HASH", "b18441a1ff607e10a989891a5462e627")
SESSION   = os.getenv("SESSION", "")
OWNER     = os.getenv("OWNER", "")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID   = os.getenv("CHAT_ID", "")
CHANNEL   = os.getenv("CHANNEL_ID", "")

INTERVAL       = float(os.getenv("INTERVAL", "2.0"))
SCAN_PER_CYCLE = int(os.getenv("SCAN_PER_CYCLE", "10"))
DEDUP_MIN      = int(os.getenv("DEDUP_MIN", "30"))

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("giftbot")

CONFIG = "config.json"
DEFAULT = {"min_price": 50, "max_price": 300, "gift_ids": [], "dedup_min": DEDUP_MIN,
           "models": [], "backdrops": [], "symbols": [], "post_channel": True}

def load_cfg():
    try:
        c = json.load(open(CONFIG, encoding="utf-8"))
        for k, v in DEFAULT.items():
            c.setdefault(k, v)
        return c
    except Exception:
        return dict(DEFAULT)

def save_cfg(c):
    json.dump(c, open(CONFIG, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

CFG = load_cfg()

def do_login():
    print("\n>>> أدخل رقمك مثل +9647xxxxxxxxx\n")
    with TelegramClient(StringSession(), API_ID, API_HASH) as c:
        s = c.session.save()
        print("\n═══════ انسخ السطر ═══════")
        print(s)
        print("══════════════════════════\n")
        open("SESSION.txt", "w").write(s + "\n")
        try:
            c.send_message("me", f"🔑 **SESSION:**\n`{s}`")
            print("✅ تم إرسال السيشن إلى الرسائل المحفوظة.")
        except Exception as e:
            print(f"⚠️ تعذر إرسال السيشن للرسائل المحفوظة: {e}")

_http = None

async def send_to(chat, text):
    global _http
    if not (BOT_TOKEN and chat):
        return False
    if _http is None or _http.closed:
        _http = aiohttp.ClientSession()
    try:
        async with _http.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={
                "chat_id": chat,
                "text": text,
                "
