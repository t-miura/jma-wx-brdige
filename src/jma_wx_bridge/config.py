"""Application configuration."""

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables (prefix: ``JMA_WX_``)."""

    model_config = SettingsConfigDict(env_prefix="JMA_WX_", env_file=".env", extra="ignore")

    db_path: Path = Path("jma_wx_bridge.db")
    geojson_path: Path | None = None
    tsunami_geojson_path: Path | None = None
    volcano_catalog_path: Path | None = None
    dictionary_path: Path | None = None

    # Upstream passthrough endpoints (for non-Japan fallback / volcano merge)
    open_meteo_base_url: str = "https://api.open-meteo.com/v1/forecast"
    noaa_alerts_base_url: str = "https://api.weather.gov/alerts/active.atom"
    usgs_quake_base_url: str = "https://earthquake.usgs.gov/fdsnws/event/1/query"
    usgs_volcano_base_url: str = (
        "https://volcanoes.usgs.gov/hans-public/api/volcano/getCapElevated"
    )

    # JMA Public XML feeds & Bosai JSON endpoints
    jma_regular_feed_url: str = "https://www.data.jma.go.jp/developer/xml/feed/regular.xml"
    jma_extra_feed_url: str = "https://www.data.jma.go.jp/developer/xml/feed/extra.xml"
    jma_extra_long_feed_url: str = "https://www.data.jma.go.jp/developer/xml/feed/extra_l.xml"
    jma_eqvol_feed_url: str = "https://www.data.jma.go.jp/developer/xml/feed/eqvol.xml"
    jma_eqvol_long_feed_url: str = "https://www.data.jma.go.jp/developer/xml/feed/eqvol_l.xml"
    jma_r8_warning_base_url: str = "https://www.jma.go.jp/bosai/warning/data/r8"
    jma_volcano_warning_url: str = "https://www.jma.go.jp/bosai/volcano/data/warning.json"

    # Polling, caching & retention
    poll_interval_minutes: int = 20
    alert_poll_interval_seconds: int = 60
    volcano_poll_interval_minutes: int = 10
    cache_retention_days: int = 3
    earthquake_retention_days: int = 14
    enable_background_poll: bool = True
    enable_disaster_poll: bool = True
    enable_r8_json_reconcile: bool = False
    enable_volcano_json_poll: bool = True
    request_timeout_seconds: float = 10.0

    # Disaster alert rendering & filtering defaults
    alert_min_level: int = 2
    alert_language: Literal["en", "ja"] = "en"
    tsunami_coastal_radius_km: float = 30.0
