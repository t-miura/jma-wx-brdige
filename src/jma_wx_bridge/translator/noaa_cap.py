"""Translate JMA weather, tornado, river flood, and tsunami alerts into NOAA CAP Atom XML."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from jma_wx_bridge.cache.sqlite import ResolvedAreaWarning
from jma_wx_bridge.geo.dictionary import (
    RIVER_FLOOD_CODE_INFO,
    TSUNAMI_CODE_INFO,
    JMADictionary,
    compact_english_place,
    warning_info_for_code,
)
from jma_wx_bridge.geo.router import AreaMatch
from jma_wx_bridge.jma.disaster_models import RiverFloodAlert, TornadoAlert, TsunamiAreaAlert

JST = ZoneInfo("Asia/Tokyo")
ATOM_NS = "http://www.w3.org/2005/Atom"
CAP_NS = "urn:oasis:names:tc:emergency:cap:1.2"

_LANDSLIDE_CODES: frozenset[str] = frozenset({"09", "29", "39", "49"})


def _atom(tag: str) -> str:
    return tag


def _cap(tag: str) -> str:
    return f"cap:{tag}"


def _parse_jst(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=JST)
        return dt.astimezone(JST)
    except ValueError:
        return None


def _fmt_time_en(raw: str | None) -> str:
    dt = _parse_jst(raw)
    if dt is None:
        return raw or ""
    return dt.strftime("%b %d %H:%M JST")


def _fmt_time_ja(raw: str | None) -> str:
    dt = _parse_jst(raw)
    if dt is None:
        return raw or ""
    return dt.strftime("%m/%d %H:%M JST")


def _fmt_iso_jst(raw: str | None, fallback: datetime) -> str:
    dt = _parse_jst(raw)
    if dt is None:
        return fallback.astimezone(JST).isoformat(timespec="seconds")
    return dt.isoformat(timespec="seconds")


def _format_area_label(area: AreaMatch, *, language: str) -> str:
    if language == "ja":
        if area.office_name and area.office_name != area.name and area.office_name not in area.name:
            return f"{area.office_name} {area.name}"
        return area.name

    sub = compact_english_place(area.name_en or area.name)
    if area.office_name_en:
        office = compact_english_place(area.office_name_en).replace(" Pref", "")
        if office and office.lower() not in sub.lower():
            return f"{sub}, {office}"
    return sub


def _severity_for_level(level: int) -> tuple[str, str, str]:
    """Return (cap:severity, cap:urgency, cap:certainty) for JMA alert level."""
    if level >= 5:
        return ("Extreme", "Immediate", "Observed")
    if level == 4:
        return ("Severe", "Immediate", "Likely")
    if level == 3:
        return ("Moderate", "Expected", "Likely")
    return ("Minor", "Expected", "Likely")


@dataclass(frozen=True, slots=True)
class _CapEntry:
    priority: int
    sort_key: str
    entry_id: str
    title: str
    summary: str
    event: str
    area_desc: str
    category: str
    severity: str
    urgency: str
    certainty: str
    sent_iso: str
    expires_iso: str | None
    author_name: str
    headline: str
    area_code: str
    event_code: str


def _build_entries(
    *,
    area: AreaMatch,
    warnings: list[ResolvedAreaWarning],
    tornado: TornadoAlert | None,
    river_floods: list[RiverFloodAlert],
    tsunamis: list[TsunamiAreaAlert],
    dictionary: JMADictionary,
    min_level: int,
    language: str,
    ref_now: datetime,
) -> list[_CapEntry]:
    entries: list[_CapEntry] = []
    area_label = _format_area_label(area, language=language)

    # 1. Tsunami Warnings / Advisories (highest priority: levels 7, 6, 4).
    for ts in tsunamis:
        if not ts.active or ts.level < min_level:
            continue
        _, default_ja, default_en = TSUNAMI_CODE_INFO.get(
            ts.category_code, (ts.level, ts.category_name_ja, "Tsunami Alert")
        )
        ts_area_label = (
            ts.area_name_ja
            if language == "ja"
            else dictionary.translate_tsunami_area(ts.area_name_ja)
        )
        sent_iso = _fmt_iso_jst(ts.report_datetime, ref_now)
        expires_iso = _fmt_iso_jst(ts.valid_datetime, ref_now) if ts.valid_datetime else None
        height_note = f" (Max {ts.max_height_text})" if ts.max_height_text else ""

        if language == "ja":
            event_name = ts.category_name_ja or default_ja
            height_ja = f"（予想高さ{ts.max_height_text}）" if ts.max_height_text else ""
            title = (
                f"{event_name}{height_ja} {ts_area_label} {_fmt_time_ja(ts.report_datetime)}発表"
            )
            summary = (
                f"* 種別...{event_name}{height_ja}。"
                f" * 対象...{ts_area_label}。"
                f" * 発表...{_fmt_time_ja(ts.report_datetime)}。"
            )
            if ts.headline_text:
                summary += f" * 詳細...{ts.headline_text}"
            author = ts.publishing_office or "気象庁"
        else:
            event_name = default_en or "Tsunami Alert"
            title = (
                f"{event_name}{height_note} for {ts_area_label} "
                f"issued {_fmt_time_en(ts.report_datetime)}"
            )
            summary = (
                f"* WHAT...{event_name}{height_note}."
                f" * WHERE...{ts_area_label}."
                f" * WHEN...Issued {_fmt_time_en(ts.report_datetime)}."
            )
            if ts.first_height_condition:
                summary += f" * STATUS...{ts.first_height_condition}."
            author = dictionary.translate_office(ts.publishing_office)

        sev = "Extreme" if ts.level >= 7 else ("Severe" if ts.level >= 6 else "Moderate")
        urg = "Immediate" if ts.level >= 4 else "Expected"
        entries.append(
            _CapEntry(
                priority=ts.level * 10 + 9,
                sort_key=f"0-{ts.tsunami_area_code}-{ts.category_code}",
                entry_id=f"urn:jma:tsunami:{ts.tsunami_area_code}:{ts.category_code}:{ts.report_datetime}",
                title=title,
                summary=summary,
                event=event_name,
                area_desc=ts_area_label,
                category="Geo",
                severity=sev,
                urgency=urg,
                certainty="Observed",
                sent_iso=sent_iso,
                expires_iso=expires_iso,
                author_name=author,
                headline=title,
                area_code=ts.tsunami_area_code,
                event_code=f"VTSE41-{ts.category_code}",
            )
        )

    # 2. Designated River Flood Forecasts (VXKO*, levels 2..5).
    for rf in river_floods:
        if not rf.active or rf.level < min_level:
            continue
        _, default_ja, default_en = RIVER_FLOOD_CODE_INFO.get(
            rf.kind_code, (rf.level, rf.kind_name_ja, "River Flood Warning")
        )
        sent_iso = _fmt_iso_jst(rf.report_datetime, ref_now)
        sev, urg, cert = _severity_for_level(rf.level)

        if language == "ja":
            river_label = rf.river_name_ja
            event_name = rf.kind_name_ja or default_ja
            title = f"{river_label} {event_name} {_fmt_time_ja(rf.report_datetime)}発表"
            summary = (
                f"* 種別...{event_name} (Lv.{rf.level})。"
                f" * 河川...{river_label}。"
                f" * 発表...{_fmt_time_ja(rf.report_datetime)}。"
            )
            if rf.headline_text:
                summary += f" * 詳細...{rf.headline_text}"
            author = rf.publishing_office or "気象庁"
        else:
            river_label = dictionary.translate_river(rf.river_name_ja)
            event_name = default_en
            title = (
                f"{event_name} (Lv.{rf.level}) for {river_label} "
                f"issued {_fmt_time_en(rf.report_datetime)}"
            )
            summary = (
                f"* WHAT...{event_name} (Lv.{rf.level})."
                f" * WHERE...{river_label} ({area_label})."
                f" * WHEN...Issued {_fmt_time_en(rf.report_datetime)}."
            )
            if rf.headline_text:
                summary += f" * DETAILS...{rf.headline_text}"
            author = dictionary.translate_office(rf.publishing_office)

        entries.append(
            _CapEntry(
                priority=rf.level * 10 + 7,
                sort_key=f"1-{rf.river_area_code}-{rf.kind_code}",
                entry_id=f"urn:jma:river:{rf.river_area_code}:{rf.kind_code}:{rf.report_datetime}",
                title=title,
                summary=summary,
                event=event_name,
                area_desc=f"{river_label} ({area_label})",
                category="Met",
                severity=sev,
                urgency=urg,
                certainty=cert,
                sent_iso=sent_iso,
                expires_iso=None,
                author_name=author,
                headline=title,
                area_code=rf.river_area_code,
                event_code=f"VXKO-{rf.kind_code}",
            )
        )

    # 3. Tornado Warning Information (VPHW50/VPHW51, priority between Lv.4 and Lv.3).
    if tornado is not None and tornado.active and min_level <= 3:
        sent_iso = _fmt_iso_jst(tornado.report_datetime, ref_now)
        expires_iso = (
            _fmt_iso_jst(tornado.valid_datetime, ref_now) if tornado.valid_datetime else None
        )
        if language == "ja":
            event_name = "竜巻注意情報"
            until_ja = (
                f"（{_fmt_time_ja(tornado.valid_datetime)}まで）" if tornado.valid_datetime else ""
            )
            title = (
                f"{event_name} {area_label} {_fmt_time_ja(tornado.report_datetime)}発表{until_ja}"
            )
            summary = (
                f"* 種別...{event_name}。"
                f" * 対象...{area_label}。"
                f" * 発表...{_fmt_time_ja(tornado.report_datetime)}{until_ja}。"
            )
            if tornado.headline_text:
                summary += f" * 詳細...{tornado.headline_text}"
            author = tornado.publishing_office or "気象庁"
        else:
            event_name = "Tornado Warning Info"
            until_en = (
                f" until {_fmt_time_en(tornado.valid_datetime)}" if tornado.valid_datetime else ""
            )
            title = (
                f"{event_name} issued {_fmt_time_en(tornado.report_datetime)}"
                f"{until_en} for {area_label}"
            )
            summary = (
                f"* WHAT...{event_name} (severe gusts, lightning, hail possible)."
                f" * WHERE...{area_label}."
                f" * WHEN...Issued {_fmt_time_en(tornado.report_datetime)}{until_en}."
            )
            author = dictionary.translate_office(tornado.publishing_office)

        entries.append(
            _CapEntry(
                priority=38,
                sort_key=f"2-{area.class10_code}-tornado",
                entry_id=f"urn:jma:tornado:{area.class10_code}:{tornado.report_datetime}",
                title=title,
                summary=summary,
                event=event_name,
                area_desc=area_label,
                category="Met",
                severity="Severe",
                urgency="Immediate",
                certainty="Observed",
                sent_iso=sent_iso,
                expires_iso=expires_iso,
                author_name=author,
                headline=title,
                area_code=area.class10_code,
                event_code="VPHW51",
            )
        )

    # 4. Weather Warnings & Advisories (VPWW55-61 / VPWW53 / R8, levels 2..5).
    for w in warnings:
        if w.kind.level < min_level:
            continue
        level, canonical_ja, canonical_en = warning_info_for_code(w.kind.code, w.kind.name_ja)
        sent_iso = _fmt_iso_jst(w.report_datetime, ref_now)
        sev, urg, cert = _severity_for_level(level)
        category = "Geo" if w.kind.code in _LANDSLIDE_CODES else "Met"

        if language == "ja":
            event_name = w.kind.name_ja or canonical_ja
            title = f"{event_name} (Lv.{level}) {area_label} {_fmt_time_ja(w.report_datetime)}発表"
            summary = (
                f"* 種別...{event_name} (Lv.{level})。"
                f" * 対象...{area_label}。"
                f" * 発表...{_fmt_time_ja(w.report_datetime)}。"
            )
            if w.headline_text:
                summary += f" * 詳細...{w.headline_text}"
            author = w.publishing_office or "気象庁"
        else:
            event_name = canonical_en
            author = dictionary.translate_office(w.publishing_office)
            title = (
                f"{event_name} (Lv.{level}) issued {_fmt_time_en(w.report_datetime)} by {author}"
            )
            summary = (
                f"* WHAT...{event_name} (Lv.{level})."
                f" * WHERE...{area_label}."
                f" * WHEN...Issued {_fmt_time_en(w.report_datetime)}."
            )
            if w.headline_text:
                summary += f" * DETAILS...{w.headline_text}"

        entries.append(
            _CapEntry(
                priority=level * 10 + 5,
                sort_key=f"3-{w.kind.code}",
                entry_id=f"urn:jma:warning:{area.class10_code}:{w.kind.code}:{w.report_datetime}",
                title=title,
                summary=summary,
                event=event_name,
                area_desc=area_label,
                category=category,
                severity=sev,
                urgency=urg,
                certainty=cert,
                sent_iso=sent_iso,
                expires_iso=None,
                author_name=author,
                headline=title,
                area_code=area.class10_code,
                event_code=f"JMA-{w.kind.code}",
            )
        )

    entries.sort(key=lambda item: (-item.priority, item.sort_key))
    return entries


def translate_alerts_to_noaa_atom(
    *,
    area: AreaMatch,
    warnings: list[ResolvedAreaWarning],
    tornado: TornadoAlert | None = None,
    river_floods: list[RiverFloodAlert] | None = None,
    tsunamis: list[TsunamiAreaAlert] | None = None,
    dictionary: JMADictionary | None = None,
    min_level: int = 2,
    language: str = "en",
    feed_url: str = "",
    now: datetime | None = None,
) -> str:
    """Render active JMA disaster alerts for a location as NOAA-compatible Atom 1.0 / CAP 1.2."""
    ref_now = now or datetime.now(UTC)
    lang = "ja" if language.lower().startswith("ja") else "en"
    dict_obj = dictionary or JMADictionary()

    cap_entries = _build_entries(
        area=area,
        warnings=warnings,
        tornado=tornado,
        river_floods=river_floods or [],
        tsunamis=tsunamis or [],
        dictionary=dict_obj,
        min_level=min_level,
        language=lang,
        ref_now=ref_now,
    )

    feed = ET.Element(_atom("feed"), {"xmlns": ATOM_NS, "xmlns:cap": CAP_NS})
    ET.SubElement(feed, _atom("id")).text = feed_url or f"urn:jma:alerts:{area.class10_code}"
    ET.SubElement(feed, _atom("generator")).text = "JMA-WX-Bridge CAP Server"
    updated_iso = max(
        (e.sent_iso for e in cap_entries),
        default=ref_now.astimezone(JST).isoformat(timespec="seconds"),
    )
    ET.SubElement(feed, _atom("updated")).text = updated_iso
    author_el = ET.SubElement(feed, _atom("author"))
    ET.SubElement(author_el, _atom("name")).text = "Japan Meteorological Agency (JMA)"
    area_label = _format_area_label(area, language=lang)
    ET.SubElement(feed, _atom("title")).text = (
        f"{area_label}の発表中警報・注意報"
        if lang == "ja"
        else f"Current warnings and advisories for {area_label}"
    )
    if feed_url:
        ET.SubElement(feed, _atom("link"), {"rel": "self", "href": feed_url})

    for item in cap_entries:
        entry = ET.SubElement(feed, _atom("entry"))
        ET.SubElement(entry, _atom("id")).text = item.entry_id
        ET.SubElement(entry, _atom("updated")).text = item.sent_iso
        ET.SubElement(entry, _atom("published")).text = item.sent_iso
        e_author = ET.SubElement(entry, _atom("author"))
        ET.SubElement(e_author, _atom("name")).text = item.author_name
        ET.SubElement(entry, _atom("title")).text = item.title
        ET.SubElement(entry, _atom("summary")).text = item.summary

        ET.SubElement(entry, _cap("event")).text = item.event
        ET.SubElement(entry, _cap("sent")).text = item.sent_iso
        ET.SubElement(entry, _cap("effective")).text = item.sent_iso
        ET.SubElement(entry, _cap("onset")).text = item.sent_iso
        if item.expires_iso:
            ET.SubElement(entry, _cap("expires")).text = item.expires_iso
        ET.SubElement(entry, _cap("status")).text = "Actual"
        ET.SubElement(entry, _cap("msgType")).text = "Alert"
        ET.SubElement(entry, _cap("category")).text = item.category
        ET.SubElement(entry, _cap("urgency")).text = item.urgency
        ET.SubElement(entry, _cap("severity")).text = item.severity
        ET.SubElement(entry, _cap("certainty")).text = item.certainty
        ET.SubElement(entry, _cap("areaDesc")).text = item.area_desc
        ET.SubElement(entry, _cap("scope")).text = "Public"
        ET.SubElement(entry, _cap("language")).text = "ja-JP" if lang == "ja" else "en-US"

        geocode = ET.SubElement(entry, _cap("geocode"))
        ET.SubElement(geocode, _atom("valueName")).text = "JMA"
        ET.SubElement(geocode, _atom("value")).text = item.area_code

        param = ET.SubElement(entry, _cap("parameter"))
        ET.SubElement(param, _atom("valueName")).text = "NWSheadline"
        ET.SubElement(param, _atom("value")).text = item.headline

        ev_code = ET.SubElement(entry, _cap("eventCode"))
        ET.SubElement(ev_code, _atom("valueName")).text = "JMA"
        ET.SubElement(ev_code, _atom("value")).text = item.event_code

    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(feed, encoding="unicode")
