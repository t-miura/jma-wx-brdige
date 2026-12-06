"""Background poller for JMA disaster Atom feeds (extra.xml, eqvol.xml) and volcano/R8 snapshots."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx

from jma_wx_bridge.jma.disaster_models import AUX_VPWW_CODES, PRIMARY_VPWW_CODES
from jma_wx_bridge.jma.disaster_parser import (
    extract_office_code_from_url,
    extract_telegram_code,
    parse_r8_warning_json,
    parse_vfvo50_xml,
    parse_volcano_warning_json,
    parse_vphw_xml,
    parse_vpww_xml,
    parse_vtse41_xml,
    parse_vxko_xml,
    parse_vxse_xml,
)
from jma_wx_bridge.jma.models import AtomEntry
from jma_wx_bridge.jma.parser import parse_atom_feed

if TYPE_CHECKING:
    from jma_wx_bridge.cache.sqlite import SQLiteCache

logger = logging.getLogger(__name__)

_SUPPORTED_EXTRA_CODES: frozenset[str] = PRIMARY_VPWW_CODES | AUX_VPWW_CODES | {"VPHW50", "VPHW51"}
_SUPPORTED_EQVOL_CODES: frozenset[str] = frozenset({"VXSE52", "VXSE53", "VTSE41", "VFVO50"})


def _parse_entry_dt(raw: str) -> datetime:
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return datetime.now(UTC) - timedelta(days=30)


def _is_supported_extra_code(code: str | None) -> bool:
    if not code:
        return False
    return code in _SUPPORTED_EXTRA_CODES or code.startswith("VXKO")


def _select_bootstrap_extra_entries(
    entries: list[AtomEntry],
    *,
    now: datetime,
) -> list[AtomEntry]:
    """Deduplicate extra_l.xml down to the latest XML per (office, vpww_code) + recent alerts."""
    latest_vpww: dict[tuple[str, str], tuple[datetime, AtomEntry]] = {}
    recent_other: list[tuple[datetime, AtomEntry]] = []

    tornado_cutoff = now - timedelta(hours=3)
    river_cutoff = now - timedelta(hours=24)

    for entry in entries:
        code = extract_telegram_code(entry.url)
        if not _is_supported_extra_code(code):
            continue
        dt = _parse_entry_dt(entry.updated)
        office = extract_office_code_from_url(entry.url) or ""

        if code in PRIMARY_VPWW_CODES or code in AUX_VPWW_CODES:
            key = (office, code)
            prev = latest_vpww.get(key)
            if prev is None or dt >= prev[0]:
                latest_vpww[key] = (dt, entry)
        elif code in {"VPHW50", "VPHW51"}:
            if dt >= tornado_cutoff:
                recent_other.append((dt, entry))
        elif code and code.startswith("VXKO"):
            if dt >= river_cutoff:
                recent_other.append((dt, entry))

    primary_offices = {office for office, code in latest_vpww if code in PRIMARY_VPWW_CODES}
    selected: list[tuple[datetime, AtomEntry]] = []
    for (office, code), (dt, entry) in latest_vpww.items():
        if code in AUX_VPWW_CODES and office in primary_offices:
            continue
        selected.append((dt, entry))
    selected.extend(recent_other)
    selected.sort(key=lambda pair: pair[0])
    return [entry for _, entry in selected]


@dataclass(frozen=True, slots=True)
class DisasterPollSummary:
    """Result metrics from a single JMA disaster poll cycle."""

    extra_fetched: int = 0
    eqvol_fetched: int = 0
    warnings_stored: int = 0
    tornadoes_stored: int = 0
    rivers_stored: int = 0
    earthquakes_stored: int = 0
    tsunamis_stored: int = 0
    volcanoes_stored: int = 0
    pruned_rows: int = 0


class JMADisasterWorker:
    """Polls JMA extra.xml / eqvol.xml (+ cold-start long feeds & volcano/R8 JSON) into SQLite."""

    def __init__(
        self,
        cache: SQLiteCache,
        *,
        extra_feed_url: str,
        extra_long_feed_url: str | None = None,
        eqvol_feed_url: str,
        eqvol_long_feed_url: str | None = None,
        r8_warning_base_url: str = "https://www.jma.go.jp/bosai/warning/data/r8",
        volcano_warning_url: str = "https://www.jma.go.jp/bosai/volcano/data/warning.json",
        office_codes: list[str] | None = None,
        enable_r8_json_reconcile: bool = False,
        enable_volcano_json_poll: bool = True,
        poll_interval_seconds: float = 60.0,
        volcano_poll_interval_seconds: float = 600.0,
        earthquake_retention_days: int = 14,
        timeout_seconds: float = 10.0,
        max_concurrency: int = 6,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._cache = cache
        self._extra_feed_url = extra_feed_url
        self._extra_long_feed_url = extra_long_feed_url
        self._eqvol_feed_url = eqvol_feed_url
        self._eqvol_long_feed_url = eqvol_long_feed_url
        self._r8_warning_base_url = r8_warning_base_url.rstrip("/")
        self._volcano_warning_url = volcano_warning_url
        self._office_codes = list(office_codes or [])
        self._enable_r8_json_reconcile = enable_r8_json_reconcile
        self._enable_volcano_json_poll = enable_volcano_json_poll
        self._poll_interval_seconds = poll_interval_seconds
        self._volcano_poll_interval_seconds = volcano_poll_interval_seconds
        self._earthquake_retention_days = earthquake_retention_days
        self._timeout_seconds = timeout_seconds
        self._max_concurrency = max_concurrency
        self._external_client = client

        self._bootstrapped = False
        self._last_volcano_poll = 0.0
        self._last_r8_poll = 0.0

    async def _fetch_atom_entries(
        self,
        client: httpx.AsyncClient,
        feed_url: str,
        *,
        use_conditional: bool = True,
    ) -> list[AtomEntry] | None:
        headers: dict[str, str] = {}
        if use_conditional:
            state = self._cache.get_feed_state(feed_url)
            if state is not None:
                if state.etag:
                    headers["If-None-Match"] = state.etag
                if state.last_modified:
                    headers["If-Modified-Since"] = state.last_modified

        resp = await client.get(feed_url, headers=headers)
        if resp.status_code == 304:
            return None
        resp.raise_for_status()
        if use_conditional:
            self._cache.save_feed_state(
                feed_url,
                etag=resp.headers.get("ETag"),
                last_modified=resp.headers.get("Last-Modified"),
            )
        return parse_atom_feed(resp.text, only_vpfd51=False)

    async def _download_xml(
        self,
        client: httpx.AsyncClient,
        sem: asyncio.Semaphore,
        entry: AtomEntry,
    ) -> tuple[AtomEntry, str]:
        async with sem:
            resp = await client.get(entry.url)
            resp.raise_for_status()
            return (entry, resp.text)

    def _ingest_extra_xml(self, entry: AtomEntry, xml_text: str) -> tuple[int, int, int]:
        code = extract_telegram_code(entry.url)
        office_code = extract_office_code_from_url(entry.url)
        warnings_stored = 0
        tornadoes_stored = 0
        rivers_stored = 0

        if code in PRIMARY_VPWW_CODES or code in AUX_VPWW_CODES:
            for snap in parse_vpww_xml(xml_text, vpww_code=code, office_code=office_code):
                if self._cache.upsert_warning_snapshot(snap):
                    warnings_stored += 1
        elif code in {"VPHW50", "VPHW51"}:
            for alert in parse_vphw_xml(xml_text, office_code=office_code):
                if self._cache.upsert_tornado_alert(alert):
                    tornadoes_stored += 1
        elif code and code.startswith("VXKO"):
            river_alert = parse_vxko_xml(xml_text)
            if river_alert is not None and self._cache.upsert_river_flood_alert(river_alert):
                rivers_stored += 1

        self._cache.mark_entry_seen(entry.entry_id, entry.updated)
        return (warnings_stored, tornadoes_stored, rivers_stored)

    def _ingest_eqvol_xml(self, entry: AtomEntry, xml_text: str) -> tuple[int, int, int]:
        code = extract_telegram_code(entry.url)
        earthquakes_stored = 0
        tsunamis_stored = 0
        volcanoes_stored = 0

        if code in {"VXSE52", "VXSE53"}:
            eq = parse_vxse_xml(xml_text, info_kind=code)
            if eq is not None and self._cache.upsert_earthquake(eq):
                earthquakes_stored += 1
        elif code == "VTSE41":
            for alert in parse_vtse41_xml(xml_text):
                if self._cache.upsert_tsunami_alert(alert):
                    tsunamis_stored += 1
        elif code == "VFVO50":
            valert = parse_vfvo50_xml(xml_text)
            if valert is not None and self._cache.upsert_volcano_alert(valert):
                volcanoes_stored += 1

        self._cache.mark_entry_seen(entry.entry_id, entry.updated)
        return (earthquakes_stored, tsunamis_stored, volcanoes_stored)

    async def _process_extra_entries(
        self,
        client: httpx.AsyncClient,
        entries: list[AtomEntry],
    ) -> tuple[int, int, int, int]:
        unseen = [
            e
            for e in entries
            if _is_supported_extra_code(extract_telegram_code(e.url))
            and not self._cache.is_entry_seen(e.entry_id, e.updated)
        ]
        if not unseen:
            return (0, 0, 0, 0)

        # Within a single poll batch, keep only the newest snapshot per (office, VPWW/VPHW code)
        # and skip legacy VPWW53 when primary R8 VPWW55-61 exists for the same office.
        unseen.sort(key=lambda e: _parse_entry_dt(e.updated))
        latest_snap_key: dict[tuple[str, str], AtomEntry] = {}
        primary_offices: set[str] = set()
        non_snap: list[AtomEntry] = []
        for entry in unseen:
            code = extract_telegram_code(entry.url) or ""
            office = extract_office_code_from_url(entry.url) or ""
            if code in PRIMARY_VPWW_CODES:
                primary_offices.add(office)
                latest_snap_key[(office, code)] = entry
            elif code in AUX_VPWW_CODES or code in {"VPHW50", "VPHW51"}:
                latest_snap_key[(office, code)] = entry
            else:
                non_snap.append(entry)

        keep_ids: set[str] = {e.entry_id for e in non_snap}
        for (office, code), entry in latest_snap_key.items():
            if code in AUX_VPWW_CODES and office in primary_offices:
                continue
            keep_ids.add(entry.entry_id)

        pending: list[AtomEntry] = []
        for entry in unseen:
            if entry.entry_id in keep_ids:
                pending.append(entry)
            else:
                self._cache.mark_entry_seen(entry.entry_id, entry.updated)

        if not pending:
            return (0, 0, 0, 0)

        sem = asyncio.Semaphore(self._max_concurrency)
        downloaded = await asyncio.gather(
            *(self._download_xml(client, sem, e) for e in pending),
            return_exceptions=True,
        )

        fetched = 0
        warnings_stored = 0
        tornadoes_stored = 0
        rivers_stored = 0
        for entry, outcome in zip(pending, downloaded, strict=True):
            if isinstance(outcome, BaseException):
                logger.warning("Failed to fetch JMA extra XML %s: %s", entry.url, outcome)
                continue
            _, xml_text = outcome
            try:
                w, t, r = self._ingest_extra_xml(entry, xml_text)
                fetched += 1
                warnings_stored += w
                tornadoes_stored += t
                rivers_stored += r
            except Exception as exc:
                logger.warning("Failed to parse JMA extra XML %s: %s", entry.url, exc)

        return (fetched, warnings_stored, tornadoes_stored, rivers_stored)

    async def _process_eqvol_entries(
        self,
        client: httpx.AsyncClient,
        entries: list[AtomEntry],
    ) -> tuple[int, int, int, int]:
        pending = [
            e
            for e in entries
            if extract_telegram_code(e.url) in _SUPPORTED_EQVOL_CODES
            and not self._cache.is_entry_seen(e.entry_id, e.updated)
        ]
        pending.sort(key=lambda e: _parse_entry_dt(e.updated))
        if not pending:
            return (0, 0, 0, 0)

        sem = asyncio.Semaphore(self._max_concurrency)
        downloaded = await asyncio.gather(
            *(self._download_xml(client, sem, e) for e in pending),
            return_exceptions=True,
        )

        fetched = 0
        eq_stored = 0
        tsunami_stored = 0
        volcano_stored = 0
        for entry, outcome in zip(pending, downloaded, strict=True):
            if isinstance(outcome, BaseException):
                logger.warning("Failed to fetch JMA eqvol XML %s: %s", entry.url, outcome)
                continue
            _, xml_text = outcome
            try:
                eq_c, ts_c, vo_c = self._ingest_eqvol_xml(entry, xml_text)
                fetched += 1
                eq_stored += eq_c
                tsunami_stored += ts_c
                volcano_stored += vo_c
            except Exception as exc:
                logger.warning("Failed to parse JMA eqvol XML %s: %s", entry.url, exc)

        return (fetched, eq_stored, tsunami_stored, volcano_stored)

    async def _poll_volcano_json(self, client: httpx.AsyncClient) -> int:
        try:
            resp = await client.get(self._volcano_warning_url)
            resp.raise_for_status()
            alerts = parse_volcano_warning_json(resp.json())
            return self._cache.replace_volcano_alerts_from_snapshot(alerts)
        except Exception as exc:
            logger.warning("Failed to fetch JMA volcano warning JSON: %s", exc)
            return 0

    async def _poll_r8_json_reconcile(self, client: httpx.AsyncClient) -> int:
        if not self._office_codes:
            return 0
        sem = asyncio.Semaphore(self._max_concurrency)

        async def _fetch_office(office: str) -> tuple[str, list[dict[str, object]]]:
            async with sem:
                resp = await client.get(f"{self._r8_warning_base_url}/{office}.json")
                resp.raise_for_status()
                return (office, resp.json())

        outcomes = await asyncio.gather(
            *(_fetch_office(code) for code in self._office_codes),
            return_exceptions=True,
        )
        stored = 0
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                logger.debug("Optional R8 JSON fetch skipped: %s", outcome)
                continue
            office, raw_data = outcome
            for snap in parse_r8_warning_json(office, raw_data):
                if self._cache.upsert_warning_snapshot(snap):
                    stored += 1
        return stored

    async def poll_once(self, *, bootstrap: bool | None = None) -> DisasterPollSummary:
        """Execute one disaster polling cycle (with optional cold-start long-feed bootstrap)."""
        own_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(timeout=self._timeout_seconds)
        do_bootstrap = (not self._bootstrapped) if bootstrap is None else bootstrap
        now_dt = datetime.now(UTC)
        now_mono = time.monotonic()

        extra_fetched = 0
        eqvol_fetched = 0
        warnings_stored = 0
        tornadoes_stored = 0
        rivers_stored = 0
        earthquakes_stored = 0
        tsunamis_stored = 0
        volcanoes_stored = 0

        try:
            # 1. Cold-start bootstrap from long-term XML feeds (deduplicated).
            if do_bootstrap:
                if self._extra_long_feed_url:
                    try:
                        long_extra = await self._fetch_atom_entries(
                            client, self._extra_long_feed_url, use_conditional=False
                        )
                        if long_extra:
                            selected = _select_bootstrap_extra_entries(long_extra, now=now_dt)
                            f, w, t, r = await self._process_extra_entries(client, selected)
                            extra_fetched += f
                            warnings_stored += w
                            tornadoes_stored += t
                            rivers_stored += r
                    except Exception as exc:
                        logger.warning("JMA extra_l.xml bootstrap failed: %s", exc)

                if self._eqvol_long_feed_url:
                    try:
                        long_eqvol = await self._fetch_atom_entries(
                            client, self._eqvol_long_feed_url, use_conditional=False
                        )
                        if long_eqvol:
                            f, eq_c, ts_c, vo_c = await self._process_eqvol_entries(
                                client, long_eqvol
                            )
                            eqvol_fetched += f
                            earthquakes_stored += eq_c
                            tsunamis_stored += ts_c
                            volcanoes_stored += vo_c
                    except Exception as exc:
                        logger.warning("JMA eqvol_l.xml bootstrap failed: %s", exc)

                self._bootstrapped = True

            # 2. High-frequency extra.xml conditional poll.
            try:
                extra_entries = await self._fetch_atom_entries(
                    client, self._extra_feed_url, use_conditional=True
                )
                if extra_entries:
                    f, w, t, r = await self._process_extra_entries(client, extra_entries)
                    extra_fetched += f
                    warnings_stored += w
                    tornadoes_stored += t
                    rivers_stored += r
            except Exception as exc:
                logger.warning("JMA extra.xml poll failed: %s", exc)

            # 3. High-frequency eqvol.xml conditional poll.
            try:
                eqvol_entries = await self._fetch_atom_entries(
                    client, self._eqvol_feed_url, use_conditional=True
                )
                if eqvol_entries:
                    f, eq_c, ts_c, vo_c = await self._process_eqvol_entries(client, eqvol_entries)
                    eqvol_fetched += f
                    earthquakes_stored += eq_c
                    tsunamis_stored += ts_c
                    volcanoes_stored += vo_c
            except Exception as exc:
                logger.warning("JMA eqvol.xml poll failed: %s", exc)

            # 4. Periodic standing volcano alerts snapshot (bosai/volcano/data/warning.json).
            if self._enable_volcano_json_poll and (
                self._last_volcano_poll == 0.0
                or (now_mono - self._last_volcano_poll) >= self._volcano_poll_interval_seconds
            ):
                volcanoes_stored += await self._poll_volcano_json(client)
                self._last_volcano_poll = now_mono

            # 5. Optional R8 JSON warning snapshot reconciliation (opt-in Option A toggle).
            if self._enable_r8_json_reconcile and (
                self._last_r8_poll == 0.0
                or (now_mono - self._last_r8_poll) >= self._volcano_poll_interval_seconds
            ):
                warnings_stored += await self._poll_r8_json_reconcile(client)
                self._last_r8_poll = now_mono

            pruned = self._cache.prune_old_disaster_data(
                earthquake_retention_days=self._earthquake_retention_days,
                now=now_dt,
            )
            return DisasterPollSummary(
                extra_fetched=extra_fetched,
                eqvol_fetched=eqvol_fetched,
                warnings_stored=warnings_stored,
                tornadoes_stored=tornadoes_stored,
                rivers_stored=rivers_stored,
                earthquakes_stored=earthquakes_stored,
                tsunamis_stored=tsunamis_stored,
                volcanoes_stored=volcanoes_stored,
                pruned_rows=pruned,
            )
        finally:
            if own_client:
                await client.aclose()

    async def run_forever(self) -> None:
        """Background loop that polls JMA disaster feeds periodically until cancelled."""
        while True:
            try:
                summary = await self.poll_once()
                logger.info(
                    "JMA disaster poll complete: extra=%d eqvol=%d warnings=%d "
                    "tornadoes=%d rivers=%d quakes=%d tsunamis=%d volcanoes=%d pruned=%d",
                    summary.extra_fetched,
                    summary.eqvol_fetched,
                    summary.warnings_stored,
                    summary.tornadoes_stored,
                    summary.rivers_stored,
                    summary.earthquakes_stored,
                    summary.tsunamis_stored,
                    summary.volcanoes_stored,
                    summary.pruned_rows,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("JMA disaster background poll failed")
            await asyncio.sleep(self._poll_interval_seconds)
