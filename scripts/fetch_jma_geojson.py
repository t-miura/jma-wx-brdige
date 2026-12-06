"""Fetch official JMA static assets (GeoJSON, tsunami zones, volcanoes, EN dictionary)."""

from __future__ import annotations

import io
import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import httpx

AREA_URL = "https://www.jma.go.jp/bosai/common/const/area.json"
CLASS10S_GEOJSON_URL = "https://www.jma.go.jp/bosai/common/const/geojson/class10s.json"
TSUNAMI_GEOJSON_URL = "https://www.jma.go.jp/bosai/common/const/geojson/tsunami.json"
VOLCANO_LIST_URL = "https://www.jma.go.jp/bosai/volcano/const/volcano_list.json"
MULTILINGUAL_XLSX_URL = "https://www.data.jma.go.jp/developer/jma_multilingual.xlsx"

DATA_DIR = Path(__file__).resolve().parent.parent / "src" / "jma_wx_bridge" / "geo" / "data"
DEFAULT_OUTPUT = DATA_DIR / "jma_areas.geojson"
DEFAULT_TSUNAMI_OUTPUT = DATA_DIR / "jma_tsunami_areas.geojson"
DEFAULT_VOLCANO_OUTPUT = DATA_DIR / "jma_volcanoes.json"
DEFAULT_DICTIONARY_OUTPUT = DATA_DIR / "jma_dictionary_en.json"

_XLSX_MAIN_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_DICT_CATEGORY_MAP: dict[str, str] = {
    "震央地名": "epicenters",
    "津波予報区": "tsunami_areas",
    "指定河川洪水予報（予報区域）": "rivers",
    "火山名": "volcanoes",
    "特別警報・警報・注意報": "warnings",
    "津波警報・注意報": "warnings",
    "指定河川洪水予報": "warnings",
    "竜巻注意情報": "warnings",
    "土砂災害警戒情報": "warnings",
    "噴火警報": "warnings",
    "一次細分区域": "areas",
    "府県予報区等": "areas",
    "都道府県": "areas",
    "共通": "common",
}


def build_jma_geojson(output_path: Path = DEFAULT_OUTPUT) -> int:
    """Download JMA area metadata + Class10s polygons and write normalized GeoJSON."""
    with httpx.Client(timeout=20.0) as client:
        area_resp = client.get(AREA_URL)
        area_resp.raise_for_status()
        area_data = area_resp.json()

        geo_resp = client.get(CLASS10S_GEOJSON_URL)
        geo_resp.raise_for_status()
        geo_data = geo_resp.json()

    class10_meta: dict[str, dict[str, str]] = area_data.get("class10s", {})
    office_meta: dict[str, dict[str, str]] = area_data.get("offices", {})
    normalized_features = []

    for feat in geo_data.get("features", []):
        props = feat.get("properties") or {}
        geom = feat.get("geometry")
        code = str(props.get("code") or "")
        if not code or not geom:
            continue

        meta = class10_meta.get(code, {})
        office_code = str(meta.get("parent") or f"{code[:4]}00")
        office_info = office_meta.get(office_code, {})
        name = str(meta.get("name") or props.get("name") or code)
        name_en = meta.get("enName") or props.get("enName")
        office_name = office_info.get("name")
        office_name_en = office_info.get("enName")

        normalized_features.append(
            {
                "type": "Feature",
                "properties": {
                    "office_code": office_code,
                    "class10_code": code,
                    "name": name,
                    "name_en": name_en,
                    "office_name": office_name,
                    "office_name_en": office_name_en,
                },
                "geometry": geom,
            }
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output = {"type": "FeatureCollection", "features": normalized_features}
    output_path.write_text(json.dumps(output, ensure_ascii=False), encoding="utf-8")
    return len(normalized_features)


def build_jma_tsunami_geojson(output_path: Path = DEFAULT_TSUNAMI_OUTPUT) -> int:
    """Download JMA Tsunami Forecast Region coastlines GeoJSON."""
    with httpx.Client(timeout=20.0) as client:
        resp = client.get(TSUNAMI_GEOJSON_URL)
        resp.raise_for_status()
        geo_data = resp.json()

    features = [
        f for f in geo_data.get("features", []) if f.get("geometry") and f.get("properties")
    ]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output = {"type": "FeatureCollection", "features": features}
    output_path.write_text(json.dumps(output, ensure_ascii=False), encoding="utf-8")
    return len(features)


def build_jma_volcanoes(output_path: Path = DEFAULT_VOLCANO_OUTPUT) -> int:
    """Download JMA active volcano catalog (codes, coordinates, JA/EN names)."""
    with httpx.Client(timeout=20.0) as client:
        resp = client.get(VOLCANO_LIST_URL)
        resp.raise_for_status()
        raw_list = resp.json()

    catalog: dict[str, dict[str, object]] = {}
    for entry in raw_list:
        code = str(entry.get("code") or "").strip()
        latlon = entry.get("latlon")
        if not code or not isinstance(latlon, list) or len(latlon) < 2:
            continue
        try:
            lat = float(latlon[0])
            lon = float(latlon[1])
        except (TypeError, ValueError):
            continue
        name_ja = str(entry.get("name_jp") or code).strip()
        name_en = str(entry.get("name_en") or name_ja).strip()
        catalog[code] = {
            "code": code,
            "name_ja": name_ja,
            "name_en": name_en,
            "latitude": lat,
            "longitude": lon,
        }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(catalog)


def parse_multilingual_xlsx_bytes(xlsx_bytes: bytes) -> dict[str, dict[str, str]]:
    """Extract categorized JA->EN translations from JMA's official jma_multilingual.xlsx."""
    result: dict[str, dict[str, str]] = {
        "epicenters": {},
        "tsunami_areas": {},
        "rivers": {},
        "volcanoes": {},
        "warnings": {},
        "areas": {},
        "common": {},
    }

    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
        strings: list[str] = []
        for si in ss_root.findall(f"{_XLSX_MAIN_NS}si"):
            parts: list[str] = []
            for child in si:
                if child.tag == f"{_XLSX_MAIN_NS}t":
                    parts.append(child.text or "")
                elif child.tag == f"{_XLSX_MAIN_NS}r":
                    t_elem = child.find(f"{_XLSX_MAIN_NS}t")
                    if t_elem is not None and t_elem.text:
                        parts.append(t_elem.text)
                # Intentionally ignore <rPh> phonetic furigana runs.
            strings.append("".join(parts).strip())

        sheet_name = "xl/worksheets/sheet2.xml"
        if sheet_name not in zf.namelist():
            sheet_name = "xl/worksheets/sheet1.xml"
        sh_root = ET.fromstring(zf.read(sheet_name))

        for row in sh_root.iter(f"{_XLSX_MAIN_NS}row"):
            vals: dict[str, str] = {}
            for cell in row:
                ref = cell.attrib.get("r", "")
                col = "".join(ch for ch in ref if ch.isalpha())
                if col not in {"C", "D", "E"}:
                    continue
                v_elem = cell.find(f"{_XLSX_MAIN_NS}v")
                if v_elem is None or v_elem.text is None:
                    continue
                if cell.attrib.get("t") == "s":
                    idx = int(v_elem.text)
                    vals[col] = strings[idx] if 0 <= idx < len(strings) else ""
                else:
                    vals[col] = v_elem.text.strip()

            category_raw = vals.get("C", "")
            ja = vals.get("D", "").strip()
            en = vals.get("E", "").strip()
            bucket = _DICT_CATEGORY_MAP.get(category_raw)
            if bucket and ja and en and ja != "日本語":
                result[bucket].setdefault(ja, en)

    return result


def build_jma_dictionary_en(output_path: Path = DEFAULT_DICTIONARY_OUTPUT) -> int:
    """Download JMA's official multilingual xlsx and build a compact JA->EN JSON dictionary."""
    with httpx.Client(timeout=30.0) as client:
        resp = client.get(MULTILINGUAL_XLSX_URL)
        resp.raise_for_status()
        parsed = parse_multilingual_xlsx_bytes(resp.content)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
    return sum(len(v) for v in parsed.values())


def fetch_all_assets() -> dict[str, int]:
    """Download all JMA static datasets needed for forecasts and disaster alerts."""
    return {
        "class10_areas": build_jma_geojson(),
        "tsunami_areas": build_jma_tsunami_geojson(),
        "volcanoes": build_jma_volcanoes(),
        "dictionary_entries": build_jma_dictionary_en(),
    }


if __name__ == "__main__":
    counts = fetch_all_assets()
    print(f"Wrote {counts['class10_areas']} JMA Class10s features to {DEFAULT_OUTPUT}")
    print(f"Wrote {counts['tsunami_areas']} JMA Tsunami features to {DEFAULT_TSUNAMI_OUTPUT}")
    print(f"Wrote {counts['volcanoes']} JMA Volcano entries to {DEFAULT_VOLCANO_OUTPUT}")
    print(
        f"Wrote {counts['dictionary_entries']} JMA EN dict entries to {DEFAULT_DICTIONARY_OUTPUT}"
    )
