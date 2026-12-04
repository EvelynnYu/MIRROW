"""Weather fetching via wttr.in (free, no API key required)."""

import httpx
from datetime import datetime, timezone
from urllib.parse import quote

WTTR_URL = "https://wttr.in/{}?format=j1&lang=zh"


async def fetch_weather(city: str) -> dict:
    """Fetch current weather for a city from wttr.in.

    Returns structured dict:
        {status, temp_high, temp_high_period, temp_low, temp_low_period,
         temp_avg_day, humidity, wind_speed, description, raw}
    """
    url = WTTR_URL.format(quote(city, safe=""))
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        raw = resp.json()

    current = raw.get("current_condition", [{}])[0]
    weather = raw.get("weather", [{}])[0]

    # Parse daily temp ranges
    hourly = weather.get("hourly", [])
    temps = []
    for h in hourly:
        try:
            temps.append((int(h["tempC"]), int(h.get("time", "0")) // 100))
        except (ValueError, KeyError):
            pass

    if temps:
        max_temp = max(temps, key=lambda x: x[0])
        min_temp = min(temps, key=lambda x: x[0])
        avg_day = round(sum(t[0] for t in temps) / len(temps), 1)

        # Find time range for max/min
        max_hour = int(max_temp[1])
        min_hour = int(min_temp[1])
        max_period = f"{max_hour:02d}:00-{max_hour+2:02d}:00"
        min_period = f"{min_hour:02d}:00-{min_hour+2:02d}:00"
    else:
        # Fallback to daily high/low
        try:
            max_temp_val = int(weather.get("maxtempC", 0))
            min_temp_val = int(weather.get("mintempC", 0))
        except (ValueError, TypeError):
            max_temp_val = 0
            min_temp_val = 0
        max_temp = (max_temp_val, "")
        min_temp = (min_temp_val, "")
        avg_day = round((max_temp_val + min_temp_val) / 2, 1)
        max_period = "白天"
        min_period = "夜间"

    # Weather status mapping
    weather_code = int(current.get("weatherCode", "0"))
    status_map = {
        113: "晴",
        116: "多云",
        119: "阴",
        122: "阴",
        143: "雾",
        176: "阵雨", 179: "雪", 182: "雨夹雪",
        200: "雷阵雨",
        227: "暴风雪",
        230: "暴风雪",
        248: "雾",
        260: "雾",
        263: "小雨", 266: "小雨",
        281: "雨夹雪",
        284: "雨夹雪",
        293: "小雨", 296: "小雨",
        299: "中雨", 302: "中雨", 305: "大雨", 308: "大雨",
        311: "小雨", 314: "中雨",
        317: "雨夹雪", 320: "雨夹雪",
        323: "小雪", 326: "小雪", 329: "中雪", 332: "中雪",
        335: "大雪", 338: "大雪",
        350: "冰雹",
        353: "阵雨", 356: "中雨", 359: "大雨",
        362: "雨夹雪", 365: "雨夹雪",
        368: "小雪", 371: "中雪",
        374: "雨夹雪",
        377: "雨夹雪",
        386: "雷阵雨",
        389: "雷阵雨",
        392: "雷阵雨",
        395: "大雪",
    }
    status_cn = status_map.get(weather_code, current.get("weatherDesc", [{}])[0].get("value", "未知"))

    return {
        "city": city,
        "status": status_cn,
        "status_code": weather_code,
        "temp_high": max_temp[0],
        "temp_high_period": max_period,
        "temp_low": min_temp[0],
        "temp_low_period": min_period,
        "temp_avg_day": avg_day,
        "humidity": current.get("humidity", ""),
        "wind_speed": current.get("windspeedKmph", ""),
        "description": current.get("weatherDesc", [{}])[0].get("value", ""),
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
    }
