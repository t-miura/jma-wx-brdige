"""Point-in-polygon geofencing, JMA area/tsunami code lookup, and volcano catalog."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

# Coarse bounding box covering Japan including Okinawa/Yonaguni and Ogasawara/Minamitorishima.
JAPAN_MIN_LAT = 20.0
JAPAN_MAX_LAT = 46.0
JAPAN_MIN_LON = 122.0
JAPAN_MAX_LON = 154.5

EARTH_RADIUS_KM = 6371.0

Ring = list[tuple[float, float]]
PolygonRings = list[Ring]
LinePoints = list[tuple[float, float]]


@dataclass(frozen=True, slots=True)
class AreaMatch:
    """Resolved JMA forecast/warning area for a coordinate pair."""

    office_code: str
    class10_code: str
    name: str
    name_en: str | None = None
    office_name: str | None = None
    office_name_en: str | None = None


@dataclass(frozen=True, slots=True)
class _AreaFeature:
    """Internal indexed GeoJSON feature with precomputed bounding box."""

    match: AreaMatch
    bbox: tuple[float, float, float, float]  # (min_lon, min_lat, max_lon, max_lat)
    polygons: list[PolygonRings]


@dataclass(frozen=True, slots=True)
class _TsunamiFeature:
    """Internal indexed JMA tsunami coastline feature."""

    code: str
    bbox: tuple[float, float, float, float]
    lines: list[LinePoints]


@dataclass(frozen=True, slots=True)
class VolcanoEntry:
    """Static metadata for a JMA monitored volcano."""

    code: str
    name_ja: str
    name_en: str
    latitude: float
    longitude: float


def is_in_japan_bbox(lat: float, lon: float) -> bool:
    """Return True if (lat, lon) falls inside Japan's coarse outer bounding box."""
    return JAPAN_MIN_LAT <= lat <= JAPAN_MAX_LAT and JAPAN_MIN_LON <= lon <= JAPAN_MAX_LON


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometers between two WGS84 lat/lon points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def _point_to_segment_km(
    lat: float,
    lon: float,
    a_lon: float,
    a_lat: float,
    b_lon: float,
    b_lat: float,
) -> float:
    """Approximate shortest distance in km from (lat, lon) to segment A->B via local projection."""
    cos_lat = math.cos(math.radians(lat))
    km_per_lat = 111.32
    km_per_lon = 111.32 * max(0.1, cos_lat)

    ax = (a_lon - lon) * km_per_lon
    ay = (a_lat - lat) * km_per_lat
    bx = (b_lon - lon) * km_per_lon
    by = (b_lat - lat) * km_per_lat

    dx = bx - ax
    dy = by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-12:
        return math.hypot(ax, ay)

    t = max(0.0, min(1.0, -(ax * dx + ay * dy) / seg_len_sq))
    cx = ax + t * dx
    cy = ay + t * dy
    return math.hypot(cx, cy)


def _point_in_ring(lon: float, lat: float, ring: Ring) -> bool:
    """Ray-casting even-odd check for a single closed or unclosed coordinate ring."""
    inside = False
    n = len(ring)
    if n < 3:
        return False

    j = n - 1
    for i in range(n):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat):
            intersect_x = (xj - xi) * (lat - yi) / (yj - yi) + xi
            if lon < intersect_x:
                inside = not inside
        j = i
    return inside


def _point_in_polygon(lon: float, lat: float, rings: PolygonRings) -> bool:
    """Return True if (lon, lat) is inside the outer ring and outside any interior holes."""
    if not rings or not _point_in_ring(lon, lat, rings[0]):
        return False
    return not any(_point_in_ring(lon, lat, hole) for hole in rings[1:])


def _normalize_ring(raw_ring: list[list[float]]) -> Ring:
    return [(float(pt[0]), float(pt[1])) for pt in raw_ring]


def _extract_polygons(geometry: dict[str, Any]) -> list[PolygonRings]:
    gtype = geometry.get("type")
    coords = geometry.get("coordinates") or []
    if gtype == "Polygon":
        return [[_normalize_ring(ring) for ring in coords]]
    if gtype == "MultiPolygon":
        return [[_normalize_ring(ring) for ring in poly] for poly in coords]
    return []


def _extract_lines(geometry: dict[str, Any]) -> list[LinePoints]:
    gtype = geometry.get("type")
    coords = geometry.get("coordinates") or []
    if gtype == "LineString":
        return [_normalize_ring(coords)]
    if gtype == "MultiLineString":
        return [_normalize_ring(line) for line in coords if line]
    return []


def _compute_bbox(polygons: list[PolygonRings]) -> tuple[float, float, float, float]:
    lons = [pt[0] for poly in polygons for ring in poly for pt in ring]
    lats = [pt[1] for poly in polygons for ring in poly for pt in ring]
    return (min(lons), min(lats), max(lons), max(lats))


def _compute_lines_bbox(lines: list[LinePoints]) -> tuple[float, float, float, float]:
    lons = [pt[0] for line in lines for pt in line]
    lats = [pt[1] for line in lines for pt in line]
    return (min(lons), min(lats), max(lons), max(lats))


class GeoRouter:
    """Maps (lat, lon) coordinates to JMA forecast areas using local GeoJSON polygons."""

    def __init__(self, features: list[_AreaFeature]) -> None:
        self._features = features

    @property
    def area_count(self) -> int:
        """Number of loaded JMA area features."""
        return len(self._features)

    @property
    def office_codes(self) -> list[str]:
        """Sorted list of unique JMA 6-digit Office codes present in loaded features."""
        return sorted({f.match.office_code for f in self._features})

    @classmethod
    def from_geojson_data(cls, data: dict[str, Any]) -> GeoRouter:
        """Build a GeoRouter from a parsed GeoJSON FeatureCollection dict."""
        features: list[_AreaFeature] = []
        for raw in data.get("features", []):
            props = raw.get("properties") or {}
            geom = raw.get("geometry") or {}
            polygons = _extract_polygons(geom)
            if not polygons:
                continue

            office_code = str(props.get("office_code") or props.get("parent") or "")
            class10_code = str(props.get("class10_code") or props.get("code") or office_code)
            name = str(props.get("name") or class10_code)
            name_en = props.get("name_en")
            office_name = props.get("office_name")
            office_name_en = props.get("office_name_en")

            if not office_code:
                continue

            features.append(
                _AreaFeature(
                    match=AreaMatch(
                        office_code=office_code,
                        class10_code=class10_code,
                        name=name,
                        name_en=str(name_en) if name_en is not None else None,
                        office_name=str(office_name) if office_name is not None else None,
                        office_name_en=str(office_name_en) if office_name_en is not None else None,
                    ),
                    bbox=_compute_bbox(polygons),
                    polygons=polygons,
                )
            )
        return cls(features)

    @classmethod
    def from_file(cls, path: Path | None = None) -> GeoRouter:
        """Load GeoRouter from a GeoJSON file path, or the local fetched dataset."""
        if path is not None:
            if not path.exists():
                raise FileNotFoundError(f"GeoJSON file not found: {path}")
            raw_text = path.read_text(encoding="utf-8")
        else:
            resource = resources.files("jma_wx_bridge.geo.data").joinpath("jma_areas.geojson")
            try:
                raw_text = resource.read_text(encoding="utf-8")
            except FileNotFoundError as exc:
                raise FileNotFoundError(
                    "JMA area GeoJSON not found. Run 'uv run python scripts/fetch_jma_geojson.py' "
                    "or set JMA_WX_GEOJSON_PATH."
                ) from exc
        return cls.from_geojson_data(json.loads(raw_text))

    def resolve(
        self,
        lat: float,
        lon: float,
        *,
        coastal_tolerance_deg: float = 0.5,
    ) -> AreaMatch | None:
        """Resolve (lat, lon) to a JMA AreaMatch, or None if outside Japan / unmapped."""
        if not is_in_japan_bbox(lat, lon):
            return None

        for feat in self._features:
            min_lon, min_lat, max_lon, max_lat = feat.bbox
            if not (min_lon <= lon <= max_lon and min_lat <= lat <= max_lat):
                continue
            for poly in feat.polygons:
                if _point_in_polygon(lon, lat, poly):
                    return feat.match

        # Coastal / small-island fallback: snap to nearest area within coastal_tolerance_deg.
        if coastal_tolerance_deg <= 0:
            return None
        best_dist_sq = coastal_tolerance_deg * coastal_tolerance_deg
        best_match: AreaMatch | None = None
        for feat in self._features:
            min_lon, min_lat, max_lon, max_lat = feat.bbox
            if (
                lon < min_lon - coastal_tolerance_deg
                or lon > max_lon + coastal_tolerance_deg
                or lat < min_lat - coastal_tolerance_deg
                or lat > max_lat + coastal_tolerance_deg
            ):
                continue
            for poly in feat.polygons:
                if not poly:
                    continue
                for vx, vy in poly[0]:
                    dist_sq = (vx - lon) ** 2 + (vy - lat) ** 2
                    if dist_sq <= best_dist_sq:
                        best_dist_sq = dist_sq
                        best_match = feat.match
        return best_match


class TsunamiAreaRouter:
    """Maps (lat, lon) coordinates to nearby JMA 3-digit Tsunami Forecast Region codes."""

    def __init__(self, features: list[_TsunamiFeature] | None = None) -> None:
        self._features = features or []

    @property
    def area_count(self) -> int:
        return len(self._features)

    @classmethod
    def from_geojson_data(cls, data: dict[str, Any]) -> TsunamiAreaRouter:
        features: list[_TsunamiFeature] = []
        for raw in data.get("features", []):
            props = raw.get("properties") or {}
            geom = raw.get("geometry") or {}
            code = str(props.get("code") or "").strip()
            lines = _extract_lines(geom)
            if not code or not lines:
                continue
            features.append(
                _TsunamiFeature(
                    code=code,
                    bbox=_compute_lines_bbox(lines),
                    lines=lines,
                )
            )
        return cls(features)

    @classmethod
    def from_file(cls, path: Path | None = None) -> TsunamiAreaRouter:
        """Load tsunami regions from file if present; otherwise return empty router."""
        try:
            if path is not None:
                if not path.exists():
                    return cls()
                raw_text = path.read_text(encoding="utf-8")
            else:
                resource = resources.files("jma_wx_bridge.geo.data").joinpath(
                    "jma_tsunami_areas.geojson"
                )
                raw_text = resource.read_text(encoding="utf-8")
            return cls.from_geojson_data(json.loads(raw_text))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return cls()

    def resolve(self, lat: float, lon: float, *, max_distance_km: float = 30.0) -> list[str]:
        """Return JMA tsunami region codes within max_distance_km, sorted closest-first."""
        if not self._features or not is_in_japan_bbox(lat, lon) or max_distance_km <= 0:
            return []

        pad_lat = max_distance_km / 111.0 + 0.05
        pad_lon = max_distance_km / (111.0 * max(0.2, math.cos(math.radians(lat)))) + 0.05
        matches: list[tuple[float, str]] = []

        for feat in self._features:
            min_lon, min_lat, max_lon, max_lat = feat.bbox
            if (
                lon < min_lon - pad_lon
                or lon > max_lon + pad_lon
                or lat < min_lat - pad_lat
                or lat > max_lat + pad_lat
            ):
                continue

            best_km = float("inf")
            for line in feat.lines:
                if len(line) == 1:
                    d = haversine_km(lat, lon, line[0][1], line[0][0])
                    if d < best_km:
                        best_km = d
                else:
                    for i in range(len(line) - 1):
                        a_lon, a_lat = line[i]
                        b_lon, b_lat = line[i + 1]
                        d = _point_to_segment_km(lat, lon, a_lon, a_lat, b_lon, b_lat)
                        if d < best_km:
                            best_km = d
            if best_km <= max_distance_km:
                matches.append((best_km, feat.code))

        matches.sort(key=lambda item: (item[0], item[1]))
        return [code for _, code in matches]


class VolcanoCatalog:
    """Static lookup of JMA monitored volcanoes by 3-digit code or Japanese name."""

    def __init__(self, entries: dict[str, VolcanoEntry] | None = None) -> None:
        self._by_code: dict[str, VolcanoEntry] = dict(entries or {})
        self._by_name_ja: dict[str, VolcanoEntry] = {e.name_ja: e for e in self._by_code.values()}

    @property
    def count(self) -> int:
        return len(self._by_code)

    @classmethod
    def from_dict(cls, data: dict[str, dict[str, Any]]) -> VolcanoCatalog:
        entries: dict[str, VolcanoEntry] = {}
        for code, raw in data.items():
            try:
                entries[str(code)] = VolcanoEntry(
                    code=str(raw.get("code") or code),
                    name_ja=str(raw.get("name_ja") or code),
                    name_en=str(raw.get("name_en") or raw.get("name_ja") or code),
                    latitude=float(raw["latitude"]),
                    longitude=float(raw["longitude"]),
                )
            except (KeyError, TypeError, ValueError):
                continue
        return cls(entries)

    @classmethod
    def from_file(cls, path: Path | None = None) -> VolcanoCatalog:
        """Load volcano catalog JSON if present; otherwise return empty catalog."""
        try:
            if path is not None:
                if not path.exists():
                    return cls()
                raw_text = path.read_text(encoding="utf-8")
            else:
                resource = resources.files("jma_wx_bridge.geo.data").joinpath("jma_volcanoes.json")
                raw_text = resource.read_text(encoding="utf-8")
            return cls.from_dict(json.loads(raw_text))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return cls()

    def get(self, code: str | None = None, name_ja: str | None = None) -> VolcanoEntry | None:
        if code and code in self._by_code:
            return self._by_code[code]
        if name_ja and name_ja in self._by_name_ja:
            return self._by_name_ja[name_ja]
        return None
