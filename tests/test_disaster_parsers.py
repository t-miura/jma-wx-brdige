"""Unit tests for JMA disaster XML/JSON parsers, SQLite precedence/pruning, and worker."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from jma_wx_bridge.cache import SQLiteCache
from jma_wx_bridge.geo import JMADictionary, TsunamiAreaRouter, haversine_km
from jma_wx_bridge.jma import (
    JMADisasterWorker,
    parse_iso6709_coordinate,
    parse_r8_warning_json,
    parse_vfvo50_xml,
    parse_volcano_warning_json,
    parse_vphw_xml,
    parse_vpww_xml,
    parse_vtse41_xml,
    parse_vxko_xml,
    parse_vxse_xml,
)


def _vpww55_xml(
    *,
    report_dt: str = "2026-12-06T21:50:00+09:00",
    kind_code: str = "03",
    kind_name: str = "レベル３大雨警報",
    kind_status: str = "継続",
    control_status: str = "通常",
) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Report xmlns="http://xml.kishou.go.jp/jmaxml1/">
  <Control>
    <Title>気象警報・注意報（Ｒ０６）（大雨）</Title>
    <Status>{control_status}</Status>
    <PublishingOffice>長崎地方気象台</PublishingOffice>
  </Control>
  <Head xmlns="http://xml.kishou.go.jp/jmaxml1/informationBasis1/">
    <Title>長崎県大雨警報・注意報</Title>
    <ReportDateTime>{report_dt}</ReportDateTime>
    <InfoType>発表</InfoType>
    <Headline><Text>南部では、低い土地の浸水に警戒してください。</Text></Headline>
  </Head>
  <Body xmlns="http://xml.kishou.go.jp/jmaxml1/body/meteorology1/">
    <Warning type="気象警報・注意報（一次細分区域等）">
      <Item>
        <Kind><Name>{kind_name}</Name><Code>{kind_code}</Code><Status>{kind_status}</Status></Kind>
        <Area><Name>南部</Name><Code>420010</Code></Area>
      </Item>
      <Item>
        <Kind><Status>発表警報・注意報はなし</Status></Kind>
        <Area><Name>壱岐・対馬</Name><Code>420030</Code></Area>
      </Item>
    </Warning>
  </Body>
</Report>"""


def _vpww53_xml(*, report_dt: str = "2026-12-06T21:40:00+09:00") -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Report xmlns="http://xml.kishou.go.jp/jmaxml1/">
  <Control><Title>気象特別警報・警報・注意報</Title><Status>通常</Status><PublishingOffice>長崎地方気象台</PublishingOffice></Control>
  <Head xmlns="http://xml.kishou.go.jp/jmaxml1/informationBasis1/">
    <ReportDateTime>{report_dt}</ReportDateTime>
    <InfoType>発表</InfoType>
    <Headline><Text>雷に注意してください。</Text></Headline>
  </Head>
  <Body xmlns="http://xml.kishou.go.jp/jmaxml1/body/meteorology1/">
    <Warning type="気象警報・注意報（一次細分区域等）">
      <Item>
        <Kind><Name>雷注意報</Name><Code>14</Code><Status>継続</Status></Kind>
        <Kind><Name>強風注意報</Name><Code>15</Code><Status>解除</Status></Kind>
        <Area><Name>南部</Name><Code>420010</Code></Area>
      </Item>
    </Warning>
  </Body>
</Report>"""


def _vphw51_xml(
    *, valid_dt: str = "2026-12-06T23:20:00+09:00", control_status: str = "通常"
) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Report xmlns="http://xml.kishou.go.jp/jmaxml1/">
  <Control><Title>竜巻注意情報（目撃情報付き）</Title><Status>{control_status}</Status><PublishingOffice>気象庁</PublishingOffice></Control>
  <Head xmlns="http://xml.kishou.go.jp/jmaxml1/informationBasis1/">
    <Title>東京都気象防災速報（竜巻注意）</Title>
    <ReportDateTime>2026-12-06T22:10:00+09:00</ReportDateTime>
    <ValidDateTime>{valid_dt}</ValidDateTime>
    <InfoType>発表</InfoType>
    <Headline><Text>東京地方は竜巻などの激しい突風が発生しやすい状況です。</Text></Headline>
  </Head>
  <Body xmlns="http://xml.kishou.go.jp/jmaxml1/body/meteorology1/">
    <Warning type="竜巻注意情報（一次細分区域等）">
      <Item>
        <Kind><Name>竜巻注意情報</Name><Code>1</Code><Status>発表</Status></Kind>
        <Area><Name>東京地方</Name><Code>130010</Code></Area>
      </Item>
      <Item>
        <Kind><Name>なし</Name><Code>0</Code><Status>なし</Status></Kind>
        <Area><Name>小笠原諸島</Name><Code>130040</Code></Area>
      </Item>
    </Warning>
  </Body>
</Report>"""


def _vxko_xml(
    *,
    kind_code: str = "40",
    kind_name: str = "レベル４氾濫危険警報",
    report_dt: str = "2026-12-06T21:10:00+09:00",
) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Report xmlns="http://xml.kishou.go.jp/jmaxml1/">
  <Control>
    <Title>指定河川洪水予報</Title>
    <Status>通常</Status>
    <PublishingOffice>東京都 気象庁</PublishingOffice>
  </Control>
  <Head xmlns="http://xml.kishou.go.jp/jmaxml1/informationBasis1/">
    <Title>神田川{kind_name}</Title>
    <ReportDateTime>{report_dt}</ReportDateTime>
    <InfoType>発表</InfoType>
    <Headline>
      <Text>神田川では氾濫危険水位に到達しました。</Text>
      <Information type="指定河川洪水予報（予報区域）">
        <Item>
          <Kind><Name>{kind_name}</Name><Code>{kind_code}</Code></Kind>
          <Areas><Area><Name>神田川</Name><Code>130001000100</Code></Area></Areas>
        </Item>
      </Information>
      <Information type="指定河川洪水予報（府県予報区等）">
        <Item>
          <Kind><Name>{kind_name}</Name><Code>{kind_code}</Code></Kind>
          <Areas><Area><Name>東京都</Name><Code>130000</Code></Area></Areas>
        </Item>
      </Information>
    </Headline>
  </Head>
  <Body xmlns="http://xml.kishou.go.jp/jmaxml1/body/meteorology1/"/>
</Report>"""


def _vxse52_xml(*, event_id: str = "20261206180823") -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Report xmlns="http://xml.kishou.go.jp/jmaxml1/">
  <Control><Title>震源に関する情報</Title><Status>通常</Status><PublishingOffice>気象庁</PublishingOffice></Control>
  <Head xmlns="http://xml.kishou.go.jp/jmaxml1/informationBasis1/">
    <ReportDateTime>2026-12-06T18:09:30+09:00</ReportDateTime>
    <EventID>{event_id}</EventID>
    <InfoType>発表</InfoType>
    <Serial/>
  </Head>
  <Body xmlns="http://xml.kishou.go.jp/jmaxml1/body/seismology1/" xmlns:jmx_eb="http://xml.kishou.go.jp/jmaxml1/elementBasis1/">
    <Earthquake>
      <OriginTime>2026-12-06T18:08:00+09:00</OriginTime>
      <Hypocenter><Area>
        <Name>熊本県天草・芦北地方</Name><Code>743</Code>
        <jmx_eb:Coordinate>+32.3+130.5-10000/</jmx_eb:Coordinate>
      </Area></Hypocenter>
      <jmx_eb:Magnitude type="Mj">4.5</jmx_eb:Magnitude>
    </Earthquake>
    <Comments><ForecastComment><Text>この地震による津波の心配はありません。</Text><Code>0215</Code></ForecastComment></Comments>
  </Body>
</Report>"""


def _vxse53_xml(
    *,
    event_id: str = "20261206180823",
    mag: str = "4.6",
    max_int: str = "4",
    info_type: str = "発表",
    status: str = "通常",
) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Report xmlns="http://xml.kishou.go.jp/jmaxml1/">
  <Control><Title>震源・震度に関する情報</Title><Status>{status}</Status><PublishingOffice>気象庁</PublishingOffice></Control>
  <Head xmlns="http://xml.kishou.go.jp/jmaxml1/informationBasis1/">
    <ReportDateTime>2026-12-06T18:11:00+09:00</ReportDateTime>
    <EventID>{event_id}</EventID>
    <InfoType>{info_type}</InfoType>
    <Serial>1</Serial>
  </Head>
  <Body xmlns="http://xml.kishou.go.jp/jmaxml1/body/seismology1/" xmlns:jmx_eb="http://xml.kishou.go.jp/jmaxml1/elementBasis1/">
    <Earthquake>
      <OriginTime>2026-12-06T18:08:00+09:00</OriginTime>
      <Hypocenter><Area>
        <Name>熊本県天草・芦北地方</Name><Code>743</Code>
        <jmx_eb:Coordinate>+32.3+130.5-10000/</jmx_eb:Coordinate>
      </Area></Hypocenter>
      <jmx_eb:Magnitude type="Mj">{mag}</jmx_eb:Magnitude>
    </Earthquake>
    <Intensity><Observation><MaxInt>{max_int}</MaxInt></Observation></Intensity>
    <Comments><ForecastComment><Text>この地震による津波の心配はありません。</Text><Code>0215</Code></ForecastComment></Comments>
  </Body>
</Report>"""


def _vtse41_xml(
    *, cat_code: str = "51", cat_name: str = "津波警報", valid_dt: str = "2026-12-07T15:00:00+09:00"
) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Report xmlns="http://xml.kishou.go.jp/jmaxml1/">
  <Control><Title>津波警報・注意報・予報a</Title><Status>通常</Status><PublishingOffice>気象庁</PublishingOffice></Control>
  <Head xmlns="http://xml.kishou.go.jp/jmaxml1/informationBasis1/">
    <ReportDateTime>2026-12-06T13:00:00+09:00</ReportDateTime>
    <ValidDateTime>{valid_dt}</ValidDateTime>
    <EventID>20261206125500</EventID>
    <InfoType>発表</InfoType>
    <Headline><Text>津波警報を発表しました。</Text></Headline>
  </Head>
  <Body xmlns="http://xml.kishou.go.jp/jmaxml1/body/seismology1/" xmlns:jmx_eb="http://xml.kishou.go.jp/jmaxml1/elementBasis1/">
    <Tsunami><Forecast>
      <Item>
        <Area><Name>東京湾内湾</Name><Code>312</Code></Area>
        <Category><Kind><Name>{cat_name}</Name><Code>{cat_code}</Code></Kind></Category>
        <FirstHeight><Condition>津波到達中と推測</Condition></FirstHeight>
        <MaxHeight>
          <jmx_eb:TsunamiHeight unit="m" description="３ｍ">3</jmx_eb:TsunamiHeight>
        </MaxHeight>
      </Item>
    </Forecast></Tsunami>
  </Body>
</Report>"""


def _vfvo50_xml(*, kind_code: str = "13", condition: str = "引上げ") -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Report xmlns="http://xml.kishou.go.jp/jmaxml1/">
  <Control><Title>噴火警報・予報</Title><Status>通常</Status><PublishingOffice>福岡管区気象台</PublishingOffice></Control>
  <Head xmlns="http://xml.kishou.go.jp/jmaxml1/informationBasis1/">
    <ReportDateTime>2026-12-06T10:00:00+09:00</ReportDateTime>
    <InfoType>発表</InfoType>
    <Headline><Text>桜島に火口周辺警報（噴火警戒レベル３）を発表しました。</Text></Headline>
  </Head>
  <Body xmlns="http://xml.kishou.go.jp/jmaxml1/body/volcanology1/">
    <VolcanoInfo type="噴火警報・予報（対象火山）">
      <Item>
        <Kind><Name>レベル３（入山規制）</Name><Code>{kind_code}</Code><Condition>{condition}</Condition></Kind>
        <LastKind><Name>レベル２（火口周辺規制）</Name><Code>12</Code></LastKind>
        <Areas><Area><Name>桜島</Name><Code>506</Code></Area></Areas>
      </Item>
    </VolcanoInfo>
  </Body>
</Report>"""


def test_parse_iso6709_coordinate_variants() -> None:
    assert parse_iso6709_coordinate("+32.3+130.5-10000/") == (32.3, 130.5, 10.0)
    assert parse_iso6709_coordinate("+35.7+139.6+0/") == (35.7, 139.6, 0.0)
    assert parse_iso6709_coordinate("+51.6+177.0/") == (51.6, 177.0, None)
    assert parse_iso6709_coordinate("invalid") is None


def test_drill_and_test_telegrams_are_rejected() -> None:
    assert parse_vpww_xml(_vpww55_xml(control_status="訓練"), vpww_code="VPWW55") == []
    assert parse_vpww_xml(_vpww55_xml(control_status="試験"), vpww_code="VPWW55") == []
    assert parse_vphw_xml(_vphw51_xml(control_status="訓練")) == []
    assert parse_vxse_xml(_vxse53_xml(status="訓練")) is None


def test_vpww_r8_precedence_and_clear_semantics(tmp_path: Path) -> None:
    cache = SQLiteCache(tmp_path / "warn.db")
    try:
        # Insert legacy VPWW53 (Thunderstorm Advisory) and newer R8 VPWW55 (Heavy Rain Warning)
        for snap in parse_vpww_xml(_vpww53_xml(), vpww_code="VPWW53", office_code="420000"):
            cache.upsert_warning_snapshot(snap)
        # Before any VPWW55-61 exists, VPWW53 is active (and 解除 15 was excluded).
        active_legacy = cache.get_active_warnings_for_area("420010")
        assert [w.kind.code for w in active_legacy] == ["14"]

        # Once R8 VPWW55 arrives, R8 primary supersedes VPWW53.
        for snap in parse_vpww_xml(_vpww55_xml(), vpww_code="VPWW55", office_code="420000"):
            cache.upsert_warning_snapshot(snap)
        active_r8 = cache.get_active_warnings_for_area("420010")
        assert [w.kind.code for w in active_r8] == ["03"]
        assert active_r8[0].kind.level == 3

        # Add R8 VPWW56 (Lv.4 Landslide Urgent Warning code 49) -> both active, Lv.4 first.
        vpww56 = _vpww55_xml(
            report_dt="2026-12-06T22:00:00+09:00",
            kind_code="49",
            kind_name="レベル４土砂災害危険警報",
            kind_status="発表",
        )
        for snap in parse_vpww_xml(vpww56, vpww_code="VPWW56", office_code="420000"):
            cache.upsert_warning_snapshot(snap)
        both = cache.get_active_warnings_for_area("420010")
        assert [(w.kind.code, w.kind.level) for w in both] == [("49", 4), ("03", 3)]

        # Clearing VPWW55 with a newer report removes code 03 while leaving 49 intact.
        cleared_55 = _vpww55_xml(
            report_dt="2026-12-06T22:30:00+09:00",
            kind_code="03",
            kind_name="レベル３大雨警報",
            kind_status="解除",
        )
        for snap in parse_vpww_xml(cleared_55, vpww_code="VPWW55", office_code="420000"):
            cache.upsert_warning_snapshot(snap)
        remaining = cache.get_active_warnings_for_area("420010")
        assert [w.kind.code for w in remaining] == ["49"]

        # Optional R8 JSON snapshot newer than XML supersedes cleanly.
        r8_snaps = parse_r8_warning_json(
            "420000",
            [
                {
                    "reportDatetime": "2026-12-06T23:00:00+09:00",
                    "publishingOffice": "長崎地方気象台",
                    "headlineText": "大雨特別警報を発表。",
                    "warning": {
                        "class10Items": [
                            {"areaCode": "420010", "kinds": [{"code": "33", "status": "発表"}]}
                        ]
                    },
                }
            ],
        )
        for snap in r8_snaps:
            cache.upsert_warning_snapshot(snap)
        from_r8 = cache.get_active_warnings_for_area("420010")
        assert [(w.kind.code, w.kind.level) for w in from_r8] == [("33", 5)]
    finally:
        cache.close()


def test_tornado_river_tsunami_volcano_and_earthquake_lifecycle(tmp_path: Path) -> None:
    cache = SQLiteCache(tmp_path / "life.db")
    try:
        # Tornado: active for 130010, inactive for 130040, respects expiry.
        for t in parse_vphw_xml(_vphw51_xml(valid_dt="2026-12-06T23:20:00+09:00")):
            cache.upsert_tornado_alert(t)
        assert (
            cache.get_active_tornado_alert("130010", now=datetime(2026, 12, 6, 14, 0, tzinfo=UTC))
            is not None
        )
        assert (
            cache.get_active_tornado_alert("130010", now=datetime(2026, 12, 6, 15, 0, tzinfo=UTC))
            is None
        )
        assert cache.get_active_tornado_alert("130040") is None

        # River flood: active at Lv.4, then cleared by code 10.
        rf = parse_vxko_xml(_vxko_xml(kind_code="40", report_dt="2026-12-06T21:10:00+09:00"))
        assert rf is not None and rf.active and rf.level == 4
        cache.upsert_river_flood_alert(rf)
        assert len(cache.get_active_river_floods_for_office("130000")) == 1
        rf_lift = parse_vxko_xml(
            _vxko_xml(
                kind_code="10",
                kind_name="レベル２氾濫注意報解除",
                report_dt="2026-12-06T22:00:00+09:00",
            )
        )
        assert rf_lift is not None and not rf_lift.active
        cache.upsert_river_flood_alert(rf_lift)
        assert cache.get_active_river_floods_for_office("130000") == []

        # Earthquake: VXSE52 inserted, upgraded by VXSE53, not downgraded by VXSE52, then cancelled.
        eq52 = parse_vxse_xml(_vxse52_xml(), info_kind="VXSE52")
        eq53 = parse_vxse_xml(_vxse53_xml(mag="4.6", max_int="4"), info_kind="VXSE53")
        assert eq52 is not None and eq53 is not None
        assert cache.upsert_earthquake(eq52) is True
        assert cache.upsert_earthquake(eq53) is True
        assert cache.upsert_earthquake(eq52) is False  # never downgrade VXSE53 -> VXSE52
        quakes = cache.get_earthquakes()
        assert len(quakes) == 1
        assert quakes[0].info_kind == "VXSE53"
        assert quakes[0].magnitude == 4.6
        assert quakes[0].max_int == "4"

        eq_cancel = parse_vxse_xml(_vxse53_xml(info_type="取消"), info_kind="VXSE53")
        assert eq_cancel is not None and eq_cancel.cancelled
        cache.upsert_earthquake(eq_cancel)
        assert cache.get_earthquakes() == []

        # Tsunami: active for 312 (Tokyo Bay), expires after ValidDateTime.
        for ts in parse_vtse41_xml(_vtse41_xml()):
            cache.upsert_tsunami_alert(ts)
        ts_active = cache.get_active_tsunami_alerts(
            ["312"], now=datetime(2026, 12, 6, 5, 0, tzinfo=UTC)
        )
        assert len(ts_active) == 1 and ts_active[0].level == 6
        assert (
            cache.get_active_tsunami_alerts(["312"], now=datetime(2026, 12, 8, 0, 0, tzinfo=UTC))
            == []
        )

        # Volcano: VFVO50 XML + standing JSON snapshot replacement.
        va = parse_vfvo50_xml(_vfvo50_xml(kind_code="13", condition="引上げ"))
        assert va is not None and va.active and va.level == 3
        cache.upsert_volcano_alert(va)
        assert len(cache.get_active_volcano_alerts()) == 1
        json_alerts = parse_volcano_warning_json(
            [
                {
                    "reportDatetime": "2026-12-06T12:00:00+09:00",
                    "eventId": "506",
                    "volcanoInfos": [
                        {
                            "type": "噴火警報・予報（対象火山）",
                            "items": [
                                {
                                    "code": "12",
                                    "name": "レベル２（火口周辺規制）",
                                    "condition": "引下げ",
                                    "areas": [{"code": "506", "name": "桜島"}],
                                }
                            ],
                        }
                    ],
                }
            ]
        )
        cache.replace_volcano_alerts_from_snapshot(json_alerts)
        active_v = cache.get_active_volcano_alerts()
        assert len(active_v) == 1 and active_v[0].level == 2
    finally:
        cache.close()


def test_tsunami_router_and_dictionary_loaded() -> None:
    router = TsunamiAreaRouter.from_file()
    if router.area_count > 0:
        # Suginami, Tokyo (~13 km from Tokyo Bay coastline) -> includes 312 (東京湾内湾)
        tokyo_codes = router.resolve(35.70, 139.63, max_distance_km=30.0)
        assert "312" in tokyo_codes
        # Matsumoto, Nagano (landlocked Alps) -> no tsunami regions within 30 km
        assert router.resolve(36.23, 137.97, max_distance_km=30.0) == []

    assert 10.0 < haversine_km(35.70, 139.63, 35.68, 139.77) < 15.0

    dictionary = JMADictionary.from_file()
    if dictionary.entry_count > 0:
        assert "Kumamoto" in dictionary.translate_epicenter("熊本県天草・芦北地方")


@pytest.mark.anyio
async def test_disaster_worker_bootstrap_and_conditional_poll(tmp_path: Path) -> None:
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    older_iso = (datetime.now(UTC) - timedelta(hours=2)).isoformat().replace("+00:00", "Z")

    extra_l_atom = f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>urn:jma:old55</id><title>old</title><updated>{older_iso}</updated>
    <link href="https://jma.test/20261206100000_0_VPWW55_420000.xml"/>
  </entry>
  <entry>
    <id>urn:jma:new55</id><title>new</title><updated>{now_iso}</updated>
    <link href="https://jma.test/20261206120000_0_VPWW55_420000.xml"/>
  </entry>
  <entry>
    <id>urn:jma:aux53</id><title>aux</title><updated>{now_iso}</updated>
    <link href="https://jma.test/20261206120000_0_VPWW53_420000.xml"/>
  </entry>
</feed>"""

    eqvol_atom = f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>urn:jma:eq53</id><title>震源・震度に関する情報</title><updated>{now_iso}</updated>
    <link href="https://jma.test/20261206091050_0_VXSE53_270000.xml"/>
  </entry>
</feed>"""

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if url.endswith("/extra_l.xml"):
            return httpx.Response(200, text=extra_l_atom)
        if url.endswith("/extra.xml"):
            if request.headers.get("If-None-Match") == '"extra-v1"':
                return httpx.Response(304)
            return httpx.Response(
                200,
                text='<feed xmlns="http://www.w3.org/2005/Atom"/>',
                headers={"ETag": '"extra-v1"'},
            )
        if url.endswith("/eqvol_l.xml"):
            return httpx.Response(200, text=eqvol_atom)
        if url.endswith("/eqvol.xml"):
            if request.headers.get("If-None-Match") == '"eq-v1"':
                return httpx.Response(304)
            return httpx.Response(200, text=eqvol_atom, headers={"ETag": '"eq-v1"'})
        if url.endswith("20261206120000_0_VPWW55_420000.xml"):
            return httpx.Response(200, text=_vpww55_xml())
        if url.endswith("20261206091050_0_VXSE53_270000.xml"):
            return httpx.Response(200, text=_vxse53_xml())
        if url.endswith("/warning.json"):
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    cache = SQLiteCache(tmp_path / "worker.db")
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            worker = JMADisasterWorker(
                cache,
                extra_feed_url="https://jma.test/extra.xml",
                extra_long_feed_url="https://jma.test/extra_l.xml",
                eqvol_feed_url="https://jma.test/eqvol.xml",
                eqvol_long_feed_url="https://jma.test/eqvol_l.xml",
                volcano_warning_url="https://jma.test/warning.json",
                client=client,
            )
            first = await worker.poll_once()
            # Bootstrap skipped old VPWW55 and skipped aux VPWW53 because VPWW55 existed for 420000!
            assert "https://jma.test/20261206100000_0_VPWW55_420000.xml" not in calls
            assert "https://jma.test/20261206120000_0_VPWW53_420000.xml" not in calls
            assert first.warnings_stored == 2
            assert first.earthquakes_stored == 1

            # Second poll gets HTTP 304 on both feeds and fetches 0 XMLs.
            second = await worker.poll_once()
            assert second.extra_fetched == 0
            assert second.eqvol_fetched == 0
    finally:
        cache.close()
