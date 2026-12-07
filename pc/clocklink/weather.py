"""秦皇岛天气：wttr.in 免 key 取当前温度/湿度。

不依赖第三方包，只用标准库；网络失败时回退到本地缓存。
"""
from __future__ import annotations

import json
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "weather_cache.json"
WTTR_URL = "https://wttr.in/Qinhuangdao?format=j1"
# wttr.in 没有空气质量，AQI 另取 Open-Meteo 的空气质量接口（免 key，0~500 的 US AQI）
AQI_URL = ("https://air-quality-api.open-meteo.com/v1/air-quality"
           "?latitude=39.94&longitude=119.60&current=us_aqi&timezone=Asia%2FShanghai")
USER_AGENT = "ClockLink/1.4 (+course project)"
WEATHER_KIND_MAX = 9

# Existing glyph IDs 0–6 remain valid in stored forecasts.
# 7 is overcast, 8 is mainly clear, and 9 is cloudy without visible sun.
WWO_KIND = {
    113: 1, 116: 2, 119: 9, 122: 7, 143: 5, 176: 3, 179: 4, 182: 4, 185: 3,
    200: 6, 227: 4, 230: 4, 248: 5, 260: 5, 263: 3, 266: 3, 281: 3, 284: 3,
    293: 3, 296: 3, 299: 3, 302: 3, 305: 3, 308: 3, 311: 3, 314: 3, 317: 4,
    320: 4, 323: 4, 326: 4, 329: 4, 332: 4, 335: 4, 338: 4, 350: 4, 353: 3,
    356: 3, 359: 3, 362: 4, 365: 4, 368: 4, 371: 4, 374: 4, 377: 4, 386: 6,
    389: 6, 392: 6, 395: 6,
}


def fetch_aqi(timeout: float = 8.0) -> int | None:
    """取室外空气质量指数（0~500）；失败返回 None，不影响温湿度。"""
    try:
        req = urllib.request.Request(AQI_URL, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
        value = payload["current"]["us_aqi"]
        if value is None:
            return None
        aqi = int(round(float(value)))
        return aqi if 0 <= aqi <= 500 else None
    except Exception:                            # noqa: BLE001 - 网络/字段异常都当没数据
        return None


FORECAST_URL = ("https://api.open-meteo.com/v1/forecast?latitude=39.94&longitude=119.60"
                "&daily=weather_code,temperature_2m_max,temperature_2m_min,"
                "relative_humidity_2m_mean&timezone=Asia%2FShanghai&forecast_days=7")


def wmo_kind(code: int | None) -> int:
    """Map Open-Meteo weather_code to a ClockLink glyph ID."""
    if code in (95, 96, 97, 99):
        return 6
    if code in (45, 48):
        return 5
    if code in (71, 73, 75, 77, 85, 86):
        return 4
    if code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return 3
    return {0: 1, 1: 8, 2: 2, 3: 7}.get(code, 0)


def fetch_daily(timeout: float = 10.0) -> list[dict] | None:
    """Return seven dated forecasts with the original WMO code and glyph ID."""
    try:
        req = urllib.request.Request(FORECAST_URL, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
        daily = payload["daily"]
        days = []
        for i, date in enumerate(daily["time"][:7]):
            code = daily["weather_code"][i]
            days.append({
                "date": date,
                "code": code,
                "low": int(round(daily["temperature_2m_min"][i])),
                "high": int(round(daily["temperature_2m_max"][i])),
                "humidity": int(round(daily["relative_humidity_2m_mean"][i] or 0)),
                "kind": wmo_kind(code),
            })
        return days if len(days) == 7 else None
    except Exception:                            # noqa: BLE001
        return None




def condition_kind(desc: str) -> int:
    """旧缓存缺少天气代码时，按原始描述选择图标。"""
    text = desc.casefold()
    if any(word in text for word in ("thunder", "thundery", "storm", "雷")):
        return 6
    if any(word in text for word in ("haze", "hazy", "smoke", "smoky", "mist", "fog",
                                     "dust", "sand", "霾", "雾", "沙", "尘")):
        return 5
    if any(word in text for word in ("snow", "sleet", "blizzard", "ice", "雪")):
        return 4
    if any(word in text for word in ("rain", "drizzle", "shower", "freezing", "雨")):
        return 3
    if any(word in text for word in ("overcast", "阴")):
        return 7
    if any(word in text for word in ("mainly clear", "mostly clear", "mostly sunny", "晴间少云", "晴间多云")):
        return 8
    if any(word in text for word in ("partly cloudy", "partly sunny", "局部多云", "少云", "多云间晴")):
        return 2
    if any(word in text for word in ("cloud", "云")):
        return 9
    if any(word in text for word in ("clear", "sunny", "sun", "晴")):
        return 1
    return 0


@dataclass(frozen=True)
class Weather:
    area: str
    temp_c: int
    humidity: int
    desc: str
    fetched_at: float
    aqi: int | None = None
    code: int | None = None

    @property
    def kind(self) -> int:
        return WWO_KIND[self.code] if self.code in WWO_KIND else condition_kind(self.desc)

    @property
    def line(self) -> str:
        return f"{self.area} {self.temp_c}°C {self.humidity}%"

    @property
    def age_text(self) -> str:
        age = max(0, int(time.time() - self.fetched_at))
        if age < 60:
            return "刚刚"
        if age < 3600:
            return f"{age // 60} 分钟前"
        return f"{age // 3600} 小时前"


def _parse(payload: dict) -> Weather:
    current = payload["current_condition"][0]
    area = "秦皇岛"
    try:
        area = payload["nearest_area"][0]["areaName"][0]["value"] or area
    except (KeyError, IndexError, TypeError):
        pass
    if "Qinhuangdao" in area:
        area = "秦皇岛"
    temp = int(round(float(current["temp_C"])))
    humidity = int(current["humidity"])
    desc = ""
    try:
        desc = current["weatherDesc"][0]["value"].strip()
    except (KeyError, IndexError, TypeError):
        pass
    try:
        code = int(current["weatherCode"])
    except (KeyError, ValueError, TypeError):
        code = None
    if not (0 <= humidity <= 100):
        raise ValueError(f"湿度越界：{humidity}")
    return Weather(area=area, temp_c=temp, humidity=humidity, desc=desc,
                   fetched_at=time.time(), aqi=fetch_aqi(), code=code)


def fetch(timeout: float = 12.0) -> Weather:
    req = urllib.request.Request(WTTR_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    payload = json.loads(raw.decode("utf-8", "replace"))
    weather = _parse(payload)
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(
            json.dumps(
                {
                    "area": weather.area,
                    "temp_c": weather.temp_c,
                    "humidity": weather.humidity,
                    "desc": weather.desc,
                    "fetched_at": weather.fetched_at,
                    "aqi": weather.aqi,
                    "code": weather.code,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError:
        pass
    return weather


def load_cache() -> Weather | None:
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        return Weather(
            area=str(data.get("area", "秦皇岛")),
            temp_c=int(data["temp_c"]),
            humidity=int(data["humidity"]),
            desc=str(data.get("desc", "")),
            fetched_at=float(data.get("fetched_at", 0)),
            aqi=(int(data["aqi"]) if isinstance(data.get("aqi"), (int, float)) else None),
            code=data["code"] if type(data.get("code")) is int else None,
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def fetch_or_cache() -> Weather | None:
    try:
        return fetch()
    except Exception:
        return load_cache()
