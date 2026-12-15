"""Send the day's timetable to a Telegram group."""

import argparse
import json
import logging
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_NAMES = ("တနင်္လာ", "အင်္ဂါ", "ဗုဒ္ဓဟူး", "ကြာသပတေး", "သောကြာ", "စနေ", "တနင်္ဂနွေ")
SEND_HOUR = 4
RETRY_WINDOW_MINUTES = 5


class TelegramError(Exception):
    pass


def telegram(token, method, **payload):
    request = Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=15) as response:
            result = json.load(response)
    except HTTPError as error:
        raise TelegramError(f"Telegram {method} failed (HTTP {error.code}).") from None
    except (URLError, TimeoutError, ValueError):
        raise TelegramError(f"Telegram {method} did not return a usable response.") from None
    if not result.get("ok"):
        raise TelegramError(f"Telegram {method} was rejected.")
    return result["result"]


def load_timetable(path):
    with open(path, encoding="utf-8") as file:
        timetable = json.load(file)
    days = timetable["days"]
    courses = timetable["courses"]
    if set(days) != set(WEEKDAYS) or not any(days.values()):
        raise ValueError("Provide all seven weekdays and at least one timetable entry.")
    for day, entries in days.items():
        for entry in entries:
            if "course" in entry and entry["course"] not in courses:
                raise ValueError(f"{day}: unknown course {entry['course']}.")
            if entry["type"] not in {"Lecture", "Practical", "Tutorial", "Other"}:
                raise ValueError(f"{day}: unknown class type {entry['type']}.")
            if type(entry["periods"]) is not int or entry["periods"] < 1:
                raise ValueError(f"{day}: periods must be a positive integer.")
            if not entry.get("time") or not (entry.get("course") or entry.get("title")):
                raise ValueError(f"{day}: each entry needs a time and course or title.")
    return timetable


def format_timetable(day, timetable):
    weekday = day.weekday()
    classes = timetable["days"][WEEKDAYS[weekday]]
    lines = [f"📅 ဒီနေ့ အတန်းဇယား | {DAY_NAMES[weekday]} {day:%d-%m-%Y}"]
    if timetable.get("room"):
        lines.append(f"အခန်း {timetable['room']}")
    practical = [entry for entry in classes if entry["type"] == "Practical"]
    lectures = sum(entry["type"] == "Lecture" for entry in classes)
    lines += [
        f"Lecture {lectures} ကြိမ်",
        f"Practical {len(practical)} ကြိမ် ({sum(entry['periods'] for entry in practical)} ချိန်)",
    ]
    if not classes:
        lines += ["", "ဒီနေ့ အတန်းမရှိပါ။"]
    for entry in classes:
        code = entry.get("course")
        course = timetable["courses"][code] if code else None
        title = f"{code} · {course['name']}" if course else entry["title"]
        class_type = f" ({entry['type']})" if entry["type"] != "Other" else ""
        lines += ["", f"🕒 {entry['time']} | {title}{class_type}"]
        if course:
            teachers = course.get("teachers", [])
            lines.append("ဆရာ/ဆရာမစာရင်း · " + ("၊ ".join(teachers) if teachers else "မဖော်ပြထားပါ"))
    message = "\n".join(lines)
    if len(message.encode("utf-16-le")) // 2 > 4096:
        raise ValueError("This day's timetable is too long for a Telegram message.")
    return message


def send_daily(connection, token, chat_id, day, message):
    date_key = day.isoformat()
    # The write lock keeps two runners sharing this database from sending together.
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        already_sent = connection.execute(
            "SELECT 1 FROM reminders WHERE chat_id = ? AND day = ?", (chat_id, date_key)
        ).fetchone()
        if already_sent:
            return False
        telegram(token, "sendMessage", chat_id=chat_id, text=message)
        connection.execute("INSERT INTO reminders VALUES (?, ?)", (chat_id, date_key))
    return True


def run(token, chat_id, zone, timetable_path):
    with sqlite3.connect(os.getenv("BOT_STATE_PATH", "reminders.sqlite3"), timeout=20) as state:
        state.execute(
            "CREATE TABLE IF NOT EXISTS reminders (chat_id INTEGER, day TEXT, "
            "PRIMARY KEY (chat_id, day))"
        )
        logging.info("Reminder scheduled for 04:00 (%s).", zone)
        attempted_minute = None
        while True:
            now = datetime.now(zone)
            minute = (now.date(), now.hour, now.minute)
            if now.hour == SEND_HOUR and now.minute < RETRY_WINDOW_MINUTES and minute != attempted_minute:
                attempted_minute = minute
                try:
                    message = format_timetable(now.date(), load_timetable(timetable_path))
                    if send_daily(state, token, chat_id, now.date(), message):
                        logging.info("Sent timetable for %s.", now.date())
                except (TelegramError, sqlite3.Error, OSError, ValueError, KeyError, TypeError) as error:
                    logging.error("Reminder attempt failed: %s", error)
            time.sleep(1)


def list_groups(token):
    chats = {}
    updates = telegram(token, "getUpdates", allowed_updates=["my_chat_member", "message"])
    for update in updates:
        event = update.get("my_chat_member") or update.get("message") or {}
        chat = event.get("chat", {})
        if chat.get("type") in {"group", "supergroup"}:
            chats[chat["id"]] = chat["title"]
    for chat_id, title in chats.items():
        print(f"{chat_id}\t{title}")
    if not chats:
        print("No recent groups found. Add the bot or send /start@YourBotUsername in the group.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preview", metavar="YYYY-MM-DD", help="print a day's message locally")
    modes.add_argument("--list-groups", action="store_true", help="show group IDs from recent updates")
    modes.add_argument("--check-group", action="store_true", help="verify bot membership without posting")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    path = Path(os.getenv("TIMETABLE_PATH", "timetable.json"))

    try:
        if args.preview:
            day = datetime.strptime(args.preview, "%Y-%m-%d").date()
            print(format_timetable(day, load_timetable(path)))
            return 0
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise ValueError("Set TELEGRAM_BOT_TOKEN to the token from BotFather.")
        if args.list_groups:
            list_groups(token)
            return 0
        chat_id = int(os.environ.get("TELEGRAM_CHAT_ID", "0"))
        if chat_id >= 0:
            raise ValueError("Set TELEGRAM_CHAT_ID to the negative ID of your Telegram group.")
        if args.check_group:
            bot = telegram(token, "getMe")
            membership = telegram(token, "getChatMember", chat_id=chat_id, user_id=bot["id"])
            status = membership["status"]
            if status in {"left", "kicked"} or (
                status == "restricted" and not membership.get("can_send_messages")
            ):
                raise ValueError(f"@{bot['username']} cannot post in this group ({status}).")
            chat = telegram(token, "getChat", chat_id=chat_id)
            if status == "member" and chat.get("permissions", {}).get("can_send_messages") is False:
                raise ValueError("This group restricts ordinary members from sending messages.")
            print(f"@{bot['username']} is connected to {chat['title']} ({status}).")
            return 0
        zone = ZoneInfo(os.getenv("BOT_TIMEZONE", "Asia/Yangon"))
        load_timetable(path)
        run(token, chat_id, zone, path)
    except (TelegramError, sqlite3.Error, OSError, ValueError, KeyError, TypeError, ZoneInfoNotFoundError) as error:
        logging.error("%s", error)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
