"""Persistent group selection and admin controls for the Telegram webhook."""

import sqlite3
import time


def open_state(path):
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    return db


def init_state(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS known_groups (
            chat_id INTEGER PRIMARY KEY, title TEXT NOT NULL, active INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS control (
            id INTEGER PRIMARY KEY CHECK (id = 1), chat_id INTEGER, enabled INTEGER NOT NULL
        );
        INSERT OR IGNORE INTO control VALUES (1, NULL, 1);
        CREATE TABLE IF NOT EXISTS reminders (
            chat_id INTEGER, day TEXT, PRIMARY KEY (chat_id, day)
        );
    """)


def remember_group(db, chat, active=True):
    if chat.get("type") not in {"group", "supergroup"}:
        return
    with db:
        db.execute(
            "INSERT INTO known_groups VALUES (?, ?, ?) ON CONFLICT(chat_id) DO UPDATE "
            "SET title = excluded.title, active = excluded.active",
            (chat["id"], chat["title"], active),
        )


def selection(db):
    return db.execute(
        "SELECT control.enabled, known_groups.chat_id, known_groups.title FROM control "
        "LEFT JOIN known_groups ON known_groups.chat_id = control.chat_id AND known_groups.active = 1 "
        "WHERE control.id = 1"
    ).fetchone()


def admin_menu(db, api, admin_id):
    chosen = selection(db)
    status = "ဖွင့်ထားသည်" if chosen["enabled"] else "ရပ်ထားသည်"
    group = chosen["title"] or "မရွေးရသေးပါ"
    api(
        "sendMessage", chat_id=admin_id,
        text=f"⚙️ Physics Bot Admin\nGroup · {group}\nService · {status}",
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
        "SELECT chat_id, title FROM known_groups WHERE active = 1 ORDER BY title COLLATE NOCASE"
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
        with db:
            db.execute("UPDATE control SET chat_id = ? WHERE id = 1", (chat_id,))
        admin_menu(db, api, admin_id)
    elif action == "groups":
        group_list(db, api, admin_id)
    elif action == "search":
        api("sendMessage", chat_id=admin_id, text="Group ရှာရန် /gps group-name လို့ ရိုက်ပါ။")
    elif action in {"stop", "resume"}:
        with db:
            db.execute("UPDATE control SET enabled = ? WHERE id = 1", (action == "resume",))
        admin_menu(db, api, admin_id)
    elif action in {"mute", "ban"}:
        command = "/mute 60" if action == "mute" else "/ban"
        api("sendMessage", chat_id=admin_id,
            text=f"ရွေးထားတဲ့ group မှာ သက်ဆိုင်သူရဲ့ message ကို reply လုပ်ပြီး {command} လို့ ရိုက်ပါ။")


def moderate(api, chat, message, actor_id, bot_id, command, argument):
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
    if not membership_is_admin(api, chat_id, actor_id):
        send("ဒီ group ရဲ့ admin ပဲ လုပ်နိုင်ပါတယ်။")
        return
    bot_member = api("getChatMember", chat_id=chat_id, user_id=bot_id)
    if bot_member["status"] != "administrator" or not bot_member.get("can_restrict_members"):
        send("Bot ကို Restrict Members permission ပါတဲ့ admin အဖြစ် ထည့်ပေးပါ။")
        return
    member = api("getChatMember", chat_id=chat_id, user_id=target["id"])
    if member["status"] not in {"member", "restricted"}:
        send("ဒီလုပ်ဆောင်ချက်ကို group member တွေအတွက် သုံးနိုင်ပါတယ်။")
        return
    if command == "/ban":
        if argument:
            send("Ban လုပ်မယ့် message ကို reply လုပ်ပြီး /ban လို့ ရိုက်ပါ။")
            return
        api("banChatMember", chat_id=chat_id, user_id=target["id"], revoke_messages=False)
        send("🚫 Member ကို ban လုပ်ပြီးပါပြီ။")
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
