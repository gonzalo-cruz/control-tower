"""OSRM road-distance, duration and GeoJSON polyline connector (D14)."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from .base import BaseFeedClient
from .errors import FeedFetchError, FeedValidationError
from .models import LineStringGeometry, OsrmRoute
from .nodes import NODE_BY_ID, OSRM_ROUTE_SPECS
from .snapshots import DEFAULT_SNAPSHOT_DIR

FEED_NAME = "osrm_routes"
SNAPSHOT_FILENAME = "osrm_routes.json"
DEFAULT_BASE_URL = "https://router.project-osrm.org"
ROUTE_OVERVIEW = "simplified"


def _as_positive_float(value: Any, field: str) -> float:
    """Validate a strictly positive numeric OSRM route field."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FeedValidationError(f"OSRM route field {field!r} is not numeric")
    number = float(value)
    if number <= 0.0:
        raise FeedValidationError(f"OSRM route field {field!r} must be positive")
    return number


class OsrmRouteClient(BaseFeedClient[OsrmRoute]):
    """Fetch real motorway distances, durations and polylines from OSRM."""

    feed_name = FEED_NAME
    snapshot_filename = SNAPSHOT_FILENAME

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
        transport: httpx.BaseTransport | None = None,
        timeout_seconds: float = 60.0,
        max_attempts: int = 3,
        backoff_base_seconds: float = 0.25,
        sleep: Callable[[float], None] = time.sleep,
        persist_snapshots: bool = True,
    ) -> None:
        """Configure the OSRM endpoint, retry policy and snapshot storage."""
        super().__init__(
            snapshot_dir=snapshot_dir,
            transport=transport,
            timeout_seconds=timeout_seconds,
            max_attempts=max_attempts,
            backoff_base_seconds=backoff_base_seconds,
            sleep=sleep,
            persist_snapshots=persist_snapshots,
        )
        self._base_url = base_url.rstrip("/")

    def _fetch_live_payload(
        self, client: httpx.Client
    ) -> tuple[dict[str, Any], str, int]:
        routes_payload: dict[str, Any] = {}
        attempts_total = 0
        try:
            for spec in OSRM_ROUTE_SPECS:
                source = NODE_BY_ID[spec.source_node_id]
                target = NODE_BY_ID[spec.target_node_id]
                coordinates = (
                    f"{source.longitude},{source.latitude};"
                    f"{target.longitude},{target.latitude}"
                )
                url = f"{self._base_url}/route/v1/driving/{coordinates}"
                payload, attempts = self._fetcher.get_json(
                    client,
                    url,
                    params={
                        "overview": ROUTE_OVERVIEW,
                        "geometries": "geojson",
                        "steps": "false",
                    },
                )
                attempts_total += attempts
                routes_payload[spec.route_id] = payload
        except FeedFetchError as exc:
            raise FeedFetchError(
                str(exc),
                attempts=attempts_total + exc.attempts,
            ) from exc
        return (
            {"routes": routes_payload},
            f"{self._base_url}/route/v1/driving",
            attempts_total,
        )

    def _normalize_payload(
        self, payload: dict[str, Any], *, fetched_at: datetime
    ) -> tuple[OsrmRoute, ...]:
        del fetched_at
        routes_map = payload.get("routes")
        if not isinstance(routes_map, dict):
            raise FeedValidationError("OSRM snapshot payload needs a routes mapping")
        records: list[OsrmRoute] = []
        missing: list[str] = []
        for spec in OSRM_ROUTE_SPECS:
            raw = routes_map.get(spec.route_id)
            if not isinstance(raw, dict):
                missing.append(spec.route_id)
                continue
            if raw.get("code") != "Ok":
                raise FeedValidationError(
                    f"OSRM route {spec.route_id} returned code {raw.get('code')!r}"
                )
            routes = raw.get("routes")
            if not isinstance(routes, list) or not routes:
                raise FeedValidationError(
                    f"OSRM route {spec.route_id} has no routes array"
                )
            route = routes[0]
            if not isinstance(route, dict):
                raise FeedValidationError(
                    f"OSRM route {spec.route_id} has malformed route object"
                )
            distance_m = _as_positive_float(route.get("distance"), "distance")
            duration_s = _as_positive_float(route.get("duration"), "duration")
            geometry_raw = route.get("geometry")
            if not isinstance(geometry_raw, dict):
                raise FeedValidationError(
                    f"OSRM route {spec.route_id} has no GeoJSON geometry"
                )
            geometry = LineStringGeometry.model_validate(geometry_raw)
            records.append(
                OsrmRoute(
                    route_id=spec.route_id,
                    source_node_id=spec.source_node_id,
                    target_node_id=spec.target_node_id,
                    corridor=spec.corridor,
                    distance_km=round(distance_m / 1000.0, 3),
                    duration_hours=round(duration_s / 3600.0, 4),
                    geometry=geometry,
                )
            )
        if missing:
            raise FeedValidationError(
                "OSRM snapshot payload missing routes: " + ", ".join(missing)
            )
        return tuple(records)
