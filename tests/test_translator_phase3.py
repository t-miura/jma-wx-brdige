"""Tests for Phase 3 TELOPS-to-WMO mapping and Open-Meteo JSON translation."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from jma_wx_bridge.jma import parse_vpfd51_xml
from jma_wx_bridge.translator import telops_to_wmo, translate_forecast

JST = ZoneInfo("Asia/Tokyo")

HACHIJOJIMA_VPFD51_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Report xmlns="http://xml.kishou.go.jp/jmaxml1/"
        xmlns:jmx_ib="http://xml.kishou.go.jp/jmaxml1/informationBasis1/"
        xmlns:jmx_mete="http://xml.kishou.go.jp/jmaxml1/body/meteorology1/"
        xmlns:jmx_eb="http://xml.kishou.go.jp/jmaxml1/elementBasis1/">
  <Control><Title>府県天気予報</Title><PublishingOffice>気象庁</PublishingOffice></Control>
  <Head xmlns="http://xml.kishou.go.jp/jmaxml1/informationBasis1/">
    <Title>東京都天気予報</Title>
    <ReportDateTime>2026-11-17T11:00:00+09:00</ReportDateTime>
  </Head>
  <Body xmlns="http://xml.kishou.go.jp/jmaxml1/body/meteorology1/">
    <MeteorologicalInfos type="区域予報">
      <TimeSeriesInfo>
        <TimeDefines>
          <TimeDefine timeId="1">
            <DateTime>2026-11-17T11:00:00+09:00</DateTime>
            <Duration>PT13H</Duration>
          </TimeDefine>
          <TimeDefine timeId="2">
            <DateTime>2026-11-18T00:00:00+09:00</DateTime>
            <Duration>PT24H</Duration>
          </TimeDefine>
        </TimeDefines>
        <Item>
          <Kind><Property><Type>天気コード</Type><WeatherCodePart>
            <jmx_eb:WeatherCode refID="1">202</jmx_eb:WeatherCode>
            <jmx_eb:WeatherCode refID="2">100</jmx_eb:WeatherCode>
          </WeatherCodePart></Property></Kind>
          <Area><Name>伊豆諸島南部</Name><Code>130030</Code></Area>
        </Item>
      </TimeSeriesInfo>
      <TimeSeriesInfo>
        <TimeDefines>
          <TimeDefine timeId="1">
            <DateTime>2026-11-17T12:00:00+09:00</DateTime>
            <Duration>PT6H</Duration>
          </TimeDefine>
          <TimeDefine timeId="2">
            <DateTime>2026-11-17T18:00:00+09:00</DateTime>
            <Duration>PT6H</Duration>
          </TimeDefine>
        </TimeDefines>
        <Item>
          <Kind><Property><Type>降水確率</Type><ProbabilityOfPrecipitationPart>
            <jmx_eb:ProbabilityOfPrecipitation
                refID="1" unit="%">30</jmx_eb:ProbabilityOfPrecipitation>
            <jmx_eb:ProbabilityOfPrecipitation
                refID="2" unit="%">--</jmx_eb:ProbabilityOfPrecipitation>
          </ProbabilityOfPrecipitationPart></Property></Kind>
          <Area><Name>伊豆諸島南部</Name><Code>130030</Code></Area>
        </Item>
      </TimeSeriesInfo>
    </MeteorologicalInfos>
    <MeteorologicalInfos type="地点予報">
      <TimeSeriesInfo>
        <TimeDefines>
          <TimeDefine timeId="1"><DateTime>2026-11-17T09:00:00+09:00</DateTime></TimeDefine>
          <TimeDefine timeId="2"><DateTime>2026-11-18T00:00:00+09:00</DateTime></TimeDefine>
        </TimeDefines>
        <Item>
          <Kind><Property><Type>最高気温</Type><TemperaturePart>
            <jmx_eb:Temperature refID="1" type="最高気温" unit="度">21</jmx_eb:Temperature>
            <jmx_eb:Temperature refID="2" type="最低気温" unit="度">15</jmx_eb:Temperature>
          </TemperaturePart></Property></Kind>
          <Station><Name>八丈島</Name><Code>44263</Code></Station>
        </Item>
      </TimeSeriesInfo>
    </MeteorologicalInfos>
  </Body>
</Report>
"""


def test_telops_to_wmo_mapping_and_fallbacks() -> None:
    assert telops_to_wmo("100") == 0
    assert telops_to_wmo("200") == 3
    assert telops_to_wmo("202") == 61
    assert telops_to_wmo("300") == 63
    assert telops_to_wmo("400") == 73
    assert telops_to_wmo("199") == 0
    assert telops_to_wmo("299") == 3
    assert telops_to_wmo("399") == 63
    assert telops_to_wmo("499") == 73
    assert telops_to_wmo(None) is None


def test_translate_forecast_hachijojima_hourly_daily_current() -> None:
    forecasts = parse_vpfd51_xml(HACHIJOJIMA_VPFD51_XML)
    izu_south = next(fc for fc in forecasts if fc.class10_code == "130030")

    result = translate_forecast(
        izu_south,
        latitude=32.72367,
        longitude=139.62445,
        hourly=["temperature_2m", "weather_code", "precipitation_probability"],
        daily=[
            "weather_code",
            "temperature_2m_max",
            "temperature_2m_min",
            "precipitation_probability_max",
        ],
        current=["temperature_2m", "weather_code", "precipitation_probability"],
        timezone="Asia/Tokyo",
        forecast_days=2,
        now=datetime(2026, 11, 17, 12, 0, tzinfo=JST),
    )

    assert result["latitude"] == 32.72367
    assert result["longitude"] == 139.62445
    assert result["timezone"] == "Asia/Tokyo"
    assert result["timezone_abbreviation"] == "JST"
    assert result["utc_offset_seconds"] == 32400

    hourly = result["hourly"]
    assert isinstance(hourly, dict)
    assert len(hourly["time"]) == 48
    assert len(hourly["temperature_2m"]) == 48
    assert len(hourly["weather_code"]) == 48
    assert len(hourly["precipitation_probability"]) == 48
    # 11:00 -> 12:00..17:00 should have 30% PoP from the 12:00 PT6H slot
    idx_12 = hourly["time"].index("2026-11-17T12:00")
    assert hourly["precipitation_probability"][idx_12 : idx_12 + 6] == [30] * 6
    # 14:00 should be at the diurnal max (21.0 C)
    idx_14 = hourly["time"].index("2026-11-17T14:00")
    assert hourly["temperature_2m"][idx_14] == 21.0
    # 202 (Cloudy with Rain) -> WMO 61 for 2026-11-17
    assert hourly["weather_code"][idx_12] == 61

    daily = result["daily"]
    assert isinstance(daily, dict)
    assert daily["time"] == ["2026-11-17", "2026-11-18"]
    assert daily["weather_code"] == [61, 0]
    assert daily["precipitation_probability_max"] == [30, 0]

    current = result["current"]
    assert isinstance(current, dict)
    assert current["time"] == "2026-11-17T12:00"
    assert current["weather_code"] == 61
    assert current["precipitation_probability"] == 30


def test_translate_forecast_fahrenheit_conversion() -> None:
    forecasts = parse_vpfd51_xml(HACHIJOJIMA_VPFD51_XML)
    izu_south = next(fc for fc in forecasts if fc.class10_code == "130030")

    result = translate_forecast(
        izu_south,
        latitude=32.72367,
        longitude=139.62445,
        hourly=["temperature_2m"],
        timezone="Asia/Tokyo",
        temperature_unit="fahrenheit",
        forecast_days=1,
    )
    assert result["hourly_units"]["temperature_2m"] == "°F"
    idx_14 = result["hourly"]["time"].index("2026-11-17T14:00")
    assert result["hourly"]["temperature_2m"][idx_14] == 69.8


def test_1700_issuance_preserves_today_minmax_from_earlier_report() -> None:
    """At 19:00 JST, JMA's 17:00 VPFD51 drops today's daytime max; history must backfill it."""
    from jma_wx_bridge.jma.models import AreaForecast, StationTemperature, TempSlot, WeatherSlot

    fc_0500 = AreaForecast(
        office_code="130000",
        class10_code="130010",
        area_name="東京地方",
        report_datetime="2026-11-17T05:00:00+09:00",
        stations=[
            StationTemperature(
                station_code="44132",
                station_name="東京",
                temperatures=[
                    TempSlot(
                        target_time="2026-11-17T00:00:00+09:00",
                        temp_type="最低気温",
                        celsius=9.0,
                    ),
                    TempSlot(
                        target_time="2026-11-17T09:00:00+09:00",
                        temp_type="最高気温",
                        celsius=15.0,
                    ),
                ],
            )
        ],
    )
    fc_1100 = AreaForecast(
        office_code="130000",
        class10_code="130010",
        area_name="東京地方",
        report_datetime="2026-11-17T11:00:00+09:00",
        stations=[
            StationTemperature(
                station_code="44132",
                station_name="東京",
                temperatures=[
                    TempSlot(
                        target_time="2026-11-17T09:00:00+09:00",
                        temp_type="最高気温",
                        celsius=15.0,
                    ),
                ],
            )
        ],
    )
    fc_1700 = AreaForecast(
        office_code="130000",
        class10_code="130010",
        area_name="東京地方",
        report_datetime="2026-11-17T17:00:00+09:00",
        weather=[
            WeatherSlot(
                start_time="2026-11-17T17:00:00+09:00",
                duration="PT7H",
                weather_code="300",
            ),
            WeatherSlot(
                start_time="2026-11-18T00:00:00+09:00",
                duration="PT24H",
                weather_code="301",
            ),
        ],
        stations=[
            StationTemperature(
                station_code="44132",
                station_name="東京",
                temperatures=[
                    TempSlot(
                        target_time="2026-11-18T00:00:00+09:00",
                        temp_type="最低気温",
                        celsius=9.0,
                    ),
                    TempSlot(
                        target_time="2026-11-18T09:00:00+09:00",
                        temp_type="最高気温",
                        celsius=21.0,
                    ),
                ],
            )
        ],
    )

    result = translate_forecast(
        fc_1700,
        latitude=35.72,
        longitude=139.62,
        daily=["weather_code", "temperature_2m_max", "temperature_2m_min"],
        timezone="Asia/Tokyo",
        forecast_days=2,
        now=datetime(2026, 11, 17, 19, 30, tzinfo=JST),
        history=[fc_0500, fc_1100],
    )
    daily = result["daily"]
    assert daily["time"] == ["2026-11-17", "2026-11-18"]
    assert daily["weather_code"] == [63, 61]
    assert daily["temperature_2m_max"] == [15.0, 21.0]
    assert daily["temperature_2m_min"] == [9.0, 9.0]


def test_post_midnight_1700_report_merges_vpfw50_weekly_without_nulls() -> None:
    """At 01:47 JST, yesterday's 17:00 VPFD51 lacks day-2 PoP/temps; VPFW50 fills them."""
    from jma_wx_bridge.jma.models import (
        AreaForecast,
        PopSlot,
        StationTemperature,
        TempSlot,
        WeatherSlot,
        WeeklyAreaForecast,
        WeeklyDay,
    )

    fc_1700 = AreaForecast(
        office_code="130000",
        class10_code="130010",
        area_name="東京地方",
        report_datetime="2026-12-05T17:00:00+09:00",
        weather=[
            WeatherSlot(
                start_time="2026-12-05T17:00:00+09:00", duration="PT7H", weather_code="111"
            ),
            WeatherSlot(start_time="2026-12-06T00:00:00+09:00", duration="P1D", weather_code="202"),
            WeatherSlot(start_time="2026-12-07T00:00:00+09:00", duration="P1D", weather_code="203"),
        ],
        pop=[
            PopSlot(start_time="2026-12-05T18:00:00+09:00", duration="PT6H", pop_percent=10),
            PopSlot(start_time="2026-12-06T00:00:00+09:00", duration="PT6H", pop_percent=50),
            PopSlot(start_time="2026-12-06T06:00:00+09:00", duration="PT6H", pop_percent=50),
            PopSlot(start_time="2026-12-06T12:00:00+09:00", duration="PT6H", pop_percent=30),
            PopSlot(start_time="2026-12-06T18:00:00+09:00", duration="PT6H", pop_percent=30),
        ],
        stations=[
            StationTemperature(
                station_code="44132",
                station_name="東京",
                temperatures=[
                    TempSlot(
                        target_time="2026-12-06T00:00:00+09:00",
                        temp_type="朝の最低気温",
                        celsius=10.0,
                    ),
                    TempSlot(
                        target_time="2026-12-06T09:00:00+09:00",
                        temp_type="日中の最高気温",
                        celsius=17.0,
                    ),
                ],
            )
        ],
    )
    weekly = WeeklyAreaForecast(
        office_code="130000",
        area_code="130010",
        area_name="東京地方",
        report_datetime="2026-12-05T17:00:00+09:00",
        station_code="44132",
        station_name="東京",
        days=[
            WeeklyDay(date="2026-12-06", weather_code="202", pop_percent=None),
            WeeklyDay(
                date="2026-12-07",
                weather_code="203",
                pop_percent=80,
                temp_min_c=11.0,
                temp_max_c=15.0,
            ),
            WeeklyDay(
                date="2026-12-08",
                weather_code="200",
                pop_percent=40,
                temp_min_c=9.0,
                temp_max_c=16.0,
            ),
        ],
    )

    daily_vars = [
        "weather_code",
        "temperature_2m_max",
        "temperature_2m_min",
        "precipitation_hours",
        "precipitation_probability_max",
        "wind_speed_10m_max",
        "wind_gusts_10m_max",
        "wind_direction_10m_dominant",
    ]

    with_weekly = translate_forecast(
        fc_1700,
        latitude=35.7273671,
        longitude=139.623591,
        daily=daily_vars,
        hourly=["temperature_2m", "weather_code", "precipitation_probability"],
        current=["temperature_2m", "weather_code", "precipitation_probability"],
        timezone="auto",
        forecast_days=3,
        now=datetime(2026, 12, 6, 1, 47, 44, tzinfo=JST),
        weekly=weekly,
    )
    daily = with_weekly["daily"]
    assert daily["time"] == ["2026-12-06", "2026-12-07", "2026-12-08"]
    assert daily["weather_code"] == [61, 61, 3]
    assert daily["temperature_2m_max"] == [17.0, 15.0, 16.0]
    assert daily["temperature_2m_min"] == [10.0, 11.0, 9.0]
    assert daily["precipitation_probability_max"] == [50, 80, 40]
    assert daily["precipitation_hours"] == [12.0, 6.0, 0.0]

    for key in daily_vars:
        assert all(v is not None for v in daily[key])
    for key in ("temperature_2m", "weather_code", "precipitation_probability"):
        assert all(v is not None for v in with_weekly["hourly"][key])
        assert with_weekly["current"][key] is not None

    # Even without VPFW50 cached yet, day-2 PoP must fall back cleanly to a non-null int.
    without_weekly = translate_forecast(
        fc_1700,
        latitude=35.7273671,
        longitude=139.623591,
        daily=daily_vars,
        hourly=["temperature_2m", "weather_code", "precipitation_probability"],
        current=["temperature_2m", "weather_code", "precipitation_probability"],
        timezone="auto",
        forecast_days=2,
        now=datetime(2026, 12, 6, 1, 47, 44, tzinfo=JST),
        weekly=None,
    )
    assert without_weekly["daily"]["precipitation_probability_max"] == [50, 50]
    assert without_weekly["daily"]["precipitation_hours"] == [12.0, 6.0]
    for key in daily_vars:
        assert all(isinstance(v, (int, float)) for v in without_weekly["daily"][key])


def test_history_backfills_dropped_pop_and_empty_forecast_has_no_nulls() -> None:
    from jma_wx_bridge.jma.models import AreaForecast, PopSlot

    fc_1100 = AreaForecast(
        office_code="130000",
        class10_code="130010",
        area_name="東京地方",
        report_datetime="2026-12-05T11:00:00+09:00",
        pop=[PopSlot(start_time="2026-12-05T12:00:00+09:00", duration="PT6H", pop_percent=70)],
    )
    fc_1700 = AreaForecast(
        office_code="130000",
        class10_code="130010",
        area_name="東京地方",
        report_datetime="2026-12-05T17:00:00+09:00",
        pop=[PopSlot(start_time="2026-12-05T18:00:00+09:00", duration="PT6H", pop_percent=10)],
    )
    res = translate_forecast(
        fc_1700,
        latitude=35.72,
        longitude=139.62,
        daily=[
            "weather_code",
            "temperature_2m_max",
            "temperature_2m_min",
            "precipitation_probability_max",
            "precipitation_hours",
        ],
        current=["temperature_2m", "weather_code", "precipitation_probability"],
        timezone="Asia/Tokyo",
        forecast_days=2,
        now=datetime(2026, 12, 5, 17, 30, tzinfo=JST),
        history=[fc_1100],
    )
    assert res["current"]["precipitation_probability"] == 70
    assert res["daily"]["precipitation_probability_max"] == [70, 0]
    assert res["daily"]["temperature_2m_max"] == [0.0, 0.0]
    assert res["daily"]["temperature_2m_min"] == [0.0, 0.0]
    assert res["daily"]["weather_code"] == [0, 0]
