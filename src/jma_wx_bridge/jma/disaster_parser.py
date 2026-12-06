"""Defensive parsers for JMA disaster XML telegrams (VPWW, VPHW, VXKO, VXSE, VTSE41, VFVO50)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

from jma_wx_bridge.geo.dictionary import (
    RIVER_FLOOD_CODE_INFO,
    TSUNAMI_CODE_INFO,
    VOLCANO_CODE_INFO,
    warning_info_for_code,
)
from jma_wx_bridge.jma.disaster_models import (
    AreaWarningSnapshot,
    EarthquakeEvent,
    RiverFloodAlert,
    TornadoAlert,
    TsunamiAreaAlert,
    VolcanoAlert,
    WarningKindItem,
)

_TELEGRAM_CODE_RE = re.compile(r"_([A-Z]{4}\d{2})_")
_OFFICE_CODE_RE = re.compile(r"_(\d{6})\.xml(?:\?.*)?$")
_ISO6709_RE = re.compile(r"^([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)?/?$")

_CLEARED_WARNING_STATUSES: frozenset[str] = frozenset({"解除", "発表警報・注意報はなし", "なし"})


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _find_child(elem: ET.Element, name: str) -> ET.Element | None:
    for child in elem:
        if _local_name(child.tag) == name:
            return child
    return None


def _find_children(elem: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in elem if _local_name(child.tag) == name]


def _find_first(elem: ET.Element, name: str) -> ET.Element | None:
    for node in elem.iter():
        if _local_name(node.tag) == name:
            return node
    return None


def _child_text(elem: ET.Element | None, name: str) -> str | None:
    if elem is None:
        return None
    child = _find_child(elem, name)
    if child is not None and child.text is not None:
        text = child.text.strip()
        return text or None
    return None


def _derive_office_code(class10_code: str) -> str:
    if len(class10_code) == 6 and class10_code.isdigit():
        return f"{class10_code[:4]}00"
    return class10_code


def extract_telegram_code(url: str) -> str | None:
    """Extract JMA 6-char telegram code (e.g. VPWW55, VXSE53, VTSE41) from an Atom entry URL."""
    m = _TELEGRAM_CODE_RE.search(url)
    return m.group(1) if m else None


def extract_office_code_from_url(url: str) -> str | None:
    """Extract trailing 6-digit JMA office code from an XML URL, if present."""
    m = _OFFICE_CODE_RE.search(url)
    return m.group(1) if m else None


def is_normal_telegram(root: ET.Element) -> bool:
    """Return True only for operational telegrams (rejects 訓練 drills and 試験 tests)."""
    control = _find_child(root, "Control")
    status = _child_text(control, "Status")
    if status is None:
        return True
    return status == "通常"


def _is_cancelled_telegram(head: ET.Element | None) -> bool:
    return (_child_text(head, "InfoType") or "") == "取消"


def parse_iso6709_coordinate(raw: str | None) -> tuple[float, float, float | None] | None:
    """Parse JMA ISO 6709 coordinate string (e.g. '+32.3+130.5-10000/') -> (lat, lon, depth_km)."""
    if not raw:
        return None
    m = _ISO6709_RE.match(raw.strip())
    if not m:
        return None
    try:
        lat = float(m.group(1))
        lon = float(m.group(2))
        depth_km: float | None = None
        if m.group(3) is not None:
            depth_m = float(m.group(3))
            depth_km = round(abs(depth_m) / 1000.0, 1)
        return (lat, lon, depth_km)
    except ValueError:
        return None


# ------------------------------------------------------------------
# Weather Warnings (VPWW55-61 R8, VPWW53 legacy, and optional R8 JSON)
# ------------------------------------------------------------------


def parse_vpww_xml(
    xml_text: str,
    *,
    vpww_code: str,
    office_code: str | None = None,
) -> list[AreaWarningSnapshot]:
    """Parse a JMA VPWW55-61 or VPWW53 XML telegram into per-Class10s snapshots."""
    root = ET.fromstring(xml_text)
    if not is_normal_telegram(root):
        return []

    control = _find_child(root, "Control")
    publishing_office = _child_text(control, "PublishingOffice")

    head = _find_child(root, "Head")
    report_datetime = _child_text(head, "ReportDateTime") or ""
    if not report_datetime:
        return []
    cancelled = _is_cancelled_telegram(head)
    headline = _find_child(head, "Headline") if head is not None else None
    headline_text = _child_text(headline, "Text")

    body = _find_child(root, "Body")
    if body is None:
        return []

    snapshots: list[AreaWarningSnapshot] = []
    for warning in _find_children(body, "Warning"):
        if warning.attrib.get("type") != "気象警報・注意報（一次細分区域等）":
            continue
        for item in _find_children(warning, "Item"):
            area = _find_child(item, "Area")
            class10_code = _child_text(area, "Code")
            if not class10_code:
                continue
            area_name = _child_text(area, "Name") or class10_code
            resolved_office = office_code or _derive_office_code(class10_code)

            active_kinds: list[WarningKindItem] = []
            if not cancelled:
                for kind in _find_children(item, "Kind"):
                    k_status = _child_text(kind, "Status") or ""
                    if k_status in _CLEARED_WARNING_STATUSES:
                        continue
                    k_code_raw = _child_text(kind, "Code")
                    if not k_code_raw:
                        continue
                    k_code = k_code_raw.zfill(2)
                    if k_code == "00":
                        continue
                    k_name = _child_text(kind, "Name") or ""
                    level, canonical_ja, _ = warning_info_for_code(k_code, k_name)
                    active_kinds.append(
                        WarningKindItem(
                            code=k_code,
                            name_ja=k_name or canonical_ja,
                            status=k_status,
                            level=level,
                        )
                    )

            snapshots.append(
                AreaWarningSnapshot(
                    office_code=resolved_office,
                    vpww_code=vpww_code,
                    class10_code=class10_code,
                    area_name_ja=area_name,
                    report_datetime=report_datetime,
                    publishing_office=publishing_office,
                    headline_text=headline_text,
                    kinds=active_kinds,
                )
            )

    return snapshots


def parse_r8_warning_json(
    office_code: str,
    entries: list[dict[str, Any]],
) -> list[AreaWarningSnapshot]:
    """Parse JMA bosai/warning/data/r8/{office}.json into per-Class10s snapshots."""
    if not isinstance(entries, list) or not entries:
        return []

    sorted_entries = sorted(entries, key=lambda e: str(e.get("reportDatetime") or ""))
    state_by_area: dict[str, dict[str, tuple[str, str]]] = {}
    meta_by_area: dict[str, tuple[str, str | None, str | None]] = {}

    for entry in sorted_entries:
        report_dt = str(entry.get("reportDatetime") or "")
        pub_office = entry.get("publishingOffice")
        headline = entry.get("headlineText")
        warning_obj = entry.get("warning") or {}
        for item in warning_obj.get("class10Items") or []:
            area_code = str(item.get("areaCode") or "").strip()
            if not area_code:
                continue
            area_kinds = state_by_area.setdefault(area_code, {})
            meta_by_area[area_code] = (
                report_dt,
                str(pub_office) if pub_office else None,
                str(headline) if headline else None,
            )
            for kind in item.get("kinds") or []:
                status = str(kind.get("status") or "").strip()
                raw_code = str(kind.get("code") or "").strip()
                if not raw_code:
                    if status in _CLEARED_WARNING_STATUSES:
                        continue
                    continue
                area_kinds[raw_code.zfill(2)] = (status, report_dt)

    snapshots: list[AreaWarningSnapshot] = []
    for area_code, kind_map in state_by_area.items():
        report_dt, pub_office, headline = meta_by_area[area_code]
        active_kinds: list[WarningKindItem] = []
        latest_dt = report_dt
        for k_code, (status, k_dt) in kind_map.items():
            if status in _CLEARED_WARNING_STATUSES or k_code == "00":
                continue
            level, canonical_ja, _ = warning_info_for_code(k_code)
            active_kinds.append(
                WarningKindItem(
                    code=k_code,
                    name_ja=canonical_ja,
                    status=status,
                    level=level,
                )
            )
            if k_dt > latest_dt:
                latest_dt = k_dt
        snapshots.append(
            AreaWarningSnapshot(
                office_code=office_code,
                vpww_code="R8",
                class10_code=area_code,
                area_name_ja=area_code,
                report_datetime=latest_dt,
                publishing_office=pub_office,
                headline_text=headline,
                kinds=active_kinds,
            )
        )
    return snapshots


# ------------------------------------------------------------------
# Tornado Warning Information (VPHW50 / VPHW51)
# ------------------------------------------------------------------


def parse_vphw_xml(xml_text: str, *, office_code: str | None = None) -> list[TornadoAlert]:
    """Parse JMA VPHW50/VPHW51 Tornado Warning Information into per-Class10s records."""
    root = ET.fromstring(xml_text)
    if not is_normal_telegram(root):
        return []

    control = _find_child(root, "Control")
    publishing_office = _child_text(control, "PublishingOffice")

    head = _find_child(root, "Head")
    report_datetime = _child_text(head, "ReportDateTime") or ""
    if not report_datetime:
        return []
    valid_datetime = _child_text(head, "ValidDateTime")
    title_ja = _child_text(head, "Title")
    cancelled = _is_cancelled_telegram(head)
    headline = _find_child(head, "Headline") if head is not None else None
    headline_text = _child_text(headline, "Text")

    body = _find_child(root, "Body")
    if body is None:
        return []

    alerts: list[TornadoAlert] = []
    for warning in _find_children(body, "Warning"):
        if warning.attrib.get("type") != "竜巻注意情報（一次細分区域等）":
            continue
        for item in _find_children(warning, "Item"):
            area = _find_child(item, "Area")
            class10_code = _child_text(area, "Code")
            if not class10_code:
                continue
            area_name = _child_text(area, "Name") or class10_code
            resolved_office = office_code or _derive_office_code(class10_code)

            is_active = False
            if not cancelled:
                for kind in _find_children(item, "Kind"):
                    k_code = _child_text(kind, "Code") or ""
                    k_status = _child_text(kind, "Status") or ""
                    if k_code == "1" and k_status not in _CLEARED_WARNING_STATUSES:
                        is_active = True
                        break

            alerts.append(
                TornadoAlert(
                    office_code=resolved_office,
                    class10_code=class10_code,
                    area_name_ja=area_name,
                    active=is_active,
                    report_datetime=report_datetime,
                    valid_datetime=valid_datetime,
                    publishing_office=publishing_office,
                    headline_text=headline_text,
                    title_ja=title_ja,
                )
            )
    return alerts


# ------------------------------------------------------------------
# Designated River Flood Forecasts (VXKO*)
# ------------------------------------------------------------------


def parse_vxko_xml(xml_text: str) -> RiverFloodAlert | None:
    """Parse a JMA VXKO* Designated River Flood Forecast telegram."""
    root = ET.fromstring(xml_text)
    if not is_normal_telegram(root):
        return None

    control = _find_child(root, "Control")
    publishing_office = _child_text(control, "PublishingOffice")

    head = _find_child(root, "Head")
    if head is None:
        return None
    report_datetime = _child_text(head, "ReportDateTime") or ""
    if not report_datetime:
        return None
    title_ja = _child_text(head, "Title")
    cancelled = _is_cancelled_telegram(head)
    headline = _find_child(head, "Headline")
    if headline is None:
        return None
    headline_text = _child_text(headline, "Text")

    river_area_code = ""
    river_name_ja = ""
    kind_code = ""
    kind_name_ja = ""
    office_codes: list[str] = []
    pref_names_ja: list[str] = []

    for info in _find_children(headline, "Information"):
        itype = info.attrib.get("type", "")
        if itype == "指定河川洪水予報（予報区域）":
            for item in _find_children(info, "Item"):
                for kind in _find_children(item, "Kind"):
                    kc = _child_text(kind, "Code")
                    kn = _child_text(kind, "Name")
                    if kc and kc in RIVER_FLOOD_CODE_INFO:
                        kind_code = kc
                        kind_name_ja = kn or RIVER_FLOOD_CODE_INFO[kc][1]
                areas = _find_child(item, "Areas")
                if areas is not None:
                    for area in _find_children(areas, "Area"):
                        ac = _child_text(area, "Code")
                        an = _child_text(area, "Name")
                        if ac:
                            river_area_code = ac
                        if an:
                            river_name_ja = an
        elif itype == "指定河川洪水予報（府県予報区等）":
            for item in _find_children(info, "Item"):
                areas = _find_child(item, "Areas")
                if areas is not None:
                    for area in _find_children(areas, "Area"):
                        ac = _child_text(area, "Code")
                        an = _child_text(area, "Name")
                        if ac and ac not in office_codes:
                            office_codes.append(ac)
                        if an and an not in pref_names_ja:
                            pref_names_ja.append(an)

    if not river_area_code or not river_name_ja or not kind_code:
        return None

    level, default_ja, _ = RIVER_FLOOD_CODE_INFO[kind_code]
    if cancelled:
        level = 0
    return RiverFloodAlert(
        river_area_code=river_area_code,
        river_name_ja=river_name_ja,
        office_codes=office_codes,
        pref_names_ja=pref_names_ja,
        kind_code=kind_code,
        kind_name_ja=kind_name_ja or default_ja,
        level=level,
        active=level >= 2,
        report_datetime=report_datetime,
        publishing_office=publishing_office,
        headline_text=headline_text,
        title_ja=title_ja,
    )


# ------------------------------------------------------------------
# Earthquakes (VXSE52 / VXSE53)
# ------------------------------------------------------------------


def parse_vxse_xml(xml_text: str, *, info_kind: str = "VXSE53") -> EarthquakeEvent | None:
    """Parse a JMA VXSE52 (Hypocenter) or VXSE53 (Hypocenter & Intensity) XML telegram."""
    root = ET.fromstring(xml_text)
    if not is_normal_telegram(root):
        return None

    control = _find_child(root, "Control")
    publishing_office = _child_text(control, "PublishingOffice")

    head = _find_child(root, "Head")
    if head is None:
        return None
    event_id = _child_text(head, "EventID") or ""
    report_datetime = _child_text(head, "ReportDateTime") or ""
    if not event_id or not report_datetime:
        return None

    serial_raw = _child_text(head, "Serial") or ""
    serial = int(serial_raw) if serial_raw.isdigit() else 0
    headline = _find_child(head, "Headline")
    headline_text = _child_text(headline, "Text")

    if _is_cancelled_telegram(head):
        return EarthquakeEvent(
            event_id=event_id,
            info_kind=info_kind,
            serial=serial,
            origin_time=report_datetime,
            report_datetime=report_datetime,
            publishing_office=publishing_office,
            epicenter_name_ja="",
            latitude=0.0,
            longitude=0.0,
            cancelled=True,
        )

    body = _find_child(root, "Body")
    if body is None:
        return None
    eq_elem = _find_child(body, "Earthquake")
    if eq_elem is None:
        return None

    origin_time = _child_text(eq_elem, "OriginTime") or report_datetime
    hypo = _find_child(eq_elem, "Hypocenter")
    area = _find_child(hypo, "Area") if hypo is not None else None
    if area is None:
        return None

    epicenter_name_ja = _child_text(area, "Name") or ""
    epicenter_code = _child_text(area, "Code")
    coord_elem = _find_first(area, "Coordinate")
    parsed_coord = parse_iso6709_coordinate(coord_elem.text if coord_elem is not None else None)
    if parsed_coord is None:
        return None
    lat, lon, depth_km = parsed_coord

    mag_elem = _find_first(eq_elem, "Magnitude")
    magnitude: float | None = None
    if mag_elem is not None and mag_elem.text:
        try:
            magnitude = float(mag_elem.text.strip())
        except ValueError:
            magnitude = None

    max_int: str | None = None
    intensity = _find_child(body, "Intensity")
    obs = _find_child(intensity, "Observation") if intensity is not None else None
    if obs is not None:
        max_int = _child_text(obs, "MaxInt")

    tsunami_comment_code: str | None = None
    tsunami_comment_ja: str | None = None
    comments = _find_child(body, "Comments")
    if comments is not None:
        for fc in _find_children(comments, "ForecastComment"):
            code_txt = _child_text(fc, "Code")
            text_txt = _child_text(fc, "Text")
            if code_txt or text_txt:
                # JMA sometimes lists multiple space-separated codes in <Code>.
                first_code = code_txt.split()[0] if code_txt else None
                tsunami_comment_code = first_code
                tsunami_comment_ja = text_txt
                break

    return EarthquakeEvent(
        event_id=event_id,
        info_kind=info_kind,
        serial=serial,
        origin_time=origin_time,
        report_datetime=report_datetime,
        publishing_office=publishing_office,
        epicenter_code=epicenter_code,
        epicenter_name_ja=epicenter_name_ja,
        latitude=lat,
        longitude=lon,
        depth_km=depth_km,
        magnitude=magnitude,
        max_int=max_int,
        tsunami_comment_code=tsunami_comment_code,
        tsunami_comment_ja=tsunami_comment_ja,
        headline_text=headline_text,
        cancelled=False,
    )


# ------------------------------------------------------------------
# Tsunami Alerts (VTSE41)
# ------------------------------------------------------------------


def parse_vtse41_xml(xml_text: str) -> list[TsunamiAreaAlert]:
    """Parse a JMA VTSE41 Tsunami Warning/Advisory/Forecast XML telegram."""
    root = ET.fromstring(xml_text)
    if not is_normal_telegram(root):
        return []

    control = _find_child(root, "Control")
    publishing_office = _child_text(control, "PublishingOffice")

    head = _find_child(root, "Head")
    if head is None:
        return []
    report_datetime = _child_text(head, "ReportDateTime") or ""
    if not report_datetime:
        return []
    event_id = _child_text(head, "EventID") or report_datetime
    valid_datetime = _child_text(head, "ValidDateTime")
    cancelled = _is_cancelled_telegram(head)
    headline = _find_child(head, "Headline")
    headline_text = _child_text(headline, "Text")

    body = _find_child(root, "Body")
    tsunami = _find_child(body, "Tsunami") if body is not None else None
    forecast = _find_child(tsunami, "Forecast") if tsunami is not None else None
    if forecast is None:
        return []

    alerts: list[TsunamiAreaAlert] = []
    for item in _find_children(forecast, "Item"):
        area = _find_child(item, "Area")
        area_code = _child_text(area, "Code")
        if not area_code:
            continue
        area_name_ja = _child_text(area, "Name") or area_code

        cat = _find_child(item, "Category")
        kind = _find_child(cat, "Kind") if cat is not None else None
        cat_code = (_child_text(kind, "Code") or "00").zfill(2)
        cat_name = _child_text(kind, "Name") or ""

        level, default_ja, _ = TSUNAMI_CODE_INFO.get(cat_code, (0, cat_name or "津波情報", ""))
        if cancelled:
            level = 0

        max_height_text: str | None = None
        mh = _find_child(item, "MaxHeight")
        if mh is not None:
            th = _find_first(mh, "TsunamiHeight")
            if th is not None:
                desc = (th.attrib.get("description") or "").strip()
                val = (th.text or "").strip()
                unit = (th.attrib.get("unit") or "").strip()
                max_height_text = desc or (f"{val}{unit}" if val else None)

        fh = _find_child(item, "FirstHeight")
        first_cond = _child_text(fh, "Condition")

        alerts.append(
            TsunamiAreaAlert(
                tsunami_area_code=area_code,
                area_name_ja=area_name_ja,
                event_id=event_id,
                category_code=cat_code,
                category_name_ja=cat_name or default_ja,
                level=level,
                active=level > 0,
                max_height_text=max_height_text,
                first_height_condition=first_cond,
                report_datetime=report_datetime,
                valid_datetime=valid_datetime,
                publishing_office=publishing_office,
                headline_text=headline_text,
            )
        )
    return alerts


# ------------------------------------------------------------------
# Volcano Alerts (VFVO50 XML & bosai/volcano/data/warning.json)
# ------------------------------------------------------------------


def parse_vfvo50_xml(xml_text: str) -> VolcanoAlert | None:
    """Parse a JMA VFVO50 Eruption Warning/Forecast XML telegram."""
    root = ET.fromstring(xml_text)
    if not is_normal_telegram(root):
        return None

    control = _find_child(root, "Control")
    publishing_office = _child_text(control, "PublishingOffice")

    head = _find_child(root, "Head")
    if head is None:
        return None
    report_datetime = _child_text(head, "ReportDateTime") or ""
    if not report_datetime:
        return None
    cancelled = _is_cancelled_telegram(head)
    headline = _find_child(head, "Headline")
    headline_text = _child_text(headline, "Text")

    body = _find_child(root, "Body")
    if body is None:
        return None

    target_vinfo: ET.Element | None = None
    for vinfo in body.iter():
        if (
            _local_name(vinfo.tag) == "VolcanoInfo"
            and vinfo.attrib.get("type") == "噴火警報・予報（対象火山）"
        ):
            target_vinfo = vinfo
            break
    if target_vinfo is None:
        return None

    item = _find_first(target_vinfo, "Item")
    if item is None:
        return None

    # Read direct Kind child (do not confuse with LastKind).
    kind = _find_child(item, "Kind")
    k_code = (_child_text(kind, "Code") or "").zfill(2) if kind is not None else ""
    k_name = _child_text(kind, "Name") or ""
    condition = _child_text(kind, "Condition")

    area = _find_first(item, "Area")
    volcano_code = _child_text(area, "Code") or ""
    volcano_name_ja = _child_text(area, "Name") or ""
    if not volcano_code or not volcano_name_ja:
        return None

    level, default_ja, _ = VOLCANO_CODE_INFO.get(k_code, (1, k_name or "平常", ""))
    if cancelled or condition == "解除":
        level = 1

    return VolcanoAlert(
        volcano_code=volcano_code,
        volcano_name_ja=volcano_name_ja,
        kind_code=k_code,
        kind_name_ja=k_name or default_ja,
        condition=condition,
        level=level,
        active=level >= 2,
        report_datetime=report_datetime,
        headline_text=headline_text,
        publishing_office=publishing_office,
    )


def parse_volcano_warning_json(entries: list[dict[str, Any]]) -> list[VolcanoAlert]:
    """Parse JMA bosai/volcano/data/warning.json standing elevated volcano warnings."""
    if not isinstance(entries, list):
        return []

    alerts: list[VolcanoAlert] = []
    for entry in entries:
        report_dt = str(entry.get("reportDatetime") or "")
        if not report_dt:
            continue
        target_vinfo = next(
            (
                vi
                for vi in (entry.get("volcanoInfos") or [])
                if vi.get("type") == "噴火警報・予報（対象火山）"
            ),
            None,
        )
        if not target_vinfo:
            continue
        for item in target_vinfo.get("items") or []:
            k_code = str(item.get("code") or "").strip().zfill(2)
            k_name = str(item.get("name") or "").strip()
            condition = str(item.get("condition") or "").strip() or None
            level, default_ja, _ = VOLCANO_CODE_INFO.get(k_code, (1, k_name or "平常", ""))
            if condition == "解除":
                level = 1
            for area in item.get("areas") or []:
                v_code = str(area.get("code") or entry.get("eventId") or "").strip()
                v_name = str(area.get("name") or v_code).strip()
                if not v_code:
                    continue
                alerts.append(
                    VolcanoAlert(
                        volcano_code=v_code,
                        volcano_name_ja=v_name,
                        kind_code=k_code,
                        kind_name_ja=k_name or default_ja,
                        condition=condition,
                        level=level,
                        active=level >= 2,
                        report_datetime=report_dt,
                        publishing_office="気象庁",
                    )
                )
    return alerts
