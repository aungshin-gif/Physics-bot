# Physics bot

Telegram group reminder for the day's classes, sent as a native [Telegram Rich Message table](https://core.telegram.org/bots/api#inputrichblocktable). Classes are listed by start time with the lecturers listed for each module and the daily counts for lectures, practical sessions, and practical periods. Colored buttons copy the class times or practical times. Days without entries get a short no-class message.

## Run

1. Use [BotFather](https://t.me/BotFather) to register the bot. Add it to the Telegram group as a member with permission to send messages.
2. On the host, set `TELEGRAM_BOT_TOKEN` through the host's secret settings or a private shell environment. Use `python3 bot.py --list-groups` to find the group ID. If the list is empty, send `/start@YourBotUsername` in the group and try again. Set the negative ID as `TELEGRAM_CHAT_ID`.
3. Edit the class schedule in `timetable.json` when it changes. Each row has a time in 24-hour format, such as `09:00–09:50`, along with the type, course code or title, and the number of periods it spans. Use an empty list for a day with no classes.
4. Check the message with `python3 bot.py --preview 2026-12-07` and check group membership with `python3 bot.py --check-group`.
5. On an always-on host with Python 3.10+ and IANA time-zone data, run `python3 bot.py` as a supervised service. The default time zone is `Asia/Yangon`. Set `BOT_TIMEZONE` for another IANA zone.

The service attempts the daily send at 04:00 local time. If an attempt fails, it retries once per minute through 04:04. Keep its SQLite database on persistent writable storage. It records confirmed deliveries and suppresses repeat sends across restarts. Set `BOT_STATE_PATH` to choose another path. A lost connection before Telegram's response can leave the delivery status uncertain.

## Deploy on Render

Create a Python Web Service from `main`.

| Render setting | Value |
|---|---|
| Root Directory | Leave blank |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `python bot.py --webhook` |
| Health Check Path | `/healthz` |
| `TELEGRAM_BOT_TOKEN` | Your BotFather token |
| `TELEGRAM_WEBHOOK_SECRET` | Optional. The service generates a secret at startup if this is absent or invalid. |
| `REMINDER_SECRET` | A separate random secret shared with the Cron Job, for example from `openssl rand -hex 32`. |
| `TELEGRAM_ADMIN_ID` | Your positive Telegram user ID. Send `/start` to the bot privately for setup instructions, or use `/whoami`. Set the value and redeploy to enable the admin menu. |
| `TIMETABLE_PATH` | Optional override. The bot defaults to the repository's `timetable.json`. |
| `DATABASE_URL` | PostgreSQL connection URL. Use this on Render Free to keep the groups and settings across Web Service restarts. |
| `BOT_STATE_PATH` | SQLite alternative on a persistent disk, e.g. `/var/data/physics.sqlite3` with a disk mounted at `/var/data`. |

Render gets `timetable.json` with the Git repository and supplies `PORT` and `RENDER_EXTERNAL_URL`. The private `/admin` menu displays the storage type and timetable status.

To keep group settings across deployments, create a PostgreSQL database and add its URL to the **Web Service** environment as `DATABASE_URL`. Use a direct connection or a session-mode pooler and enable TLS for an external database connection. The bot creates its tables in the private `physics_bot` schema at startup. The database role needs permission to create that schema. Group lists, the selected group, Stop/Resume state, sent reminders, and Telegram replay history all live in that database. Keep the connection URL in Render's environment settings.

When moving from an erased or local SQLite database to PostgreSQL, send `/register@YourBotUsername` once in each existing group and select the target in `/admin` → **Group list**. Telegram provides membership updates and allows checking a known group by ID. The Bot API has no method to list every existing group a bot belongs to. Free Render PostgreSQL databases expire after 30 days, so select a database that meets your retention needs.

For the 04:00 Myanmar reminder, create a **separate Render Cron Job** using the same repository and build command. Set the cron expression to `30 21 * * *` (UTC) and the run command to `python bot.py --trigger-reminder`. Set `BOT_SERVICE_URL` to the public HTTPS origin of the Web Service and put the same `REMINDER_SECRET` on both services. Remove any older `--send-once` cron configuration when switching to this setup. The Cron Job asks the Web Service to send the reminder using the selected group and service state. A free Web Service can take longer to answer while waking up.

## Group and admin controls

- Add the bot to the target group. If it was already present when the webhook was enabled, send `/register@YourBotUsername` as the configured admin in that group.
- In a private chat with the bot, use `/admin` to open the admin panel. Choose **Group list** and tap the destination group. Use **Search groups** or `/gps name` to find it. The configured bot admin must also be a Telegram admin in the group to select it.
- Use **Stop service** to pause the timetable commands, buttons, and scheduled reminder. Use **Resume service** to re-enable them. The private admin panel remains available.
- In the selected group, `/ask` opens the welcome message and the Today, Tomorrow, and Weekly Timetable buttons. The buttons update the same Telegram message, including in forum topics. The weekly view shows the current Monday–Friday in expandable sections and opens today's section on weekdays.
- In the selected group, `/weather` shows the Maubin-area forecast. The **Weather** button switches the existing bot message to the forecast. Weather uses [Open-Meteo](https://open-meteo.com/) in Myanmar time, with a ten-minute cache and no API key.
- Use the **Mute** or **Ban** keys for instructions. In the selected group, reply to the member's message with `/mute@YourBotUsername 60` or `/ban@YourBotUsername`. The same admin must tap **Confirm Ban** within 60 seconds to complete a ban. Mute requires a supergroup. The bot needs Telegram's **Restrict Members** admin permission. Telegram can remove a banned member's previous messages in a supergroup.

The webhook ignores repeated Telegram update IDs for 48 hours. Timetable and weather requests share limits of five per user per ten seconds and fifteen per group per minute. Replay history and admin settings persist across restarts with PostgreSQL or a persistent SQLite disk.

Keep your Telegram token and service secrets out of public commits. The repository timetable includes the class schedule and lecturer names.

## Weather data

Weather forecast data comes from [Open-Meteo](https://open-meteo.com/) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The bot rounds temperatures, translates weather codes into Burmese, and shows selected hourly and daily values.
