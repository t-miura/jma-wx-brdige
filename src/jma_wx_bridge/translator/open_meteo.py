"""Translate JMA AreaForecast and WeeklyAreaForecast records into Open-Meteo JSON."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from jma_wx_bridge.jma.models import (
    AreaForecast,
    StationTemperature,
    WeatherSlot,
    WeeklyAreaForecast,
    WeeklyDay,
)
from jma_wx_bridge.translator.wmo import telops_to_wmo

JST = ZoneInfo("Asia/Tokyo")
_DURATION_RE = re.compile(r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<mins>\d+)M)?)?$")


def _parse_iso_duration(raw: str | None, default_hours: int = 24) -> timedelta:
    if not raw:
        return timedelta(hours=default_hours)
    m = _DURATION_RE.match(raw.strip())
    if not m:
        return timedelta(hours=default_hours)
    days = int(m.group("days") or 0)
    hours = int(m.group("hours") or 0)
    mins = int(m.group("mins") or 0)
    td = timedelta(days=days, hours=hours, minutes=mins)
    return td if td.total_seconds() > 0 else timedelta(hours=default_hours)


def _resolve_timezone(tz_param: str) -> tuple[ZoneInfo | UTC.__class__, str, str]:
    """Return (tzinfo, timezone_name, abbreviation)."""
    cleaned = (tz_param or "GMT").strip()
    if cleaned.lower() in {"auto", "asia/tokyo"}:
        return JST, "Asia/Tokyo", "JST"
    if cleaned.upper() in {"GMT", "UTC"}:
        return UTC, "GMT", "GMT"
    try:
        zi = ZoneInfo(cleaned)
        abbr = datetime.now(zi).tzname() or cleaned
        return zi, cleaned, abbr
    except Exception:
        return JST, "Asia/Tokyo", "JST"


def _convert_temp(celsius: float, unit: str) -> float:
    if unit == "fahrenheit":
        return round(celsius * 9.0 / 5.0 + 32.0, 1)
    return round(celsius, 1)


def _wind_unit_label(unit: str) -> str:
    return {
        "kmh": "km/h",
        "mph": "mp/h",
        "ms": "m/s",
        "kn": "kn",
    }.get(unit, "km/h")


def _convert_wind_from_ms(speed_ms: float, unit: str) -> float:
    factor = {
        "kmh": 3.6,
        "mph": 2.23694,
        "ms": 1.0,
        "kn": 1.94384,
    }.get(unit, 3.6)
    return round(speed_ms * factor, 1)


def _parse_wind_text(wind_text: str | None) -> tuple[float, float]:
    """Extract approximate (direction_deg, speed_ms) from JMA Japanese wind text."""
    if not wind_text:
        return (0.0, 4.0)

    direction = 0.0
    for token, deg in (
        ("北東", 45.0),
        ("南東", 135.0),
        ("南西", 225.0),
        ("北西", 315.0),
        ("北", 0.0),
        ("東", 90.0),
        ("南", 180.0),
        ("西", 270.0),
    ):
        if token in wind_text:
            direction = deg
            break

    speed_ms = 4.0
    if "猛烈" in wind_text:
        speed_ms = 25.0
    elif "非常に強く" in wind_text:
        speed_ms = 20.0
    elif "やや強く" in wind_text:
        speed_ms = 9.0
    elif "強く" in wind_text:
        speed_ms = 13.0

    return (direction, speed_ms)


def _parse_iso_dt(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp, defaulting naive values to JST."""
    dt = datetime.fromisoformat(raw)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=JST)


def _exact_weather_slot_for_time(
    forecast: AreaForecast,
    target: datetime,
    *,
    require_code: bool = False,
) -> WeatherSlot | None:
    slots = [s for s in forecast.weather if s.weather_code] if require_code else forecast.weather
    for slot in slots:
        start = _parse_iso_dt(slot.start_time)
        end = start + _parse_iso_duration(slot.duration, default_hours=24)
        if start <= target < end:
            return slot
    return None


def _weather_slot_for_time(
    forecast: AreaForecast,
    target: datetime,
    *,
    require_code: bool = False,
) -> WeatherSlot | None:
    slots = [s for s in forecast.weather if s.weather_code] if require_code else forecast.weather
    if not slots:
        return None
    exact = _exact_weather_slot_for_time(forecast, target, require_code=require_code)
    if exact is not None:
        return exact
    return min(
        slots,
        key=lambda s: abs((_parse_iso_dt(s.start_time) - target).total_seconds()),
    )


def _select_station(forecast: AreaForecast) -> StationTemperature | None:
    if not forecast.stations:
        return None
    for st in forecast.stations:
        if st.station_name and st.station_name in forecast.area_name:
            return st
    return forecast.stations[0]


def _diurnal_temp(hour_local: int, t_min: float, t_max: float) -> float:
    """Synthesize hourly temperature with trough at 05:00 and peak at 14:00."""
    t_peak = 14
    t_trough = 5
    if t_trough <= hour_local <= t_peak:
        # Rising limb: 05:00 -> 14:00 (9 hours)
        phase = (hour_local - t_trough) / (t_peak - t_trough)
        weight = 0.5 * (1.0 - math.cos(math.pi * phase))
    else:
        # Falling limb: 14:00 -> next 05:00 (15 hours)
        elapsed = (hour_local - t_peak) if hour_local > t_peak else (24 - t_peak + hour_local)
        phase = elapsed / (24 - (t_peak - t_trough))
        weight = 0.5 * (1.0 + math.cos(math.pi * phase))
    return round(t_min + (t_max - t_min) * weight, 1)


def _build_weekly_day_map(weekly: WeeklyAreaForecast | None) -> dict[date, WeeklyDay]:
    if weekly is None:
        return {}
    result: dict[date, WeeklyDay] = {}
    for day in weekly.days:
        try:
            d = date.fromisoformat(day.date)
        except ValueError:
            continue
        result[d] = day
    return result


def _build_daily_minmax(
    forecasts: list[AreaForecast],
    weekly_by_date: dict[date, WeeklyDay] | None = None,
) -> dict[date, tuple[float | None, float | None]]:
    """Merge (min_c, max_c) by JST date across chronological VPFD51s, backfilled by VPFW50."""
    merged: dict[date, list[float | None]] = {}

    for fc in forecasts:
        station = _select_station(fc)
        if station is None:
            continue
        by_day: dict[date, list[tuple[str | None, float]]] = defaultdict(list)
        for slot in station.temperatures:
            if slot.celsius is None:
                continue
            dt = _parse_iso_dt(slot.target_time).astimezone(JST)
            by_day[dt.date()].append((slot.temp_type, slot.celsius))

        for d, items in by_day.items():
            mins = [val for ttype, val in items if ttype and "最低" in ttype]
            maxs = [val for ttype, val in items if ttype and "最高" in ttype]
            untyped = [val for ttype, val in items if not ttype]
            entry = merged.setdefault(d, [None, None])
            if mins:
                entry[0] = min(mins)
            elif untyped and entry[0] is None:
                entry[0] = min(untyped)
            if maxs:
                entry[1] = max(maxs)
            elif untyped and entry[1] is None:
                entry[1] = max(untyped)

    # Backfill days missing from VPFD51 (e.g. 明後日..Day 7) using VPFW50 weekly forecasts.
    if weekly_by_date:
        for d, wday in weekly_by_date.items():
            entry = merged.setdefault(d, [None, None])
            if entry[0] is None and wday.temp_min_c is not None:
                entry[0] = wday.temp_min_c
            if entry[1] is None and wday.temp_max_c is not None:
                entry[1] = wday.temp_max_c

    return {d: (vals[0], vals[1]) for d, vals in merged.items()}


def _wmo_for_time(
    forecast: AreaForecast,
    target: datetime,
    weekly_by_date: dict[date, WeeklyDay],
) -> int:
    """Resolve a non-null WMO weather code for target from VPFD51, then VPFW50, then 0."""
    exact_slot = _exact_weather_slot_for_time(forecast, target, require_code=True)
    if exact_slot is not None:
        wmo = telops_to_wmo(exact_slot.weather_code)
        if wmo is not None:
            return wmo

    jst_day = target.astimezone(JST).date()
    wday = weekly_by_date.get(jst_day)
    if wday is not None:
        wmo = telops_to_wmo(wday.weather_code)
        if wmo is not None:
            return wmo

    nearest_slot = _weather_slot_for_time(forecast, target, require_code=True)
    if nearest_slot is not None:
        wmo = telops_to_wmo(nearest_slot.weather_code)
        if wmo is not None:
            return wmo

    coded_weekly = [
        (d, wmo)
        for d, day in weekly_by_date.items()
        if (wmo := telops_to_wmo(day.weather_code)) is not None
    ]
    if coded_weekly:
        return min(coded_weekly, key=lambda pair: abs((pair[0] - jst_day).days))[1]

    return 0


def _fallback_pop_from_wmo(wmo: int | None) -> int:
    """Infer a non-null probability of precipitation (%) from a WMO weather code."""
    if wmo is None:
        return 0
    if wmo in {65, 75, 95}:
        return 80
    if wmo in {63, 73}:
        return 70
    if wmo >= 51:
        return 50
    return 0


def _short_term_pop_for_time(
    chronological: list[AreaForecast],
    target: datetime,
) -> int | None:
    """Look up a 6-hour VPFD51 PoP slot covering target, preferring newer reports."""
    for fc in reversed(chronological):
        for slot in fc.pop:
            if slot.pop_percent is None:
                continue
            start = _parse_iso_dt(slot.start_time)
            end = start + _parse_iso_duration(slot.duration, default_hours=6)
            if start <= target < end:
                return slot.pop_percent
    return None


def _resolved_pop_for_time(
    chronological: list[AreaForecast],
    forecast: AreaForecast,
    weekly_by_date: dict[date, WeeklyDay],
    target: datetime,
) -> int:
    """Resolve non-null PoP (%) for target: VPFD51 6h -> VPFW50 daily -> WMO fallback."""
    short_pop = _short_term_pop_for_time(chronological, target)
    if short_pop is not None:
        return short_pop
    wday = weekly_by_date.get(target.astimezone(JST).date())
    if wday is not None and wday.pop_percent is not None:
        return wday.pop_percent
    return _fallback_pop_from_wmo(_wmo_for_time(forecast, target, weekly_by_date))


def translate_forecast(
    forecast: AreaForecast,
    *,
    latitude: float,
    longitude: float,
    hourly: list[str] | None = None,
    daily: list[str] | None = None,
    current: list[str] | None = None,
    timezone: str = "GMT",
    temperature_unit: str = "celsius",
    wind_speed_unit: str = "kmh",
    forecast_days: int = 3,
    generationtime_ms: float = 0.5,
    now: datetime | None = None,
    history: list[AreaForecast] | None = None,
    weekly: WeeklyAreaForecast | None = None,
) -> dict[str, object]:
    """Translate JMA VPFD51 (and optional VPFW50) records into Open-Meteo JSON."""
    tzinfo, tz_name, tz_abbr = _resolve_timezone(timezone)
    ref_now = (now or _parse_iso_dt(forecast.report_datetime)).astimezone(tzinfo)
    utc_offset = int((ref_now.utcoffset() or timedelta(0)).total_seconds())

    start_date = ref_now.date()
    start_hour = datetime(start_date.year, start_date.month, start_date.day, 0, 0, tzinfo=tzinfo)

    total_hours = max(1, min(forecast_days, 7)) * 24
    hourly_times = [start_hour + timedelta(hours=i) for i in range(total_hours)]

    chronological = [*(history or []), forecast]
    weekly_by_date = _build_weekly_day_map(weekly)
    daily_minmax = _build_daily_minmax(chronological, weekly_by_date)

    # Global fallback min/max if a specific day lacks both VPFD51 and VPFW50 station entries.
    all_mins = [v[0] for v in daily_minmax.values() if v[0] is not None]
    all_maxs = [v[1] for v in daily_minmax.values() if v[1] is not None]
    fallback_min = sum(all_mins) / len(all_mins) if all_mins else None
    fallback_max = sum(all_maxs) / len(all_maxs) if all_maxs else None

    def _day_minmax_c(d: date) -> tuple[float, float]:
        raw_min, raw_max = daily_minmax.get(d, (None, None))
        lo = raw_min if raw_min is not None else fallback_min
        hi = raw_max if raw_max is not None else fallback_max
        if lo is None and hi is None:
            return (0.0, 0.0)
        if lo is None:
            assert hi is not None
            lo = hi
        if hi is None:
            hi = lo
        if lo > hi:
            lo, hi = hi, lo
        return (lo, hi)

    def _temp_at(dt: datetime) -> float:
        lo, hi = _day_minmax_c(dt.astimezone(JST).date())
        c_val = _diurnal_temp(dt.astimezone(JST).hour, lo, hi)
        return _convert_temp(c_val, temperature_unit)

    temp_unit_label = "°F" if temperature_unit == "fahrenheit" else "°C"

    payload: dict[str, object] = {
        "latitude": latitude,
        "longitude": longitude,
        "generationtime_ms": round(generationtime_ms, 3),
        "utc_offset_seconds": utc_offset,
        "timezone": tz_name,
        "timezone_abbreviation": tz_abbr,
        "elevation": 0.0,
    }

    if current:
        curr_dt = ref_now.replace(minute=0, second=0, microsecond=0)
        curr_units: dict[str, str] = {"time": "iso8601", "interval": "seconds"}
        curr_data: dict[str, object] = {
            "time": curr_dt.strftime("%Y-%m-%dT%H:%M"),
            "interval": 3600,
        }
        for var in current:
            if var == "temperature_2m":
                curr_units[var] = temp_unit_label
                curr_data[var] = _temp_at(curr_dt)
            elif var == "weather_code":
                curr_units[var] = "wmo code"
                curr_data[var] = _wmo_for_time(forecast, curr_dt, weekly_by_date)
            elif var == "precipitation_probability":
                curr_units[var] = "%"
                curr_data[var] = _resolved_pop_for_time(
                    chronological, forecast, weekly_by_date, curr_dt
                )
        payload["current_units"] = curr_units
        payload["current"] = curr_data

    if hourly:
        h_units: dict[str, str] = {"time": "iso8601"}
        h_data: dict[str, object] = {"time": [dt.strftime("%Y-%m-%dT%H:%M") for dt in hourly_times]}
        for var in hourly:
            if var == "temperature_2m":
                h_units[var] = temp_unit_label
                h_data[var] = [_temp_at(dt) for dt in hourly_times]
            elif var == "weather_code":
                h_units[var] = "wmo code"
                h_data[var] = [_wmo_for_time(forecast, dt, weekly_by_date) for dt in hourly_times]
            elif var == "precipitation_probability":
                h_units[var] = "%"
                h_data[var] = [
                    _resolved_pop_for_time(chronological, forecast, weekly_by_date, dt)
                    for dt in hourly_times
                ]
        payload["hourly_units"] = h_units
        payload["hourly"] = h_data

    if daily:
        start_date = start_hour.date()
        dates = [start_date + timedelta(days=i) for i in range(max(1, min(forecast_days, 7)))]
        d_units: dict[str, str] = {"time": "iso8601"}
        d_data: dict[str, object] = {"time": [d.isoformat() for d in dates]}
        wind_unit_lbl = _wind_unit_label(wind_speed_unit)

        def _day_noon(d: date) -> datetime:
            return datetime(d.year, d.month, d.day, 12, 0, tzinfo=tzinfo)

        def _day_slot(d: date) -> WeatherSlot | None:
            return _weather_slot_for_time(forecast, _day_noon(d))

        for var in daily:
            if var == "weather_code":
                d_units[var] = "wmo code"
                d_data[var] = [_wmo_for_time(forecast, _day_noon(d), weekly_by_date) for d in dates]
            elif var == "temperature_2m_max":
                d_units[var] = temp_unit_label
                d_data[var] = [
                    _convert_temp(
                        _day_minmax_c(_day_noon(d).astimezone(JST).date())[1],
                        temperature_unit,
                    )
                    for d in dates
                ]
            elif var == "temperature_2m_min":
                d_units[var] = temp_unit_label
                d_data[var] = [
                    _convert_temp(
                        _day_minmax_c(_day_noon(d).astimezone(JST).date())[0],
                        temperature_unit,
                    )
                    for d in dates
                ]
            elif var == "precipitation_probability_max":
                d_units[var] = "%"
                max_pops: list[int] = []
                for d in dates:
                    day_vals = [
                        p
                        for h in range(24)
                        if (
                            p := _short_term_pop_for_time(
                                chronological, datetime(d.year, d.month, d.day, h, 0, tzinfo=tzinfo)
                            )
                        )
                        is not None
                    ]
                    if day_vals:
                        max_pops.append(max(day_vals))
                    else:
                        jst_d = _day_noon(d).astimezone(JST).date()
                        wday = weekly_by_date.get(jst_d)
                        if wday is not None and wday.pop_percent is not None:
                            max_pops.append(wday.pop_percent)
                        else:
                            wmo = _wmo_for_time(forecast, _day_noon(d), weekly_by_date)
                            max_pops.append(_fallback_pop_from_wmo(wmo))
                d_data[var] = max_pops
            elif var == "precipitation_hours":
                d_units[var] = "h"
                precip_hours: list[float] = []
                for d in dates:
                    short_vals = [
                        p
                        for h in range(24)
                        if (
                            p := _short_term_pop_for_time(
                                chronological, datetime(d.year, d.month, d.day, h, 0, tzinfo=tzinfo)
                            )
                        )
                        is not None
                    ]
                    wet_hours = sum((1.0 for p in short_vals if p >= 50), 0.0)
                    if wet_hours == 0.0:
                        wmo = _wmo_for_time(forecast, _day_noon(d), weekly_by_date)
                        jst_d = _day_noon(d).astimezone(JST).date()
                        wday = weekly_by_date.get(jst_d)
                        weekly_pop = wday.pop_percent if wday is not None else None
                        if wmo >= 51 or (
                            not short_vals and weekly_pop is not None and weekly_pop >= 50
                        ):
                            wet_hours = 6.0
                    precip_hours.append(wet_hours)
                d_data[var] = precip_hours
            elif var == "wind_speed_10m_max":
                d_units[var] = wind_unit_lbl
                d_data[var] = [
                    _convert_wind_from_ms(
                        _parse_wind_text(slot.wind_text if (slot := _day_slot(d)) else None)[1],
                        wind_speed_unit,
                    )
                    for d in dates
                ]
            elif var == "wind_gusts_10m_max":
                d_units[var] = wind_unit_lbl
                d_data[var] = [
                    _convert_wind_from_ms(
                        _parse_wind_text(slot.wind_text if (slot := _day_slot(d)) else None)[1]
                        * 1.4,
                        wind_speed_unit,
                    )
                    for d in dates
                ]
            elif var == "wind_direction_10m_dominant":
                d_units[var] = "°"
                d_data[var] = [
                    _parse_wind_text(slot.wind_text if (slot := _day_slot(d)) else None)[0]
                    for d in dates
                ]

        payload["daily_units"] = d_units
        payload["daily"] = d_data

    return payload
