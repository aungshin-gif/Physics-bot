"""Persistent group selection and admin controls for the Telegram webhook."""

import secrets
import sqlite3
import time
from contextlib import contextmanager

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None


DATABASE_ERRORS = (sqlite3.Error,) if psycopg is None else (sqlite3.Error, psycopg.Error)


class State:
    def __init__(self, connection, postgres=False):
        self.connection = connection
        self.postgres = postgres

    def execute(self, query, parameters=()):
        if self.postgres:
            query = query.replace("?", "%s")
        return self.connection.execute(query, parameters)

    @contextmanager
    def write(self):
        if self.postgres:
            with self.connection.transaction():
                self.connection.execute("SET LOCAL lock_timeout = '20s'")
                self.execute("SELECT pg_advisory_xact_lock(?)", (0x50485953,))
                yield
        else:
            with self.connection:
                self.connection.execute("BEGIN IMMEDIATE")
                yield

    def close(self):
        self.connection.close()


def open_state(path, database_url=""):
    if database_url:
        if psycopg is None:
            raise ValueError("Install requirements.txt before using DATABASE_URL.")
        db = psycopg.connect(
            database_url, autocommit=True, connect_timeout=8, row_factory=dict_row,
        )
        try:
            db.execute("SET search_path TO physics_bot, pg_catalog")
        except psycopg.Error:
            db.close()
            raise
        return State(db, postgres=True)
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    return State(db)


def init_state(db):
    schema = """
        CREATE TABLE IF NOT EXISTS known_groups (
            chat_id BIGINT PRIMARY KEY, title TEXT NOT NULL, active INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS control (
            id INTEGER PRIMARY KEY CHECK (id = 1), chat_id BIGINT, enabled INTEGER NOT NULL
        );
        INSERT INTO control VALUES (1, NULL, 1) ON CONFLICT(id) DO NOTHING;
        CREATE TABLE IF NOT EXISTS reminders (
            chat_id BIGINT, day TEXT, PRIMARY KEY (chat_id, day)
        );
        CREATE TABLE IF NOT EXISTS delivered_updates (
            update_id BIGINT PRIMARY KEY, seen_at BIGINT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS delivered_updates_age ON delivered_updates (seen_at);
        CREATE TABLE IF NOT EXISTS timetable_requests (
            chat_id BIGINT NOT NULL, actor_id BIGINT NOT NULL, seen_at BIGINT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS timetable_requests_age ON timetable_requests (seen_at);
        CREATE TABLE IF NOT EXISTS pending_bans (
            nonce TEXT PRIMARY KEY, chat_id BIGINT NOT NULL, actor_id BIGINT NOT NULL,
            target_id BIGINT NOT NULL, expires_at BIGINT NOT NULL
        );
    """
    with db.write():
        if db.postgres:
            db.execute("CREATE SCHEMA IF NOT EXISTS physics_bot")
        for statement in schema.split(";"):
            if statement.strip():
                db.execute(statement)


def accept_update(db, update_id):
    now = int(time.time())
    with db.write():
        db.execute("DELETE FROM delivered_updates WHERE seen_at < ?", (now - 172800,))
        return db.execute(
            "INSERT INTO delivered_updates VALUES (?, ?) ON CONFLICT(update_id) DO NOTHING", (update_id, now)
        ).rowcount == 1


def allow_timetable_request(db, chat_id, actor_id):
    now = int(time.time())
    with db.write():
        db.execute("DELETE FROM timetable_requests WHERE seen_at <= ?", (now - 60,))
        counts = db.execute(
            "SELECT COUNT(*) AS group_count, "
            "COUNT(CASE WHEN actor_id = ? AND seen_at > ? THEN 1 END) AS actor_count "
            "FROM timetable_requests WHERE chat_id = ?",
            (actor_id, now - 10, chat_id),
        ).fetchone()
        if counts["group_count"] >= 15 or counts["actor_count"] >= 5:
            return False
        db.execute("INSERT INTO timetable_requests VALUES (?, ?, ?)", (chat_id, actor_id, now))
    return True


def remember_group(db, chat, active=True):
    if chat.get("type") not in {"group", "supergroup"}:
        return
    with db.write():
        if not active:
            db.execute("UPDATE known_groups SET active = 0 WHERE chat_id = ?", (chat["id"],))
            return
        db.execute(
            "INSERT INTO known_groups VALUES (?, ?, ?) ON CONFLICT(chat_id) DO UPDATE "
            "SET title = excluded.title, active = excluded.active",
            (chat["id"], chat["title"], int(active)),
        )


def selection(db):
    return db.execute(
        "SELECT control.enabled, known_groups.chat_id, known_groups.title FROM control "
        "LEFT JOIN known_groups ON known_groups.chat_id = control.chat_id AND known_groups.active = 1 "
        "WHERE control.id = 1"
    ).fetchone()


def admin_menu(db, api, admin_id, timetable_status=None):
    chosen = selection(db)
    status = "ဖွင့်ထားသည်" if chosen["enabled"] else "ရပ်ထားသည်"
    group = chosen["title"] or "မရွေးရသေးပါ"
    storage = "PostgreSQL" if db.postgres else "SQLite"
    text = f"⚙️ Physics Bot Admin\nGroup · {group}\nService · {status}\nStorage · {storage}"
    if timetable_status:
        text += f"\nTimetable · {timetable_status}"
    api(
        "sendMessage", chat_id=admin_id,
        text=text,
        reply_markup={"inline_keyboard": [
            [{"text": "📋 Group list", "callback_data": "admin:groups", "style": "primary"},
             {"text": "🔎 Search groups", "callback_data": "admin:search", "style": "primary"}],
            [{"text": "⏹ Stop service", "callback_data": "admin:stop", "style": "danger"},
             {"text": "▶️ Resume service", "callback_data": "admin:resume", "style": "success"}],
            [{"text": "🔇 Mute", "callback_data": "admin:mute", "style": "primary"},
             {"text": "🚫 Ban", "callback_data": "admin:ban", "style": "danger"}],
        ]},
    )


def group_list(db, api, admin_id, query=""):
    groups = db.execute(
        "SELECT chat_id, title FROM known_groups WHERE active = 1 ORDER BY LOWER(title)"
    )
    matches = [row for row in groups if query.casefold() in row["title"].casefold()]
    if not matches:
        text = "ကိုက်ညီတဲ့ group မရှိပါ။ Bot ထည့်ပြီးသား group မှာ /register@BotUsername လို့ ရိုက်နိုင်ပါတယ်။"
        api("sendMessage", chat_id=admin_id, text=text)
        return
    chosen_id = selection(db)["chat_id"]
    rows = []
    for group in matches[:20]:
        label = f"✓ {group['title']}" if group["chat_id"] == chosen_id else group["title"]
        rows.append([{"text": label, "callback_data": f"admin:group:{group['chat_id']}"}])
    text = "စာပို့မယ့် group ကို ရွေးပါ။"
    if len(matches) > 20:
        text += "\nပထမ group ၂၀ ကို ပြထားပါတယ်။ /gps group-name နဲ့ ရှာနိုင်ပါတယ်။"
    api("sendMessage", chat_id=admin_id, text=text, reply_markup={"inline_keyboard": rows})


def membership_is_admin(api, chat_id, user_id):
    member = api("getChatMember", chat_id=chat_id, user_id=user_id)
    return member["status"] in {"administrator", "creator"}


def moderation_allowed(api, chat_id, actor_id, bot_id, target_id):
    if not membership_is_admin(api, chat_id, actor_id):
        return "ဒီ group ရဲ့ admin ပဲ လုပ်နိုင်ပါတယ်။"
    bot = api("getChatMember", chat_id=chat_id, user_id=bot_id)
    if bot["status"] != "administrator" or not bot.get("can_restrict_members"):
        return "Bot ကို Restrict Members permission ပါတဲ့ admin အဖြစ် ထည့်ပေးပါ။"
    member = api("getChatMember", chat_id=chat_id, user_id=target_id)
    if member["status"] not in {"member", "restricted"} or member.get("user", {}).get("is_bot"):
        return "ဒီလုပ်ဆောင်ချက်ကို group member တွေအတွက် သုံးနိုင်ပါတယ်။"
    return None


def confirm_ban(db, api, nonce, chat_id, actor_id, bot_id, callback_id):
    with db.write():
        result = db.execute(
            "DELETE FROM pending_bans WHERE nonce = ? AND chat_id = ? AND actor_id = ? "
            "AND expires_at >= ? RETURNING target_id",
            (nonce, chat_id, actor_id, int(time.time())),
        ).fetchone()
    if result is None:
        api("answerCallbackQuery", callback_query_id=callback_id, text="ဒီ Ban ခလုတ် သက်တမ်းကုန်ပါပြီ။")
        return
    target_id = result["target_id"]
    error = moderation_allowed(api, chat_id, actor_id, bot_id, target_id)
    if error:
        api("answerCallbackQuery", callback_query_id=callback_id, text=error)
        return
    api("banChatMember", chat_id=chat_id, user_id=target_id, revoke_messages=False)
    api("answerCallbackQuery", callback_query_id=callback_id, text="Member ကို ban လုပ်ပြီးပါပြီ။")


def admin_action(db, api, admin_id, action):
    if action.startswith("group:"):
        value = action.removeprefix("group:")
        if not value.startswith("-") or not value[1:].isascii() or not value[1:].isdigit():
            return
        chat_id = int(value)
        group = db.execute(
            "SELECT title FROM known_groups WHERE chat_id = ? AND active = 1", (chat_id,)
        ).fetchone()
        if not group or not membership_is_admin(api, chat_id, admin_id):
            api("sendMessage", chat_id=admin_id, text="ဒီ group ကို ရွေးဖို့ group admin ဖြစ်ရပါမယ်။")
            return
        with db.write():
            db.execute("UPDATE control SET chat_id = ? WHERE id = 1", (chat_id,))
        admin_menu(db, api, admin_id)
    elif action == "groups":
        group_list(db, api, admin_id)
    elif action == "search":
        api("sendMessage", chat_id=admin_id, text="Group ရှာရန် /gps group-name လို့ ရိုက်ပါ။")
    elif action in {"stop", "resume"}:
        with db.write():
            db.execute("UPDATE control SET enabled = ? WHERE id = 1", (int(action == "resume"),))
        admin_menu(db, api, admin_id)
    elif action in {"mute", "ban"}:
        command = "/mute 60" if action == "mute" else "/ban"
        api("sendMessage", chat_id=admin_id,
            text=f"ရွေးထားတဲ့ group မှာ သက်ဆိုင်သူရဲ့ message ကို reply လုပ်ပြီး {command} လို့ ရိုက်ပါ။")


def moderate(db, api, chat, message, actor_id, bot_id, command, argument):
    chat_id = chat["id"]

    def send(text):
        api("sendMessage", chat_id=chat_id, text=text)

    target = (message.get("reply_to_message") or {}).get("from") or {}
    if not target or message["reply_to_message"].get("sender_chat") or target.get("is_bot") or target["id"] == actor_id:
        send("Mute သို့မဟုတ် Ban လုပ်မယ့် member ရဲ့ message ကို reply လုပ်ပါ။")
        return
    if command == "/mute" and chat["type"] != "supergroup":
        send("Mute လုပ်ဖို့ Telegram supergroup လိုပါတယ်။")
        return
    error = moderation_allowed(api, chat_id, actor_id, bot_id, target["id"])
    if error:
        send(error)
        return
    if command == "/ban":
        if argument:
            send("Ban လုပ်မယ့် message ကို reply လုပ်ပြီး /ban လို့ ရိုက်ပါ။")
            return
        nonce = secrets.token_urlsafe(18)
        now = int(time.time())
        with db.write():
            db.execute("DELETE FROM pending_bans WHERE expires_at < ?", (now,))
            db.execute(
                "INSERT INTO pending_bans VALUES (?, ?, ?, ?, ?)",
                (nonce, chat_id, actor_id, target["id"], now + 60),
            )
        api(
            "sendMessage", chat_id=chat_id, text=f"Telegram user ID {target['id']} ကို ban လုပ်ရန် အတည်ပြုပါ။",
            reply_parameters={"message_id": message["reply_to_message"]["message_id"]},
            reply_markup={"inline_keyboard": [[{
                "text": "🚫 Confirm Ban", "callback_data": f"confirm-ban:{nonce}", "style": "danger",
            }]]},
        )
    else:
        try:
            minutes = int(argument or "60")
        except ValueError:
            minutes = 0
        if not 1 <= minutes <= 10080:
            send("Mute အတွက် ၁ မိနစ် မှ ၁၀၀၈၀ မိနစ်အထိ ရိုက်ပါ။ ဥပမာ /mute 60")
            return
        api(
            "restrictChatMember", chat_id=chat_id, user_id=target["id"],
            permissions={"can_send_messages": False}, use_independent_chat_permissions=True,
            until_date=int(time.time()) + minutes * 60,
        )
        send(f"🔇 Member ကို {minutes} မိနစ် mute လုပ်ပြီးပါပြီ။")
