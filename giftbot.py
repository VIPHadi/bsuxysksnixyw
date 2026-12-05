#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
giftbot.py v28.2 — الرادار
(إعدادات من متغيرات البيئة / GitHub Secrets + تحليل آمن للقيم — لا ينهار على مسافة أو تنصيص)
"""
import asyncio
import json
import logging
import os
import random
import sys
import time

# dotenv اختياري
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

import aiohttp
from telethon import TelegramClient
from telethon.errors import FloodWaitError, RpcCallFailError
from telethon.sessions import StringSession
from telethon.tl import functions, types
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

# =========================================================
# دوال تحليل آمنة — لا تنهار على مسافات أو تنصيص أو قيم فاسدة
# =========================================================
def env_raw(name, default=""):
    """قراءة خام: تنظيف المسافات وعلامات التنصيص الشائعة"""
    v = os.getenv(name)
    if v is None:
        return default
    v = str(v).strip().strip('"').strip("'").strip()
    return v if v else default

def env_int(name, default):
    v = env_raw(name, "")
    if not v:
        return default
    try:
        return int(v)
    except ValueError:
        log.error("⚠️ المتغير %s يحتوي قيمة غير رقمية: %r — سيتم استخدام الافتراضي %s", name, v, default)
        return default

def env_float(name, default):
    v = env_raw(name, "")
    if not v:
        return default
    try:
        return float(v)
    except ValueError:
        log.error("⚠️ المتغير %s يحتوي قيمة غير رقمية: %r — سيتم استخدام الافتراضي %s", name, v, default)
        return default

# =========================================================
# الإعدادات من متغيرات البيئة (GitHub Secrets)
# =========================================================
API_ID = env_int("API_ID", 2040)
API_HASH = env_raw("API_HASH", "")
SESSION = env_raw("SESSION", "")
BOT_TOKEN = env_raw("BOT_TOKEN", "")
CHAT_ID = env_raw("CHAT_ID", "")
CHANNEL = env_raw("CHANNEL_ID", "")
OWNER_USERNAME = env_raw("OWNER_USERNAME", "")

DEDUP_MIN = env_int("DEDUP_MIN", 720)
SEND_GAP = env_float("SEND_GAP", 0.5)

MIN_PRICE = env_int("MIN_PRICE", 10)
MAX_PRICE = env_int("MAX_PRICE", 10000)

# الفحص المتوازي — يتكيف تلقائياً
CONCURRENT_MAX = env_int("CONCURRENT", 10)
CONCURRENT_MIN = 2
concurrent = CONCURRENT_MAX

# مدة الدورة بالثواني
CYCLE_SECONDS = env_float("CYCLE_SECONDS", 25)

# Backoff لأخطاء تيليجرام
RPC_BASE_WAIT = 5.0
RPC_MAX_WAIT = 120.0

# تهدئة إضافية بعد FloodWait
FLOOD_COOLDOWN = 30.0

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("giftbot")

# تشخيص: طباعة القيم المقروءة (بدون كشف الأسرار كاملة)
log.info(
    "📋 الإعدادات المقروءة: API_ID=%s | API_HASH=%s | SESSION=%s | BOT_TOKEN=%s | CHAT_ID=%s",
    API_ID,
    (API_HASH[:4] + "...") if API_HASH else "❌ فارغ!",
    "✔ موجود" if SESSION else "❌ فارغ!",
    (BOT_TOKEN[:8] + "...") if BOT_TOKEN else "❌ فارغ!",
    CHAT_ID or "❌ فارغ!",
)

# تحقق مبكر من الأسرار
_missing = []
for _name, _val in (("API_HASH", API_HASH), ("SESSION", SESSION), ("BOT_TOKEN", BOT_TOKEN), ("CHAT_ID", CHAT_ID)):
    if not _val:
        _missing.append(_name)
if _missing:
    log.error("⚠️ متغيرات بيئة ناقصة: %s — أضفها في GitHub Secrets (Settings → Secrets and variables → Actions)", ", ".join(_missing))
    log.error("⚠️ تأكد أن الاسم مطابق تماماً بدون مسافات، وأن القيمة ملصوقة بدون تنصيص")
    sys.exit(1)

CONFIG = "config.json"

CFG = {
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
            data = json.load(f)
        for k in CFG:
            if k in data:
                CFG[k] = data[k]
    except Exception:
        pass

def save_cfg():
    try:
        with open(CONFIG, "w", encoding="utf-8") as f:
            json.dump(CFG, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log.warning("تعذر حفظ config.json: %s", e)

load_cfg()

def normalize_prices():
    try:
        CFG["min_price"] = max(1, int(CFG.get("min_price", MIN_PRICE)))
    except Exception:
        CFG["min_price"] = MIN_PRICE
    try:
        CFG["max_price"] = int(CFG.get("max_price", MAX_PRICE))
    except Exception:
        CFG["max_price"] = MAX_PRICE
    if CFG["max_price"] < CFG["min_price"]:
        CFG["min_price"], CFG["max_price"] = CFG["max_price"], CFG["min_price"]

normalize_prices()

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

        if CHAT_ID:
            row1 = []
            if link:
                row1.append(InlineKeyboardButton("🛒 شراء فوري", url=link))
            row1.append(InlineKeyboardButton("⏹ إيقاف", callback_data="toggle_off"))
            row2 = [
                InlineKeyboardButton("▶️ تشغيل", callback_data="toggle_on"),
                InlineKeyboardButton("📊 الحالة", callback_data="status"),
            ]
            tasks.append(send_to(CHAT_ID, text, InlineKeyboardMarkup([row1, row2])))

        if CHANNEL and CFG.get("post_channel", True):
            row1 = []
            if link:
                row1.append(InlineKeyboardButton("🛒 شراء فوري", url=link))
            owner_link = f"https://t.me/{OWNER_USERNAME}" if OWNER_USERNAME else "https://t.me/Telegram"
            row1.append(InlineKeyboardButton("👤 الحقوق", url=owner_link))
            tasks.append(send_to(CHANNEL, text, InlineKeyboardMarkup([row1])))

        if not tasks:
            return False
        results = await asyncio.gather(*tasks, return_exceptions=True)
        last_send_ts = time.time()
        return any(r is True for r in results)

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
        if type(it).__name__ == "StarsAmount":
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

# =========================================================
# الذاكرة: أي رقم نموذج جديد = هدية نزلت الآن
# =========================================================
seen = {}

def _prune():
    now = time.time()
    for k in list(seen):
        if now - seen[k] > int(CFG["dedup_min"]) * 60:
            seen.pop(k)

def is_new(g):
    _prune()
    key = (id_of(g), num_of(g))
    return key not in seen and num_of(g) > 0

def mark_seen(g):
    seen[(id_of(g), num_of(g))] = time.time()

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

def text_of(g, floor_price):
    a = attrs_of(g)
    price = price_of(g)
    slug = getattr(g, "slug", "") or ""
    link = f"https://t.me/nft/{slug}" if slug else ""

    badge = "🆕 <b>هدية جديدة نزلت الآن!</b>\n"
    if floor_price > 0:
        if price < floor_price:
            badge += f"🔥 وأرخص من الفلور بـ {floor_price - price} ⭐\n"
        elif price == floor_price:
            badge += "⚡ وعلى الفلور مباشرة\n"

    text = (
        f"{badge}"
        f"⭐ <b>السعر:</b> <code>{price}</code> نجمة\n"
        f"📉 <b>الفلور الحالي:</b> <code>{floor_price or '—'}</code> نجمة\n"
        f"🎨 <b>الموديل:</b> {a['model'] or '—'}\n"
        f"🖼 <b>الخلفية:</b> {a['backdrop'] or '—'}\n"
        f"✨ <b>الرمز:</b> {a['symbol'] or '—'}\n\n"
        f"🔗 {link}"
    )
    return text, link

client = TelegramClient(
    StringSession(SESSION) if SESSION else StringSession(),
    API_ID,
    API_HASH,
)

gift_cache, cache_time = [], 0

rpc_fail_streak = 0
rpc_extra_wait = 0.0

flood_until = 0.0
flood_streak = 0

def adapt_concurrency_on_flood():
    global concurrent
    if concurrent > CONCURRENT_MIN:
        concurrent = max(CONCURRENT_MIN, concurrent // 2)
    log.warning("📉 تقليل التزامن إلى %s نوع/لحظة بسبب FloodWait", concurrent)

def adapt_concurrency_on_success():
    global concurrent
    if concurrent < CONCURRENT_MAX:
        concurrent = min(CONCURRENT_MAX, concurrent + 1)

def rpc_record_success():
    global rpc_fail_streak, rpc_extra_wait
    if rpc_fail_streak > 0:
        log.info("🟢 تيليجرام رجع طبيعي — تصفير Backoff")
    rpc_fail_streak = 0
    rpc_extra_wait = 0.0

def rpc_record_failure():
    global rpc_fail_streak, rpc_extra_wait
    rpc_fail_streak += 1
    rpc_extra_wait = min(RPC_BASE_WAIT * (2 ** (rpc_fail_streak - 1)), RPC_MAX_WAIT)
    log.warning("⚠️ أخطاء تيليجرام المتتالية: %d → انتظار %.0fs", rpc_fail_streak, rpc_extra_wait)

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
        log.info("الرادار يراقب %s نوع هدية (تزامن: %s)", len(gift_cache), concurrent)
    except Exception as e:
        log.warning("GetStarGifts: %s", e)
    return gift_cache

async def prime_memory():
    log.info("⏳ جاري بناء الذاكرة (تسجيل العروض الحالية كقديمة)...")
    ids = await refresh_gift_ids()
    count = 0

    for i in range(0, len(ids), concurrent):
        batch = ids[i:i + concurrent]
        sem = asyncio.Semaphore(concurrent)

        async def scan_one(gid):
            nonlocal count
            async with sem:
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
                    for g in (getattr(res, "gifts", None) or []):
                        mark_seen(g)
                        count += 1
                except FloodWaitError as e:
                    log.warning("FloodWait أثناء البناء: انتظار %ss", e.seconds)
                    await asyncio.sleep(e.seconds + FLOOD_COOLDOWN)
                except Exception:
                    pass
                await asyncio.sleep(0.5)

        await asyncio.gather(*[scan_one(g) for g in batch])
        await asyncio.sleep(1.5)

    log.info(f"✅ تم تسجيل {count} عرض قديم. الرادار جاهز!")

async def scan_one_type(gid):
    new_gifts = []
    floor_price = 0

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
        rpc_record_success()
        gifts = getattr(res, "gifts", None) or []

        if gifts:
            market_prices = [price_of(x) for x in gifts if price_of(x) > 0]
            floor_price = min(market_prices) if market_prices else 0

            for g in gifts:
                if is_new(g):
                    mark_seen(g)
                    if passes_filters(g):
                        new_gifts.append(g)

    except FloodWaitError:
        raise
    except RpcCallFailError:
        rpc_record_failure()
    except Exception as e:
        log.warning("خطأ فحص %s: %s", gid, e)

    return new_gifts, floor_price

async def scan():
    global flood_until, flood_streak

    if TASK is None or TASK.done():
        return 0

    remaining = flood_until - time.time()
    if remaining > 0:
        log.info("😴 تهدئة فلود: %.0fs متبقية", remaining)
        await asyncio.sleep(remaining)

    ids = await refresh_gift_ids()
    if not ids:
        return 0

    sent_count = 0
    sem = asyncio.Semaphore(concurrent)
    results_lock = asyncio.Lock()
    pending_sends = []
    flood_hit = False

    async def scan_and_collect(gid):
        nonlocal flood_hit
        if flood_hit:
            return
        async with sem:
            if flood_hit:
                return
            try:
                new_gifts, floor = await scan_one_type(gid)
                async with results_lock:
                    for g in new_gifts:
                        pending_sends.append((g, floor))
            except FloodWaitError as e:
                flood_hit = True
                wait = e.seconds + FLOOD_COOLDOWN
                flood_until = time.time() + wait
                flood_streak += 1
                adapt_concurrency_on_flood()
                log.warning(
                    "🛑 FloodWait %ss → إيقاف الدورة كاملة + تهدئة %ss (تزامن: %s)",
                    e.seconds, FLOOD_COOLDOWN, concurrent,
                )
                await asyncio.sleep(wait)

    for i in range(0, len(ids), concurrent):
        if flood_hit or TASK is None or TASK.done():
            break
        batch = ids[i:i + concurrent]
        await asyncio.gather(*[scan_and_collect(g) for g in batch])
        await asyncio.sleep(0.8)

    if not flood_hit:
        flood_streak = 0
        adapt_concurrency_on_success()

    if pending_sends:
        pending_sends.sort(key=lambda x: price_of(x[0]))
        for g, floor in pending_sends:
            if TASK is None or TASK.done():
                break
            txt, link = text_of(g, floor)
            if await publish(txt, link):
                sent_count += 1
                log.info(
                    "🆕 رادار: هدية جديدة! %s | سعر=%s⭐ | فلور=%s⭐",
                    attrs_of(g)["model"], price_of(g), floor,
                )

    return sent_count

TASK = None

async def loop():
    log.info("🛰 بدأ الرادار | فحص متوازي متكيف — أي هدية جديدة ترسل فوراً")
    while True:
        t = time.time()
        try:
            if rpc_extra_wait > 0:
                await asyncio.sleep(rpc_extra_wait)
            await scan()
        except Exception as e:
            log.warning("loop: %s", e)
        await asyncio.sleep(max(5.0, CYCLE_SECONDS - (time.time() - t)))

def is_owner(update):
    return update.effective_user and str(update.effective_user.id) == str(CHAT_ID)

tg = Application.builder().token(BOT_TOKEN).build() if BOT_TOKEN else None

def menu_text():
    live = "🟢 يعمل بنشاط" if (TASK and not TASK.done()) else "🔴 متوقف"
    chan_state = "🟢 مفعّل" if (CFG.get("post_channel") and CHANNEL) else "🔴 معطّل"
    gifts_txt = ", ".join(map(str, CFG["gift_ids"])) if CFG["gift_ids"] else "الكل"
    models_txt = ", ".join(CFG["models"]) if CFG["models"] else "الكل"
    tg_state = f"⚠️ {rpc_fail_streak} خطأ متتالي" if rpc_fail_streak > 0 else "🟢 سليم"
    flood_state = f"😴 تهدئة {max(0, flood_until - time.time()):.0f}s" if flood_until > time.time() else "🟢 نظيف"
    return (
        "╭──────────────────────╮\n"
        "│   🛰 <b>GIFT RADAR — لوحة التحكم</b>   │\n"
        "╰──────────────────────╯\n\n"
        "📌 <b>الحالة العامة:</b>\n"
        f"├ الحالة: <b>{live}</b>\n"
        f"├ اتصال تيليجرام: <b>{tg_state}</b>\n"
        f"├ حالة الفلود: <b>{flood_state}</b>\n"
        f"├ النطاق السعري: <code>{CFG['min_price']}</code> – <code>{CFG['max_price']}</code> ⭐\n"
        f"├ الهدايا المحددة: <b>{gifts_txt}</b>\n"
        f"├ الموديلات المحددة: <b>{models_txt}</b>\n"
        f"├ التزامن: <code>{concurrent}</code> (يتكيف {CONCURRENT_MIN}–{CONCURRENT_MAX})\n"
        f"├ مدة الدورة: <code>{CYCLE_SECONDS:.0f}s</code>\n"
        f"├ ذاكرة العروض: <code>{len(seen)}</code> عرض\n"
        f"└ القناة (<code>{CHANNEL or 'غير مربوطة'}</code>): <b>{chan_state}</b>\n\n"
        "🛠 <b>أوامر التحكم:</b>\n"
        "• /minprice <code>50</code> — تحديد أقل سعر\n"
        "• /maxprice <code>5000</code> — تحديد أعلى سعر\n"
        "• /price <code>50-5000</code> — تحديد النطاق كامل\n"
        "• /only <code>123,456</code> — مراقبة هدايا محددة (<code>0</code> = الكل)\n"
        "• /model <code>happy,Vice Cream</code> — فلترة حسب الموديل (<code>0</code> = الكل)\n"
        "• /chan <code>on|off</code> — تفعيل أو تعطيل النشر في القناة\n"
        "• /cycle <code>20</code> — ضبط مدة الدورة بالثواني\n"
        "• /on  |  /off  |  /status"
    )

async def c_menu(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u):
        return await u.message.reply_text("⛔️ عذراً، هذا البوت مخصص للمالك فقط.")
    await u.message.reply_text(menu_text(), parse_mode="HTML")

def parse_int(val):
    try:
        n = int(str(val).strip().replace("⭐", "").replace(",", ""))
        return n if n >= 1 else None
    except Exception:
        return None

async def apply_and_confirm(u, note=""):
    normalize_prices()
    save_cfg()
    await u.message.reply_text(
        f"✅ النطاق السعري الآن: <code>{CFG['min_price']}</code> – <code>{CFG['max_price']}</code> ⭐{note}",
        parse_mode="HTML",
    )

async def c_min(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    n = parse_int(c.args[0]) if c.args else None
    if n is None:
        return await u.message.reply_text("⚠️ الصيغة: <code>/minprice 50</code>", parse_mode="HTML")
    if n > int(CFG["max_price"]):
        return await u.message.reply_text(
            f"⚠️ أقل سعر (<code>{n}</code>) أكبر من أعلى سعر (<code>{CFG['max_price']}</code>)!\n"
            f"استخدم: <code>/price {CFG['max_price']}-{n}</code>",
            parse_mode="HTML",
        )
    CFG["min_price"] = n
    await apply_and_confirm(u)

async def c_max(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    n = parse_int(c.args[0]) if c.args else None
    if n is None:
        return await u.message.reply_text("⚠️ الصيغة: <code>/maxprice 5000</code>", parse_mode="HTML")
    if n < int(CFG["min_price"]):
        return await u.message.reply_text(
            f"⚠️ أعلى سعر (<code>{n}</code>) أقل من أقل سعر (<code>{CFG['min_price']}</code>)!\n"
            f"استخدم: <code>/price {n}-{CFG['min_price']}</code>",
            parse_mode="HTML",
        )
    CFG["max_price"] = n
    await apply_and_confirm(u)

async def c_price(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    if not c.args:
        return await u.message.reply_text(
            "⚠️ الصيغة: <code>/price 50-5000</code> أو <code>/price 50 5000</code>",
            parse_mode="HTML",
        )
    raw = " ".join(c.args).strip()
    lo = hi = None

    for sep in ("-", " ", "إلى", "الي", "to"):
        if sep in raw:
            parts = [p for p in raw.split(sep) if p.strip()]
            if len(parts) == 2:
                lo, hi = parse_int(parts[0]), parse_int(parts[1])
                break

    if lo is None and hi is None:
        n = parse_int(raw)
        if n is None:
            return await u.message.reply_text("⚠️ رقم غير صالح! مثال: <code>/price 50-5000</code>", parse_mode="HTML")
        CFG["max_price"] = n
        await apply_and_confirm(u)
        return

    if lo is None or hi is None:
        return await u.message.reply_text("⚠️ رقم غير صالح! مثال: <code>/price 50-5000</code>", parse_mode="HTML")

    note = ""
    if lo > hi:
        lo, hi = hi, lo
        note = " (تم تصحيح الترتيب تلقائياً)"

    CFG["min_price"], CFG["max_price"] = lo, hi
    await apply_and_confirm(u, note)

async def c_only(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    try:
        raw = c.args[0]
        CFG["gift_ids"] = [] if raw == "0" else [int(x) for x in raw.replace(" ", "").split(",") if x.strip()]
        save_cfg()
        global cache_time
        cache_time = 0
        txt = ", ".join(map(str, CFG["gift_ids"])) if CFG["gift_ids"] else "الكل"
        await u.message.reply_text(f"✅ الهدايا: <b>{txt}</b>", parse_mode="HTML")
    except Exception:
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
    save_cfg()
    txt = ", ".join(CFG["models"]) if CFG["models"] else "الكل"
    await u.message.reply_text(f"✅ فلتر الموديلات: <b>{txt}</b>", parse_mode="HTML")

async def c_chan(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    if not CHANNEL:
        return await u.message.reply_text("⚠️ أضف CHANNEL_ID في GitHub Secrets.", parse_mode="HTML")
    CFG["post_channel"] = (c.args[0].lower() == "on") if c.args else (not CFG["post_channel"])
    save_cfg()
    state = "🟢 مفعّل" if CFG["post_channel"] else "🔴 معطّل"
    await u.message.reply_text(f"📢 النشر في القناة: <b>{state}</b>", parse_mode="HTML")

async def c_cycle(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    global CYCLE_SECONDS
    n = parse_int(c.args[0]) if c.args else None
    if n is None:
        return await u.message.reply_text(
            f"⏱ الدورة الحالية: <code>{CYCLE_SECONDS:.0f}s</code>\nالصيغة: <code>/cycle 20</code>",
            parse_mode="HTML",
        )
    CYCLE_SECONDS = max(10.0, float(n))
    await u.message.reply_text(f"✅ مدة الدورة: <code>{CYCLE_SECONDS:.0f}s</code>", parse_mode="HTML")

async def c_status(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    live = TASK and not TASK.done()
    chan = "🟢" if (CFG.get("post_channel") and CHANNEL) else "🔴"
    tg_state = f"⚠️ {rpc_fail_streak} خطأ متتالي" if rpc_fail_streak > 0 else "🟢 سليم"
    flood_state = f"😴 تهدئة {max(0, flood_until - time.time()):.0f}s" if flood_until > time.time() else "🟢 نظيف"
    await u.message.reply_text(
        f"🛰 <b>الرادار:</b> {'🟢 يعمل' if live else '🔴 متوقف'}\n"
        f"📡 <b>تيليجرام:</b> {tg_state}\n"
        f"😴 <b>الفلود:</b> {flood_state}\n"
        f"💰 <b>السعر:</b> <code>{CFG['min_price']}</code>–<code>{CFG['max_price']}</code> ⭐\n"
        f"🧠 <b>ذاكرة العروض:</b> <code>{len(seen)}</code>\n"
        f"⚡ <b>التزامن:</b> <code>{concurrent}</code> (يتكيف {CONCURRENT_MIN}–{CONCURRENT_MAX})\n"
        f"⏱ <b>الدورة:</b> <code>{CYCLE_SECONDS:.0f}s</code>  |  📢 <b>القناة:</b> {chan}",
        parse_mode="HTML",
    )

async def c_off(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    global TASK
    if TASK:
        TASK.cancel()
        TASK = None
    msg = "⏹ <b>تم إيقاف الرادار مؤقتاً.</b>"
    if getattr(u, "callback_query", None):
        await u.callback_query.answer("تم الإيقاف")
        await u.callback_query.message.reply_text(msg, parse_mode="HTML")
    else:
        await u.message.reply_text(msg, parse_mode="HTML")

async def c_on(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    global TASK
    if TASK and not TASK.done():
        msg = "🟢 الرادار يعمل مسبقاً."
    else:
        TASK = asyncio.create_task(loop())
        msg = "🟢 <b>تم تشغيل الرادار بنجاح!</b>"
    if getattr(u, "callback_query", None):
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

    await prime_memory()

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
        tg.add_handler(CommandHandler("cycle", c_cycle))
        tg.add_handler(CommandHandler("status", c_status))
        tg.add_handler(CommandHandler("on", c_on))
        tg.add_handler(CommandHandler("off", c_off))
        tg.add_handler(CallbackQueryHandler(button_handler))

        await tg.initialize()
        await tg.start()
        await tg.updater.start_polling(allowed_updates=Update.ALL_TYPES)

        await send_to(
            CHAT_ID,
            "🛰 <b>Gift Radar v28.2 جاهز ويعمل!</b>\n"
            "────────────────────\n"
            "🆕 يلتقط أي هدية جديدة لحظة عرضها\n"
            "⚡ فحص متوازي متكيف — يعرف السرعة الآمنة تلقائياً\n"
            "🛡 عند FloodWait: يتوقف فوراً وينتظر ثم يكمل بهدوء.",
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
