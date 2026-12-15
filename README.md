# Physics bot

Telegram group reminder for the day's classes, sent as a native [Telegram Rich Message table](https://core.telegram.org/bots/api#inputrichblocktable). Classes are listed by start time with the lecturers listed for each module and the daily counts for lectures, practical sessions, and practical periods. Colored buttons copy the class times or practical times. Days without entries get a short no-class message.

## Run

1. Use [BotFather](https://t.me/BotFather) to register the bot. Add it to the Telegram group as a member with permission to send messages.
2. On the host, set `TELEGRAM_BOT_TOKEN` through the host's secret settings or a private shell environment. Use `python3 bot.py --list-groups` to find the group ID. If the list is empty, send `/start@YourBotUsername` in the group and try again. Set the negative ID as `TELEGRAM_CHAT_ID`.
3. Place the real timetable in `timetable.json` or set `TIMETABLE_PATH`. Use `timetable.example.json` as a format reference. Each row has a time in 24-hour format, such as `09:00–09:50`, along with the type, course code or title, and the number of periods it spans. Use an empty list for a day with no classes.
4. Check the message with `python3 bot.py --preview 2026-12-07` and check group membership with `python3 bot.py --check-group`.
5. On an always-on host with Python 3.10+ and IANA time-zone data, run `python3 bot.py` as a supervised service. The default time zone is `Asia/Yangon`. Set `BOT_TIMEZONE` for another IANA zone.

The service attempts the daily send at 04:00 local time. If an attempt fails, it retries once per minute through 04:04. Keep its SQLite database on persistent writable storage. It records confirmed deliveries and suppresses repeat sends across restarts. Set `BOT_STATE_PATH` to choose another path. A lost connection before Telegram's response can leave the delivery status uncertain.

## Render Cron Job

Use the Python runtime for the repository. Leave the root directory blank, set the build command to `python -m py_compile bot.py`, and set the run command to `python bot.py --send-once`. Schedule `30 21 * * *` for 04:00 in Myanmar, since Render cron schedules use UTC. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` as above. Add the real timetable as a Render Secret File named `timetable.json` and set `TIMETABLE_PATH=/etc/secrets/timetable.json`. Each run sends the day's reminder and exits. A manual run also sends to the configured group.

## Render Web Service for Telegram interactions

Run `python3 bot.py --list-groups` before deploying the webhook if you still need the group ID. Telegram provides updates to either the registered webhook or the polling API.

| Render setting | Value |
|---|---|
| Runtime | Python 3 |
| Branch | `main` |
| Root Directory | Leave blank |
| Build Command | `python -m py_compile bot.py` |
| Start Command | `python bot.py --webhook` |
| Health Check Path | `/healthz` |

Give the Web Service the same bot token, group ID, and private timetable as the Cron Job. Add `TELEGRAM_WEBHOOK_SECRET` to the Web Service. Generate a random value, for example with `openssl rand -hex 32`. Render supplies `PORT` and `RENDER_EXTERNAL_URL`. The bot registers its HTTPS webhook on startup.

Send `/ask` or `/ask@YourBotUsername` in the configured group to show the welcome message, the local date, and the Today and Tomorrow buttons. Either button posts the corresponding timetable in the same chat or forum topic. The Web Service handles commands and button presses. Keep the Cron Job for the 04:00 reminder. A free Web Service can sleep when idle, so the first response after idle time can be delayed.

Keep your Telegram token and the real timetable out of public commits. The example uses fictional class information.
