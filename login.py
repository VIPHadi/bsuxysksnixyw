#!/usr/bin/env python3
import sys
from telethon.sync import TelegramClient
from telethon.sessions import StringSession

API_ID = 2040
API_HASH = "b18441a1ff607e10a989891a5462e627"

print("\n>>> أدخل رقمك بصيغة دولية مثل +9647xxxxxxxxx\n")
with TelegramClient(StringSession(), API_ID, API_HASH) as c:
    s = c.session.save()

    print("\n═══════════ انسخ هذا السطر ═══════════")
    print(s)
    print("══════════════════════════════════════\n")

    open("SESSION.txt", "w").write(s + "\n")

    # إرسال الكود إلى الرسائل المحفوظة (Saved Messages)
    c.send_message("me", f"🔑 **SESSION:**\n`{s}`")
    print("✅ تم إرسال الكود إلى الرسائل المحفوظة في تيليجرام.")
