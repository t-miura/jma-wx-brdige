"""End-to-end API and meshing-around compatibility tests for disaster alert endpoints."""

from __future__ import annotations

import xml.dom.minidom
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from jma_wx_bridge.jma import (
    AreaWarningSnapshot,
    EarthquakeEvent,
    RiverFloodAlert,
    TornadoAlert,
    TsunamiAreaAlert,
    VolcanoAlert,
    WarningKindItem,
)
from jma_wx_bridge.main import app


def _meshing_around_parse_noaa_summary(
    xml_text: str, *, num_alerts: int = 2
) -> tuple[str, int] | str:
    """Exact xml.dom.minidom logic mirrored from SpudGunMan/meshing-around getWeatherAlertsNOAA."""
    alertxml = xml.dom.minidom.parseString(xml_text)
    alerts = ""
    for entry in alertxml.getElementsByTagName("entry"):
        title = entry.getElementsByTagName("title")[0].childNodes[0].nodeValue
        area_nodes = entry.getElementsByTagName("cap:areaDesc")
        area_desc = (
            area_nodes[0].childNodes[0].nodeValue
            if (area_nodes and area_nodes[0].childNodes)
            else ""
        )
        nws_headline = ""
        for param in entry.getElementsByTagName("cap:parameter"):
            val_name = param.getElementsByTagName("valueName")[0].childNodes[0].nodeValue
            if val_name == "NWSheadline":
                nws_headline = param.getElementsByTagName("value")[0].childNodes[0].nodeValue
                break
        main_alert = nws_headline if ("special" in title.lower() and nws_headline) else title
        assert area_desc  # ensure areaDesc is populated
        alerts += f"{main_alert}\n"
    if not alerts:
        return "No alerts"
    alerts = alerts.rstrip("\n")
    lines = alerts.split("\n")
    return "\n".join(lines[:num_alerts]), len(lines)


def _meshing_around_parse_noaa_detail(xml_text: str, *, num_alerts: int = 2) -> str:
    """Exact xml.dom.minidom logic mirrored from getActiveWeatherAlertsDetailNOAA."""
    alertxml = xml.dom.minidom.parseString(xml_text)
    alerts = ""
    for entry in alertxml.getElementsByTagName("entry"):
        summary = entry.getElementsByTagName("summary")[0].childNodes[0].nodeValue
        summary = summary.replace("\n\n", " ").replace("\n", " ").replace("*", "\n")
        title = entry.getElementsByTagName("title")[0].childNodes[0].nodeValue
        alerts += title + summary + "\n***\n"
    parts = alerts.split("\n***\n")[:num_alerts]
    if parts == [""]:
        return "No alerts"
    return "\n".join(parts)


def _meshing_around_parse_usgs_quake(xml_text: str) -> str:
    """Exact xml.dom.minidom logic mirrored from checkUSGSEarthQuake."""
    if not xml_text.strip():
        return "No alerts"
    quake_xml = xml.dom.minidom.parseString(xml_text)
    events = quake_xml.getElementsByTagName("event")
    quake_count = len(events)
    if quake_count == 0:
        return "No alerts"
    largest_mag = 0.0
    description_text = ""
    for event in events:
        mag = event.getElementsByTagName("magnitude")[0]
        mag_value = float(mag.getElementsByTagName("value")[0].childNodes[0].nodeValue)
        if mag_value > largest_mag:
            largest_mag = mag_value
            description_text = (
                event.getElementsByTagName("description")[0]
                .getElementsByTagName("text")[0]
                .childNodes[0]
                .nodeValue
            )
    return f"{quake_count} quakes. Largest: {round(largest_mag, 1)}M\n{description_text}"


def test_noaa_alerts_japan_priority_detail_lang_and_quiet_area(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("JMA_WX_ENABLE_BACKGROUND_POLL", "false")
    monkeypatch.setenv("JMA_WX_DB_PATH", str(tmp_path / "noaa_jp.db"))

    def failing_wan(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("WAN offline", request=request)

    future_valid = (datetime.now(UTC) + timedelta(hours=2)).isoformat()

    with TestClient(app) as client:
        app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(failing_wan))

        # 1. Quiet Tokyo location with 0 active alerts -> valid empty Atom feed -> "No alerts"
        quiet = client.get("/alerts/active.atom", params={"point": "35.70,139.63"})
        assert quiet.status_code == 200
        assert quiet.headers["X-JMA-WX-Source"] == "jma-cache"
        assert quiet.headers["X-JMA-Area-Code"] == "130010"
        assert _meshing_around_parse_noaa_summary(quiet.text) == "No alerts"
        assert _meshing_around_parse_noaa_detail(quiet.text) == "No alerts"

        # 2. Populate mixed severities for Tokyo (130010 / office 130000 / Tokyo Bay 312):
        #    Advisory (Lv.2), Warning (Lv.3), Tornado, River (Lv.4), Emergency (Lv.5), Tsunami.
        app.state.cache.upsert_warning_snapshot(
            AreaWarningSnapshot(
                office_code="130000",
                vpww_code="VPWW55",
                class10_code="130010",
                area_name_ja="東京地方",
                report_datetime="2026-12-06T21:50:00+09:00",
                publishing_office="気象庁",
                headline_text="東京地方では大雨に最大級の警戒。",
                kinds=[
                    WarningKindItem(code="21", name_ja="乾燥注意報", status="継続", level=2),
                    WarningKindItem(code="03", name_ja="レベル３大雨警報", status="発表", level=3),
                    WarningKindItem(code="33", name_ja="大雨特別警報", status="発表", level=5),
                ],
            )
        )
        app.state.cache.upsert_tornado_alert(
            TornadoAlert(
                office_code="130000",
                class10_code="130010",
                area_name_ja="東京地方",
                active=True,
                report_datetime="2026-12-06T22:00:00+09:00",
                valid_datetime=future_valid,
                publishing_office="気象庁",
                headline_text="突風に注意。",
            )
        )
        app.state.cache.upsert_river_flood_alert(
            RiverFloodAlert(
                river_area_code="130001000100",
                river_name_ja="善福寺川",
                office_codes=["130000"],
                pref_names_ja=["東京都"],
                kind_code="40",
                kind_name_ja="レベル４氾濫危険警報",
                level=4,
                active=True,
                report_datetime="2026-12-06T21:55:00+09:00",
                publishing_office="東京都 気象庁",
                headline_text="氾濫危険水位到達。",
            )
        )
        app.state.cache.upsert_tsunami_alert(
            TsunamiAreaAlert(
                tsunami_area_code="312",
                area_name_ja="東京湾内湾",
                event_id="20261206214000",
                category_code="51",
                category_name_ja="津波警報",
                level=6,
                active=True,
                max_height_text="3m",
                report_datetime="2026-12-06T21:45:00+09:00",
                valid_datetime=future_valid,
                publishing_office="気象庁",
            )
        )

        resp = client.get("/alerts/active.atom", params={"point": "35.70,139.63"})
        assert resp.status_code == 200
        assert "special" not in resp.text.lower()  # avoids meshing-around 'special' trap!

        summary, total = _meshing_around_parse_noaa_summary(resp.text, num_alerts=2)
        assert total == 6
        top_lines = summary.split("\n")
        # Top 2 must be Tsunami Warning (Lv.6) and Heavy Rain Emergency Warning (Lv.5)!
        assert "Tsunami Warning" in top_lines[0]
        assert "Heavy Rain Emergency Warning" in top_lines[1]

        # Broadcast deduplication stability: repeated call produces identical summary text.
        resp2 = client.get("/alerts/active.atom", params={"point": "35.70,139.63"})
        summary2, _ = _meshing_around_parse_noaa_summary(resp2.text, num_alerts=2)
        assert summary == summary2

        # Detailed wxalert parsing works cleanly with newline break between title and WHAT...
        detail = _meshing_around_parse_noaa_detail(resp.text, num_alerts=2)
        assert "\n WHAT..." in detail

        # min_level=4 keeps Tsunami (Lv.6), Emergency (Lv.5), and River Flood (Lv.4).
        strict_resp = client.get(
            "/alerts/active.atom", params={"point": "35.70,139.63", "min_level": 4}
        )
        _, strict_count = _meshing_around_parse_noaa_summary(strict_resp.text, num_alerts=10)
        assert strict_count == 3

        # lang=ja returns Japanese titles & summaries
        ja_resp = client.get("/alerts/active.atom", params={"point": "35.70,139.63", "lang": "ja"})
        ja_summary, _ = _meshing_around_parse_noaa_summary(ja_resp.text, num_alerts=6)
        assert "津波警報" in ja_summary
        assert "大雨特別警報" in ja_summary
        assert "善福寺川" in ja_summary


def test_noaa_alerts_non_japan_passthrough_and_stale_fallback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("JMA_WX_ENABLE_BACKGROUND_POLL", "false")
    monkeypatch.setenv("JMA_WX_DB_PATH", str(tmp_path / "noaa_us.db"))

    sample_us_atom = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:cap="urn:oasis:names:tc:emergency:cap:1.2">
  <entry>
    <title>Wind Advisory issued by NWS Seattle</title>
    <summary>* WHAT...South winds 25 mph.</summary>
    <cap:areaDesc>Seattle</cap:areaDesc>
  </entry>
</feed>"""
    state = {"fail": False}

    def upstream(request: httpx.Request) -> httpx.Response:
        assert "min_level" not in str(request.url)
        assert "lang" not in str(request.url)
        if state["fail"]:
            return httpx.Response(503)
        return httpx.Response(
            200, text=sample_us_atom, headers={"content-type": "application/atom+xml"}
        )

    with TestClient(app) as client:
        app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))

        first = client.get("/alerts/active.atom", params={"point": "47.61,-122.33", "lang": "en"})
        assert first.status_code == 200
        assert first.headers["X-JMA-WX-Source"] == "noaa"
        assert "Wind Advisory" in first.text

        state["fail"] = True
        second = client.get("/alerts/active.atom", params={"point": "47.61,-122.33", "lang": "en"})
        assert second.status_code == 200
        assert second.headers["X-JMA-WX-Source"] == "noaa-stale-cache"


def test_usgs_earthquakes_japan_radius_shindo_and_non_japan_passthrough(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("JMA_WX_ENABLE_BACKGROUND_POLL", "false")
    monkeypatch.setenv("JMA_WX_DB_PATH", str(tmp_path / "quake.db"))

    us_quakeml = """<?xml version="1.0" encoding="UTF-8"?>
<q:quakeml xmlns="http://quakeml.org/xmlns/bed/1.2" xmlns:q="http://quakeml.org/xmlns/quakeml/1.2">
  <eventParameters publicID="test">
    <event publicID="us1">
      <description><text>10 km N of Los Angeles, CA</text></description>
      <magnitude><mag><value>3.2</value></mag></magnitude>
    </event>
  </eventParameters>
</q:quakeml>"""

    def upstream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=us_quakeml, headers={"content-type": "application/xml"})

    with TestClient(app) as client:
        app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))

        # Populate 3 JMA quakes: 2 near Kumamoto, 1 far away in Hokkaido, 1 with unknown mag.
        for ev in [
            EarthquakeEvent(
                event_id="eq1",
                info_kind="VXSE53",
                serial=1,
                origin_time="2026-12-06T18:08:00+09:00",
                report_datetime="2026-12-06T18:10:00+09:00",
                epicenter_name_ja="熊本県天草・芦北地方",
                latitude=32.3,
                longitude=130.5,
                depth_km=10.0,
                magnitude=2.4,
                max_int="1",
                tsunami_comment_code="0215",
            ),
            EarthquakeEvent(
                event_id="eq2",
                info_kind="VXSE53",
                serial=1,
                origin_time="2026-12-03T13:01:00+09:00",
                report_datetime="2026-12-03T13:05:00+09:00",
                epicenter_name_ja="熊本県熊本地方",
                latitude=32.5,
                longitude=130.6,
                depth_km=10.0,
                magnitude=4.5,
                max_int="4",
                tsunami_comment_code="0215",
            ),
            EarthquakeEvent(
                event_id="eq3",
                info_kind="VXSE53",
                serial=1,
                origin_time="2026-12-05T10:00:00+09:00",
                report_datetime="2026-12-05T10:05:00+09:00",
                epicenter_name_ja="十勝地方南部",
                latitude=42.5,
                longitude=143.2,
                depth_km=50.0,
                magnitude=5.8,
                max_int="4",
            ),
            EarthquakeEvent(
                event_id="eq_nomag",
                info_kind="VXSE53",
                serial=1,
                origin_time="2026-12-06T12:00:00+09:00",
                report_datetime="2026-12-06T12:05:00+09:00",
                epicenter_name_ja="熊本県熊本地方",
                latitude=32.5,
                longitude=130.6,
                depth_km=10.0,
                magnitude=None,
                max_int="1",
            ),
        ]:
            app.state.cache.upsert_earthquake(ev)

        # Query Kumamoto (note leading ?& like meshing-around sends!)
        resp = client.get(
            "/fdsnws/event/1/query?&format=xml&latitude=32.5&longitude=130.6"
            "&maxradiuskm=100&minmagnitude=1.5&starttime=2026-11-30"
        )
        assert resp.status_code == 200
        assert resp.headers["X-JMA-WX-Source"] == "jma-cache"
        assert resp.headers["X-JMA-Event-Count"] == "2"
        parsed = _meshing_around_parse_usgs_quake(resp.text)
        assert "2 quakes. Largest: 4.5M" in parsed
        assert "Max Shindo 4" in parsed
        assert "Depth 10km" in parsed

        # Japanese output option
        resp_ja = client.get(
            "/fdsnws/event/1/query",
            params={
                "format": "xml",
                "latitude": 32.5,
                "longitude": 130.6,
                "maxradiuskm": 100,
                "minmagnitude": 1.5,
                "starttime": "2026-11-30",
                "lang": "ja",
            },
        )
        assert "最大震度4" in _meshing_around_parse_usgs_quake(resp_ja.text)

        # Zero matches with nodata=204 vs default 200
        empty_200 = client.get(
            "/fdsnws/event/1/query",
            params={"format": "xml", "latitude": 35.7, "longitude": 139.6, "maxradiuskm": 50},
        )
        assert empty_200.status_code == 200
        assert _meshing_around_parse_usgs_quake(empty_200.text) == "No alerts"
        empty_204 = client.get(
            "/fdsnws/event/1/query",
            params={
                "format": "xml",
                "latitude": 35.7,
                "longitude": 139.6,
                "maxradiuskm": 50,
                "nodata": 204,
            },
        )
        assert empty_204.status_code == 204

        # Non-Japan coordinate -> passthrough to USGS
        us_resp = client.get(
            "/fdsnws/event/1/query",
            params={"format": "xml", "latitude": 34.05, "longitude": -118.24, "maxradiuskm": 100},
        )
        assert us_resp.status_code == 200
        assert us_resp.headers["X-JMA-WX-Source"] == "usgs"
        assert "Los Angeles" in _meshing_around_parse_usgs_quake(us_resp.text)


def test_usgs_volcano_merge_and_offline_resilience(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("JMA_WX_ENABLE_BACKGROUND_POLL", "false")
    monkeypatch.setenv("JMA_WX_DB_PATH", str(tmp_path / "volc.db"))

    state = {"fail": False}

    def usgs_volcano_upstream(request: httpx.Request) -> httpx.Response:
        if state["fail"]:
            raise httpx.ConnectError("WAN offline", request=request)
        return httpx.Response(
            200,
            json=[
                {
                    "volcano_name_appended": "Kilauea Volcano",
                    "latitude": 19.421,
                    "longitude": -155.287,
                    "alert_level": "ADVISORY",
                    "color_code": "YELLOW",
                    "cap_severity": "Minor",
                    "synopsis": "Summit unrest.",
                }
            ],
        )

    with TestClient(app) as client:
        app.state.http_client = httpx.AsyncClient(
            transport=httpx.MockTransport(usgs_volcano_upstream)
        )
        app.state.cache.upsert_volcano_alert(
            VolcanoAlert(
                volcano_code="506",
                volcano_name_ja="桜島",
                kind_code="13",
                kind_name_ja="レベル３（入山規制）",
                condition="継続",
                level=3,
                active=True,
                report_datetime="2026-12-06T10:00:00+09:00",
            )
        )

        # 1. Online: merged JMA + USGS list
        merged = client.get("/hans-public/api/volcano/getCapElevated")
        assert merged.status_code == 200
        assert merged.headers["X-JMA-WX-Source"] == "jma-usgs-merged"
        items = merged.json()
        names = [item["volcano_name_appended"] for item in items]
        assert any("Sakurajima" in n for n in names)
        assert "Kilauea Volcano" in names
        # Verify meshing-around ±10° Japan filter finds Sakurajima (lat ~31.59, lon ~130.65)
        jp_matches = [
            v
            for v in items
            if (31.5 - 10 <= v["latitude"] <= 31.5 + 10)
            and (130.5 - 10 <= v["longitude"] <= 130.5 + 10)
        ]
        assert len(jp_matches) == 1
        assert jp_matches[0]["alert_level"] == "WATCH"
        assert jp_matches[0]["color_code"] == "ORANGE"

        # 2. WAN outage: still serves JMA + stale-cached USGS
        state["fail"] = True
        offline = client.get("/hans-public/api/volcano/getCapElevated")
        assert offline.status_code == 200
        assert offline.headers["X-JMA-WX-Source"] == "jma-usgs-stale-merged"
        assert len(offline.json()) == 2

        # 3. /healthz reports all new disaster counters
        health = client.get("/healthz").json()
        assert health["status"] == "ok"
        assert health["cached_volcano_alerts"] == 1
        assert health["volcanoes_loaded"] >= 1
