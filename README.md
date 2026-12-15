# Physics bot

Telegram group reminder for the day's classes, sent as a native [Telegram Rich Message table](https://core.telegram.org/bots/api#inputrichblocktable). Classes are listed by start time with the lecturers listed for each module and the daily counts for lectures, practical sessions, and practical periods. Colored buttons copy the class times or practical times. Days without entries get a short no-class message.

## Run

1. Use [BotFather](https://t.me/BotFather) to register the bot. Add it to the Telegram group as a member with permission to send messages.
2. On the host, set `TELEGRAM_BOT_TOKEN` through the host's secret settings or a private shell environment. Use `python3 bot.py --list-groups` to find the group ID. If the list is empty, send `/start@YourBotUsername` in the group and try again. Set the negative ID as `TELEGRAM_CHAT_ID`.
3. Place the real timetable in `timetable.json` or set `TIMETABLE_PATH`. Use `timetable.example.json` as a format reference. Each row has a time in 24-hour format, such as `09:00–09:50`, along with the type, course code or title, and the number of periods it spans. Use an empty list for a day with no classes.
4. Check the message with `python3 bot.py --preview 2026-12-07` and check group membership with `python3 bot.py --check-group`.
5. On an always-on host with Python 3.10+ and IANA time-zone data, run `python3 bot.py` as a supervised service. The default time zone is `Asia/Yangon`. Set `BOT_TIMEZONE` for another IANA zone.

The service attempts the daily send at 04:00 local time. If an attempt fails, it retries once per minute through 04:04. Keep its SQLite database on persistent writable storage. It records confirmed deliveries and suppresses repeat sends across restarts. Set `BOT_STATE_PATH` to choose another path. A lost connection before Telegram's response can leave the delivery status uncertain.

## Deploy on Render

Create a Python Web Service from `main`.

| Render setting | Value |
|---|---|
| Root Directory | Leave blank |
| Build Command | `python -m py_compile bot.py group_admin.py` |
| Start Command | `python bot.py --webhook` |
| Health Check Path | `/healthz` |
| `TELEGRAM_BOT_TOKEN` | Your BotFather token |
| `TELEGRAM_WEBHOOK_SECRET` | Optional. The service generates a secret at startup if this is absent or invalid. |
| `REMINDER_SECRET` | A separate random secret shared with the Cron Job, for example from `openssl rand -hex 32`. |
| `TELEGRAM_ADMIN_ID` | Your positive Telegram user ID. Send `/start` to the bot privately for setup instructions, or use `/whoami`. Set the value and redeploy to enable the admin menu. |
| `TIMETABLE_PATH` | Optional. Render defaults to the Secret File named `timetable.json`. |
| `BOT_STATE_PATH` | A writable file on the service's persistent disk, e.g. `/var/data/physics.sqlite3` with the disk mounted at `/var/data` |

Upload the real timetable under **Environment → Secret Files** as `timetable.json`. The private `/admin` menu reports whether the timetable file can be read. Render supplies `PORT` and `RENDER_EXTERNAL_URL`, which the bot uses to register its HTTPS webhook. Its SQLite database stores the discovered groups, selected group, service status, and sent reminders. On a plan with ephemeral storage, group selection and stop status can reset when the platform replaces the instance. Use persistent storage for durable settings.

For the 04:00 Myanmar reminder, create a **separate Render Cron Job** using the same repository and build command. Set the cron expression to `30 21 * * *` (UTC) and the run command to `python bot.py --trigger-reminder`. Set `BOT_SERVICE_URL` to the public HTTPS origin of the Web Service and put the same `REMINDER_SECRET` on both services. Remove any older `--send-once` cron configuration when switching to this setup. The Cron Job asks the Web Service to send the reminder using the selected group and service state. A free Web Service can take longer to answer while waking up.

## Group and admin controls

- Add the bot to the target group. If it was already present when the webhook was enabled, send `/register@YourBotUsername` as the configured admin in that group.
- In a private chat with the bot, use `/admin` to open the admin panel. Choose **Group list** and tap the destination group. Use **Search groups** or `/gps name` to find it. The configured bot admin must also be a Telegram admin in the group to select it.
- Use **Stop service** to pause the timetable commands, buttons, and scheduled reminder. Use **Resume service** to re-enable them. The private admin panel remains available.
- In the selected group, `/ask` opens the welcome message and the Today and Tomorrow buttons. These buttons post the corresponding timetable in the same group or topic.
- Use the **Mute** or **Ban** keys for instructions. In the selected group, reply to the member's message with `/mute@YourBotUsername 60` or `/ban@YourBotUsername`. The same admin must tap **Confirm Ban** within 60 seconds to complete a ban. Mute requires a supergroup. The bot needs Telegram's **Restrict Members** admin permission. Telegram can remove a banned member's previous messages in a supergroup.

The webhook ignores repeated Telegram update IDs for 48 hours. Timetable requests are limited to three per user per ten seconds and fifteen per group per minute. The SQLite file must persist across restarts for replay history and admin settings to persist.

Keep your Telegram token and the real timetable out of public commits. The example uses fictional class information.
