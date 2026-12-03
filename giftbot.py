#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
giftbot.py v9.0 — إشعارات منفصلة لكل نوع وسعر
"""
import asyncio
import json
import logging
import os
import random
import sys
import time

import aiohttp
from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession
from telethon.tl import functions, types
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

API_ID = int(os.getenv("API_ID", "2040"))
API_HASH = os.getenv("API_HASH", "b18441a1ff607e10a989891a5462e627")
SESSION = os.getenv("SESSION", "")
OWNER = os.getenv("OWNER", "")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")
CHANNEL = os.getenv("CHANNEL_ID", "")

INTERVAL = float(os.getenv("INTERVAL", "2.0"))
# رفعنا الحد الأقصى للإرسال لكل دورة ليتمكن من إرسال كل الأنواع
MAX_PER_CYCLE = int(os.getenv("MAX_PER_CYCLE", "10")) 
DEDUP_MIN = int(os.getenv("DEDUP_MIN", "30"))
SEND_GAP = float(os.getenv("SEND_GAP", "2.0"))
MIN_PRICE = int(os.getenv("MIN_PRICE", "10")) 
MAX_PRICE = int(os.getenv("MAX_PRICE", "5000"))

OWNER_USERNAME = os.getenv("OWNER_USERNAME", "WwWwWwZ") 

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("giftbot")

CONFIG = "config.json"
DEFAULT = {
    "min_price": MIN_PRICE,
    "max_price": MAX_PRICE,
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

_http = None

async def send_to(chat, text, reply_markup=None):
    global _http
    if not (BOT_TOKEN and chat):
        return False
    if _http is None or _http.closed:
        _http = aiohttp.ClientSession()
    try:
        payload = {
            "chat_id": chat,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": False, 
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup.to_dict()
            
        async with _http.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json=payload,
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

send_lock = asyncio.Lock()
last_send_ts = 0.0

async def publish(text, link=None):
    global last_send_ts
    async with send_lock:
        wait = SEND_GAP - (time.time() - last_send_ts)
        if wait > 0:
            await asyncio.sleep(wait)

        tasks = []
        targets = []

        # 1. أزرار حسابك الشخصي (DM)
        if CHAT_ID:
            dm_buttons = []
            row1 = []
            if link:
                row1.append(InlineKeyboardButton("🛒 شراء فوري", url=link))
            row1.append(InlineKeyboardButton("⏹ إيقاف", callback_data="toggle_off"))
            dm_buttons.append(row1)

            row2 = [
                InlineKeyboardButton("▶️ تشغيل", callback_data="toggle_on"),
                InlineKeyboardButton("📊 الحالة", callback_data="status")
            ]
            dm_buttons.append(row2)
            
            markup_dm = InlineKeyboardMarkup(dm_buttons)
            targets.append(("BOT/DM", CHAT_ID))
            tasks.append(send_to(CHAT_ID, text, markup_dm))

        # 2. أزرار القناة (Channel)
        if CHANNEL and CFG.get("post_channel", True):
            ch_buttons = []
            row1 = []
            if link:
                row1.append(InlineKeyboardButton("🛒 شراء فوري", url=link))
            
            owner_link = f"https://t.me/{OWNER_USERNAME}" if OWNER_USERNAME else "https://t.me/Telegram"
            row1.append(InlineKeyboardButton("👤 الحقوق", url=owner_link))
            
            ch_buttons.append(row1)
            markup_ch = InlineKeyboardMarkup(ch_buttons)
            
            targets.append(("CHANNEL", CHANNEL))
            tasks.append(send_to(CHANNEL, text, markup_ch))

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
        last_send_ts = time.time()
        return ok_any

def attrs_of(g):
    out = {"model": "", "backdrop": "", "symbol": ""}
    gift_obj = getattr(g, "gift", g) 
    for a in (getattr(gift_obj, "attributes", None) or []):
        if isinstance(a, types.StarGiftAttributeModel):
            out["model"] = getattr(a, "name", "") or ""
        elif isinstance(a, types.StarGiftAttributeBackdrop):
            out["backdrop"] = getattr(a, "name", "") or ""
        elif isinstance(a, types.StarGiftAttributePattern):
            out["symbol"] = getattr(a, "name", "") or ""
    return out

def _resell_items(g):
    val = getattr(g, "resell_amount", None) or []
    if not isinstance(val, (list, tuple)):
        val = [val]
    return val

def price_of(g):
    for it in _resell_items(g):
        t_name = type(it).__name__
        if t_name == "StarsAmount":
            amt = getattr(it, "amount", 0)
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
    slug = getattr(g, "slug", "") or ""
    link = f"https://t.me/nft/{slug}" if slug else ""
    
    text = (
        f"⭐ <b>السعر:</b> <code>{price}</code> نجمة\n"
        f"🆔 <b>المعرّف:</b> <code>{gid}</code>\n"
        f"🎨 <b>الموديل:</b> {a['model'] or '—'}\n"
        f"🖼 <b>الخلفية:</b> {a['backdrop'] or '—'}\n"
        f"✨ <b>الرمز:</b> {a['symbol'] or '—'}\n\n"
        f"🔗 {link}"
    )
    return text, link

seen = {}

def _prune():
    now = time.time()
    for k in list(seen):
        if now - seen[k] > int(CFG["dedup_min"]) * 60:
            seen.pop(k)

def is_fresh(g):
    _prune()
    # إذا كانت الهدية رخيصة جداً (أقل من 100 نجمة)، اعتبرها جديدة دائماً
    if price_of(g) < 100:
        return True
    return (id_of(g), num_of(g), price_of(g)) not in seen

def mark_seen(g):
    # سجل جميع الهدايا في الذاكرة لمنع التكرار
    seen[(id_of(g), num_of(g), price_of(g))] = time.time()

client = TelegramClient(
    StringSession(SESSION) if SESSION else StringSession(),
    API_ID,
    API_HASH,
)

gift_cache, cache_time = [], 0
MIN_DELAY = INTERVAL
adaptive_delay = INTERVAL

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
    global adaptive_delay
    if TASK is None or TASK.done():
        return 0

    ids = await refresh_gift_ids()
    if not ids:
        return 0

    sent_this_cycle = 0
    
    for gid in ids:
        if sent_this_cycle >= MAX_PER_CYCLE:
            break
            
        try:
            res = await client(
                functions.payments.GetResaleStarGiftsRequest(
                    gift_id=gid,
                    sort_by_price=True,
                    offset="",
                    limit=50,
                    stars_only=True,
                )
            )
            gifts = getattr(res, "gifts", None) or []
            
            in_range = [x for x in gifts if passes_filters(x)]
            fresh = [x for x in in_range if is_fresh(x)]

            log.info(
                "فحص gift_id=%s | معروض بالنجوم=%s | ضمن النطاق=%s | جديد=%s",
                gid, len(gifts), len(in_range), len(fresh),
            )

            if fresh:
                # نقوم بترتيب الهدايا الجديدة من الأرخص للأغلى
                fresh.sort(key=lambda x: price_of(x))
                
                for best_gift in fresh:
                    if sent_this_cycle >= MAX_PER_CYCLE:
                        break
                        
                    mark_seen(best_gift)
                    txt, link = text_of(best_gift)
                    
                    # إرسال كل هدية برسالة منفصلة
                    if await publish(txt, link):
                        sent_this_cycle += 1
                        log.info(
                            "✅ تم إرسال هدية: %s | id=%s رقم=%s بسعر=%s⭐",
                            attrs_of(best_gift)['model'], id_of(best_gift), num_of(best_gift), price_of(best_gift),
                        )
                        # فاصل زمني بسيط بين كل إشعار وإشعار لتجنب الحظر
                        await asyncio.sleep(1.5) 

            adaptive_delay = max(MIN_DELAY, adaptive_delay * 0.85)

        except FloodWaitError as e:
            wait = e.seconds + 2
            adaptive_delay = min(max(adaptive_delay * 2, wait), 180)
            log.warning("FloodWait %ss → الفاصل %.0fs", e.seconds, adaptive_delay)
            await asyncio.sleep(wait)
        except Exception as e:
            log.warning("خطأ فحص resale %s: %s", gid, e)

    return sent_this_cycle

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
        try:
            await scan()
        except Exception as e:
            log.warning("loop: %s", e)
        await asyncio.sleep(max(0.8, adaptive_delay - (time.time() - t)))

def is_owner(update):
    return update.effective_user and str(update.effective_user.id) == str(CHAT_ID)

tg = Application.builder().token(BOT_TOKEN).build() if BOT_TOKEN else None

def menu_text():
    live = "🟢 يعمل بنشاط" if (TASK and not TASK.done()) else "🔴 متوقف"
    chan_state = "🟢 مفعّل" if (CFG.get("post_channel") and CHANNEL) else "🔴 معطّل"
    gifts_txt = ", ".join(map(str, CFG["gift_ids"])) if CFG["gift_ids"] else "الكل"
    models_txt = ", ".join(CFG["models"]) if CFG["models"] else "الكل"
    return (
        "╭──────────────────────╮\n"
        "│   🎁 <b>GIFT BOT — لوحة التحكم</b>   │\n"
        "╰──────────────────────╯\n\n"
        "📌 <b>الحالة العامة:</b>\n"
        f"├ الحالة: <b>{live}</b>\n"
        f"├ النطاق السعري: <code>{CFG['min_price']}</code> – <code>{CFG['max_price']}</code> ⭐\n"
        f"├ الهدايا المحددة: <b>{gifts_txt}</b>\n"
        f"├ الموديلات المحددة: <b>{models_txt}</b>\n"
        f"├ الفاصل الأدنى: <code>{MIN_DELAY:.1f}s</code>\n"
        f"└ القناة (<code>{CHANNEL or 'غير مربوطة'}</code>): <b>{chan_state}</b>\n\n"
        "🛠 <b>أوامر التحكم:</b>\n"
        "• /minprice <code>50</code> — تحديد أقل سعر\n"
        "• /maxprice <code>5000</code> — تحديد أعلى سعر\n"
        "• /price <code>50-5000</code> — تحديد النطاق كامل\n"
        "• /only <code>123,456</code> — مراقبة هدايا محددة (<code>0</code> = الكل)\n"
        "• /model <code>happy,Vice Cream</code> — فلترة حسب الموديل (<code>0</code> = الكل)\n"
        "• /chan <code>on|off</code> — تفعيل أو تعطيل النشر في القناة\n"
        "• /speed <code>5</code> — ضبط الفاصل الزمني\n"
        "• /on  |  /off  |  /status"
    )

async def c_menu(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u):
        return await u.message.reply_text("⛔️ عذراً، هذا البوت مخصص للمالك فقط.")
    await u.message.reply_text(menu_text(), parse_mode="HTML")

async def c_min(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    try:
        CFG["min_price"] = int(c.args[0])
        save_cfg(CFG)
        await u.message.reply_text(f"✅ أقل سعر: <code>{CFG['min_price']}</code> ⭐", parse_mode="HTML")
    except:
        await u.message.reply_text("⚠️ الصيغة: <code>/minprice 50</code>", parse_mode="HTML")

async def c_max(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    try:
        CFG["max_price"] = int(c.args[0])
        save_cfg(CFG)
        await u.message.reply_text(f"✅ أعلى سعر: <code>{CFG['max_price']}</code> ⭐", parse_mode="HTML")
    except:
        await u.message.reply_text("⚠️ الصيغة: <code>/maxprice 5000</code>", parse_mode="HTML")

async def c_price(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    try:
        a = c.args[0]
        if "-" in a:
            lo, hi = a.split("-", 1)
            CFG["min_price"], CFG["max_price"] = int(lo), int(hi)
        else:
            CFG["max_price"] = int(a)
        save_cfg(CFG)
        await u.message.reply_text(f"✅ النطاق: <code>{CFG['min_price']}</code> – <code>{CFG['max_price']}</code> ⭐", parse_mode="HTML")
    except:
        await u.message.reply_text("⚠️ الصيغة: <code>/price 50-5000</code>", parse_mode="HTML")

async def c_only(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    try:
        raw = c.args[0]
        CFG["gift_ids"] = [] if raw == "0" else [int(x) for x in raw.split(",")]
        save_cfg(CFG)
        global cache_time
        cache_time = 0
        txt = ", ".join(map(str, CFG["gift_ids"])) if CFG["gift_ids"] else "الكل"
        await u.message.reply_text(f"✅ الهدايا: <b>{txt}</b>", parse_mode="HTML")
    except:
        await u.message.reply_text("⚠️ الصيغة: <code>/only 123,456</code> أو <code>/only 0</code>", parse_mode="HTML")

async def c_model(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    if not c.args:
        return await u.message.reply_text("⚠️ الصيغة: <code>/model happy,Vice Cream</code>", parse_mode="HTML")
    raw = " ".join(c.args)
    if raw == "0":
        CFG["models"] = []
    else:
        CFG["models"] = [m.strip() for m in raw.split(",") if m.strip()]
    save_cfg(CFG)
    txt = ", ".join(CFG["models"]) if CFG["models"] else "الكل"
    await u.message.reply_text(f"✅ فلتر الموديلات: <b>{txt}</b>", parse_mode="HTML")

async def c_chan(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    if not CHANNEL:
        return await u.message.reply_text("⚠️ أضف CHANNEL_ID في الإعدادات.", parse_mode="HTML")
    CFG["post_channel"] = (c.args[0].lower() == "on") if c.args else (not CFG["post_channel"])
    save_cfg(CFG)
    state = "🟢 مفعّل" if CFG["post_channel"] else "🔴 معطّل"
    await u.message.reply_text(f"📢 النشر في القناة: <b>{state}</b>", parse_mode="HTML")

async def c_speed(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    global MIN_DELAY, adaptive_delay
    if c.args:
        try:
            MIN_DELAY = max(0.5, float(c.args[0]))
        except:
            return await u.message.reply_text("⚠️ الصيغة: <code>/speed 5</code>", parse_mode="HTML")
    else:
        MIN_DELAY = max(0.5, MIN_DELAY / 2)
    adaptive_delay = MIN_DELAY
    await u.message.reply_text(f"⚡ الفاصل: <code>{MIN_DELAY:.1f}s</code>", parse_mode="HTML")

async def c_status(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    live = TASK and not TASK.done()
    chan = "🟢" if (CFG.get("post_channel") and CHANNEL) else "🔴"
    await u.message.reply_text(
        f"📊 <b>حالة البوت:</b> {'🟢 يعمل' if live else '🔴 متوقف'}\n"
        f"💰 <b>السعر:</b> <code>{CFG['min_price']}</code>–<code>{CFG['max_price']}</code> ⭐\n"
        f"⏱ <b>الفاصل:</b> <code>{adaptive_delay:.1f}s</code>  |  📢 <b>القناة:</b> {chan}",
        parse_mode="HTML",
    )

async def c_off(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    global TASK
    if TASK:
        TASK.cancel()
        TASK = None
    msg = "⏹ <b>تم إيقاف المراقبة مؤقتاً.</b>"
    if hasattr(u, 'callback_query') and u.callback_query:
        await u.callback_query.answer("تم الإيقاف")
        await u.callback_query.message.reply_text(msg, parse_mode="HTML")
    else:
        await u.message.reply_text(msg, parse_mode="HTML")

async def c_on(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    global TASK
    if TASK and not TASK.done():
        msg = "🟢 البوت يعمل مسبقاً."
    else:
        TASK = asyncio.create_task(loop())
        msg = "🟢 <b>تم تشغيل المراقبة بنجاح!</b>"
    if hasattr(u, 'callback_query') and u.callback_query:
        await u.callback_query.answer("تم التشغيل")
        await u.callback_query.message.reply_text(msg, parse_mode="HTML")
    else:
        await u.message.reply_text(msg, parse_mode="HTML")

async def button_handler(u: Update, c: ContextTypes.DEFAULT_TYPE):
    q = u.callback_query
    if str(q.from_user.id) != str(CHAT_ID):
        return await q.answer("⛔️ هذا الزر للمالك فقط.", show_alert=True)

    if q.data == "toggle_off":
        await c_off(u, c)
    elif q.data == "toggle_on":
        await c_on(u, c)
    elif q.data == "status":
        await c_status(u, c)
    await q.answer()

async def main():
    global TASK
    await client.start()
    log.info("المراقب: %s", (await client.get_me()).phone)
    TASK = asyncio.create_task(loop())

    if tg:
        tg.add_handler(CommandHandler("start", c_menu))
        tg.add_handler(CommandHandler("giftbot", c_menu))
        tg.add_handler(CommandHandler("minprice", c_min))
        tg.add_handler(CommandHandler("maxprice", c_max))
        tg.add_handler(CommandHandler("price", c_price))
        tg.add_handler(CommandHandler("only", c_only))
        tg.add_handler(CommandHandler("model", c_model))
        tg.add_handler(CommandHandler("chan", c_chan))
        tg.add_handler(CommandHandler("speed", c_speed))
        tg.add_handler(CommandHandler("status", c_status))
        tg.add_handler(CommandHandler("on", c_on))
        tg.add_handler(CommandHandler("off", c_off))
        tg.add_handler(CallbackQueryHandler(button_handler))

        await tg.initialize()
        await tg.start()
        await tg.updater.start_polling(allowed_updates=Update.ALL_TYPES)
        
        await send_to(
            CHAT_ID,
            "🎁 <b>Gift Bot v9.0 جاهز ويعمل!</b>\n"
            "────────────────────\n"
            "أرسل /giftbot لعرض لوحة التحكم.",
        )

    try:
        await client.run_until_disconnected()
    finally:
        if tg:
            await tg.updater.stop()
            await tg.stop()
            await tg.shutdown()
        if _http and not _http.closed:
            await _http.close()

if __name__ == "__main__":
    asyncio.run(main())
