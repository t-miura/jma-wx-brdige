"""End-to-end tests for Phase 4 /v1/forecast proxy, JMA local cache, and fallback."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from fastapi.testclient import TestClient

from jma_wx_bridge.jma import parse_vpfd51_xml, parse_vpfw50_xml
from jma_wx_bridge.main import app

JST = ZoneInfo("Asia/Tokyo")


def _sample_vpfd51_xml(base_date: str, next_date: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Report xmlns="http://xml.kishou.go.jp/jmaxml1/"
        xmlns:jmx_ib="http://xml.kishou.go.jp/jmaxml1/informationBasis1/"
        xmlns:jmx_mete="http://xml.kishou.go.jp/jmaxml1/body/meteorology1/"
        xmlns:jmx_eb="http://xml.kishou.go.jp/jmaxml1/elementBasis1/">
  <Control><Title>府県天気予報</Title><PublishingOffice>気象庁</PublishingOffice></Control>
  <Head xmlns="http://xml.kishou.go.jp/jmaxml1/informationBasis1/">
    <Title>東京都天気予報</Title>
    <ReportDateTime>{base_date}T11:00:00+09:00</ReportDateTime>
  </Head>
  <Body xmlns="http://xml.kishou.go.jp/jmaxml1/body/meteorology1/">
    <MeteorologicalInfos type="区域予報">
      <TimeSeriesInfo>
        <TimeDefines>
          <TimeDefine timeId="1">
            <DateTime>{base_date}T11:00:00+09:00</DateTime>
            <Duration>PT13H</Duration>
          </TimeDefine>
          <TimeDefine timeId="2">
            <DateTime>{next_date}T00:00:00+09:00</DateTime>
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
            <DateTime>{base_date}T12:00:00+09:00</DateTime>
            <Duration>PT6H</Duration>
          </TimeDefine>
        </TimeDefines>
        <Item>
          <Kind><Property><Type>降水確率</Type><ProbabilityOfPrecipitationPart>
            <jmx_eb:ProbabilityOfPrecipitation
                refID="1" unit="%">30</jmx_eb:ProbabilityOfPrecipitation>
          </ProbabilityOfPrecipitationPart></Property></Kind>
          <Area><Name>伊豆諸島南部</Name><Code>130030</Code></Area>
        </Item>
      </TimeSeriesInfo>
    </MeteorologicalInfos>
    <MeteorologicalInfos type="地点予報">
      <TimeSeriesInfo>
        <TimeDefines>
          <TimeDefine timeId="1"><DateTime>{base_date}T09:00:00+09:00</DateTime></TimeDefine>
          <TimeDefine timeId="2"><DateTime>{next_date}T00:00:00+09:00</DateTime></TimeDefine>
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


def _sample_vpfw50_xml(dates: list[str]) -> str:
    tds = "\n".join(
        f'<TimeDefine timeId="{idx}"><DateTime>{d}T00:00:00+09:00</DateTime>'
        "<Duration>P1D</Duration></TimeDefine>"
        for idx, d in enumerate(dates, start=1)
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Report xmlns="http://xml.kishou.go.jp/jmaxml1/"
        xmlns:jmx_ib="http://xml.kishou.go.jp/jmaxml1/informationBasis1/"
        xmlns:jmx_mete="http://xml.kishou.go.jp/jmaxml1/body/meteorology1/"
        xmlns:jmx_eb="http://xml.kishou.go.jp/jmaxml1/elementBasis1/">
  <Control><Title>府県週間天気予報</Title><PublishingOffice>気象庁</PublishingOffice></Control>
  <Head xmlns="http://xml.kishou.go.jp/jmaxml1/informationBasis1/">
    <Title>東京都府県週間天気予報</Title>
    <ReportDateTime>{dates[0]}T17:00:00+09:00</ReportDateTime>
  </Head>
  <Body xmlns="http://xml.kishou.go.jp/jmaxml1/body/meteorology1/">
    <MeteorologicalInfos type="区域予報">
      <TimeSeriesInfo>
        <TimeDefines>{tds}</TimeDefines>
        <Item>
          <Kind>
            <Property>
              <Type>天気</Type>
              <WeatherCodePart>
                <jmx_eb:WeatherCode refID="1">202</jmx_eb:WeatherCode>
                <jmx_eb:WeatherCode refID="2">203</jmx_eb:WeatherCode>
                <jmx_eb:WeatherCode refID="3">100</jmx_eb:WeatherCode>
              </WeatherCodePart>
            </Property>
            <Property>
              <Type>降水確率</Type>
              <ProbabilityOfPrecipitationPart>
                <jmx_eb:ProbabilityOfPrecipitation refID="1" condition="値なし"/>
                <jmx_eb:ProbabilityOfPrecipitation refID="2">80</jmx_eb:ProbabilityOfPrecipitation>
                <jmx_eb:ProbabilityOfPrecipitation refID="3">10</jmx_eb:ProbabilityOfPrecipitation>
              </ProbabilityOfPrecipitationPart>
            </Property>
          </Kind>
          <Area><Name>伊豆諸島南部</Name><Code>130030</Code></Area>
        </Item>
      </TimeSeriesInfo>
    </MeteorologicalInfos>
    <MeteorologicalInfos type="地点予報">
      <TimeSeriesInfo>
        <TimeDefines>{tds}</TimeDefines>
        <Item>
          <Kind>
            <Property>
              <Type>最低気温</Type>
              <TemperaturePart>
                <jmx_eb:Temperature type="最低気温" refID="2">14</jmx_eb:Temperature>
                <jmx_eb:Temperature type="最低気温" refID="3">12</jmx_eb:Temperature>
              </TemperaturePart>
            </Property>
            <Property>
              <Type>最高気温</Type>
              <TemperaturePart>
                <jmx_eb:Temperature type="最高気温" refID="2">18</jmx_eb:Temperature>
                <jmx_eb:Temperature type="最高気温" refID="3">19</jmx_eb:Temperature>
              </TemperaturePart>
            </Property>
          </Kind>
          <Station><Name>八丈島</Name><Code>44263</Code></Station>
        </Item>
      </TimeSeriesInfo>
    </MeteorologicalInfos>
  </Body>
</Report>
"""


def test_case_a_and_c_japan_cache_hit_even_during_wan_outage(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("JMA_WX_ENABLE_BACKGROUND_POLL", "false")
    monkeypatch.setenv("JMA_WX_DB_PATH", str(tmp_path / "phase4_a.db"))

    def failing_upstream(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("WAN down", request=request)

    today = datetime.now(JST).date()
    xml_doc = _sample_vpfd51_xml(today.isoformat(), (today + timedelta(days=1)).isoformat())

    with TestClient(app) as client:
        for fc in parse_vpfd51_xml(xml_doc):
            app.state.cache.upsert_forecast(fc)
        app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(failing_upstream))

        resp = client.get(
            "/v1/forecast",
            params={
                "latitude": 32.72367,
                "longitude": 139.62445,
                "hourly": "temperature_2m,weather_code,precipitation_probability",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min",
                "timezone": "Asia/Tokyo",
                "forecast_days": 2,
            },
        )
        assert resp.status_code == 200
        assert resp.headers["X-JMA-WX-Source"] == "jma-cache"
        assert resp.headers["X-JMA-Area-Code"] == "130030"
        data = resp.json()
        assert data["timezone"] == "Asia/Tokyo"
        assert len(data["hourly"]["temperature_2m"]) == 48
        assert data["daily"]["weather_code"] == [61, 0]


def test_case_b_open_meteo_passthrough_and_stale_fallback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("JMA_WX_ENABLE_BACKGROUND_POLL", "false")
    monkeypatch.setenv("JMA_WX_DB_PATH", str(tmp_path / "phase4_b.db"))

    mode = {"fail": False}

    def upstream_handler(request: httpx.Request) -> httpx.Response:
        if mode["fail"]:
            return httpx.Response(503, json={"error": True, "reason": "Overloaded"})
        return httpx.Response(
            200,
            json={
                "latitude": 40.71,
                "longitude": -74.0,
                "timezone": "America/New_York",
                "current": {"temperature_2m": 12.3, "weather_code": 1},
            },
        )

    with TestClient(app) as client:
        app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream_handler))

        params = {
            "latitude": 40.71,
            "longitude": -74.00,
            "current": "temperature_2m,weather_code",
            "timezone": "auto",
        }
        first = client.get("/v1/forecast", params=params)
        assert first.status_code == 200
        assert first.headers["X-JMA-WX-Source"] == "open-meteo"
        assert first.json()["current"]["temperature_2m"] == 12.3

        # Simulate Open-Meteo 503 outage -> stale cache serves the last good response
        mode["fail"] = True
        second = client.get("/v1/forecast", params=params)
        assert second.status_code == 200
        assert second.headers["X-JMA-WX-Source"] == "open-meteo-stale-cache"
        assert second.json()["current"]["temperature_2m"] == 12.3

        # Uncached outside-JP location during outage -> clean 502
        uncached = client.get("/v1/forecast", params={"latitude": 51.50, "longitude": -0.12})
        assert uncached.status_code == 502


def test_meshing_around_wx_meteo_compatibility(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("JMA_WX_ENABLE_BACKGROUND_POLL", "false")
    monkeypatch.setenv("JMA_WX_DB_PATH", str(tmp_path / "phase4_mesh.db"))

    today = datetime.now(JST).date()
    dates = [(today + timedelta(days=i)).isoformat() for i in range(3)]
    vpfd_xml = _sample_vpfd51_xml(dates[0], dates[1])
    vpfw_xml = _sample_vpfw50_xml(dates)

    with TestClient(app) as client:
        for fc in parse_vpfd51_xml(vpfd_xml):
            app.state.cache.upsert_forecast(fc)

        params = {
            "latitude": 32.72367,
            "longitude": 139.62445,
            "daily": [
                "weather_code",
                "temperature_2m_max",
                "temperature_2m_min",
                "precipitation_hours",
                "precipitation_probability_max",
                "wind_speed_10m_max",
                "wind_gusts_10m_max",
                "wind_direction_10m_dominant",
            ],
            "timezone": "auto",
            "forecast_days": 3,
            "temperature_unit": "fahrenheit",
            "wind_speed_unit": "mph",
        }
        expected_keys = (
            "weather_code",
            "temperature_2m_max",
            "temperature_2m_min",
            "precipitation_hours",
            "precipitation_probability_max",
            "wind_speed_10m_max",
            "wind_gusts_10m_max",
            "wind_direction_10m_dominant",
        )

        # 1. Even with only VPFD51 cached, every daily value must be numeric (round()-safe).
        resp_short = client.get("/v1/forecast", params=params)
        assert resp_short.status_code == 200
        body_short = resp_short.json()
        assert body_short["timezone"] == "Asia/Tokyo"
        assert body_short["timezone_abbreviation"] == "JST"
        daily_short = body_short["daily"]
        for key in expected_keys:
            assert key in daily_short
            assert len(daily_short[key]) == 3
            assert all(isinstance(v, (int, float)) for v in daily_short[key])
            # Mimic meshing-around/modules/wx_meteo.py round(..., 2) calls
            assert len([round(v, 2) for v in daily_short[key]]) == 3
        assert body_short["daily_units"]["wind_speed_10m_max"] == "mp/h"

        # 2. Once VPFW50 is cached, day 2 & day 3 use official JMA weekly PoP & temps.
        for wf in parse_vpfw50_xml(vpfw_xml, office_code="130000"):
            app.state.cache.upsert_weekly_forecast(wf)

        health = client.get("/healthz").json()
        assert health["cached_weekly_forecasts"] == 1

        resp_merged = client.get("/v1/forecast", params={**params, "temperature_unit": "celsius"})
        assert resp_merged.status_code == 200
        daily_merged = resp_merged.json()["daily"]
        assert daily_merged["precipitation_probability_max"] == [30, 80, 10]
        assert daily_merged["temperature_2m_max"] == [21.0, 18.0, 19.0]
        # Day 1 keeps VPFD51's 15.0 over VPFW50's 14.0; Day 2 uses VPFW50's 12.0;
        # Day 0 had no min in either XML so it uses fallback_min = (15.0 + 12.0) / 2 = 13.5.
        assert daily_merged["temperature_2m_min"] == [13.5, 15.0, 12.0]
