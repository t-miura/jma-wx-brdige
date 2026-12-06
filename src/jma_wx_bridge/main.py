"""FastAPI application entrypoint."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import urlencode

import httpx
from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse

from jma_wx_bridge.cache import SQLiteCache
from jma_wx_bridge.config import Settings
from jma_wx_bridge.geo import GeoRouter, JMADictionary, TsunamiAreaRouter, VolcanoCatalog
from jma_wx_bridge.jma import AreaForecast, JMADisasterWorker, JMAWorker
from jma_wx_bridge.translator import (
    translate_alerts_to_noaa_atom,
    translate_earthquakes_to_quakeml,
    translate_forecast,
    translate_volcanoes_to_usgs_hans,
)

BRIDGE_USER_AGENT = "JMA-WX-Bridge/0.2 (+https://github.com/t-miura/JMA-WX-Bridge)"


def _parse_var_list(values: list[str] | None) -> list[str]:
    """Parse comma-separated or repeated Open-Meteo variable query params."""
    if not values:
        return []
    result: list[str] = []
    for item in values:
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned:
                result.append(cleaned)
    return result


def _parse_point_param(point: str | None) -> tuple[float, float] | None:
    """Parse NOAA 'lat,lon' point query parameter."""
    if not point or "," not in point:
        return None
    parts = point.split(",", 1)
    try:
        lat = float(parts[0].strip())
        lon = float(parts[1].strip())
    except ValueError:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return (lat, lon)


def _parse_fdsn_time(raw: str | None) -> float | None:
    """Parse FDSN starttime/endtime (YYYY-MM-DD or ISO-8601) into a UTC epoch timestamp."""
    if not raw or not raw.strip():
        return None
    cleaned = raw.strip()
    try:
        if len(cleaned) == 10 and cleaned[4] == "-" and cleaned[7] == "-":
            dt = datetime.fromisoformat(f"{cleaned}T00:00:00+00:00")
        else:
            dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except ValueError:
        return None


async def _proxy_upstream(
    *,
    namespace: str,
    upstream_url: str,
    params: list[tuple[str, str]],
    source_name: str,
    cache: SQLiteCache,
    http_client: httpx.AsyncClient,
    extra_headers: dict[str, str] | None = None,
    error_reason: str = "Upstream API unavailable and no cache.",
) -> Response:
    """Forward request upstream, caching 200s and falling back to stale cache on error."""
    cache_key = (
        f"{namespace}:{urlencode(sorted(params))}" if namespace else urlencode(sorted(params))
    )

    try:
        upstream = await http_client.get(upstream_url, params=params, headers=extra_headers)
        if upstream.status_code < 500:
            content_type = upstream.headers.get("content-type", "application/json")
            if upstream.status_code == 200:
                cache.save_passthrough_cache(
                    cache_key,
                    status_code=upstream.status_code,
                    content_type=content_type,
                    body=upstream.content,
                )
            return Response(
                content=upstream.content,
                status_code=upstream.status_code,
                media_type=content_type,
                headers={"X-JMA-WX-Source": source_name},
            )
    except httpx.RequestError:
        pass

    stale = cache.get_passthrough_cache(cache_key)
    if stale is not None:
        return Response(
            content=stale.body,
            status_code=stale.status_code,
            media_type=stale.content_type,
            headers={"X-JMA-WX-Source": f"{source_name}-stale-cache"},
        )

    return JSONResponse(
        status_code=502,
        content={"error": True, "reason": error_reason},
    )


async def _proxy_open_meteo(
    request: Request,
    settings: Settings,
    cache: SQLiteCache,
    http_client: httpx.AsyncClient,
) -> Response:
    """Forward request to Open-Meteo, caching 200s and falling back to stale cache on error."""
    return await _proxy_upstream(
        namespace="open_meteo",
        upstream_url=settings.open_meteo_base_url,
        params=list(request.query_params.multi_items()),
        source_name="open-meteo",
        cache=cache,
        http_client=http_client,
        error_reason="Upstream Open-Meteo API unavailable and no cache.",
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize shared resources and background JMA workers on startup."""
    settings = Settings()
    cache = SQLiteCache(settings.db_path)
    geo_router = GeoRouter.from_file(settings.geojson_path)
    tsunami_router = TsunamiAreaRouter.from_file(settings.tsunami_geojson_path)
    volcano_catalog = VolcanoCatalog.from_file(settings.volcano_catalog_path)
    dictionary = JMADictionary.from_file(settings.dictionary_path)
    http_client = httpx.AsyncClient(
        timeout=settings.request_timeout_seconds,
        headers={"User-Agent": BRIDGE_USER_AGENT},
    )
    worker = JMAWorker(
        cache,
        feed_url=settings.jma_regular_feed_url,
        poll_interval_seconds=settings.poll_interval_minutes * 60.0,
        retention_days=settings.cache_retention_days,
        timeout_seconds=settings.request_timeout_seconds,
    )
    disaster_worker = JMADisasterWorker(
        cache,
        extra_feed_url=settings.jma_extra_feed_url,
        extra_long_feed_url=settings.jma_extra_long_feed_url,
        eqvol_feed_url=settings.jma_eqvol_feed_url,
        eqvol_long_feed_url=settings.jma_eqvol_long_feed_url,
        r8_warning_base_url=settings.jma_r8_warning_base_url,
        volcano_warning_url=settings.jma_volcano_warning_url,
        office_codes=geo_router.office_codes,
        enable_r8_json_reconcile=settings.enable_r8_json_reconcile,
        enable_volcano_json_poll=settings.enable_volcano_json_poll,
        poll_interval_seconds=float(settings.alert_poll_interval_seconds),
        volcano_poll_interval_seconds=settings.volcano_poll_interval_minutes * 60.0,
        earthquake_retention_days=settings.earthquake_retention_days,
        timeout_seconds=settings.request_timeout_seconds,
    )

    app.state.settings = settings
    app.state.cache = cache
    app.state.geo_router = geo_router
    app.state.tsunami_router = tsunami_router
    app.state.volcano_catalog = volcano_catalog
    app.state.dictionary = dictionary
    app.state.http_client = http_client
    app.state.jma_worker = worker
    app.state.disaster_worker = disaster_worker

    tasks: list[asyncio.Task[None]] = []
    if settings.enable_background_poll:
        tasks.append(asyncio.create_task(worker.run_forever()))
        if settings.enable_disaster_poll:
            tasks.append(asyncio.create_task(disaster_worker.run_forever()))

    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await http_client.aclose()
        cache.close()


app = FastAPI(title="JMA-WX-Bridge", version="0.2.0", lifespan=lifespan)


@app.get("/healthz")
async def healthz(request: Request) -> dict[str, object]:
    """Return service health, loaded dataset counts, and cached record counts."""
    router: GeoRouter = request.app.state.geo_router
    tsunami_router: TsunamiAreaRouter = request.app.state.tsunami_router
    volcano_catalog: VolcanoCatalog = request.app.state.volcano_catalog
    dictionary: JMADictionary = request.app.state.dictionary
    cache: SQLiteCache = request.app.state.cache
    return {
        "status": "ok",
        "areas_loaded": router.area_count,
        "tsunami_areas_loaded": tsunami_router.area_count,
        "volcanoes_loaded": volcano_catalog.count,
        "dictionary_entries": dictionary.entry_count,
        "cached_forecasts": cache.count_forecasts(),
        "cached_weekly_forecasts": cache.count_weekly_forecasts(),
        "cached_warning_snapshots": cache.count_warning_snapshots(),
        "cached_river_floods": cache.count_active_river_floods(),
        "cached_tsunami_alerts": cache.count_active_tsunami_alerts(),
        "cached_earthquakes": cache.count_earthquakes(),
        "cached_volcano_alerts": cache.count_active_volcano_alerts(),
    }


@app.get("/v1/forecast")
async def forecast(
    request: Request,
    latitude: Annotated[float, Query(ge=-90.0, le=90.0)],
    longitude: Annotated[float, Query(ge=-180.0, le=180.0)],
    hourly: Annotated[list[str] | None, Query()] = None,
    daily: Annotated[list[str] | None, Query()] = None,
    current: Annotated[list[str] | None, Query()] = None,
    timezone: Annotated[str, Query()] = "GMT",
    temperature_unit: Annotated[str, Query()] = "celsius",
    wind_speed_unit: Annotated[str, Query()] = "kmh",
    forecast_days: Annotated[int, Query(ge=1, le=16)] = 3,
) -> Response:
    """Serve JMA-backed Open-Meteo forecasts for Japan, or passthrough to Open-Meteo."""
    started = time.perf_counter()
    router: GeoRouter = request.app.state.geo_router
    cache: SQLiteCache = request.app.state.cache
    settings: Settings = request.app.state.settings
    http_client: httpx.AsyncClient = request.app.state.http_client

    area = router.resolve(latitude, longitude)
    if area is not None:
        recent = cache.get_recent_forecasts(
            area.class10_code, office_code=area.office_code, limit=8
        )
        weekly = cache.get_latest_weekly_forecast(area.class10_code, office_code=area.office_code)
        if recent or weekly is not None:
            cached = (
                recent[-1]
                if recent
                else AreaForecast(
                    office_code=area.office_code,
                    class10_code=area.class10_code,
                    area_name=area.name,
                    report_datetime=weekly.report_datetime if weekly is not None else "",
                )
            )
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            payload = translate_forecast(
                cached,
                latitude=latitude,
                longitude=longitude,
                hourly=_parse_var_list(hourly),
                daily=_parse_var_list(daily),
                current=_parse_var_list(current),
                timezone=timezone,
                temperature_unit=temperature_unit,
                wind_speed_unit=wind_speed_unit,
                forecast_days=forecast_days,
                generationtime_ms=elapsed_ms,
                now=datetime.now(UTC),
                history=recent[:-1] if recent else None,
                weekly=weekly,
            )
            return JSONResponse(
                content=payload,
                headers={
                    "X-JMA-WX-Source": "jma-cache",
                    "X-JMA-Area-Code": area.class10_code,
                },
            )

    return await _proxy_open_meteo(request, settings, cache, http_client)


@app.get("/alerts/active.atom")
async def active_alerts_atom(
    request: Request,
    point: Annotated[str | None, Query()] = None,
    min_level: Annotated[int | None, Query(ge=1, le=7)] = None,
    lang: Annotated[str | None, Query()] = None,
) -> Response:
    """Serve JMA disaster alerts in NOAA CAP Atom XML for Japan, or passthrough to NOAA NWS."""
    router: GeoRouter = request.app.state.geo_router
    tsunami_router: TsunamiAreaRouter = request.app.state.tsunami_router
    dictionary: JMADictionary = request.app.state.dictionary
    cache: SQLiteCache = request.app.state.cache
    settings: Settings = request.app.state.settings
    http_client: httpx.AsyncClient = request.app.state.http_client

    coords = _parse_point_param(point)
    if coords is not None:
        lat, lon = coords
        area = router.resolve(lat, lon)
        if area is not None:
            now_utc = datetime.now(UTC)
            effective_min_level = min_level if min_level is not None else settings.alert_min_level
            effective_lang = lang or settings.alert_language

            warnings = cache.get_active_warnings_for_area(area.class10_code)
            tornado = cache.get_active_tornado_alert(area.class10_code, now=now_utc)
            river_floods = cache.get_active_river_floods_for_office(area.office_code)
            tsunami_codes = tsunami_router.resolve(
                lat, lon, max_distance_km=settings.tsunami_coastal_radius_km
            )
            tsunamis = cache.get_active_tsunami_alerts(tsunami_codes, now=now_utc)

            xml_text = translate_alerts_to_noaa_atom(
                area=area,
                warnings=warnings,
                tornado=tornado,
                river_floods=river_floods,
                tsunamis=tsunamis,
                dictionary=dictionary,
                min_level=effective_min_level,
                language=effective_lang,
                feed_url=str(request.url),
                now=now_utc,
            )
            return Response(
                content=xml_text,
                status_code=200,
                media_type="application/atom+xml; charset=utf-8",
                headers={
                    "X-JMA-WX-Source": "jma-cache",
                    "X-JMA-Area-Code": area.class10_code,
                },
            )

    # Passthrough non-Japan coordinates or non-point queries (e.g. ?area=WA) to NOAA NWS.
    passthrough_params = [
        (k, v) for k, v in request.query_params.multi_items() if k not in {"min_level", "lang"}
    ]
    return await _proxy_upstream(
        namespace="noaa_alerts",
        upstream_url=settings.noaa_alerts_base_url,
        params=passthrough_params,
        source_name="noaa",
        cache=cache,
        http_client=http_client,
        extra_headers={
            "User-Agent": BRIDGE_USER_AGENT,
            "Accept": "application/atom+xml",
        },
        error_reason="Upstream NOAA Alerts API unavailable and no cache.",
    )


@app.get("/fdsnws/event/1/query")
async def fdsn_earthquake_query(
    request: Request,
    format: Annotated[str, Query()] = "xml",
    latitude: Annotated[float | None, Query(ge=-90.0, le=90.0)] = None,
    longitude: Annotated[float | None, Query(ge=-180.0, le=180.0)] = None,
    maxradiuskm: Annotated[float | None, Query(ge=0.0)] = None,
    minmagnitude: Annotated[float | None, Query()] = None,
    starttime: Annotated[str | None, Query()] = None,
    endtime: Annotated[str | None, Query()] = None,
    limit: Annotated[int | None, Query(ge=1, le=20000)] = None,
    orderby: Annotated[str, Query()] = "time",
    nodata: Annotated[int, Query()] = 200,
    lang: Annotated[str | None, Query()] = None,
) -> Response:
    """Serve JMA VXSE52/VXSE53 earthquakes as USGS QuakeML 1.2 for Japan, else passthrough."""
    router: GeoRouter = request.app.state.geo_router
    dictionary: JMADictionary = request.app.state.dictionary
    cache: SQLiteCache = request.app.state.cache
    settings: Settings = request.app.state.settings
    http_client: httpx.AsyncClient = request.app.state.http_client

    fmt = (format or "xml").strip().lower()
    if latitude is not None and longitude is not None and fmt in {"xml", "quakeml"}:
        area = router.resolve(latitude, longitude)
        if area is not None:
            start_epoch = _parse_fdsn_time(starttime)
            end_epoch = _parse_fdsn_time(endtime)
            effective_lang = lang or settings.alert_language

            events = cache.get_earthquakes(
                start_epoch=start_epoch,
                end_epoch=end_epoch,
                min_magnitude=minmagnitude,
            )
            xml_text, count = translate_earthquakes_to_quakeml(
                events,
                latitude=latitude,
                longitude=longitude,
                max_radius_km=maxradiuskm,
                min_magnitude=minmagnitude,
                limit=limit,
                orderby=orderby,
                dictionary=dictionary,
                language=effective_lang,
                public_id=f"quakeml:jma.go.jp{request.url.path}",
                now=datetime.now(UTC),
            )
            if count == 0 and nodata == 204:
                return Response(
                    status_code=204,
                    headers={
                        "X-JMA-WX-Source": "jma-cache",
                        "X-JMA-Event-Count": "0",
                    },
                )
            return Response(
                content=xml_text,
                status_code=200,
                media_type="application/xml; charset=utf-8",
                headers={
                    "X-JMA-WX-Source": "jma-cache",
                    "X-JMA-Event-Count": str(count),
                },
            )

    passthrough_params = [
        (k, v) for k, v in request.query_params.multi_items() if k and k not in {"lang"}
    ]
    return await _proxy_upstream(
        namespace="usgs_quake",
        upstream_url=settings.usgs_quake_base_url,
        params=passthrough_params,
        source_name="usgs",
        cache=cache,
        http_client=http_client,
        error_reason="Upstream USGS Earthquake API unavailable and no cache.",
    )


@app.get("/hans-public/api/volcano/getCapElevated")
async def usgs_volcano_elevated(
    request: Request,
    lang: Annotated[str | None, Query()] = None,
) -> Response:
    """Return elevated Japan volcanoes (JMA) merged with upstream USGS HANS elevated volcanoes."""
    volcano_catalog: VolcanoCatalog = request.app.state.volcano_catalog
    dictionary: JMADictionary = request.app.state.dictionary
    cache: SQLiteCache = request.app.state.cache
    settings: Settings = request.app.state.settings
    http_client: httpx.AsyncClient = request.app.state.http_client

    effective_lang = lang or settings.alert_language
    jma_alerts = cache.get_active_volcano_alerts()
    jma_items = translate_volcanoes_to_usgs_hans(
        jma_alerts,
        catalog=volcano_catalog,
        dictionary=dictionary,
        language=effective_lang,
    )

    usgs_items: list[dict[str, Any]] = []
    source_header = "jma-cache-only"
    cache_key = "usgs_volcano:getCapElevated"

    try:
        upstream = await http_client.get(settings.usgs_volcano_base_url)
        if upstream.status_code == 200:
            parsed = upstream.json()
            if isinstance(parsed, list):
                usgs_items = parsed
                cache.save_passthrough_cache(
                    cache_key,
                    status_code=200,
                    content_type="application/json",
                    body=upstream.content,
                )
                source_header = "jma-usgs-merged"
    except (httpx.RequestError, ValueError):
        stale = cache.get_passthrough_cache(cache_key)
        if stale is not None:
            try:
                parsed_stale = json.loads(stale.body.decode("utf-8"))
                if isinstance(parsed_stale, list):
                    usgs_items = parsed_stale
                    source_header = "jma-usgs-stale-merged"
            except (UnicodeDecodeError, ValueError):
                pass

    return JSONResponse(
        content=jma_items + usgs_items,
        headers={
            "X-JMA-WX-Source": source_header,
            "X-JMA-Volcano-Count": str(len(jma_items)),
        },
    )
