"""Geofencing, JMA area/tsunami code resolution, volcano catalog, and multilingual dictionary."""

from jma_wx_bridge.geo.dictionary import (
    RIVER_FLOOD_CODE_INFO,
    TSUNAMI_CODE_INFO,
    TSUNAMI_COMMENT_STATUS,
    VOLCANO_CODE_INFO,
    WARNING_CODE_INFO,
    JMADictionary,
    compact_english_place,
    warning_info_for_code,
)
from jma_wx_bridge.geo.router import (
    AreaMatch,
    GeoRouter,
    TsunamiAreaRouter,
    VolcanoCatalog,
    VolcanoEntry,
    haversine_km,
    is_in_japan_bbox,
)

__all__ = [
    "AreaMatch",
    "GeoRouter",
    "JMADictionary",
    "RIVER_FLOOD_CODE_INFO",
    "TSUNAMI_CODE_INFO",
    "TSUNAMI_COMMENT_STATUS",
    "TsunamiAreaRouter",
    "VOLCANO_CODE_INFO",
    "VolcanoCatalog",
    "VolcanoEntry",
    "WARNING_CODE_INFO",
    "compact_english_place",
    "haversine_km",
    "is_in_japan_bbox",
    "warning_info_for_code",
]
