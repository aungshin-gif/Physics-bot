"""Send the day's timetable to a Telegram group."""

import argparse
import hmac
import json
import logging
import os
import re
import secrets
import time
from contextlib import closing
from datetime import datetime, timedelta
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from group_admin import (
    DATABASE_ERRORS, accept_update, admin_action, admin_menu, allow_timetable_request, confirm_ban,
    group_list, init_state, membership_is_admin, moderate, open_state, remember_group, selection,
)
from weather import WeatherUnavailable, weather_summary

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_NAMES = ("တနင်္လာ", "အင်္ဂါ", "ဗုဒ္ဓဟူး", "ကြာသပတေး", "သောကြာ", "စနေ", "တနင်္ဂနွေ")
WEEKLY_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
SEND_HOUR = 4
RETRY_WINDOW_MINUTES = 5
TIMETABLE_DAYS = {"timetable:today": 0, "timetable:tomorrow": 1}
WEEKLY_CALLBACK = "timetable:weekly"
WEATHER_CALLBACK = "weather:maubin"
VIEW_CALLBACKS = {*TIMETABLE_DAYS, WEEKLY_CALLBACK, WEATHER_CALLBACK}
WEATHER_UNAVAILABLE = "မအူပင်မြို့ မိုးလေဝသခန့်မှန်းချက် ခဏရယူလို့မရသေးပါ။ နောက်မှ ပြန်စမ်းပါ။"
CLASS_LABELS = {"Lecture": "📖 Lecture", "Practical": "🔬 Practical", "Tutorial": "📝 Tutorial"}
TIME_RANGE_SEPARATOR = re.compile(r"\s*[–—-]\s*")


def view_keyboard():
    return {"inline_keyboard": [
        [
            {"text": "📅 Today", "style": "success", "callback_data": "timetable:today"},
            {"text": "🗓 Tomorrow", "style": "primary", "callback_data": "timetable:tomorrow"},
        ],
        [
            {"text": "🗂 Weekly Timetable", "style": "primary", "callback_data": WEEKLY_CALLBACK},
            {"text": "🌦 Weather", "style": "primary", "callback_data": WEATHER_CALLBACK},
        ],
    ]}


def weather_payload():
    title = {
        "type": "url",
        "text": "🌦 မအူပင်တက္ကသိုလ်အနီး မိုးလေဝသ",
        "url": "https://github.com/aungshin-gif/Physics-bot#weather-data",
    }
    return {
        "rich_message": {"blocks": [
            {"type": "heading", "size": 3, "text": title},
            {"type": "paragraph", "text": weather_summary()},
        ], "skip_entity_detection": True},
        "reply_markup": view_keyboard(),
    }


class TelegramError(Exception):
    pass


class TimetableError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


http_client = build_opener(NoRedirect())


class WebhookServer(ThreadingHTTPServer):
    def __init__(self, server_address, handler):
        self.slots = BoundedSemaphore(24)
        super().__init__(server_address, handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            request.settimeout(15)
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def telegram(token, method, **payload):
    request = Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with http_client.open(request, timeout=15) as response:
            result = json.load(response)
    except HTTPError as error:
        with error:
            if method == "editMessageText" and error.code == 400:
                try:
                    details = json.loads(error.read(4096))
                except (OSError, ValueError):
                    details = {}
                if isinstance(details, dict) and str(details.get("description", "")).lower().startswith(
                    "bad request: message is not modified"
                ):
                    return None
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
    classes = sorted(
        timetable["days"][WEEKDAYS[weekday]],
        key=lambda entry: datetime.strptime(
            TIME_RANGE_SEPARATOR.split(entry["time"], maxsplit=1)[0].strip(), "%H:%M"
        ).time(),
    )
    practical = [entry for entry in classes if entry["type"] == "Practical"]
    lectures = sum(entry["type"] == "Lecture" for entry in classes)
    periods = sum(entry["periods"] for entry in practical)
    heading = f"📅 {DAY_NAMES[weekday]}နေ့ အတန်းဇယား · {day:%d-%m-%Y}"
    summary = [
        f"📖 Lecture · {lectures} ကြိမ်",
        f"🔬 Practical · {len(practical)} ကြိမ်",
        f"⏱ စုစုပေါင်း · {periods} ချိန်",
    ]
    if timetable.get("room"):
        summary.insert(0, f"🏫 အခန်း {timetable['room']}")
    blocks = [
        {"type": "heading", "size": 3, "text": heading},
        {"type": "paragraph", "text": "\n".join(summary)},
    ]
    payload = {
        "rich_message": {"blocks": blocks, "skip_entity_detection": True},
        "reply_markup": view_keyboard(),
    }
    if not classes:
        blocks.append({"type": "paragraph", "text": "ဒီနေ့ အတန်းမရှိပါ။"})
        return payload

    rows = [("အချိန်\nစ / ဆုံး", "အမျိုးအစား / ဘာသာရပ်", "ဆရာ/ဆရာမ")]
    for entry in classes:
        code = entry.get("course")
        course = timetable["courses"][code] if code else None
        title = f"{code} · {course['name']}" if course else entry["title"]
        if label := CLASS_LABELS.get(entry["type"]):
            title = f"{label}\n{title}"
        teachers = "၊ ".join(course.get("teachers", [])) if course else ""
        # Stack complete clock times in the narrow Telegram table column.
        time_cell = "\n".join(TIME_RANGE_SEPARATOR.split(entry["time"].strip(), maxsplit=1))
        rows.append((time_cell, title, teachers or "—"))

    blocks.append({
        "type": "table",
        "is_bordered": True,
        "is_striped": True,
        "is_compact": True,
        "cells": [
            [
                {
                    "text": text,
                    "align": "center" if column == 0 else "left",
                    "valign": "middle" if index == 0 else "top",
                    **({"is_header": True} if index == 0 else {}),
                }
                for column, text in enumerate(row)
            ]
            for index, row in enumerate(rows)
        ],
    })
    buttons = []
    for label, style, entries in (
        ("📋 အတန်းချိန် ကူးရန်", "success", classes),
        ("🔬 Practical အချိန် ကူးရန်", "primary", practical),
    ):
        text = "\n".join(
            f"{entry['time']}  {entry.get('course') or entry['title']}" for entry in entries
        )
        if 1 <= len(text) <= 256:
            buttons.append({"text": label, "style": style, "copy_text": {"text": text}})
    if buttons:
        payload["reply_markup"]["inline_keyboard"].append(buttons)
    return payload


def format_weekly(today, timetable):
    monday = today - timedelta(days=today.weekday())
    friday = monday + timedelta(days=4)
    week_label = f"📅 {monday:%d-%m-%Y} → {friday:%d-%m-%Y}\nအတန်းဇယားကြည့်ရန် နေ့အမည်ကို နှိပ်ပါ။"
    blocks = [
        {"type": "heading", "size": 3, "text": "🗂 Weekly Timetable"},
        {"type": "paragraph", "text": week_label},
    ]
    for offset, name in enumerate(WEEKLY_DAY_NAMES):
        day = monday + timedelta(days=offset)
        is_today = day == today
        daily_blocks = format_timetable(day, timetable)["rich_message"]["blocks"]
        details = {
            "type": "details",
            "summary": f"{name}{' (Today)' if is_today else ''} · {day:%d-%m}",
            "blocks": daily_blocks[1:],
        }
        if is_today:
            details["is_open"] = True
        blocks.append(details)
    return {
        "rich_message": {"blocks": blocks, "skip_entity_detection": True},
        "reply_markup": view_keyboard(),
    }


def timetable_path_from_environment():
    bundled_path = Path(__file__).resolve().with_name("timetable.json")
    legacy_render_path = Path("/etc/secrets/timetable.json")
    if configured := os.getenv("TIMETABLE_PATH"):
        path = Path(configured)
        if path != legacy_render_path or path.exists() or not bundled_path.is_file():
            return path
    if not bundled_path.is_file() and legacy_render_path.is_file():
        return legacy_render_path
    return bundled_path


def timetable_payload(day, path, *, weekly=False):
    try:
        timetable = load_timetable(path)
        return format_weekly(day, timetable) if weekly else format_timetable(day, timetable)
    except FileNotFoundError:
        raise TimetableError("Timetable file missing. Check the repository's timetable.json or the configured TIMETABLE_PATH.") from None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise TimetableError("Timetable file could not be read. Check the JSON and its timetable fields.") from None


def print_preview(payload):
    for block in payload["rich_message"]["blocks"]:
        if block["type"] == "table":
            for index, row in enumerate(block["cells"]):
                time_text = row[0]["text"].replace("\n", " " if index == 0 else "–")
                title_text = row[1]["text"].replace("\n", " · ")
                print(" | ".join((time_text, title_text, row[2]["text"])))
        else:
            print(block["text"])
    for row in payload.get("reply_markup", {}).get("inline_keyboard", []):
        print(" | ".join(button["text"] for button in row))


def send_daily(connection, token, chat_id, day, message):
    date_key = day.isoformat()
    # The write lock keeps two runners sharing this database from sending together.
    with connection.write():
        if chat_id is None:
            current = selection(connection)
            if not current["enabled"] or current["chat_id"] is None:
                return False
            chat_id = current["chat_id"]
        already_sent = connection.execute(
            "SELECT 1 FROM reminders WHERE chat_id = ? AND day = ?", (chat_id, date_key)
        ).fetchone()
        if already_sent:
            return False
        telegram(token, "sendRichMessage", chat_id=chat_id, **message)
        connection.execute("INSERT INTO reminders VALUES (?, ?)", (chat_id, date_key))
    return True


def run(token, chat_id, zone, timetable_path):
    with closing(open_state(os.getenv("BOT_STATE_PATH", "reminders.sqlite3"))) as state:
        init_state(state)
        logging.info("Reminder scheduled for 04:00 (%s).", zone)
        attempted_minute = None
        while True:
            now = datetime.now(zone)
            minute = (now.date(), now.hour, now.minute)
            if now.hour == SEND_HOUR and now.minute < RETRY_WINDOW_MINUTES and minute != attempted_minute:
                attempted_minute = minute
                try:
                    message = timetable_payload(now.date(), timetable_path)
                    if send_daily(state, token, chat_id, now.date(), message):
                        logging.info("Sent timetable for %s.", now.date())
                except DATABASE_ERRORS + (TelegramError, OSError, ValueError, KeyError, TypeError) as error:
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


def handle_update(update, token, bot, admin_id, zone, timetable_path, db):
    api = partial(telegram, token)
    if member_update := update.get("my_chat_member"):
        new_member = member_update["new_chat_member"]
        active = new_member["status"] in {"member", "administrator"} or (
            new_member["status"] == "restricted" and new_member.get("is_member")
        )
        if not active or member_update.get("from", {}).get("id") == admin_id:
            remember_group(db, member_update["chat"], active)
        return

    callback = update.get("callback_query")
    message = callback.get("message", {}) if callback else update.get("message", {})
    chat = message.get("chat", {})
    chat_id = chat.get("id")
    actor = (callback or message).get("from", {}).get("id")
    if not isinstance(actor, int) or actor <= 0:
        return
    if callback and message.get("from", {}).get("id") != bot["id"]:
        return
    if not callback and any(message.get(field) for field in ("forward_origin", "via_bot", "sender_chat")):
        return
    text = message.get("text", "").split(maxsplit=1)
    command, _, username = text[0].lower().partition("@") if text else ("", "", "")
    if not callback and username and username != bot["username"].lower():
        return
    argument = text[1].strip() if len(text) > 1 else ""

    if chat.get("type") == "private":
        if actor != chat_id:
            return
        if not callback and command == "/whoami":
            api("sendMessage", chat_id=chat_id, text=f"Telegram user ID · {actor}")
            return
        if actor != admin_id:
            if not callback and command in {"/start", "/admin"} and allow_timetable_request(db, chat_id, actor):
                if not admin_id:
                    text = (
                        "👋 Welcome to Physics SEM 3 Bot.\n\n"
                        f"သင့် Telegram user ID · {actor}\n"
                        "Bot ပိုင်ရှင်ဆိုရင် ဒီ ID ကို Render → Environment → TELEGRAM_ADMIN_ID မှာ "
                        "ထည့်ပြီး Save and deploy လုပ်ပါ။ ပြီးရင် ဒီ chat ထဲ /admin ရိုက်ပါ။"
                    )
                elif command == "/admin":
                    text = "ဒီ Telegram အကောင့်အတွက် admin ခွင့်ပြုချက် မရှိပါ။ ကိုယ့် user ID ကြည့်ရန် /whoami ရိုက်ပါ။"
                else:
                    text = "👋 Welcome to Physics SEM 3 Bot.\nPhysics group ထဲမှာ /ask သုံးပြီး အတန်းဇယား ကြည့်နိုင်ပါတယ်။"
                api("sendMessage", chat_id=chat_id, text=text)
            return
        if callback:
            action = callback.get("data", "")
            if action.startswith("admin:"):
                api("answerCallbackQuery", callback_query_id=callback["id"])
                admin_action(db, api, admin_id, action.removeprefix("admin:"))
        elif command in {"/admin", "/start"}:
            try:
                timetable_payload(datetime.now(zone).date(), timetable_path)
                timetable_status = "✅ ဖိုင်ဖတ်လို့ရပါတယ်။"
            except TimetableError as error:
                timetable_status = str(error)
            admin_menu(db, api, admin_id, timetable_status)
        elif command in {"/gps", "/groups"}:
            group_list(db, api, admin_id, argument)
        return

    if not admin_id or chat.get("type") not in {"group", "supergroup"}:
        return
    if not callback and command == "/register" and actor == admin_id:
        destination = {"chat_id": chat_id}
        if message.get("is_topic_message") and message.get("message_thread_id"):
            destination["message_thread_id"] = message["message_thread_id"]
        if not membership_is_admin(api, chat_id, admin_id):
            api("sendMessage", **destination, text="Group ကို စာရင်းသွင်းဖို့ ဒီ group ရဲ့ admin ဖြစ်ရပါမယ်။")
            return
        remember_group(db, chat)
        api("sendMessage", **destination,
            text="✅ Group list ထဲ ထည့်ပြီးပါပြီ။ Bot private chat မှာ /admin → Group list ကို ဖွင့်ပြီး ရွေးပါ။")
        return

    current = selection(db)
    if chat_id != current["chat_id"]:
        return
    if not callback and actor == admin_id and command in {"/mute", "/ban"}:
        moderate(db, api, chat, message, admin_id, bot["id"], command, argument)
        return
    if callback and actor == admin_id and callback.get("data", "").startswith("confirm-ban:"):
        nonce = callback["data"].removeprefix("confirm-ban:")
        confirm_ban(db, api, nonce, chat_id, admin_id, bot["id"], callback["id"])
        return
    if not current["enabled"]:
        if callback and callback.get("data") in VIEW_CALLBACKS:
            api("answerCallbackQuery", callback_query_id=callback["id"], text="Bot service ရပ်ထားပါတယ်။")
        return
    destination = {"chat_id": chat_id}
    if message.get("is_topic_message") and message.get("message_thread_id"):
        destination["message_thread_id"] = message["message_thread_id"]

    today = datetime.now(zone).date()
    if callback:
        action = callback.get("data")
        if action not in VIEW_CALLBACKS or not allow_timetable_request(db, chat_id, actor):
            return
        error_text = None
        try:
            if action == WEATHER_CALLBACK:
                payload = weather_payload()
            else:
                day = today + timedelta(days=TIMETABLE_DAYS.get(action, 0))
                payload = timetable_payload(day, timetable_path, weekly=action == WEEKLY_CALLBACK)
        except WeatherUnavailable as error:
            logging.warning("%s", error)
            error_text = WEATHER_UNAVAILABLE
        except TimetableError as error:
            logging.warning("%s", error)
            error_text = "အတန်းဇယားဖိုင်ကို ဖတ်လို့မရသေးပါ။ Group admin ကို အသိပေးပါ။"
        if error_text:
            api(
                "answerCallbackQuery", callback_query_id=callback["id"], show_alert=True,
                text=error_text,
            )
            return
        try:
            api("editMessageText", chat_id=chat_id, message_id=message["message_id"], **payload)
        except TelegramError as error:
            logging.warning("%s", error)
            api(
                "answerCallbackQuery", callback_query_id=callback["id"], show_alert=True,
                text="ဒီ message ကို ပြောင်းလို့မရသေးပါ။ /ask ပြန်ရိုက်ပြီး စမ်းပါ။",
            )
            return
        try:
            api("answerCallbackQuery", callback_query_id=callback["id"])
        except TelegramError as error:
            logging.warning("%s", error)
        return

    if command not in {"/ask", "/weather"} or not allow_timetable_request(db, chat_id, actor):
        return
    if command == "/weather":
        try:
            payload = weather_payload()
        except WeatherUnavailable as error:
            logging.warning("%s", error)
            api("sendMessage", **destination, text=WEATHER_UNAVAILABLE)
            return
        api("sendRichMessage", **destination, **payload)
        return
    weekday = DAY_NAMES[today.weekday()]
    welcome = (
        f"📅 ဒီနေ့ · {weekday}နေ့ {today:%d-%m-%Y}\n"
        "အောက်က ခလုတ်တွေနဲ့ အတန်းဇယားနဲ့ မအူပင်မြို့ မိုးလေဝသကို ကြည့်နိုင်ပါတယ်။"
    )
    api(
        "sendRichMessage", **destination, reply_markup=view_keyboard(),
        rich_message={"blocks": [
            {"type": "heading", "size": 3, "text": "👋 Welcome to Physics SEM 3 Bot."},
            {"type": "paragraph", "text": welcome},
        ]},
    )


def read_secret(variable, optional=False):
    secret = os.getenv(variable, "")
    if optional and not secret:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", secret):
        raise ValueError(f"Set {variable} to a random 16–256 character value (A–Z, a–z, 0–9, _ or -).")
    return secret


def service_origin(variable):
    origin = urlsplit(os.getenv(variable, ""))
    if (
        origin.scheme != "https" or not origin.hostname or origin.username is not None
        or origin.path not in {"", "/"} or origin.query or origin.fragment
    ):
        raise ValueError(f"Set {variable} to the public HTTPS origin of the Web Service.")
    return f"https://{origin.netloc}"


def trigger_reminder():
    request = Request(
        f"{service_origin('BOT_SERVICE_URL')}/remind",
        data=b"",
        headers={"Authorization": f"Bearer {read_secret('REMINDER_SECRET')}"},
    )
    try:
        with http_client.open(request, timeout=120):
            logging.info("Reminder request completed.")
    except HTTPError as error:
        raise ValueError(f"Reminder request failed (HTTP {error.code}).") from None
    except (URLError, TimeoutError):
        raise ValueError("Reminder request could not reach the Web Service.") from None


def serve_webhook(token, zone, timetable_path):
    try:
        secret = read_secret("TELEGRAM_WEBHOOK_SECRET", optional=True)
    except ValueError:
        logging.warning("Invalid TELEGRAM_WEBHOOK_SECRET. Using an automatically generated secret.")
        secret = ""
    secret = secret or secrets.token_urlsafe(32)
    try:
        reminder_secret = read_secret("REMINDER_SECRET", optional=True)
    except ValueError:
        logging.warning("Invalid REMINDER_SECRET. Scheduled reminder endpoint is disabled.")
        reminder_secret = ""
    if reminder_secret and hmac.compare_digest(secret, reminder_secret):
        logging.warning("REMINDER_SECRET must differ from TELEGRAM_WEBHOOK_SECRET. Scheduled reminder endpoint is disabled.")
        reminder_secret = ""
    origin = service_origin("RENDER_EXTERNAL_URL")
    admin_id = int(os.getenv("TELEGRAM_ADMIN_ID", "0"))
    if admin_id < 0:
        raise ValueError("Set TELEGRAM_ADMIN_ID to the positive Telegram user ID of the bot admin.")
    if not admin_id:
        logging.info("Admin setup pending. Message the bot /whoami to find your Telegram user ID.")
    port = int(os.getenv("PORT", "10000"))
    bot = telegram(token, "getMe")
    state_path = os.getenv("BOT_STATE_PATH", "reminders.sqlite3")
    database_url = os.getenv("DATABASE_URL", "").strip()
    state_connection = partial(open_state, state_path, database_url)
    with closing(state_connection()) as db:
        init_state(db)
    logging.info("Group settings storage: %s.", "PostgreSQL" if database_url else "local SQLite")

    class Handler(BaseHTTPRequestHandler):
        def log_request(self, code="-", size="-"):
            # Keep untrusted request targets and headers out of service logs.
            pass

        def finish_response(self, status):
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            self.finish_response(200 if self.path in {"/", "/healthz"} else 404)

        do_HEAD = do_GET

        def do_POST(self):
            if self.path == "/remind":
                self.remind()
                return
            if self.path != "/telegram":
                self.finish_response(404)
                return
            supplied = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "").encode()
            if not hmac.compare_digest(supplied, secret.encode()):
                self.finish_response(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1_000_000:
                    raise ValueError("Invalid update length.")
                self.connection.settimeout(15)
                update = json.loads(self.rfile.read(length))
                if not isinstance(update, dict) or type(update.get("update_id")) is not int:
                    raise ValueError("Expected a Telegram update with an integer ID.")
                if not 0 <= update["update_id"] < 2**63:
                    raise ValueError("Invalid Telegram update ID.")
            except (OSError, ValueError):
                self.finish_response(400)
                return
            try:
                with closing(state_connection()) as db:
                    if accept_update(db, update["update_id"]):
                        handle_update(update, token, bot, admin_id, zone, timetable_path, db)
            except DATABASE_ERRORS + (TelegramError, OSError, ValueError, KeyError, TypeError) as error:
                logging.error("Telegram update failed (%s).", type(error).__name__)
                self.finish_response(500)
                return
            self.finish_response(200)

        def remind(self):
            supplied = self.headers.get("Authorization", "").encode()
            if not reminder_secret or not hmac.compare_digest(supplied, f"Bearer {reminder_secret}".encode()):
                self.finish_response(403)
                return
            try:
                with closing(state_connection()) as db:
                    current = selection(db)
                    if admin_id and current["enabled"] and current["chat_id"] is not None:
                        day = datetime.now(zone).date()
                        payload = timetable_payload(day, timetable_path)
                        if send_daily(db, token, None, day, payload):
                            logging.info("Sent timetable for %s.", day)
            except DATABASE_ERRORS:
                logging.error("Telegram reminder failed because the state database is unavailable.")
                self.finish_response(500)
                return
            except (TelegramError, OSError, ValueError, KeyError, TypeError) as error:
                logging.error("Telegram reminder failed: %s", error)
                self.finish_response(500)
                return
            self.finish_response(200)

    with WebhookServer(("0.0.0.0", port), Handler) as server:
        telegram(
            token,
            "setWebhook",
            url=f"{origin}/telegram",
            secret_token=secret,
            allowed_updates=["message", "callback_query", "my_chat_member"],
        )
        logging.info("Telegram webhook registered for @%s.", bot["username"])
        logging.info("Listening for Telegram updates on port %s.", port)
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preview", metavar="YYYY-MM-DD", help="print a day's message locally")
    modes.add_argument("--send-once", action="store_true", help="send today's timetable and exit")
    modes.add_argument("--webhook", action="store_true", help="serve Telegram commands and button presses")
    modes.add_argument("--trigger-reminder", action="store_true", help="run the Web Service's scheduled reminder")
    modes.add_argument("--list-groups", action="store_true", help="show group IDs from recent updates")
    modes.add_argument("--check-group", action="store_true", help="verify bot membership without posting")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    path = timetable_path_from_environment()

    try:
        if args.preview:
            day = datetime.strptime(args.preview, "%Y-%m-%d").date()
            print_preview(timetable_payload(day, path))
            return 0
        if args.trigger_reminder:
            trigger_reminder()
            return 0
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise ValueError("Set TELEGRAM_BOT_TOKEN to the token from BotFather.")
        if args.list_groups:
            list_groups(token)
            return 0
        zone = ZoneInfo(os.getenv("BOT_TIMEZONE", "Asia/Yangon"))
        if args.webhook:
            serve_webhook(token, zone, path)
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
        if args.send_once:
            day = datetime.now(zone).date()
            payload = timetable_payload(day, path)
            telegram(token, "sendRichMessage", chat_id=chat_id, **payload)
            logging.info("Sent timetable for %s.", day)
            return 0
        load_timetable(path)
        run(token, chat_id, zone, path)
    except DATABASE_ERRORS:
        logging.error("State database unavailable. Check DATABASE_URL or the local database storage.")
        return 1
    except (TelegramError, OSError, ValueError, KeyError, TypeError, ZoneInfoNotFoundError) as error:
        logging.error("%s", error)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
