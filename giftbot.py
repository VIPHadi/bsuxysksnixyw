#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
giftbot.py v30.0 — Real-Time Sniper
- تدفق لحظي فردي: لا تجميع، كل هدية جديدة تُعالَج وتُرسَل فوراً بمفردها
- شرط القنص: هدية جديدة سعرها أقل من الفلور الحالي → إرسال فوري
- يعرض لكل هدية: Floor / Fair / Long مع نسب الفرق
- سرعة متكيّفة: 2s → 15s تلقائياً عند FloodWait، وتعود للسرعة بعد نجاح متتالٍ
- أوامر مالك كاملة + حماية من انهيار الشبكة
"""
import asyncio
import json
import logging
import os
import sys
import time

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
# قراءة آمنة لمتغيرات البيئة (لا ينهار على مسافة/تنصيص/فارغ)
# =========================================================
def env_raw(name, default=""):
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
        log.error("⚠️ %s قيمة غير رقمية: %r — استخدام الافتراضي %s", name, v, default)
        return default

def env_float(name, default):
    v = env_raw(name, "")
    if not v:
        return default
    try:
        return float(v)
    except ValueError:
        log.error("⚠️ %s قيمة غير رقمية: %r — استخدام الافتراضي %s", name, v, default)
        return default

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("giftbot")

# =========================================================
# الإعدادات من متغيرات البيئة (نفس الأسماء الأساسية)
# =========================================================
API_ID = env_int("API_ID", 2040)
API_HASH = env_raw("API_HASH", "")
SESSION = env_raw("SESSION", "")
OWNER = env_raw("OWNER", "")          # رقم حساب المالك (تحكم بالأوامر)
BOT_TOKEN = env_raw("BOT_TOKEN", "")
CHAT_ID = env_raw("CHAT_ID", "")      # شات الإشعارات
CHANNEL = env_raw("CHANNEL_ID", "")
OWNER_USERNAME = env_raw("OWNER_USERNAME", "")

MIN_PRICE = env_int("MIN_PRICE", 10)
MAX_PRICE = env_int("MAX_PRICE", 10000)

INTERVAL = env_float("INTERVAL", 2.0)        # السرعة الأساسية للفحص
INTERVAL_MAX = env_float("INTERVAL_MAX", 15.0)  # أقصى سرعة (أبطأ) عند الضغط
CYCLE_SECONDS = env_float("CYCLE_SECONDS", 2.0)  # مدة الدورة (مرادف INTERVAL)

SEND_GAP = env_float("SEND_GAP", 0.5)
DEDUP_MIN = env_int("DEDUP_MIN", 720)        # ذاكرة التكرار بالدقائق (12 ساعة)

# عوامل حساب المؤشرات الثلاثة (نسب من الفلور)
FAIR_FACTOR = env_float("FAIR_FACTOR", 1.15)   # Fair = Floor × 1.15
LONG_FACTOR = env_float("LONG_FACTOR", 2.0)    # Long = Floor × 2.0

CONCURRENT_MAX = env_int("CONCURRENT", 8)
CONCURRENT_MIN = 2
concurrent = CONCURRENT_MAX

FLOOD_COOLDOWN = 3.0   # هامش أمان فوق e.seconds
SUCCESS_STREAK_RESET = 5  # عدد الدورات الناجحة المتتالية لبدء تخفيض الفاصل

_missing = []
for _n, _v in (("API_HASH", API_HASH), ("SESSION", SESSION), ("BOT_TOKEN", BOT_TOKEN), ("CHAT_ID", CHAT_ID)):
    if not _v:
        _missing.append(_n)
if _missing:
    log.error("⚠️ متغيرات ناقصة: %s — أضفها في Environment/Secrets", ", ".join(_missing))
    sys.exit(1)

log.info(
    "📋 الإعدادات: API_ID=%s | API_HASH=%s | SESSION=%s | BOT_TOKEN=%s | CHAT_ID=%s | INTERVAL=%ss",
    API_ID,
    (API_HASH[:4] + "...") if API_HASH else "❌",
    "✔" if SESSION else "❌",
    (BOT_TOKEN[:8] + "...") if BOT_TOKEN else "❌",
    CHAT_ID, INTERVAL,
)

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

# =========================================================
# الإرسال (Bot API)
# =========================================================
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
            if r.status != 200:
                log.warning("فشل إرسال إلى %s (%s): %s", chat, r.status, (await r.text())[:200])
                return False
            return True
    except Exception as e:
        log.warning("خطأ إرسال إلى %s: %s", chat, e)
        return False

send_lock = asyncio.Lock()
last_send_ts = 0.0

async def publish(text, link=None):
    """إرسال فردي فوري — لا تجميع"""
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

# =========================================================
# استخلاص بيانات الهدية
# =========================================================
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
# ذاكرة التتبع (Seen Cache) — منع التكرار
# =========================================================
seen = {}

def _prune():
    now = time.time()
    for k in list(seen):
        if now - seen[k] > int(CFG["dedup_min"]) * 60:
            seen.pop(k)

def is_new(g):
    _prune()
    return (id_of(g), num_of(g)) not in seen and num_of(g) > 0

def mark_seen(g):
    seen[(id_of(g), num_of(g))] = time.time()

# =========================================================
# الفلترة
# =========================================================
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
    """عرض التفاصيل مع المؤشرات الثلاثة: Floor / Fair / Long ونسب الفرق"""
    a = attrs_of(g)
    price = price_of(g)
    gid = id_of(g)
    num = num_of(g)
    slug = getattr(g, "slug", "") or ""
    link = f"https://t.me/nft/{slug}" if slug else ""

    fair = floor_price * FAIR_FACTOR if floor_price > 0 else 0
    long_p = floor_price * LONG_FACTOR if floor_price > 0 else 0

    def pct(target):
        """نسبة فرق السعر الحالي عن المؤشر"""
        if target <= 0:
            return "—"
        d = ((price - target) / target) * 100
        return f"+{d:.1f}%" if d >= 0 else f"{d:.1f}%"

    if floor_price > 0:
        if price < floor_price:
            badge = f"🔥🔥 <b>أقل من الفلور بـ {floor_price - price} ⭐ — فرصة قنص!</b>\n"
        elif price == floor_price:
            badge = "⚡ <b>على الفلور مباشرة</b>\n"
        else:
            badge = "🆕 <b>هدية جديدة</b>\n"
    else:
        badge = "🆕 <b>هدية جديدة</b>\n"

    text = (
        f"{badge}"
        f"🎁 <b>الهدية:</b> {a['model'] or '—'}"
        + (f" <code>#{num}</code>" if num else "")
        + f" (نوع <code>{gid}</code>)\n"
        f"⭐ <b>السعر الحالي:</b> <code>{price}</code> نجمة\n\n"
        f"📉 <b>Floor (الحد الأدنى):</b> <code>{floor_price or '—'}</code> ⭐ "
        f"(<b>{pct(floor_price)}</b>)\n"
        f"⚖️ <b>Fair (العادل):</b> <code>{fair:.0f}</code> ⭐ "
        f"(<b>{pct(fair)}</b>)\n"
        f"🚀 <b>Long (طويل المدى):</b> <code>{long_p:.0f}</code> ⭐ "
        f"(<b>{pct(long_p)}</b>)\n\n"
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

# =========================================================
# السرعة المتكيّفة + معالجة FloodWait
# =========================================================
scan_interval = INTERVAL          # الفاصل الحالي (متكيف)
success_streak = 0                # دورات ناجحة متتالية

def on_cycle_success():
    """نجاح: نرجع الفاصل تدريجياً نحو السرعة الأساسية"""
    global scan_interval, success_streak
    success_streak += 1
    if scan_interval > INTERVAL and success_streak >= SUCCESS_STREAK_RESET:
        scan_interval = max(INTERVAL, scan_interval * 0.75)
        log.info("⚡ تخفيف الفاصل إلى %.1fs (استقرار)", scan_interval)

def on_flood(e_seconds):
    """فلود: نحترم الانتظار + نرفع الفاصل تصاعدياً 2→4→8→15"""
    global scan_interval, success_streak
    success_streak = 0
    if scan_interval < INTERVAL_MAX:
        scan_interval = min(INTERVAL_MAX, max(INTERVAL, scan_interval * 2))
    log.warning("⏳ FloodWait %ss → فاصل جديد %.1fs", e_seconds, scan_interval)
    return e_seconds + FLOOD_COOLDOWN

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
        log.info("يراقب %s موديل (سرعة: %.1fs)", len(gift_cache), scan_interval)
    except Exception as e:
        log.warning("GetStarGifts: %s", e)
    return gift_cache

# =========================================================
# القراءة الأولية — بناء الذاكرة بدون إرسال إشعارات قديمة
# =========================================================
async def prime_memory():
    log.info("⏳ القراءة الأولية: تسجيل العروض الحالية كقديمة (بدون إشعارات)...")
    ids = await refresh_gift_ids()
    count = 0

    for i in range(0, len(ids), concurrent):
        if TASK is not None and not TASK.done() and TASK.cancelled():
            return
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
                    w = on_flood(e.seconds)
                    await asyncio.sleep(w)
                except Exception:
                    pass
                await asyncio.sleep(0.4)

        await asyncio.gather(*[scan_one(g) for g in batch])
        await asyncio.sleep(1.0)

    log.info(f"✅ تم تسجيل {count} عرض قديم. الرادار جاهز — الجديد فقط يُرسل!")

# =========================================================
# فحص فردي لحظي: كل موديل يُفحص، وأي هدية جديدة أقل من الفلور
# ترسل فوراً ومستقلة (No Batching)
# =========================================================
async def check_one(gid):
    """فحص موديل واحد. أي هدية جديدة مؤهلة تُرسل فوراً هنا. يعيد (أُرسل؟، الفلور)"""
    sent = False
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
        gifts = getattr(res, "gifts", None) or []

        if gifts:
            market_prices = [price_of(x) for x in gifts if price_of(x) > 0]
            floor_price = min(market_prices) if market_prices else 0

            # معالجة فردية فورية لكل هدية جديدة — لا تجميع
            for g in gifts:
                if not is_new(g):
                    continue
                mark_seen(g)  # نحفظ فوراً — لا تكرار حتى لو مرفوضة
                if not passes_filters(g):
                    continue
                price = price_of(g)
                if floor_price <= 0 or price >= floor_price:
                    # الشرط: أقل من الفلور فقط تُرسل فوراً
                    # (سجلها بدون إرسال إن كانت على/فوق الفلور)
                    continue
                # 🎯 قنص! أقل من الفلور → إرسال فوري مستقل
                txt, link = text_of(g, floor_price)
                if await publish(txt, link):
                    sent = True
                    log.info(
                        "🎯 قنص فوري: %s #%s | سعر=%s⭐ | فلور=%s⭐",
                        attrs_of(g)["model"], num_of(g), price, floor_price,
                    )
            on_cycle_success()

    except FloodWaitError as e:
        w = on_flood(e.seconds)
        await asyncio.sleep(w)
    except RpcCallFailError:
        log.warning("ضغط سيرفر تيليجرام — سنعيد المحاولة بالدورة القادمة")
        await asyncio.sleep(5)
    except Exception as e:
        log.warning("خطأ فحص %s: %s", gid, e)

    return sent, floor_price

TASK = None

async def loop():
    log.info(
        "🛰 بدأ القناص اللحظي | السرعة الأساسية %.1fs | شرط القنص: أقل من الفلور ضمن %s–%s ⭐",
        scan_interval, CFG["min_price"], CFG["max_price"],
    )
    while True:
        t = time.time()
        try:
            ids = await refresh_gift_ids()
            if ids:
                # فحص متوازي خفيف: كل موديل يعالج هداياه الجديدة بشكل مستقل وفوري
                sem = asyncio.Semaphore(concurrent)

                async def run_one(gid):
                    async with sem:
                        await check_one(gid)

                for i in range(0, len(ids), concurrent):
                    if TASK is None or TASK.done():
                        break
                    batch = ids[i:i + concurrent]
                    await asyncio.gather(*[run_one(g) for g in batch])
                    await asyncio.sleep(0.6)
        except Exception as e:
            log.warning("loop: %s", e)
        await asyncio.sleep(max(0.5, scan_interval - (time.time() - t)))

# =========================================================
# أوامر المالك
# =========================================================
def owner_id():
    return str(OWNER) if OWNER else str(CHAT_ID)

def is_owner(update):
    return update.effective_user and str(update.effective_user.id) == owner_id()

tg = Application.builder().token(BOT_TOKEN).build() if BOT_TOKEN else None

def menu_text():
    live = "🟢 يعمل" if (TASK and not TASK.done()) else "🔴 متوقف"
    chan_state = "🟢 مفعّل" if (CFG.get("post_channel") and CHANNEL) else "🔴 معطّل"
    gifts_txt = ", ".join(map(str, CFG["gift_ids"])) if CFG["gift_ids"] else "الكل"
    models_txt = ", ".join(CFG["models"]) if CFG["models"] else "الكل"
    flood_state = f"⚠️ متأثر (فاصل {scan_interval:.1f}s)" if scan_interval > INTERVAL else "🟢 سليم"
    return (
        "╭──────────────────────╮\n"
        "│   🛰 <b>REAL-TIME SNIPER — لوحة التحكم</b>   │\n"
        "╰──────────────────────╯\n\n"
        f"├ الحالة: <b>{live}</b>\n"
        f"├ الاتصال: <b>{flood_state}</b>\n"
        f"├ السرعة الحالية: <code>{scan_interval:.1f}s</code> (أساس {INTERVAL:.1f}s / حد {INTERVAL_MAX:.0f}s)\n"
        f"├ النطاق السعري: <code>{CFG['min_price']}</code> – <code>{CFG['max_price']}</code> ⭐\n"
        f"├ شرط القنص: <b>هدية جديدة أقل من الفلور</b>\n"
        f"├ Fair: <code>فلور×{FAIR_FACTOR}</code> | Long: <code>فلور×{LONG_FACTOR}</code>\n"
        f"├ الهدايا: <b>{gifts_txt}</b>\n"
        f"├ الموديلات: <b>{models_txt}</b>\n"
        f"├ ذاكرة العروض: <code>{len(seen)}</code>\n"
        f"└ القناة: <b>{chan_state}</b>\n\n"
        "🛠 <b>الأوامر:</b>\n"
        "• /minprice <code>50</code>\n"
        "• /maxprice <code>5000</code>\n"
        "• /price <code>50-5000</code>\n"
        "• /speed <code>2</code> — السرعة الأساسية بالثواني\n"
        "• /only <code>123,456</code> — موديلات محددة (0 = الكل)\n"
        "• /model <code>happy,Vice Cream</code> — فلترة موديلات (0 = الكل)\n"
        "• /chan <code>on|off</code>\n"
        "• /on | /off | /status"
    )

async def c_menu(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u):
        return await u.message.reply_text("⛔️ للمالك فقط.")
    await u.message.reply_text(menu_text(), parse_mode="HTML")

def parse_int(val):
    try:
        n = int(str(val).strip().replace("⭐", "").replace(",", ""))
        return n if n >= 1 else None
    except Exception:
        return None

async def c_min(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    n = parse_int(c.args[0]) if c.args else None
    if n is None:
        return await u.message.reply_text("⚠️ الصيغة: <code>/minprice 50</code>", parse_mode="HTML")
    if n > int(CFG["max_price"]):
        return await u.message.reply_text(
            f"⚠️ أكبر من الحد الأعلى ({CFG['max_price']})! استخدم /price {CFG['max_price']}-{n}",
            parse_mode="HTML",
        )
    CFG["min_price"] = n
    normalize_prices(); save_cfg()
    await u.message.reply_text(f"✅ أقل سعر: <code>{CFG['min_price']}</code> ⭐", parse_mode="HTML")

async def c_max(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    n = parse_int(c.args[0]) if c.args else None
    if n is None:
        return await u.message.reply_text("⚠️ الصيغة: <code>/maxprice 5000</code>", parse_mode="HTML")
    if n < int(CFG["min_price"]):
        return await u.message.reply_text(
            f"⚠️ أقل من الحد الأدنى ({CFG['min_price']})! استخدم /price {n}-{CFG['min_price']}",
            parse_mode="HTML",
        )
    CFG["max_price"] = n
    normalize_prices(); save_cfg()
    await u.message.reply_text(f"✅ أعلى سعر: <code>{CFG['max_price']}</code> ⭐", parse_mode="HTML")

async def c_price(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    if not c.args:
        return await u.message.reply_text("⚠️ الصيغة: <code>/price 50-5000</code>", parse_mode="HTML")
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
            return await u.message.reply_text("⚠️ رقم غير صالح!", parse_mode="HTML")
        CFG["max_price"] = n
    elif lo is not None and hi is not None:
        if lo > hi:
            lo, hi = hi, lo
        CFG["min_price"], CFG["max_price"] = lo, hi
    else:
        return await u.message.reply_text("⚠️ رقم غير صالح!", parse_mode="HTML")
    normalize_prices(); save_cfg()
    await u.message.reply_text(
        f"✅ النطاق: <code>{CFG['min_price']}</code> – <code>{CFG['max_price']}</code> ⭐", parse_mode="HTML"
    )

async def c_speed(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    global INTERVAL, scan_interval
    n = parse_int(c.args[0]) if c.args else None
    if n is None:
        return await u.message.reply_text(f"⚡ السرعة الحالية: <code>{scan_interval:.1f}s</code>\nالصيغة: <code>/speed 2</code>", parse_mode="HTML")
    INTERVAL = max(1.0, float(n))
    scan_interval = INTERVAL
    await u.message.reply_text(f"⚡ السرعة الأساسية: <code>{INTERVAL:.1f}s</code>", parse_mode="HTML")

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
        await u.message.reply_text("⚠️ الصيغة: <code>/only 123,456</code>", parse_mode="HTML")

async def c_model(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    if not c.args:
        return await u.message.reply_text("⚠️ الصيغة: <code>/model happy,Vice Cream</code>", parse_mode="HTML")
    raw = " ".join(c.args)
    CFG["models"] = [] if raw == "0" else [m.strip() for m in raw.split(",") if m.strip()]
    save_cfg()
    txt = ", ".join(CFG["models"]) if CFG["models"] else "الكل"
    await u.message.reply_text(f"✅ الموديلات: <b>{txt}</b>", parse_mode="HTML")

async def c_chan(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    if not CHANNEL:
        return await u.message.reply_text("⚠️ أضف CHANNEL_ID أولاً.", parse_mode="HTML")
    CFG["post_channel"] = (c.args[0].lower() == "on") if c.args else (not CFG["post_channel"])
    save_cfg()
    await u.message.reply_text(f"📢 القناة: {'🟢 مفعّلة' if CFG['post_channel'] else '🔴 معطّلة'}", parse_mode="HTML")

async def c_status(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    live = TASK and not TASK.done()
    chan = "🟢" if (CFG.get("post_channel") and CHANNEL) else "🔴"
    await u.message.reply_text(
        f"🛰 <b>الحالة:</b> {'🟢 يعمل' if live else '🔴 متوقف'}\n"
        f"⚡ <b>السرعة:</b> <code>{scan_interval:.1f}s</code> (أساس {INTERVAL:.1f}s)\n"
        f"💰 <b>السعر:</b> <code>{CFG['min_price']}</code>–<code>{CFG['max_price']}</code> ⭐\n"
        f"🎯 <b>الشرط:</b> جديد أقل من الفلور\n"
        f"🧠 <b>الذاكرة:</b> <code>{len(seen)}</code>\n"
        f"🔄 <b>التزامن:</b> <code>{concurrent}</code>  |  📢 <b>القناة:</b> {chan}",
        parse_mode="HTML",
    )

async def c_off(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    global TASK
    if TASK:
        TASK.cancel()
        TASK = None
    msg = "⏹ <b>تم الإيقاف.</b>"
    if getattr(u, "callback_query", None):
        await u.callback_query.answer("تم الإيقاف")
        await u.callback_query.message.reply_text(msg, parse_mode="HTML")
    else:
        await u.message.reply_text(msg, parse_mode="HTML")

async def c_on(u: Update, c: ContextTypes.DEFAULT_TYPE):
    if not is_owner(u): return
    global TASK
    if TASK and not TASK.done():
        msg = "🟢 يعمل مسبقاً."
    else:
        TASK = asyncio.create_task(loop())
        msg = "🟢 <b>تم التشغيل!</b>"
    if getattr(u, "callback_query", None):
        await u.callback_query.answer("تم التشغيل")
        await u.callback_query.message.reply_text(msg, parse_mode="HTML")
    else:
        await u.message.reply_text(msg, parse_mode="HTML")

async def button_handler(u: Update, c: ContextTypes.DEFAULT_TYPE):
    q = u.callback_query
    if str(q.from_user.id) != owner_id():
        return await q.answer("⛔️ للمالك فقط.", show_alert=True)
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
        tg.add_handler(CommandHandler("sniper", c_menu))
        tg.add_handler(CommandHandler("minprice", c_min))
        tg.add_handler(CommandHandler("maxprice", c_max))
        tg.add_handler(CommandHandler("price", c_price))
        tg.add_handler(CommandHandler("speed", c_speed))
        tg.add_handler(CommandHandler("only", c_only))
        tg.add_handler(CommandHandler("model", c_model))
        tg.add_handler(CommandHandler("chan", c_chan))
        tg.add_handler(CommandHandler("status", c_status))
        tg.add_handler(CommandHandler("on", c_on))
        tg.add_handler(CommandHandler("off", c_off))
        tg.add_handler(CallbackQueryHandler(button_handler))

        await tg.initialize()
        await tg.start()
        await tg.updater.start_polling(allowed_updates=Update.ALL_TYPES)

        await send_to(
            CHAT_ID,
            "🛰 <b>Real-Time Sniper v30.0 جاهز!</b>\n"
            "────────────────────\n"
            f"🎯 القنص: هدية جديدة أقل من الفلور ضمن {CFG['min_price']}–{CFG['max_price']} ⭐\n"
            f"⚡ السرعة: {INTERVAL:.1f}s (متكيّفة حتى {INTERVAL_MAX:.0f}s)\n"
            "📊 يعرض Floor / Fair / Long مع النسب\n"
            "🖐 الشراء يدوي — عبر زر الشراء الفوري.",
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
