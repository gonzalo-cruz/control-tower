"""Open-Meteo weather and marine connector for the 8 Iberian nodes (D14)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from .base import BaseFeedClient
from .errors import FeedFetchError, FeedValidationError
from .models import WeatherObservation
from .nodes import IBERIAN_NODES, IberianNode
from .snapshots import DEFAULT_SNAPSHOT_DIR

FEED_NAME = "open_meteo_weather"
SNAPSHOT_FILENAME = "open_meteo_weather.json"
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"
SOURCE_URL = f"{WEATHER_URL} + {MARINE_URL}"

WEATHER_CURRENT_FIELDS = (
    "temperature_2m,wind_speed_10m,wind_gusts_10m,precipitation,rain"
)
WEATHER_HOURLY_FIELDS = "wind_gusts_10m,precipitation"
MARINE_CURRENT_FIELDS = "wave_height,wind_wave_height,swell_wave_height,wave_period"
MARINE_HOURLY_FIELDS = "wave_height"
FORECAST_DAYS = 3


def _parse_iso_utc(raw: Any) -> datetime:
    """Parse an Open-Meteo ISO timestamp as an aware UTC datetime."""
    if not isinstance(raw, str) or not raw.strip():
        raise FeedValidationError("Open-Meteo current payload has no timestamp")
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise FeedValidationError(f"Invalid Open-Meteo timestamp: {raw!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _as_optional_float(value: Any, field: str) -> float | None:
    """Validate a nullable numeric Open-Meteo current field."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FeedValidationError(f"Open-Meteo field {field!r} is not numeric")
    return float(value)


def _query_params(
    node: IberianNode,
    *,
    current: str,
    hourly: str,
) -> dict[str, str | int | float]:
    return {
        "latitude": node.latitude,
        "longitude": node.longitude,
        "current": current,
        "hourly": hourly,
        "timezone": "UTC",
        "forecast_days": FORECAST_DAYS,
    }


class OpenMeteoClient(BaseFeedClient[WeatherObservation]):
    """Fetch current weather and marine conditions for all 8 Iberian nodes."""

    feed_name = FEED_NAME
    snapshot_filename = SNAPSHOT_FILENAME

    def __init__(
        self,
        *,
        snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
        transport: httpx.BaseTransport | None = None,
        timeout_seconds: float = 60.0,
        max_attempts: int = 3,
        backoff_base_seconds: float = 0.25,
        sleep: Callable[[float], None] = time.sleep,
        persist_snapshots: bool = True,
    ) -> None:
        """Configure HTTP retry policy and snapshot storage."""
        super().__init__(
            snapshot_dir=snapshot_dir,
            transport=transport,
            timeout_seconds=timeout_seconds,
            max_attempts=max_attempts,
            backoff_base_seconds=backoff_base_seconds,
            sleep=sleep,
            persist_snapshots=persist_snapshots,
        )

    def _fetch_live_payload(
        self, client: httpx.Client
    ) -> tuple[dict[str, Any], str, int]:
        weather_payloads: dict[str, Any] = {}
        marine_payloads: dict[str, Any] = {}
        attempts_total = 0
        try:
            for node in IBERIAN_NODES:
                weather_payload, attempts = self._fetcher.get_json(
                    client,
                    WEATHER_URL,
                    params=_query_params(
                        node,
                        current=WEATHER_CURRENT_FIELDS,
                        hourly=WEATHER_HOURLY_FIELDS,
                    ),
                )
                attempts_total += attempts
                weather_payloads[node.node_id] = weather_payload
                marine_payload, attempts = self._fetcher.get_json(
                    client,
                    MARINE_URL,
                    params=_query_params(
                        node,
                        current=MARINE_CURRENT_FIELDS,
                        hourly=MARINE_HOURLY_FIELDS,
                    ),
                )
                attempts_total += attempts
                marine_payloads[node.node_id] = marine_payload
        except FeedFetchError as exc:
            raise FeedFetchError(
                str(exc),
                attempts=attempts_total + exc.attempts,
            ) from exc
        return (
            {"weather": weather_payloads, "marine": marine_payloads},
            SOURCE_URL,
            attempts_total,
        )

    def _normalize_payload(
        self, payload: dict[str, Any], *, fetched_at: datetime
    ) -> tuple[WeatherObservation, ...]:
        weather_map = payload.get("weather")
        marine_map = payload.get("marine")
        if not isinstance(weather_map, dict) or not isinstance(marine_map, dict):
            raise FeedValidationError(
                "Open-Meteo snapshot payload needs weather and marine mappings"
            )
        missing = [
            node.node_id
            for node in IBERIAN_NODES
            if node.node_id not in weather_map or node.node_id not in marine_map
        ]
        if missing:
            raise FeedValidationError(
                "Open-Meteo payload missing nodes: " + ", ".join(missing)
            )
        records: list[WeatherObservation] = []
        for node in IBERIAN_NODES:
            weather_raw = weather_map.get(node.node_id)
            marine_raw = marine_map.get(node.node_id)
            if not isinstance(weather_raw, dict) or not isinstance(marine_raw, dict):
                raise FeedValidationError(
                    f"Open-Meteo payload for {node.node_id} must be objects"
                )
            weather_current = weather_raw.get("current")
            marine_current = marine_raw.get("current")
            if not isinstance(weather_current, dict) or not isinstance(
                marine_current, dict
            ):
                raise FeedValidationError(
                    f"Open-Meteo payload for {node.node_id} lacks current block"
                )
            observed_at = _parse_iso_utc(weather_current.get("time"))
            records.append(
                WeatherObservation(
                    node_id=node.node_id,
                    node_name=node.name,
                    province=node.province,
                    latitude=node.latitude,
                    longitude=node.longitude,
                    coastal=node.coastal,
                    observed_at=observed_at,
                    temperature_c=_as_optional_float(
                        weather_current.get("temperature_2m"), "temperature_2m"
                    ),
                    wind_speed_kmh=_as_optional_float(
                        weather_current.get("wind_speed_10m"), "wind_speed_10m"
                    ),
                    wind_gusts_kmh=_as_optional_float(
                        weather_current.get("wind_gusts_10m"), "wind_gusts_10m"
                    ),
                    precipitation_mm=_as_optional_float(
                        weather_current.get("precipitation"), "precipitation"
                    ),
                    rain_mm=_as_optional_float(weather_current.get("rain"), "rain"),
                    wave_height_m=_as_optional_float(
                        marine_current.get("wave_height"), "wave_height"
                    ),
                    wind_wave_height_m=_as_optional_float(
                        marine_current.get("wind_wave_height"),
                        "wind_wave_height",
                    ),
                    swell_wave_height_m=_as_optional_float(
                        marine_current.get("swell_wave_height"),
                        "swell_wave_height",
                    ),
                    wave_period_s=_as_optional_float(
                        marine_current.get("wave_period"), "wave_period"
                    ),
                    raw_weather_json=json.dumps(
                        weather_raw,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                    raw_marine_json=json.dumps(
                        marine_raw,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                )
            )
        return tuple(records)
