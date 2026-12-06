"""Pydantic data models for JMA disaster XML/JSON alerts, earthquakes, tsunamis, and volcanoes."""

from __future__ import annotations

from pydantic import BaseModel, Field

PRIMARY_VPWW_CODES: frozenset[str] = frozenset(
    {"VPWW55", "VPWW56", "VPWW57", "VPWW58", "VPWW59", "VPWW60", "VPWW61"}
)
AUX_VPWW_CODES: frozenset[str] = frozenset({"VPWW53"})


class WarningKindItem(BaseModel):
    """Single active weather warning/advisory phenomenon for a JMA Class10s area."""

    code: str
    name_ja: str
    status: str = ""
    level: int = 2


class AreaWarningSnapshot(BaseModel):
    """Latest weather warning snapshot for one (office, vpww_code, class10_code) tuple."""

    office_code: str
    vpww_code: str  # VPWW55..VPWW61, VPWW53, or R8
    class10_code: str
    area_name_ja: str
    report_datetime: str
    publishing_office: str | None = None
    headline_text: str | None = None
    kinds: list[WarningKindItem] = Field(default_factory=list)


class TornadoAlert(BaseModel):
    """JMA VPHW50/VPHW51 Tornado Warning Information for a Class10s area."""

    office_code: str
    class10_code: str
    area_name_ja: str
    active: bool
    report_datetime: str
    valid_datetime: str | None = None
    publishing_office: str | None = None
    headline_text: str | None = None
    title_ja: str | None = None


class RiverFloodAlert(BaseModel):
    """JMA VXKO* Designated River Flood Forecast state for a single river forecast zone."""

    river_area_code: str
    river_name_ja: str
    office_codes: list[str] = Field(default_factory=list)
    pref_names_ja: list[str] = Field(default_factory=list)
    kind_code: str
    kind_name_ja: str
    level: int = 0
    active: bool = False
    report_datetime: str
    publishing_office: str | None = None
    headline_text: str | None = None
    title_ja: str | None = None


class TsunamiAreaAlert(BaseModel):
    """JMA VTSE41 Tsunami Warning/Advisory/Forecast state for a 3-digit Tsunami Forecast Region."""

    tsunami_area_code: str
    area_name_ja: str
    event_id: str
    category_code: str
    category_name_ja: str
    level: int = 0
    active: bool = False
    max_height_text: str | None = None
    first_height_condition: str | None = None
    report_datetime: str
    valid_datetime: str | None = None
    publishing_office: str | None = None
    headline_text: str | None = None


class EarthquakeEvent(BaseModel):
    """JMA VXSE52/VXSE53 earthquake record deduplicated by Head/EventID."""

    event_id: str
    info_kind: str  # "VXSE52" or "VXSE53"
    serial: int = 0
    origin_time: str
    report_datetime: str
    publishing_office: str | None = None
    epicenter_code: str | None = None
    epicenter_name_ja: str
    latitude: float
    longitude: float
    depth_km: float | None = None
    magnitude: float | None = None
    max_int: str | None = None
    tsunami_comment_code: str | None = None
    tsunami_comment_ja: str | None = None
    headline_text: str | None = None
    cancelled: bool = False


class VolcanoAlert(BaseModel):
    """JMA VFVO50 / bosai warning.json eruption alert state for a monitored volcano."""

    volcano_code: str
    volcano_name_ja: str
    kind_code: str
    kind_name_ja: str
    condition: str | None = None
    level: int = 1
    active: bool = False
    report_datetime: str
    headline_text: str | None = None
    publishing_office: str | None = None
