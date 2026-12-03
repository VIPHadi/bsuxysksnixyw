#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
giftbot.py v4.6 — مراقبة هدايا + نشر في قناة + تحكم كامل بالأسعار
Secrets: SESSION | OWNER | BOT_TOKEN | CHAT_ID | CHANNEL_ID
"""
import asyncio
import json
import logging
import os
import sys
import time

import aiohttp
from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession
from telethon.tl import functions, types
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

API_ID = int(os.getenv("API_ID", "2040"))
API_HASH = os.getenv("API_HASH", "b18441a1ff607e10a989891a5462e627")
SESSION = os.getenv("SESSION", "")
OWNER = os.getenv("OWNER", "")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")
CHANNEL = os.getenv("CHANNEL_ID", "")

INTERVAL = float(os.getenv("INTERVAL", "2.0"))
SCAN_PER_CYCLE = int(os.getenv("SCAN_PER_CYCLE", "10"))
DEDUP_MIN = int(os.getenv("DEDUP_MIN", "30"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("giftbot")

CONFIG = "config.json"
DEFAULT = {
    "min_price": 50,
    "max_price": 300,
    "gift_ids": [],
    "dedup_min": DEDUP_MIN,
    "models": [],
    "backdrops": [],
    "symbols": [],
    "post_channel": True,
}


def load_cfg():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            c = json.load(f)
        for k, v in DEFAULT.items():
            c.setdefault(k, v)
        return c
    except Exception:
        return dict(DEFAULT)


def save_cfg(c):
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=2)


CFG = load_cfg()


def do_login():
    print("\n>>> أدخل رقمك مثل +9647xxxxxxxxx\n")
    with TelegramClient(StringSession(), API_ID, API_HASH) as c:
        s = c.session.save()
        print("\n═══════ انسخ السطر ═══════")
        print(s)
        print("══════════════════════════\n")
        with open("SESSION.txt", "w", encoding="utf-8") as f:
            f.write(s + "\n")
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
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=aiohttp.ClientTimeout(total=10),
        ) as r:
            body = await r.text()
            if r.status != 200:
                log.warning("فشل الإرسال إلى %s (%s): %s", chat, r.status, body[:200])
                return False
            log.info("تم الإرسال بنجاح إلى %s", chat)
            return True
    except Exception as e:
        log.warning("خطأ إرسال إلى %s: %s", chat, e)
        return False


async def publish(text):
    tasks = []
    targets = []
    if CHAT_ID:
        targets.append(("BOT/DM", CHAT_ID))
        tasks.append(send_to(CHAT_ID, text))
    if CHANNEL and CFG.get("post_channel", True):
        targets.append(("CHANNEL", CHANNEL))
        tasks.append(send_to(CHANNEL, text))
    if not tasks:
        log.warning("لا يوجد CHAT_ID ولا CHANNEL مفعل للإرسال!")
        return False
    results = await asyncio.gather(*tasks, return_exceptions=True)
    ok_any = False
    for (label, target), res in zip(targets, results):
        if res is True:
            ok_any = True
        else:
            log.warning("تحقق من الوجهة [%s] (%s): %s", label, target, res)
    return ok_any


def attrs_of(g):
    out = {"model": "", "backdrop": "", "symbol": ""}
    for a in (getattr(g, "attributes", None) or []):
        if isinstance(a, types.StarGiftAttributeModel):
            out["model"] = getattr(a, "name", "") or ""
        elif isinstance(a, types.StarGiftAttributeBackdrop):
            out["backdrop"] = getattr(a, "name", "") or ""
        elif isinstance(a, types.StarGiftAttributePattern):
            out["symbol"] = getattr(a, "name", "") or ""
    return out


def price_of(g):
    for attr in ("resale_amount", "price", "resale_stars", "stars", "sell_price"):
        val = getattr(g, attr, None)
        if val is None:
            continue
        items = val if isinstance(val, (list, tuple)) else [val]
        for it in items:
            # تجاهل الأسعار بالـ TON، نحتاج النجوم فقط
            if type(it).__name__ == "StarsTON":
                continue
            if isinstance(it, (int, float)) and not isinstance(it, bool):
                amt = it
            else:
                amt = getattr(it, "amount", None)
            if isinstance(amt, (int, float)) and not isinstance(amt, bool) and amt > 0:
                return int(amt)
    return 0


def id_of(g):
    val = getattr(g, "id", None)
    if val is None:
        val = getattr(g, "gift_id", 0)
    return int(val or 0)


def num_of(g):
    val = getattr(g, "num", None)
    return int(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else 0


def passes_filters(g):
    gid = id_of(g)
    price = price_of(g)
    if not gid or price <= 0:
        return False
    if price < int(CFG["min_price"]) or price > int(CFG["max_price"]):
        return False
    if CFG["gift_ids"] and gid not in [int(x) for x in CFG["gift_ids"]]:
        return False
    a = attrs_of(g)
    for key, ck in (("model", "models"), ("backdrop", "backdrops"), ("symbol", "symbols")):
        wanted = [str(x).strip().lower() for x in (CFG.get(ck) or []) if str(x).strip()]
        if wanted and a[key].strip().lower() not in wanted:
            return False
    return True


def text_of(g):
    a = attrs_of(g)
    gid = id_of(g)
    price = price_of(g)
    num = num_of(g)
    return (
        "✨ <b>فرصة هدية مميزة!</b> ✨\n"
        "────────────────────\n"
        f"⭐ <b>السعر:</b> <code>{price}</code> نجمة\n"
        f"🆔 <b>المعرّف:</b> <code>{gid}</code>  |  🔢 <b>الرقم:</b> <code>{num or '—'}</code>\n"
        f"🎨 <b>الموديل:</b> <b>{a['model'] or 'الكل'}</b>\n"
        f"🖼 <b>الخلفية:</b> <b>{a['backdrop'] or 'الكل'}</b>\n"
        f"✨ <b>الرمز:</b> <b>{a['symbol'] or 'الكل'}</b>\n"
        "────────────────────\n"
        "⚡ <i>سارع بالشراء قبل نفاد العرض!</i>"
    )


seen = {}


def is_new(g):
    gid = id_of(g)
    num = num_of(g)
    price = price_of(g)
    key = (gid, num, price)
    now = time.time()
    for k in list(seen):
        if now - seen[k] > int(CFG["dedup_min"]) * 60:
            seen.pop(k)
    if key in seen:
        return False
    seen[key] = now
    return True


client = TelegramClient(
    StringSession(SESSION) if SESSION else StringSession(),
    API_ID,
    API_HASH,
)

rr_index, gift_cache, cache_time = 0, [], 0
adaptive_delay = INTERVAL
raw_sample_printed = False


async def refresh_gift_ids():
    global gift_cache, cache_time
    if time.time() - cache_time < 300 and gift_cache:
        return gift_cache
    try:
        res = await client(functions.payments.GetStarGiftsRequest(hash=0))
        ids = [int(g.id) for g in (getattr(res, "gifts", None) or []) if getattr(g, "id", 0)]
        wanted = [int(x) for x in (CFG.get("gift_ids") or [])]
        gift_cache = [i for i in ids if not wanted or i in wanted]
        cache_time = time.time()
        log.info("الهدايا المتاحة للفحص: %s", len(gift_cache))
    except FloodWaitError as e:
        await asyncio.sleep(e.seconds + 2)
    except Exception as e:
        log.warning("GetStarGifts: %s", e)
    return gift_cache


async def scan():
    global rr_index, adaptive_delay, raw_sample_printed
    ids = await refresh_gift_ids()
    if not ids:
        return 0
    sent = 0
    for _ in range(min(SCAN_PER_CYCLE, len(ids))):
        gid = ids[rr_index % len(ids)]
        rr_index += 1
        try:
            res = await client(
                functions.payments.GetResaleStarGiftsRequest(
                    gift_id=gid,
                    sort_by_price=True,
                    offset="",
                    limit=50,
                )
            )
            gifts = getattr(res, "gifts", None) or []
            prices = [price_of(x) for x in gifts if price_of(x) > 0]
            min_found = min(prices) if prices else None
            in_range = [x for x in gifts if passes_filters(x)]

            log.info(
                "فحص gift_id=%s | معروض=%s | أقل سعر=%s | ضمن النطاق=%s",
                gid,
                len(gifts),
                min_found,
                len(in_range),
            )

            if gifts and not prices and not raw_sample_printed:
                raw_sample_printed = True
                sample = gifts[0].to_dict() if hasattr(gifts[0], "to_dict") else vars(gifts[0])
                clean_keys = {k: v for k, v in sample.items() if not isinstance(v, (bytes, bytearray))}
                log.info("GIFT_KEYS_SAMPLE: %s", clean_keys)

            adaptive_delay = max(INTERVAL, adaptive_delay * 0.85)
            for g in in_range:
                if sent >= 5:
                    break
                if is_new(g):
                    if await publish(text_of(g)):
                        sent += 1
                        log.info(
                            "تم رصد وإرسال هدية id=%s رقم=%s بسعر=%s⭐",
                            id_of(g),
                            num_of(g),
                            price_of(g),
                        )
        except FloodWaitError as e:
            wait = e.seconds + 2
            adaptive_delay = min(max(adaptive_delay * 2, wait), 180)
            log.warning("FloodWait %ss → الفاصل %.0fs", e.seconds, adaptive_delay)
            await asyncio.sleep(wait)
            break
        except Exception as e:
            log.warning("خطأ فحص resale %s: %s", gid, e)
    return sent


TASK = None


async def loop():
    log.info(
        "🟢 بدأ | %s-%s⭐ | فاصل %.1fs | قناة: %s",
        CFG["min_price"],
        CFG["max_price"],
        adaptive_delay,
        CHANNEL or "لا",
    )
    while True:
        t = time.time()
