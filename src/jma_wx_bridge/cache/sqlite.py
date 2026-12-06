"""SQLite WAL-mode cache for JMA forecasts, disaster alerts, earthquakes, and passthroughs."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from jma_wx_bridge.jma.disaster_models import (
    PRIMARY_VPWW_CODES,
    AreaWarningSnapshot,
    EarthquakeEvent,
    RiverFloodAlert,
    TornadoAlert,
    TsunamiAreaAlert,
    VolcanoAlert,
    WarningKindItem,
)
from jma_wx_bridge.jma.models import AreaForecast, WeeklyAreaForecast

# Class10s -> JMA VPFW50 composite weekly forecast area codes where VPFW50 groups
# multiple Class10s regions under a single non-office weekly code (verified against all
# 56 JMA VPFW50 offices).
_WEEKLY_AREA_OVERRIDES: dict[str, str] = {
    "014010": "014000",  # 根室地方 -> 釧路・根室・十勝地方
    "014020": "014000",  # 釧路地方 -> 釧路・根室・十勝地方
    "014030": "014000",  # 十勝地方 -> 釧路・根室・十勝地方
    "020010": "020100",  # 青森 津軽 -> 津軽・下北
    "020020": "020100",  # 青森 下北 -> 津軽・下北
    "030020": "030100",  # 岩手 沿岸北部 -> 沿岸
    "030030": "030100",  # 岩手 沿岸南部 -> 沿岸
    "070010": "070100",  # 福島 中通り -> 中通り・浜通り
    "070020": "070100",  # 福島 浜通り -> 中通り・浜通り
    "200020": "200100",  # 長野 中部 -> 中部・南部
    "200030": "200100",  # 長野 南部 -> 中部・南部
    "420010": "420100",  # 長崎 南部 -> 南部・北部・五島
    "420020": "420100",  # 長崎 北部 -> 南部・北部・五島
    "420040": "420100",  # 長崎 五島 -> 南部・北部・五島
}


def candidate_weekly_area_codes(
    class10_code: str,
    office_code: str | None = None,
) -> list[str]:
    """Return ordered candidate VPFW50 area codes for a JMA Class10s/Office pair."""
    candidates: list[str] = []

    def _add(code: str | None) -> None:
        if code and code not in candidates:
            candidates.append(code)

    _add(class10_code)
    _add(_WEEKLY_AREA_OVERRIDES.get(class10_code))
    _add(office_code)
    if len(class10_code) == 6 and class10_code.isdigit():
        _add(f"{class10_code[:4]}00")
        _add(f"{class10_code[:2]}0100")
        _add(f"{class10_code[:3]}000")
    return candidates


def _parse_iso_epoch(raw: str | None) -> float:
    if not raw:
        return 0.0
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except ValueError:
        return 0.0


@dataclass(frozen=True, slots=True)
class FeedState:
    """Stored HTTP cache validators for an Atom feed URL."""

    feed_url: str
    etag: str | None = None
    last_modified: str | None = None


@dataclass(frozen=True, slots=True)
class PassthroughCacheEntry:
    """Cached upstream response for stale-if-error fallback."""

    cache_key: str
    status_code: int
    content_type: str
    body: bytes
    fetched_at: str


@dataclass(frozen=True, slots=True)
class ResolvedAreaWarning:
    """Single active weather warning kind merged across R8/VPWW53 snapshots."""

    kind: WarningKindItem
    report_datetime: str
    publishing_office: str | None
    headline_text: str | None
    area_name_ja: str
    source_vpww: str


class SQLiteCache:
    """Thread-safe / WAL-enabled SQLite store for JMA forecasts and disaster alerts."""

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = str(db_path)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self.init_schema()

    def init_schema(self) -> None:
        """Create tables and indexes if they do not exist."""
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS feed_state (
                    feed_url TEXT PRIMARY KEY,
                    etag TEXT,
                    last_modified TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS seen_entries (
                    entry_id TEXT PRIMARY KEY,
                    entry_updated TEXT NOT NULL,
                    seen_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS forecasts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    office_code TEXT NOT NULL,
                    class10_code TEXT NOT NULL,
                    report_datetime TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    UNIQUE (office_code, class10_code, report_datetime)
                );

                CREATE INDEX IF NOT EXISTS idx_forecasts_lookup
                    ON forecasts (class10_code, report_datetime DESC);
                CREATE INDEX IF NOT EXISTS idx_forecasts_fetched_at
                    ON forecasts (fetched_at);

                CREATE TABLE IF NOT EXISTS weekly_forecasts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    office_code TEXT NOT NULL,
                    area_code TEXT NOT NULL,
                    report_datetime TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    UNIQUE (area_code, report_datetime)
                );

                CREATE INDEX IF NOT EXISTS idx_weekly_forecasts_lookup
                    ON weekly_forecasts (area_code, report_datetime DESC);
                CREATE INDEX IF NOT EXISTS idx_weekly_forecasts_office
                    ON weekly_forecasts (office_code, report_datetime DESC);
                CREATE INDEX IF NOT EXISTS idx_weekly_forecasts_fetched_at
                    ON weekly_forecasts (fetched_at);

                CREATE TABLE IF NOT EXISTS passthrough_cache (
                    cache_key TEXT PRIMARY KEY,
                    status_code INTEGER NOT NULL,
                    content_type TEXT NOT NULL,
                    body BLOB NOT NULL,
                    fetched_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS weather_warning_snapshots (
                    office_code TEXT NOT NULL,
                    vpww_code TEXT NOT NULL,
                    class10_code TEXT NOT NULL,
                    report_datetime TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (office_code, vpww_code, class10_code)
                );

                CREATE INDEX IF NOT EXISTS idx_weather_warnings_class10
                    ON weather_warning_snapshots (class10_code);

                CREATE TABLE IF NOT EXISTS tornado_alerts (
                    class10_code TEXT PRIMARY KEY,
                    office_code TEXT NOT NULL,
                    active INTEGER NOT NULL,
                    report_datetime TEXT NOT NULL,
                    valid_datetime TEXT,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS river_flood_alerts (
                    river_area_code TEXT PRIMARY KEY,
                    level INTEGER NOT NULL,
                    active INTEGER NOT NULL,
                    report_datetime TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_river_flood_active
                    ON river_flood_alerts (active, level DESC);

                CREATE TABLE IF NOT EXISTS tsunami_alerts (
                    tsunami_area_code TEXT PRIMARY KEY,
                    event_id TEXT NOT NULL,
                    level INTEGER NOT NULL,
                    active INTEGER NOT NULL,
                    report_datetime TEXT NOT NULL,
                    valid_datetime TEXT,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_tsunami_active
                    ON tsunami_alerts (active, level DESC);

                CREATE TABLE IF NOT EXISTS earthquakes (
                    event_id TEXT PRIMARY KEY,
                    info_kind TEXT NOT NULL,
                    serial INTEGER NOT NULL,
                    origin_time TEXT NOT NULL,
                    report_datetime TEXT NOT NULL,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    magnitude REAL,
                    cancelled INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_earthquakes_origin_time
                    ON earthquakes (origin_time DESC);

                CREATE TABLE IF NOT EXISTS volcano_alerts (
                    volcano_code TEXT PRIMARY KEY,
                    level INTEGER NOT NULL,
                    active INTEGER NOT NULL,
                    report_datetime TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_volcano_active
                    ON volcano_alerts (active, level DESC);
                """
            )

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()

    def get_feed_state(self, feed_url: str) -> FeedState | None:
        """Return stored ETag / Last-Modified for a feed URL, if any."""
        row = self._conn.execute(
            "SELECT feed_url, etag, last_modified FROM feed_state WHERE feed_url = ?",
            (feed_url,),
        ).fetchone()
        if row is None:
            return None
        return FeedState(
            feed_url=row["feed_url"],
            etag=row["etag"],
            last_modified=row["last_modified"],
        )

    def save_feed_state(
        self,
        feed_url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Upsert HTTP conditional-GET headers for a feed URL."""
        ts = (now or datetime.now(UTC)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO feed_state (feed_url, etag, last_modified, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(feed_url) DO UPDATE SET
                    etag = COALESCE(excluded.etag, feed_state.etag),
                    last_modified = COALESCE(excluded.last_modified, feed_state.last_modified),
                    updated_at = excluded.updated_at
                """,
                (feed_url, etag, last_modified, ts),
            )

    def is_entry_seen(self, entry_id: str, entry_updated: str) -> bool:
        """Return True if this Atom entry_id + updated timestamp was already processed."""
        row = self._conn.execute(
            "SELECT entry_updated FROM seen_entries WHERE entry_id = ?",
            (entry_id,),
        ).fetchone()
        return row is not None and row["entry_updated"] == entry_updated

    def mark_entry_seen(
        self,
        entry_id: str,
        entry_updated: str,
        *,
        now: datetime | None = None,
    ) -> None:
        """Record an Atom entry as processed."""
        ts = (now or datetime.now(UTC)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO seen_entries (entry_id, entry_updated, seen_at)
                VALUES (?, ?, ?)
                ON CONFLICT(entry_id) DO UPDATE SET
                    entry_updated = excluded.entry_updated,
                    seen_at = excluded.seen_at
                """,
                (entry_id, entry_updated, ts),
            )

    # ------------------------------------------------------------------
    # Weather Forecasts (VPFD51 & VPFW50)
    # ------------------------------------------------------------------

    def upsert_forecast(
        self,
        forecast: AreaForecast,
        *,
        now: datetime | None = None,
    ) -> None:
        """Insert or update a parsed AreaForecast."""
        ts = (now or datetime.now(UTC)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO forecasts (
                    office_code, class10_code, report_datetime, payload_json, fetched_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(office_code, class10_code, report_datetime) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    fetched_at = excluded.fetched_at
                """,
                (
                    forecast.office_code,
                    forecast.class10_code,
                    forecast.report_datetime,
                    forecast.model_dump_json(),
                    ts,
                ),
            )

    def get_latest_forecast(
        self,
        class10_code: str,
        *,
        office_code: str | None = None,
    ) -> AreaForecast | None:
        """Return the most recent cached AreaForecast for a Class10s (or Office) code."""
        row = None
        if office_code is not None:
            row = self._conn.execute(
                """
                SELECT payload_json FROM forecasts
                WHERE class10_code = ? AND office_code = ?
                ORDER BY report_datetime DESC, id DESC
                LIMIT 1
                """,
                (class10_code, office_code),
            ).fetchone()
        if row is None:
            row = self._conn.execute(
                """
                SELECT payload_json FROM forecasts
                WHERE class10_code = ?
                ORDER BY report_datetime DESC, id DESC
                LIMIT 1
                """,
                (class10_code,),
            ).fetchone()

        if row is None:
            return None
        return AreaForecast.model_validate_json(row["payload_json"])

    def get_recent_forecasts(
        self,
        class10_code: str,
        *,
        office_code: str | None = None,
        limit: int = 8,
    ) -> list[AreaForecast]:
        """Return up to ``limit`` recent forecasts ordered oldest-to-newest."""
        rows: list[sqlite3.Row] = []
        if office_code is not None:
            rows = self._conn.execute(
                """
                SELECT payload_json FROM forecasts
                WHERE class10_code = ? AND office_code = ?
                ORDER BY report_datetime DESC, id DESC
                LIMIT ?
                """,
                (class10_code, office_code, limit),
            ).fetchall()
        if not rows:
            rows = self._conn.execute(
                """
                SELECT payload_json FROM forecasts
                WHERE class10_code = ?
                ORDER BY report_datetime DESC, id DESC
                LIMIT ?
                """,
                (class10_code, limit),
            ).fetchall()

        return [AreaForecast.model_validate_json(r["payload_json"]) for r in reversed(rows)]

    def count_forecasts(self) -> int:
        """Return total number of stored forecast rows."""
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM forecasts").fetchone()
        return int(row["cnt"]) if row is not None else 0

    def upsert_weekly_forecast(
        self,
        forecast: WeeklyAreaForecast,
        *,
        now: datetime | None = None,
    ) -> None:
        """Insert or update a parsed VPFW50 WeeklyAreaForecast."""
        ts = (now or datetime.now(UTC)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO weekly_forecasts (
                    office_code, area_code, report_datetime, payload_json, fetched_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(area_code, report_datetime) DO UPDATE SET
                    office_code = excluded.office_code,
                    payload_json = excluded.payload_json,
                    fetched_at = excluded.fetched_at
                """,
                (
                    forecast.office_code,
                    forecast.area_code,
                    forecast.report_datetime,
                    forecast.model_dump_json(),
                    ts,
                ),
            )

    def get_latest_weekly_forecast(
        self,
        class10_code: str,
        *,
        office_code: str | None = None,
    ) -> WeeklyAreaForecast | None:
        """Return the most recent cached VPFW50 forecast matching a Class10s/Office pair."""
        for code in candidate_weekly_area_codes(class10_code, office_code):
            row = self._conn.execute(
                """
                SELECT payload_json FROM weekly_forecasts
                WHERE area_code = ?
                ORDER BY report_datetime DESC, id DESC
                LIMIT 1
                """,
                (code,),
            ).fetchone()
            if row is not None:
                return WeeklyAreaForecast.model_validate_json(row["payload_json"])

        if office_code is not None:
            row = self._conn.execute(
                """
                SELECT payload_json FROM weekly_forecasts
                WHERE office_code = ?
                ORDER BY report_datetime DESC, id DESC
                LIMIT 1
                """,
                (office_code,),
            ).fetchone()
            if row is not None:
                return WeeklyAreaForecast.model_validate_json(row["payload_json"])
        return None

    def count_weekly_forecasts(self) -> int:
        """Return total number of stored VPFW50 weekly forecast rows."""
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM weekly_forecasts").fetchone()
        return int(row["cnt"]) if row is not None else 0

    # ------------------------------------------------------------------
    # Disaster Alerts: Weather Warnings (VPWW55-61, VPWW53, R8)
    # ------------------------------------------------------------------

    def upsert_warning_snapshot(
        self,
        snapshot: AreaWarningSnapshot,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Upsert a weather warning snapshot if newer than or equal to the stored report."""
        existing = self._conn.execute(
            """
            SELECT report_datetime FROM weather_warning_snapshots
            WHERE office_code = ? AND vpww_code = ? AND class10_code = ?
            """,
            (snapshot.office_code, snapshot.vpww_code, snapshot.class10_code),
        ).fetchone()
        if existing is not None and _parse_iso_epoch(
            existing["report_datetime"]
        ) > _parse_iso_epoch(snapshot.report_datetime):
            return False

        ts = (now or datetime.now(UTC)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO weather_warning_snapshots (
                    office_code, vpww_code, class10_code, report_datetime, payload_json, fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(office_code, vpww_code, class10_code) DO UPDATE SET
                    report_datetime = excluded.report_datetime,
                    payload_json = excluded.payload_json,
                    fetched_at = excluded.fetched_at
                """,
                (
                    snapshot.office_code,
                    snapshot.vpww_code,
                    snapshot.class10_code,
                    snapshot.report_datetime,
                    snapshot.model_dump_json(),
                    ts,
                ),
            )
        return True

    def get_active_warnings_for_area(self, class10_code: str) -> list[ResolvedAreaWarning]:
        """Merge stored snapshots for a Class10s area using R8-over-VPWW53 precedence."""
        rows = self._conn.execute(
            """
            SELECT vpww_code, payload_json FROM weather_warning_snapshots
            WHERE class10_code = ?
            """,
            (class10_code,),
        ).fetchall()
        if not rows:
            return []

        snapshots = [AreaWarningSnapshot.model_validate_json(r["payload_json"]) for r in rows]
        primary_snaps = [s for s in snapshots if s.vpww_code in PRIMARY_VPWW_CODES]
        r8_snaps = [s for s in snapshots if s.vpww_code == "R8"]
        aux_snaps = [
            s for s in snapshots if s.vpww_code not in PRIMARY_VPWW_CODES and s.vpww_code != "R8"
        ]

        # Choose authoritative XML tier: primary R8 XMLs (VPWW55-61) supersede legacy VPWW53.
        xml_snaps = primary_snaps if primary_snaps else aux_snaps
        latest_xml_epoch = max(
            (_parse_iso_epoch(s.report_datetime) for s in xml_snaps), default=0.0
        )
        latest_r8 = max(r8_snaps, key=lambda s: _parse_iso_epoch(s.report_datetime), default=None)

        # If an optional R8 JSON snapshot is strictly newer than XML snapshots, use R8;
        # otherwise merge across the active XML phenomenon snapshots.
        if latest_r8 is not None and _parse_iso_epoch(latest_r8.report_datetime) > latest_xml_epoch:
            chosen = [latest_r8]
        else:
            chosen = xml_snaps

        by_code: dict[str, tuple[float, ResolvedAreaWarning]] = {}
        for snap in chosen:
            epoch = _parse_iso_epoch(snap.report_datetime)
            for kind in snap.kinds:
                resolved = ResolvedAreaWarning(
                    kind=kind,
                    report_datetime=snap.report_datetime,
                    publishing_office=snap.publishing_office,
                    headline_text=snap.headline_text,
                    area_name_ja=snap.area_name_ja,
                    source_vpww=snap.vpww_code,
                )
                prev = by_code.get(kind.code)
                if prev is None or epoch >= prev[0]:
                    by_code[kind.code] = (epoch, resolved)

        return sorted(
            (item[1] for item in by_code.values()),
            key=lambda w: (-w.kind.level, w.kind.code),
        )

    def count_warning_snapshots(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM weather_warning_snapshots").fetchone()
        return int(row["cnt"]) if row is not None else 0

    # ------------------------------------------------------------------
    # Disaster Alerts: Tornado (VPHW50 / VPHW51)
    # ------------------------------------------------------------------

    def upsert_tornado_alert(
        self,
        alert: TornadoAlert,
        *,
        now: datetime | None = None,
    ) -> bool:
        existing = self._conn.execute(
            "SELECT report_datetime FROM tornado_alerts WHERE class10_code = ?",
            (alert.class10_code,),
        ).fetchone()
        if existing is not None and _parse_iso_epoch(
            existing["report_datetime"]
        ) > _parse_iso_epoch(alert.report_datetime):
            return False

        ts = (now or datetime.now(UTC)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO tornado_alerts (
                    class10_code, office_code, active, report_datetime, valid_datetime,
                    payload_json, fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(class10_code) DO UPDATE SET
                    office_code = excluded.office_code,
                    active = excluded.active,
                    report_datetime = excluded.report_datetime,
                    valid_datetime = excluded.valid_datetime,
                    payload_json = excluded.payload_json,
                    fetched_at = excluded.fetched_at
                """,
                (
                    alert.class10_code,
                    alert.office_code,
                    1 if alert.active else 0,
                    alert.report_datetime,
                    alert.valid_datetime,
                    alert.model_dump_json(),
                    ts,
                ),
            )
        return True

    def get_active_tornado_alert(
        self,
        class10_code: str,
        *,
        now: datetime | None = None,
    ) -> TornadoAlert | None:
        row = self._conn.execute(
            "SELECT payload_json FROM tornado_alerts WHERE class10_code = ? AND active = 1",
            (class10_code,),
        ).fetchone()
        if row is None:
            return None
        alert = TornadoAlert.model_validate_json(row["payload_json"])
        if alert.valid_datetime:
            ref = (now or datetime.now(UTC)).timestamp()
            if _parse_iso_epoch(alert.valid_datetime) < ref:
                return None
        return alert

    # ------------------------------------------------------------------
    # Disaster Alerts: Designated River Floods (VXKO*)
    # ------------------------------------------------------------------

    def upsert_river_flood_alert(
        self,
        alert: RiverFloodAlert,
        *,
        now: datetime | None = None,
    ) -> bool:
        existing = self._conn.execute(
            "SELECT report_datetime FROM river_flood_alerts WHERE river_area_code = ?",
            (alert.river_area_code,),
        ).fetchone()
        if existing is not None and _parse_iso_epoch(
            existing["report_datetime"]
        ) > _parse_iso_epoch(alert.report_datetime):
            return False

        ts = (now or datetime.now(UTC)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO river_flood_alerts (
                    river_area_code, level, active, report_datetime, payload_json, fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(river_area_code) DO UPDATE SET
                    level = excluded.level,
                    active = excluded.active,
                    report_datetime = excluded.report_datetime,
                    payload_json = excluded.payload_json,
                    fetched_at = excluded.fetched_at
                """,
                (
                    alert.river_area_code,
                    alert.level,
                    1 if alert.active else 0,
                    alert.report_datetime,
                    alert.model_dump_json(),
                    ts,
                ),
            )
        return True

    def get_active_river_floods_for_office(self, office_code: str) -> list[RiverFloodAlert]:
        rows = self._conn.execute(
            """
            SELECT payload_json FROM river_flood_alerts
            WHERE active = 1
            ORDER BY level DESC, report_datetime DESC
            """
        ).fetchall()
        matched: list[RiverFloodAlert] = []
        for row in rows:
            alert = RiverFloodAlert.model_validate_json(row["payload_json"])
            if office_code in alert.office_codes:
                matched.append(alert)
        return matched

    def count_active_river_floods(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM river_flood_alerts WHERE active = 1"
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    # ------------------------------------------------------------------
    # Disaster Alerts: Tsunami (VTSE41)
    # ------------------------------------------------------------------

    def upsert_tsunami_alert(
        self,
        alert: TsunamiAreaAlert,
        *,
        now: datetime | None = None,
    ) -> bool:
        existing = self._conn.execute(
            "SELECT report_datetime FROM tsunami_alerts WHERE tsunami_area_code = ?",
            (alert.tsunami_area_code,),
        ).fetchone()
        if existing is not None and _parse_iso_epoch(
            existing["report_datetime"]
        ) > _parse_iso_epoch(alert.report_datetime):
            return False

        ts = (now or datetime.now(UTC)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO tsunami_alerts (
                    tsunami_area_code, event_id, level, active, report_datetime, valid_datetime,
                    payload_json, fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tsunami_area_code) DO UPDATE SET
                    event_id = excluded.event_id,
                    level = excluded.level,
                    active = excluded.active,
                    report_datetime = excluded.report_datetime,
                    valid_datetime = excluded.valid_datetime,
                    payload_json = excluded.payload_json,
                    fetched_at = excluded.fetched_at
                """,
                (
                    alert.tsunami_area_code,
                    alert.event_id,
                    alert.level,
                    1 if alert.active else 0,
                    alert.report_datetime,
                    alert.valid_datetime,
                    alert.model_dump_json(),
                    ts,
                ),
            )
        return True

    def get_active_tsunami_alerts(
        self,
        tsunami_area_codes: list[str],
        *,
        now: datetime | None = None,
    ) -> list[TsunamiAreaAlert]:
        if not tsunami_area_codes:
            return []
        placeholders = ",".join("?" for _ in tsunami_area_codes)
        rows = self._conn.execute(
            f"""
            SELECT payload_json FROM tsunami_alerts
            WHERE tsunami_area_code IN ({placeholders}) AND active = 1
            ORDER BY level DESC, report_datetime DESC
            """,
            tsunami_area_codes,
        ).fetchall()
        ref = (now or datetime.now(UTC)).timestamp()
        active_list: list[TsunamiAreaAlert] = []
        for row in rows:
            alert = TsunamiAreaAlert.model_validate_json(row["payload_json"])
            if alert.valid_datetime and _parse_iso_epoch(alert.valid_datetime) < ref:
                continue
            active_list.append(alert)
        return active_list

    def count_active_tsunami_alerts(self, *, now: datetime | None = None) -> int:
        rows = self._conn.execute(
            "SELECT valid_datetime FROM tsunami_alerts WHERE active = 1"
        ).fetchall()
        ref = (now or datetime.now(UTC)).timestamp()
        return sum(
            1
            for r in rows
            if not r["valid_datetime"] or _parse_iso_epoch(r["valid_datetime"]) >= ref
        )

    # ------------------------------------------------------------------
    # Earthquakes (VXSE52 / VXSE53)
    # ------------------------------------------------------------------

    def upsert_earthquake(
        self,
        event: EarthquakeEvent,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Insert or upgrade an earthquake keyed by Head/EventID (VXSE53 supersedes VXSE52)."""
        existing_row = self._conn.execute(
            "SELECT payload_json FROM earthquakes WHERE event_id = ?",
            (event.event_id,),
        ).fetchone()
        if existing_row is not None:
            existing = EarthquakeEvent.model_validate_json(existing_row["payload_json"])
            if not event.cancelled:
                # Never downgrade a VXSE53 back to a VXSE52.
                if existing.info_kind == "VXSE53" and event.info_kind != "VXSE53":
                    return False
                # For same info_kind, keep the higher serial / newer report.
                if existing.info_kind == event.info_kind:
                    new_rank = (event.serial, _parse_iso_epoch(event.report_datetime))
                    old_rank = (existing.serial, _parse_iso_epoch(existing.report_datetime))
                    if new_rank < old_rank:
                        return False

        ts = (now or datetime.now(UTC)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO earthquakes (
                    event_id, info_kind, serial, origin_time, report_datetime,
                    latitude, longitude, magnitude, cancelled, payload_json, fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_id) DO UPDATE SET
                    info_kind = excluded.info_kind,
                    serial = excluded.serial,
                    origin_time = excluded.origin_time,
                    report_datetime = excluded.report_datetime,
                    latitude = excluded.latitude,
                    longitude = excluded.longitude,
                    magnitude = excluded.magnitude,
                    cancelled = excluded.cancelled,
                    payload_json = excluded.payload_json,
                    fetched_at = excluded.fetched_at
                """,
                (
                    event.event_id,
                    event.info_kind,
                    event.serial,
                    event.origin_time,
                    event.report_datetime,
                    event.latitude,
                    event.longitude,
                    event.magnitude,
                    1 if event.cancelled else 0,
                    event.model_dump_json(),
                    ts,
                ),
            )
        return True

    def get_earthquakes(
        self,
        *,
        start_epoch: float | None = None,
        end_epoch: float | None = None,
        min_magnitude: float | None = None,
    ) -> list[EarthquakeEvent]:
        """Return non-cancelled cached earthquakes filtered by time and minimum magnitude."""
        rows = self._conn.execute(
            """
            SELECT payload_json FROM earthquakes
            WHERE cancelled = 0
            ORDER BY origin_time DESC
            """
        ).fetchall()
        results: list[EarthquakeEvent] = []
        for row in rows:
            eq = EarthquakeEvent.model_validate_json(row["payload_json"])
            eq_epoch = _parse_iso_epoch(eq.origin_time)
            if start_epoch is not None and eq_epoch < start_epoch:
                continue
            if end_epoch is not None and eq_epoch > end_epoch:
                continue
            if min_magnitude is not None:
                if eq.magnitude is None or eq.magnitude < min_magnitude:
                    continue
            results.append(eq)
        return results

    def count_earthquakes(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM earthquakes WHERE cancelled = 0"
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    # ------------------------------------------------------------------
    # Volcano Alerts (VFVO50 / bosai warning.json)
    # ------------------------------------------------------------------

    def upsert_volcano_alert(
        self,
        alert: VolcanoAlert,
        *,
        now: datetime | None = None,
    ) -> bool:
        existing = self._conn.execute(
            "SELECT report_datetime FROM volcano_alerts WHERE volcano_code = ?",
            (alert.volcano_code,),
        ).fetchone()
        if existing is not None and _parse_iso_epoch(
            existing["report_datetime"]
        ) > _parse_iso_epoch(alert.report_datetime):
            return False

        ts = (now or datetime.now(UTC)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO volcano_alerts (
                    volcano_code, level, active, report_datetime, payload_json, fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(volcano_code) DO UPDATE SET
                    level = excluded.level,
                    active = excluded.active,
                    report_datetime = excluded.report_datetime,
                    payload_json = excluded.payload_json,
                    fetched_at = excluded.fetched_at
                """,
                (
                    alert.volcano_code,
                    alert.level,
                    1 if alert.active else 0,
                    alert.report_datetime,
                    alert.model_dump_json(),
                    ts,
                ),
            )
        return True

    def replace_volcano_alerts_from_snapshot(
        self,
        alerts: list[VolcanoAlert],
        *,
        now: datetime | None = None,
    ) -> int:
        """Synchronize standing volcano alerts from JMA bosai warning.json snapshot."""
        ts = (now or datetime.now(UTC)).isoformat()
        active_codes = {a.volcano_code for a in alerts}
        with self._conn:
            # Mark previously active volcanoes absent from the snapshot as inactive.
            existing_rows = self._conn.execute(
                "SELECT volcano_code, payload_json FROM volcano_alerts WHERE active = 1"
            ).fetchall()
            for row in existing_rows:
                code = row["volcano_code"]
                if code not in active_codes:
                    self._conn.execute(
                        "UPDATE volcano_alerts SET active = 0, level = 1 WHERE volcano_code = ?",
                        (code,),
                    )
            for alert in alerts:
                self._conn.execute(
                    """
                    INSERT INTO volcano_alerts (
                        volcano_code, level, active, report_datetime, payload_json, fetched_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(volcano_code) DO UPDATE SET
                        level = excluded.level,
                        active = excluded.active,
                        report_datetime = excluded.report_datetime,
                        payload_json = excluded.payload_json,
                        fetched_at = excluded.fetched_at
                    WHERE excluded.report_datetime >= volcano_alerts.report_datetime
                    """,
                    (
                        alert.volcano_code,
                        alert.level,
                        1 if alert.active else 0,
                        alert.report_datetime,
                        alert.model_dump_json(),
                        ts,
                    ),
                )
        return len(alerts)

    def get_active_volcano_alerts(self) -> list[VolcanoAlert]:
        rows = self._conn.execute(
            """
            SELECT payload_json FROM volcano_alerts
            WHERE active = 1 AND level >= 2
            ORDER BY level DESC, report_datetime DESC
            """
        ).fetchall()
        return [VolcanoAlert.model_validate_json(r["payload_json"]) for r in rows]

    def count_active_volcano_alerts(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM volcano_alerts WHERE active = 1 AND level >= 2"
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    # ------------------------------------------------------------------
    # Passthrough Stale-If-Error Cache
    # ------------------------------------------------------------------

    def get_passthrough_cache(self, cache_key: str) -> PassthroughCacheEntry | None:
        """Return cached upstream passthrough response for a normalized query key."""
        row = self._conn.execute(
            """
            SELECT cache_key, status_code, content_type, body, fetched_at
            FROM passthrough_cache
            WHERE cache_key = ?
            """,
            (cache_key,),
        ).fetchone()
        if row is None:
            return None
        return PassthroughCacheEntry(
            cache_key=row["cache_key"],
            status_code=int(row["status_code"]),
            content_type=row["content_type"],
            body=bytes(row["body"]),
            fetched_at=row["fetched_at"],
        )

    def save_passthrough_cache(
        self,
        cache_key: str,
        *,
        status_code: int,
        content_type: str,
        body: bytes,
        now: datetime | None = None,
    ) -> None:
        """Store an upstream passthrough response for stale-if-error fallback."""
        ts = (now or datetime.now(UTC)).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO passthrough_cache (
                    cache_key, status_code, content_type, body, fetched_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    status_code = excluded.status_code,
                    content_type = excluded.content_type,
                    body = excluded.body,
                    fetched_at = excluded.fetched_at
                """,
                (cache_key, status_code, content_type, body, ts),
            )

    # ------------------------------------------------------------------
    # Pruning
    # ------------------------------------------------------------------

    def prune_old_forecasts(
        self,
        retention_days: int = 3,
        *,
        now: datetime | None = None,
    ) -> int:
        """Delete forecast, passthrough, and old seen_entries rows beyond retention."""
        ref_now = now or datetime.now(UTC)
        cutoff = (ref_now - timedelta(days=retention_days)).isoformat()
        seen_cutoff = (ref_now - timedelta(days=max(retention_days * 2, 7))).isoformat()
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM forecasts WHERE fetched_at < ?",
                (cutoff,),
            )
            self._conn.execute(
                "DELETE FROM weekly_forecasts WHERE fetched_at < ?",
                (cutoff,),
            )
            self._conn.execute(
                "DELETE FROM passthrough_cache WHERE fetched_at < ?",
                (cutoff,),
            )
            self._conn.execute(
                "DELETE FROM seen_entries WHERE seen_at < ?",
                (seen_cutoff,),
            )
            return cur.rowcount

    def prune_old_disaster_data(
        self,
        *,
        earthquake_retention_days: int = 14,
        warning_stale_days: int = 7,
        now: datetime | None = None,
    ) -> int:
        """Prune old earthquakes, expired tornadoes/tsunamis, and inactive old river alerts."""
        ref_now = now or datetime.now(UTC)
        eq_cutoff_epoch = (ref_now - timedelta(days=earthquake_retention_days)).timestamp()
        warn_cutoff = (ref_now - timedelta(days=warning_stale_days)).isoformat()
        ref_epoch = ref_now.timestamp()
        deleted = 0

        with self._conn:
            # Prune earthquakes older than retention window based on origin_time.
            eq_rows = self._conn.execute("SELECT event_id, origin_time FROM earthquakes").fetchall()
            old_eq_ids = [
                r["event_id"]
                for r in eq_rows
                if _parse_iso_epoch(r["origin_time"]) < eq_cutoff_epoch
            ]
            for eid in old_eq_ids:
                self._conn.execute("DELETE FROM earthquakes WHERE event_id = ?", (eid,))
                deleted += 1

            # Prune expired tornado alerts (keep active non-expired ones).
            tornado_rows = self._conn.execute(
                "SELECT class10_code, active, valid_datetime, fetched_at FROM tornado_alerts"
            ).fetchall()
            for r in tornado_rows:
                expired = (
                    bool(r["valid_datetime"]) and _parse_iso_epoch(r["valid_datetime"]) < ref_epoch
                )
                if expired or (not r["active"] and r["fetched_at"] < warn_cutoff):
                    self._conn.execute(
                        "DELETE FROM tornado_alerts WHERE class10_code = ?",
                        (r["class10_code"],),
                    )
                    deleted += 1

            # Prune expired tsunami alerts or old lifted entries.
            tsunami_rows = self._conn.execute(
                "SELECT tsunami_area_code, active, valid_datetime, fetched_at FROM tsunami_alerts"
            ).fetchall()
            for r in tsunami_rows:
                expired = (
                    bool(r["valid_datetime"]) and _parse_iso_epoch(r["valid_datetime"]) < ref_epoch
                )
                if expired or (not r["active"] and r["fetched_at"] < warn_cutoff):
                    self._conn.execute(
                        "DELETE FROM tsunami_alerts WHERE tsunami_area_code = ?",
                        (r["tsunami_area_code"],),
                    )
                    deleted += 1

            # Prune old inactive river flood rows.
            cur = self._conn.execute(
                "DELETE FROM river_flood_alerts WHERE active = 0 AND fetched_at < ?",
                (warn_cutoff,),
            )
            deleted += cur.rowcount

        return deleted
