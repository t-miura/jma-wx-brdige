"""Translate JMA VXSE52/VXSE53 earthquakes into USGS FDSN-compatible QuakeML 1.2 XML."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from jma_wx_bridge.geo.dictionary import TSUNAMI_COMMENT_STATUS, JMADictionary
from jma_wx_bridge.geo.router import haversine_km
from jma_wx_bridge.jma.disaster_models import EarthquakeEvent

JST = ZoneInfo("Asia/Tokyo")
BED_NS = "http://quakeml.org/xmlns/bed/1.2"
QML_NS = "http://quakeml.org/xmlns/quakeml/1.2"


def _bed(tag: str) -> str:
    return tag


def _qml(tag: str) -> str:
    return f"q:{tag}"


def _parse_dt(raw: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=JST)
        return dt
    except ValueError:
        return None


def _format_event_description(
    ev: EarthquakeEvent,
    *,
    dictionary: JMADictionary,
    language: str,
) -> str:
    dt = _parse_dt(ev.origin_time)
    tsunami_flag = False
    tsunami_en = ""
    tsunami_ja = ""
    if ev.tsunami_comment_code and ev.tsunami_comment_code in TSUNAMI_COMMENT_STATUS:
        tsunami_flag, tsunami_en, tsunami_ja = TSUNAMI_COMMENT_STATUS[ev.tsunami_comment_code]

    if language == "ja":
        place = ev.epicenter_name_ja or f"{ev.latitude:.1f}N {ev.longitude:.1f}E"
        parts: list[str] = []
        if ev.max_int:
            parts.append(f"最大震度{ev.max_int}")
        if ev.depth_km is not None:
            parts.append("ごく浅い" if ev.depth_km == 0 else f"深さ{int(round(ev.depth_km))}km")
        if dt is not None:
            parts.append(dt.astimezone(JST).strftime("%m/%d %H:%M JST"))
        if tsunami_flag and tsunami_ja:
            parts.append(tsunami_ja)
        return f"{place}（{'・'.join(parts)}）" if parts else place

    place = (
        dictionary.translate_epicenter(ev.epicenter_name_ja)
        if ev.epicenter_name_ja
        else f"{ev.latitude:.1f}N, {ev.longitude:.1f}E"
    )
    parts = []
    if ev.max_int:
        parts.append(f"Max Shindo {ev.max_int}")
    if ev.depth_km is not None:
        parts.append("Shallow" if ev.depth_km == 0 else f"Depth {int(round(ev.depth_km))}km")
    if dt is not None:
        parts.append(dt.astimezone(JST).strftime("%b %d %H:%M JST"))
    if tsunami_flag and tsunami_en:
        parts.append(f"TSUNAMI: {tsunami_en}")
    return f"{place} ({', '.join(parts)})" if parts else place


def filter_earthquakes(
    events: list[EarthquakeEvent],
    *,
    latitude: float | None = None,
    longitude: float | None = None,
    max_radius_km: float | None = None,
    min_magnitude: float | None = None,
    limit: int | None = None,
    orderby: str = "time",
) -> list[EarthquakeEvent]:
    """Filter and sort cached JMA earthquakes according to USGS FDSN query parameters."""
    matched: list[EarthquakeEvent] = []
    for ev in events:
        if ev.cancelled or ev.magnitude is None:
            continue
        if min_magnitude is not None and ev.magnitude < min_magnitude:
            continue
        if (
            latitude is not None
            and longitude is not None
            and max_radius_km is not None
            and haversine_km(latitude, longitude, ev.latitude, ev.longitude) > max_radius_km
        ):
            continue
        matched.append(ev)

    order = (orderby or "time").strip().lower()
    if order == "time-asc":
        matched.sort(key=lambda e: e.origin_time)
    elif order == "magnitude":
        matched.sort(key=lambda e: (-(e.magnitude or 0.0), e.origin_time))
    elif order == "magnitude-asc":
        matched.sort(key=lambda e: ((e.magnitude or 0.0), e.origin_time))
    else:
        matched.sort(key=lambda e: e.origin_time, reverse=True)

    if limit is not None and limit >= 0:
        matched = matched[:limit]
    return matched


def translate_earthquakes_to_quakeml(
    events: list[EarthquakeEvent],
    *,
    latitude: float | None = None,
    longitude: float | None = None,
    max_radius_km: float | None = None,
    min_magnitude: float | None = None,
    limit: int | None = None,
    orderby: str = "time",
    dictionary: JMADictionary | None = None,
    language: str = "en",
    public_id: str = "quakeml:jma.go.jp/fdsnws/event/1/query",
    now: datetime | None = None,
) -> tuple[str, int]:
    """Render filtered JMA earthquakes as QuakeML 1.2 XML and return (xml_text, event_count)."""
    ref_now = now or datetime.now(UTC)
    lang = "ja" if language.lower().startswith("ja") else "en"
    dict_obj = dictionary or JMADictionary()

    filtered = filter_earthquakes(
        events,
        latitude=latitude,
        longitude=longitude,
        max_radius_km=max_radius_km,
        min_magnitude=min_magnitude,
        limit=limit,
        orderby=orderby,
    )

    root = ET.Element(_qml("quakeml"), {"xmlns": BED_NS, "xmlns:q": QML_NS})
    params_el = ET.SubElement(root, _bed("eventParameters"), {"publicID": public_id})

    for ev in filtered:
        ev_pub = f"quakeml:jma.go.jp/event/{ev.event_id}"
        origin_pub = f"{ev_pub}#origin"
        mag_pub = f"{ev_pub}#magnitude"

        ev_el = ET.SubElement(params_el, _bed("event"), {"publicID": ev_pub})

        desc_el = ET.SubElement(ev_el, _bed("description"))
        ET.SubElement(desc_el, _bed("type")).text = "earthquake name"
        ET.SubElement(desc_el, _bed("text")).text = _format_event_description(
            ev, dictionary=dict_obj, language=lang
        )

        origin_el = ET.SubElement(ev_el, _bed("origin"), {"publicID": origin_pub})
        dt = _parse_dt(ev.origin_time)
        origin_utc = (
            dt.astimezone(UTC).isoformat().replace("+00:00", "Z")
            if dt is not None
            else ev.origin_time
        )
        time_el = ET.SubElement(origin_el, _bed("time"))
        ET.SubElement(time_el, _bed("value")).text = origin_utc
        lon_el = ET.SubElement(origin_el, _bed("longitude"))
        ET.SubElement(lon_el, _bed("value")).text = f"{ev.longitude:.4f}"
        lat_el = ET.SubElement(origin_el, _bed("latitude"))
        ET.SubElement(lat_el, _bed("value")).text = f"{ev.latitude:.4f}"
        if ev.depth_km is not None:
            depth_el = ET.SubElement(origin_el, _bed("depth"))
            ET.SubElement(depth_el, _bed("value")).text = str(int(round(ev.depth_km * 1000.0)))

        mag_el = ET.SubElement(ev_el, _bed("magnitude"), {"publicID": mag_pub})
        mag_val_el = ET.SubElement(mag_el, _bed("mag"))
        ET.SubElement(mag_val_el, _bed("value")).text = f"{ev.magnitude:.1f}"
        ET.SubElement(mag_el, _bed("type")).text = "Mj"
        ET.SubElement(mag_el, _bed("originID")).text = origin_pub

        ET.SubElement(ev_el, _bed("preferredOriginID")).text = origin_pub
        ET.SubElement(ev_el, _bed("preferredMagnitudeID")).text = mag_pub
        ET.SubElement(ev_el, _bed("type")).text = "earthquake"

        ci = ET.SubElement(ev_el, _bed("creationInfo"))
        ET.SubElement(ci, _bed("agencyID")).text = "JMA"
        rep_dt = _parse_dt(ev.report_datetime)
        ET.SubElement(ci, _bed("creationTime")).text = (
            rep_dt.astimezone(UTC).isoformat().replace("+00:00", "Z")
            if rep_dt is not None
            else ev.report_datetime
        )

    ci_root = ET.SubElement(params_el, _bed("creationInfo"))
    ET.SubElement(ci_root, _bed("creationTime")).text = (
        ref_now.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    )

    xml_text = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")
    return (xml_text, len(filtered))
