"""Translate JMA standing/VFVO50 volcano alerts into USGS HANS getCapElevated JSON schema."""

from __future__ import annotations

from typing import Any

from jma_wx_bridge.geo.dictionary import VOLCANO_CODE_INFO, JMADictionary
from jma_wx_bridge.geo.router import VolcanoCatalog
from jma_wx_bridge.jma.disaster_models import VolcanoAlert


def _usgs_level_mapping(level: int) -> tuple[str, str, str, str]:
    """Map JMA eruption alert level (2..5) to (alert_level, color, cap_severity, cap_urgency)."""
    if level >= 5:
        return ("WARNING", "RED", "Extreme", "Immediate")
    if level == 4:
        return ("WARNING", "RED", "Severe", "Immediate")
    if level == 3:
        return ("WATCH", "ORANGE", "Moderate", "Expected")
    return ("ADVISORY", "YELLOW", "Minor", "Expected")


def translate_volcanoes_to_usgs_hans(
    alerts: list[VolcanoAlert],
    *,
    catalog: VolcanoCatalog,
    dictionary: JMADictionary | None = None,
    language: str = "en",
) -> list[dict[str, Any]]:
    """Convert active elevated JMA volcano alerts into USGS HANS getCapElevated dicts."""
    lang = "ja" if language.lower().startswith("ja") else "en"
    dict_obj = dictionary or JMADictionary()
    output: list[dict[str, Any]] = []

    for alert in alerts:
        if not alert.active or alert.level < 2:
            continue
        meta = catalog.get(code=alert.volcano_code, name_ja=alert.volcano_name_ja)
        if meta is None:
            continue

        alert_level, color_code, cap_severity, cap_urgency = _usgs_level_mapping(alert.level)
        _, default_ja, default_en = VOLCANO_CODE_INFO.get(
            alert.kind_code,
            (alert.level, alert.kind_name_ja, f"Eruption Alert Level {alert.level}"),
        )

        if lang == "ja":
            name_appended = f"{alert.volcano_name_ja} (噴火警戒レベル{alert.level})"
            synopsis = alert.headline_text or alert.kind_name_ja or default_ja
        else:
            name_en = meta.name_en or dict_obj.translate_volcano(alert.volcano_name_ja)
            name_appended = f"{name_en} Volcano (JMA Lv.{alert.level})"
            synopsis = default_en
            if alert.condition:
                synopsis = f"{default_en} (Updated {alert.report_datetime[:10]})"

        notice_id = f"JMA-VOLC-{alert.volcano_code}-{alert.report_datetime}"
        output.append(
            {
                "volcano_name_appended": name_appended,
                "latitude": meta.latitude,
                "longitude": meta.longitude,
                "vnum": f"JMA-{alert.volcano_code}",
                "obs_fullname": "Japan Meteorological Agency",
                "alert_level": alert_level,
                "color_code": color_code,
                "cap_certainty": "Observed",
                "cap_severity": cap_severity,
                "cap_urgency": cap_urgency,
                "is_elevated_cap": True,
                "notice_identifier": notice_id,
                "sent_date_cap": alert.report_datetime,
                "synopsis": synopsis,
                "guid": notice_id,
                "msgType": "Alert",
            }
        )

    return output
