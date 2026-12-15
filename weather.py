"""Maubin-area weather forecasts from Open-Meteo."""

import json
from datetime import datetime, timedelta
from functools import lru_cache
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

MAUBIN_TIMEZONE = ZoneInfo("Asia/Yangon")
OPEN_METEO_URL = "https://open-meteo.com/"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast?" + urlencode({
    "latitude": 16.73148,
    "longitude": 95.65441,
    "timezone": MAUBIN_TIMEZONE.key,
    "current": "temperature_2m,weather_code",
    "hourly": "precipitation_probability",
    "daily": "temperature_2m_min,temperature_2m_max,precipitation_probability_max",
    "forecast_days": 2,
})


class WeatherUnavailable(Exception):
    pass


@lru_cache(maxsize=1)
def fetch_forecast(ten_minute_bucket):
    # A new time bucket refreshes the forecast, and failed requests are not cached.
    with urlopen(FORECAST_URL, timeout=5) as response:
        return json.loads(response.read(32768))


def describe_weather(code):
    if code == 0:
        return "☀️ ကောင်းကင်ကြည်လင်"
    if code in {1, 2, 3}:
        return "⛅ တိမ်အသင့်အတင့်" if code < 3 else "☁️ တိမ်ထူ"
    if code in {45, 48}:
        return "🌫 မြူဆိုင်း"
    if code >= 95:
        return "⛈ မိုးကြိုးမုန်တိုင်း"
    if code in {71, 73, 75, 77, 85, 86}:
        return "❄️ နှင်းကျ"
    if 51 <= code <= 82:
        return "🌧 မိုးရွာ"
    return "🌡 လက်ရှိ အပူချိန်"


def format_forecast(forecast, now):
    current = forecast["current"]
    observed_at = datetime.fromisoformat(current["time"])
    daily = forecast["daily"]
    day = daily["time"].index(now.date().isoformat())
    lines = [
        f"📅 {now:%d-%m-%Y} · မအူပင်မြို့",
        f"{describe_weather(current['weather_code'])} · {current['temperature_2m']:.0f}°C",
        f"🌡 ဒီနေ့ · {daily['temperature_2m_min'][day]:.0f}–{daily['temperature_2m_max'][day]:.0f}°C",
        f"☔ ဒီနေ့ မိုးရွာနိုင်ခြေ အများဆုံး · {daily['precipitation_probability_max'][day]}%",
    ]

    hourly = forecast["hourly"]
    rain_periods = []
    for time, chance in zip(hourly["time"], hourly["precipitation_probability"], strict=True):
        end = datetime.fromisoformat(time).replace(tzinfo=MAUBIN_TIMEZONE)
        start = end - timedelta(hours=1)
        if chance is not None and chance >= 50 and start.date() == now.date() and end > now:
            rain_periods.append((start, end, chance))
    if rain_periods:
        start, end, chance = max(rain_periods, key=lambda period: period[2])
        lines.append(f"🕒 ကျန်တဲ့အချိန်ထဲ မိုးရွာနိုင်ခြေ အများဆုံး\n{start:%H:%M}–{end:%H:%M} · {chance}%")
    lines.append(f"🕓 ခန့်မှန်းချက်အချိန် · {observed_at:%H:%M} (မြန်မာစံတော်ချိန်)")
    return "\n".join(lines)


def weather_summary():
    now = datetime.now(MAUBIN_TIMEZONE)
    try:
        forecast = fetch_forecast(int(now.timestamp()) // 600)
        return format_forecast(forecast, now)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        raise WeatherUnavailable("Maubin weather forecast is unavailable.") from error
