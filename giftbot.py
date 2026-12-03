#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
giftbot.py v4 — مراقبة هدايا + نشر في قناة + تحكم كامل بالأسعار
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
CHANNEL   = os.getenv("CHANNEL_ID", "")          # @mychannel أو -100123456789

INTERVAL       = float(os.getenv("INTERVAL", "3.0"))
SCAN_PER_CYCLE = 1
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

# ═══════════ إرسال عبر البوت ═══════════
_http = None

async def send_to(chat, text):
    global _http
    if not (BOT_TOKEN and chat):
        return False
    if _http is None or _http.closed:
        _http = aiohttp.ClientSession()
    try:
        async with _http.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                              json={"chat_id": chat, "text": text,
                                    "parse_mode": "HTML",
                                    "disable_web_page_preview": True},
                              timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status != 200:
                log.warning("send %s: %s", chat, (await r.text())[:200])
            return r.status == 200
    except Exception as e:
        log.warning("send_to: %s", e)
        return False

async def publish(text):
    """يرسل للمالك + ينشر بالقناة"""
    ok = False
    if CHAT_ID:
        ok = await send_to(CHAT_ID, text)
    if CHANNEL and CFG["post_channel"]:
        await send_to(CHANNEL, text)
    return ok

# ═══════════ أدوات الهدية ═══════════
def attrs_of(g):
    out = {"model": "", "backdrop": "", "symbol": ""}
    for a in (getattr(g, "attributes", None) or []):
        if isinstance(a, types.StarGiftAttributeModel):
            out["model"] = a.name
        elif isinstance(a, types.StarGiftAttributeBackdrop):
            out["backdrop"] = a.name
        elif isinstance(a, types.StarGiftAttributePattern):
            out["symbol"] = a.name
    return out

def passes_filters(g):
    gid = getattr(g, "id", getattr(g, "gift_id", 0))
    price = getattr(g, "price", 0) or 0
    if not gid or price <= 0:
        return False
    if price < CFG["min_price"] or price > CFG["max_price"]:
        return False
    if CFG["gift_ids"] and gid not in [int(x) for x in CFG["gift_ids"]]:
        return False
    a = attrs_of(g)
    for key, ck in (("model", "models"), ("backdrop", "backdrops"),
                    ("symbol", "symbols")):
        wanted = [x.lower() for x in (CFG.get(ck) or [])]
        if wanted and a[key].lower() not in wanted:
            return False
    return True

def text_of(g):
    a = attrs_of(g)
    gid = getattr(g, "id", getattr(g, "gift_id", 0))
    price = getattr(g, "price", 0) or 0
    num = getattr(g, "num", "")
    return (f"🎁 <b>هدية رخيصة!</b>\n"
            f"━━━━━━━━━━━━━━\n"
            f"⭐ السعر: <b>{price}</b>\n"
            f"🆔 ID: <code>{gid}</code> | 🔢 <code>{num or '—'}</code>\n"
            f"🎨 موديل: <b>{a['model'] or '—'}</b>\n"
            f"🖼 خلفية: <b>{a['backdrop'] or '—'}</b>\n"
            f"✨ رمز: <b>{a['symbol'] or '—'}</b>\n"
            f"━━━━━━━━━━━━━━\n"
            f"⚡ اشترِها بسرعة قبل غيرك")

seen = {}
def is_new(g):
    key = (getattr(g, "id", 0), getattr(g, "num", 0))
    now = time.time()
    for k in list(seen):
        if now - seen[k] > CFG["dedup_min"] * 60:
            seen.pop(k)
    if key in seen:
        return False
    seen[key] = now
    return True

client = TelegramClient(StringSession(SESSION) if SESSION else StringSession(),
                        API_ID, API_HASH)

rr_index, gift_cache, cache_time = 0, [], 0
adaptive_delay = INTERVAL

async def refresh_gift_ids():
    global gift_cache, cache_time
    if time.time() - cache_time < 600 and gift_cache:
        return gift_cache
    try:
        res = await client(functions.payments.GetStarGiftsRequest(hash=0))
        ids = [g.id for g in (getattr(res, "gifts", None) or []) if getattr(g, "id", 0)]
        wanted = [int(x) for x in CFG["gift_ids"] or []]
        gift_cache = [i for i in ids if not wanted or i in wanted]
        cache_time = time.time()
        log.info("الهدايا: %s", len(gift_cache))
    except FloodWaitError as e:
        await asyncio.sleep(e.seconds + 2)
    except Exception as e:
        log.warning("GetStarGifts: %s", e)
    return gift_cache

async def scan():
    global rr_index, adaptive_delay
    ids = await refresh_gift_ids()
    if not ids:
        return 0
    sent = 0
    for _ in range(min(SCAN_PER_CYCLE, len(ids))):
        gid = ids[rr_index % len(ids)]
        rr_index += 1
        try:
            res = await client(functions.payments.GetResaleStarGiftsRequest(
                gift_id=gid, sort_by_price=True, offset="", limit=30))
            adaptive_delay = max(INTERVAL, adaptive_delay * 0.8)
            for g in (getattr(res, "gifts", None) or []):
                if sent >= 5:
                    break
                if passes_filters(g) and is_new(g):
                    if await publish(text_of(g)):
                        sent += 1
                        log.info("CHEAP %s @ %s⭐", getattr(g, "id", 0),
                                 getattr(g, "price", 0))
        except FloodWaitError as e:
            wait = e.seconds + 2
            adaptive_delay = min(max(adaptive_delay * 2, wait), 300)
            log.warning("FloodWait %ss → %.0fs", e.seconds, adaptive_delay)
            await asyncio.sleep(wait)
            break
        except Exception as e:
            log.warning("resale %s: %s", gid, e)
    return sent

TASK = None

async def loop():
    log.info("🟢 بدأ | %s-%s⭐ | فاصل %.1fs | قناة: %s",
             CFG["min_price"], CFG["max_price"], adaptive_delay, CHANNEL or "لا")
    while True:
        t = time.time()
        try:
            await scan()
        except Exception as e:
            log.warning("loop: %s", e)
        await asyncio.sleep(max(1.0, adaptive_delay - (time.time() - t)))

# ═══════════ البوت (أوامر) ═══════════
def is_owner(update):
    return update.effective_user and str(update.effective_user.id) == CHAT_ID

tg = Application.builder().token(BOT_TOKEN).build() if BOT_TOKEN else None

def menu_text():
    return ("🎁 <b>Gift Bot v4</b>\n"
            "━━━━━━━━━━━━━━\n"
            f"💰 النطاق: <b>{CFG['min_price']} – {CFG['max_price']}⭐</b>\n"
            f"🎯 هدايا: <b>{CFG['gift_ids'] or 'الكل'}</b>\n"
            f"🎨 موديل: <b>{CFG['models'] or 'الكل'}</b>\n"
            f"📢 القناة: <b>{CHANNEL or 'غير مربوطة'}</b> | "
            f"نشر: <b>{'🟢' if CFG['post_channel'] else '🔴'}</b>\n"
            f"📡 الحالة: <b>{'🟢 يعمل' if TASK and not TASK.done() else '🔴 متوقف'}</b>\n"
            "━━━━━━━━━━━━━━\n"
            "/minprice 50 — أقل سعر\n"
            "/maxprice 300 — أكثر سعر\n"
            "/price 50-300 — النطاق كامل\n"
            "/only 123,456 — هدايا محددة (0=الكل)\n"
            "/model happy — فلتر الموديل (0=مسح)\n"
            "/chan on|off — النشر بالقناة\n"
            "/speed — تسريع | /on | /off | /status")

async def c_menu(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return await u.message.reply_text("⛔️ بوت خاص")
    await u.message.reply_text(menu_text(), parse_mode="HTML")

async def c_min(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    try:
        CFG["min_price"] = int(c.args[0]); save_cfg(CFG)
        await u.message.reply_text(f"✅ أقل سعر: {CFG['min_price']}⭐")
    except Exception:
        await u.message.reply_text("اكتب: /minprice 50")

async def c_max(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    try:
        CFG["max_price"] = int(c.args[0]); save_cfg(CFG)
        await u.message.reply_text(f"✅ أكثر سعر: {CFG['max_price']}⭐")
    except Exception:
        await u.message.reply_text("اكتب: /maxprice 300")

async def c_price(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    try:
        a = c.args[0]
        if "-" in a:
            lo, hi = a.split("-")
            CFG["min_price"], CFG["max_price"] = int(lo), int(hi)
        else:
            CFG["max_price"] = int(a)
        save_cfg(CFG)
        await u.message.reply_text(f"✅ النطاق: {CFG['min_price']} – {CFG['max_price']}⭐")
    except Exception:
        await u.message.reply_text("اكتب: /price 50-300")

async def c_only(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    try:
        raw = c.args[0]
        CFG["gift_ids"] = [] if raw == "0" else [int(x) for x in raw.split(",")]
        save_cfg(CFG)
        global cache_time; cache_time = 0
        await u.message.reply_text(f"✅ الهدايا: {CFG['gift_ids'] or 'الكل'}")
    except Exception:
        await u.message.reply_text("اكتب: /only 123,456")

async def c_model(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    if not c.args: return await u.message.reply_text("اكتب: /model happy")
    v = c.args[0]
    CFG["models"] = [] if v == "0" else [v]; save_cfg(CFG)
    await u.message.reply_text(f"✅ الموديل: {CFG['models'] or 'الكل'}")

async def c_chan(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    if not CHANNEL:
        return await u.message.reply_text(
            "⚠️ أضف Secret باسم CHANNEL_ID (يوزر القناة @name أو -100...)")
    CFG["post_channel"] = (c.args[0].lower() == "on") if c.args else (not CFG["post_channel"])
    save_cfg(CFG)
    await u.message.reply_text(f"📢 النشر بالقناة: "
                               f"{'🟢 مفعّل' if CFG['post_channel'] else '🔴 معطّل'}")

async def c_speed(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    global adaptive_delay
    adaptive_delay = max(1.0, adaptive_delay / 2)
    await u.message.reply_text(f"⚡ الفاصل: {adaptive_delay:.1f}s")

async def c_status(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    live = TASK and not TASK.done()
    await u.message.reply_text(
        f"{'🟢 يعمل' if live else '🔴 متوقف'} | "
        f"{CFG['min_price']}-{CFG['max_price']}⭐ | فاصل {adaptive_delay:.0f}s | "
        f"قناة: {'🟢' if CFG['post_channel'] and CHANNEL else '🔴'}")

async def c_off(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    global TASK
    if TASK: TASK.cancel(); TASK = None
    await u.message.reply_text("⏹ توقف")

async def c_on(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    global TASK
    if TASK and not TASK.done():
        return await u.message.reply_text("يعمل أصلًا ✅")
    TASK = asyncio.create_task(loop())
    await u.message.reply_text("🟢 بدأ")

async def main():
    global TASK
    await client.start()
    log.info("المراقب: %s", (await client.get_me()).phone)
    TASK = asyncio.create_task(loop())

    if tg:
        for cmd, fn in [("start", c_menu), ("giftbot", c_menu), ("minprice", c_min),
                        ("maxprice", c_max), ("price", c_price), ("only", c_only),
                        ("model", c_model), ("chan", c_chan), ("speed", c_speed),
                        ("status", c_status), ("on", c_on), ("off", c_off)]:
            tg.add_handler(CommandHandler(cmd, fn))
        await tg.initialize(); await tg.start()
        await tg.updater.start_polling(allowed_updates=Update.ALL_TYPES)
        await send_to(CHAT_ID, "🎁 <b>Gift Bot v4 شغّال!</b>\n/giftbot للأوامر")

    try:
        await client.run_until_disconnected()
    finally:
        if tg:
            await tg.updater.stop(); await tg.stop(); await tg.shutdown()
        if _http and not _http.closed:
            await _http.close()

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "login":
        do_login()
    else:
        asyncio.run(main())
