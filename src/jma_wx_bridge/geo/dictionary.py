"""Official JMA JA->EN multilingual dictionary and disaster code lookup tables."""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path
from typing import Any

# Weather warning codes (covering both legacy VPWW53 and May 2026 R8 VPWW55-61).
# Maps 2-digit code -> (alert_level 2..5, Japanese name, English name).
# Note: Level 5 uses JMA's official "Emergency Warning" (never "Special Warning")
# to avoid meshing-around's `"special" in title.lower()` title-replacement trap.
WARNING_CODE_INFO: dict[str, tuple[int, str, str]] = {
    # Level 5: Emergency Warnings (特別警報)
    "32": (5, "暴風雪特別警報", "Blizzard Emergency Warning"),
    "33": (5, "大雨特別警報", "Heavy Rain Emergency Warning"),
    "35": (5, "暴風特別警報", "Storm Emergency Warning"),
    "36": (5, "大雪特別警報", "Heavy Snow Emergency Warning"),
    "37": (5, "波浪特別警報", "High Wave Emergency Warning"),
    "38": (5, "高潮特別警報", "Storm Surge Emergency Warning"),
    "39": (5, "土砂災害特別警報", "Landslide Emergency Warning"),
    # Level 4: Urgent Warnings (危険警報, May 2026 R8 framework)
    "43": (4, "大雨危険警報", "Heavy Rain Urgent Warning"),
    "48": (4, "高潮危険警報", "Storm Surge Urgent Warning"),
    "49": (4, "土砂災害危険警報", "Landslide Urgent Warning"),
    # Level 3: Warnings (警報)
    "02": (3, "暴風雪警報", "Blizzard Warning"),
    "03": (3, "大雨警報", "Heavy Rain Warning"),
    "04": (3, "洪水警報", "Flood Warning"),
    "05": (3, "暴風警報", "Storm Warning"),
    "06": (3, "大雪警報", "Heavy Snow Warning"),
    "07": (3, "波浪警報", "High Wave Warning"),
    "08": (3, "高潮警報", "Storm Surge Warning"),
    "09": (3, "土砂災害警報", "Landslide Warning"),
    # Level 2: Advisories (注意報)
    "10": (2, "大雨注意報", "Heavy Rain Advisory"),
    "12": (2, "大雪注意報", "Heavy Snow Advisory"),
    "13": (2, "風雪注意報", "Snow and Wind Advisory"),
    "14": (2, "雷注意報", "Thunderstorm Advisory"),
    "15": (2, "強風注意報", "Strong Wind Advisory"),
    "16": (2, "波浪注意報", "High Wave Advisory"),
    "17": (2, "融雪注意報", "Snowmelt Advisory"),
    "18": (2, "洪水注意報", "Flood Advisory"),
    "19": (2, "高潮注意報", "Storm Surge Advisory"),
    "20": (2, "濃霧注意報", "Dense Fog Advisory"),
    "21": (2, "乾燥注意報", "Dry Air Advisory"),
    "22": (2, "なだれ注意報", "Avalanche Advisory"),
    "23": (2, "低温注意報", "Low Temp Advisory"),
    "24": (2, "霜注意報", "Frost Advisory"),
    "25": (2, "着氷注意報", "Ice Accretion Advisory"),
    "26": (2, "着雪注意報", "Wet Snow Advisory"),
    "27": (2, "その他の注意報", "Weather Advisory"),
    "29": (2, "土砂災害注意報", "Landslide Advisory"),
}

# Tsunami VTSE41 kind codes -> (alert_level 0..7, Japanese name, English name).
# Levels 6-7 outrank Level 5 weather emergency warnings in CAP sorting.
TSUNAMI_CODE_INFO: dict[str, tuple[int, str, str]] = {
    "52": (7, "大津波警報", "Major Tsunami Warning"),
    "53": (7, "大津波警報", "Major Tsunami Warning"),
    "51": (6, "津波警報", "Tsunami Warning"),
    "62": (4, "津波注意報", "Tsunami Advisory"),
    "71": (1, "津波予報（若干の海面変動）", "Tsunami Forecast (Slight Sea Level Change)"),
    "72": (1, "津波予報（若干の海面変動）", "Tsunami Forecast (Slight Sea Level Change)"),
    "73": (1, "津波予報（若干の海面変動）", "Tsunami Forecast (Slight Sea Level Change)"),
    "00": (0, "津波なし", "No Tsunami"),
    "50": (0, "津波警報解除", "Tsunami Warning Lifted"),
    "60": (0, "津波注意報解除", "Tsunami Advisory Lifted"),
}

# Designated River Flood Forecast VXKO* codes (R8 2026+ and legacy compatible).
# Maps 2-digit code -> (alert_level 0..5, Japanese name, English name).
RIVER_FLOOD_CODE_INFO: dict[str, tuple[int, str, str]] = {
    "51": (5, "レベル５氾濫特別警報", "River Flood Emergency Warning"),
    "53": (5, "レベル５氾濫特別警報", "River Flood Emergency Warning"),
    "40": (4, "レベル４氾濫危険警報", "River Flood Urgent Warning"),
    "41": (4, "レベル４氾濫危険警報", "River Flood Urgent Warning"),
    "30": (3, "レベル３氾濫警報", "River Flood Warning"),
    "31": (3, "レベル３氾濫警報", "River Flood Warning"),
    "20": (2, "レベル２氾濫注意報", "River Flood Advisory"),
    "21": (2, "レベル２氾濫注意報", "River Flood Advisory"),
    "22": (2, "レベル２氾濫注意報", "River Flood Advisory"),
    "10": (0, "レベル２氾濫注意報解除", "River Flood Advisory Lifted"),
}

# Volcano VFVO50 / bosai warning.json codes -> (level 1..5, Japanese desc, English desc).
VOLCANO_CODE_INFO: dict[str, tuple[int, str, str]] = {
    "11": (1, "活火山であることに留意", "Level 1: Potential for increased activity"),
    "12": (2, "火口周辺規制", "Level 2: Do not approach the crater"),
    "13": (3, "入山規制", "Level 3: Do not approach the volcano"),
    "14": (4, "高齢者等避難", "Level 4: Evacuate elderly and vulnerable"),
    "15": (5, "避難", "Level 5: Evacuate"),
    "21": (2, "火口周辺危険", "Crater area warning: Do not approach the crater"),
    "22": (2, "火口周辺危険", "Crater area warning: Do not approach the crater"),
    "23": (3, "山麓警戒", "Volcano warning: Do not approach the volcano"),
    "24": (4, "居住地域厳重警戒", "Volcano warning: Prepare to evacuate"),
    "25": (1, "平常", "Normal volcanic activity"),
    "31": (2, "周辺海域警戒", "Marine volcano warning: Caution in surrounding waters"),
    "33": (1, "平常", "Normal marine volcanic activity"),
    "35": (2, "周辺海域警戒", "Marine volcano warning: Caution in surrounding waters"),
    "36": (2, "周辺海域警戒", "Marine volcano warning: Caution in surrounding waters"),
    "41": (5, "噴火警報（避難等）", "Volcano warning: Evacuate"),
    "42": (3, "噴火警報（入山規制等）", "Volcano warning: Do not approach the volcano"),
    "43": (3, "火口周辺警報（入山規制等）", "Crater area warning: Do not approach"),
    "44": (2, "噴火警報（周辺海域）", "Marine volcano warning: Caution in surrounding waters"),
    "45": (1, "平常", "Normal volcanic activity"),
    "46": (5, "噴火警報（居住地域厳重警戒）", "Volcano warning: Evacuate residential areas"),
    "47": (4, "噴火警報（山麓厳重警戒）", "Volcano warning: Prepare to evacuate"),
}

# JMA fixed earthquake ForecastComment codes for tsunami status.
TSUNAMI_COMMENT_STATUS: dict[str, tuple[bool, str, str]] = {
    # code -> (has_tsunami_threat, en_tag, ja_tag)
    "0211": (True, "Tsunami Warning/Advisory in effect", "津波警報・注意報発表中"),
    "0212": (False, "Slight sea level change possible", "若干の海面変動"),
    "0213": (True, "Tsunami possible near epicenter", "津波のおそれあり"),
    "0214": (True, "Tsunami possible", "津波のおそれあり"),
    "0215": (False, "No tsunami threat", "津波の心配なし"),
    "0216": (False, "No tsunami threat in Japan", "日本への津波なし"),
    "0217": (True, "Checking tsunami threat", "津波の有無を調査中"),
}

_DIRECTION_SHORT_RE: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bNorthwestern\b", re.I), "NW"),
    (re.compile(r"\bNortheastern\b", re.I), "NE"),
    (re.compile(r"\bSouthwestern\b", re.I), "SW"),
    (re.compile(r"\bSoutheastern\b", re.I), "SE"),
    (re.compile(r"\bNorthwest\b", re.I), "NW"),
    (re.compile(r"\bNortheast\b", re.I), "NE"),
    (re.compile(r"\bSouthwest\b", re.I), "SW"),
    (re.compile(r"\bSoutheast\b", re.I), "SE"),
    (re.compile(r"\bNorthern\b", re.I), "N."),
    (re.compile(r"\bSouthern\b", re.I), "S."),
    (re.compile(r"\bEastern\b", re.I), "E."),
    (re.compile(r"\bWestern\b", re.I), "W."),
    (re.compile(r"\bPrefecture\b"), "Pref"),
    (re.compile(r"\s{2,}"), " "),
]


def compact_english_place(name: str) -> str:
    """Make English place names LoRa-compact and immune to meshing-around's abbreviate_noaa."""
    text = name.strip()
    for pattern, repl in _DIRECTION_SHORT_RE:
        text = pattern.sub(repl, text)
    return text.strip()


def warning_info_for_code(code: str, fallback_ja: str = "") -> tuple[int, str, str]:
    """Resolve a 2-digit JMA weather warning code to (level, ja_name, en_name)."""
    norm = code.strip().zfill(2)
    if norm in WARNING_CODE_INFO:
        return WARNING_CODE_INFO[norm]
    if "特別警報" in fallback_ja:
        return (5, fallback_ja or f"特別警報({norm})", f"Weather Emergency Warning ({norm})")
    if "危険警報" in fallback_ja:
        return (4, fallback_ja or f"危険警報({norm})", f"Weather Urgent Warning ({norm})")
    if "警報" in fallback_ja and "注意報" not in fallback_ja:
        return (3, fallback_ja or f"警報({norm})", f"Weather Warning ({norm})")
    return (2, fallback_ja or f"注意報({norm})", f"Weather Advisory ({norm})")


class JMADictionary:
    """Categorized JA->EN translator backed by JMA's official multilingual xlsx export."""

    def __init__(self, buckets: dict[str, dict[str, str]] | None = None) -> None:
        raw = buckets or {}
        self._epicenters: dict[str, str] = dict(raw.get("epicenters") or {})
        self._tsunami_areas: dict[str, str] = dict(raw.get("tsunami_areas") or {})
        self._rivers: dict[str, str] = dict(raw.get("rivers") or {})
        self._volcanoes: dict[str, str] = dict(raw.get("volcanoes") or {})
        self._warnings: dict[str, str] = dict(raw.get("warnings") or {})
        self._areas: dict[str, str] = dict(raw.get("areas") or {})
        self._common: dict[str, str] = dict(raw.get("common") or {})

    @property
    def entry_count(self) -> int:
        return (
            len(self._epicenters)
            + len(self._tsunami_areas)
            + len(self._rivers)
            + len(self._volcanoes)
            + len(self._warnings)
            + len(self._areas)
            + len(self._common)
        )

    @classmethod
    def from_file(cls, path: Path | None = None) -> JMADictionary:
        """Load dictionary JSON if available, else return empty dictionary with built-ins."""
        try:
            if path is not None:
                if not path.exists():
                    return cls()
                data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
                return cls(data)
            resource = resources.files("jma_wx_bridge.geo.data").joinpath("jma_dictionary_en.json")
            return cls(json.loads(resource.read_text(encoding="utf-8")))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return cls()

    def translate_epicenter(self, name_ja: str, *, compact: bool = True) -> str:
        en = self._epicenters.get(name_ja) or self._areas.get(name_ja) or name_ja
        return compact_english_place(en) if compact and en != name_ja else en

    def translate_tsunami_area(self, name_ja: str, *, compact: bool = True) -> str:
        en = self._tsunami_areas.get(name_ja) or self._areas.get(name_ja) or name_ja
        return compact_english_place(en) if compact and en != name_ja else en

    def translate_river(self, name_ja: str) -> str:
        if name_ja in self._rivers:
            return self._rivers[name_ja]
        # JMA river forecast zones sometimes append 水系 / 上流 / 下流; try base stem lookup.
        for suffix in ("上流", "中流", "下流", "水系"):
            if name_ja.endswith(suffix):
                base = name_ja[: -len(suffix)]
                if base in self._rivers:
                    return self._rivers[base]
        return name_ja

    def translate_volcano(self, name_ja: str) -> str:
        return self._volcanoes.get(name_ja) or name_ja

    def translate_area(self, name_ja: str, *, compact: bool = True) -> str:
        en = self._areas.get(name_ja) or self._common.get(name_ja) or name_ja
        return compact_english_place(en) if compact and en != name_ja else en

    def translate_office(self, office_ja: str | None) -> str:
        if not office_ja:
            return "JMA"
        cleaned = office_ja.strip()
        if cleaned == "気象庁":
            return "JMA"
        if cleaned in self._common:
            return self._common[cleaned]
        if cleaned in self._areas:
            return f"{compact_english_place(self._areas[cleaned])} JMA"
        # Common meteorological observatory patterns: e.g. "長崎地方気象台" -> "Nagasaki JMA"
        for suffix in ("管区気象台", "地方気象台", "海洋気象台", "気象台"):
            if cleaned.endswith(suffix):
                stem = cleaned[: -len(suffix)]
                for cand in (stem, f"{stem}県", f"{stem}府", f"{stem}都", f"{stem}道"):
                    if cand in self._areas:
                        en = compact_english_place(self._areas[cand]).replace(" Pref", "")
                        return f"{en} JMA"
        return "JMA"
