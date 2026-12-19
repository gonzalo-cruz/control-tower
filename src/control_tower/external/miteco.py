"""MITECO Spanish retail fuel price connector (Gasoleo A, zero API key, D14)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from pydantic import ValidationError

from .base import BaseFeedClient
from .errors import FeedFetchError, FeedValidationError
from .models import ProvinceFuelPrice
from .nodes import IBERIAN_NODES
from .snapshots import DEFAULT_SNAPSHOT_DIR

FEED_NAME = "miteco_fuel_prices"
SNAPSHOT_FILENAME = "miteco_fuel_prices.json"
PRODUCT_ID = "4"
PRODUCT_NAME = "Gasóleo A"
PRODUCT_FIELD = "Precio Gasoleo A"
PRIMARY_BASE_URL = (
    "https://sedeaplicaciones.minetur.gob.es/ServiciosRESTCarburantes/"
    "PreciosCarburantes"
)
FALLBACK_BASE_URL = (
    "https://energia.serviciosmin.gob.es/ServiciosRestCarburantes/PreciosCarburantes"
)
DEFAULT_BASE_URLS: tuple[str, ...] = (PRIMARY_BASE_URL, FALLBACK_BASE_URL)

_MADRID_TZ = ZoneInfo("Europe/Madrid")
_PROVINCE_NAMES: dict[str, str] = {
    node.province_id: node.province for node in IBERIAN_NODES
}
_TARGET_PROVINCE_IDS = frozenset(_PROVINCE_NAMES)


def _parse_observed_at(raw: Any) -> datetime:
    """Parse a MITECO ``dd/mm/YYYY HH:MM:SS`` timestamp into UTC."""
    if not isinstance(raw, str) or not raw.strip():
        raise FeedValidationError("MITECO payload has no Fecha timestamp")
    text = raw.strip()
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            naive = datetime.strptime(text, fmt)  # noqa: DTZ007
        except ValueError:
            continue
        return naive.replace(tzinfo=_MADRID_TZ).astimezone(UTC)
    raise FeedValidationError(f"Unparseable MITECO Fecha timestamp: {raw!r}")


def _parse_price(raw: Any) -> float | None:
    """Parse a Spanish-decimal EUR/litre string, returning ``None`` if blank."""
    if not isinstance(raw, str):
        return None
    text = raw.strip().replace(" ", "")
    if not text:
        return None
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        value = float(text)
    except ValueError:
        return None
    if 0.0 < value < 10.0:
        return value
    return None


def _iter_province_responses(
    payload: dict[str, Any],
) -> Iterator[tuple[str | None, dict[str, Any]]]:
    """Yield ``(province_key, response)`` pairs from full or combined payloads."""
    if "ListaEESSPrecio" in payload:
        yield None, payload
        return
    responses_obj = payload.get("responses", payload)
    if not isinstance(responses_obj, dict):
        raise FeedValidationError("MITECO payload has no station list mapping")
    yielded = False
    for key, value in responses_obj.items():
        if isinstance(value, dict) and "ListaEESSPrecio" in value:
            yielded = True
            yield str(key), value
    if not yielded:
        raise FeedValidationError("MITECO payload contains no ListaEESSPrecio")


def group_target_province_responses(payload: dict[str, Any]) -> dict[str, Any]:
    """Group a national MITECO response into compact per-province payloads."""
    if "ListaEESSPrecio" not in payload:
        return payload
    rows = payload.get("ListaEESSPrecio")
    if not isinstance(rows, list):
        raise FeedValidationError("MITECO ListaEESSPrecio must be a list")
    grouped: dict[str, list[dict[str, Any]]] = {
        province_id: [] for province_id in sorted(_TARGET_PROVINCE_IDS)
    }
    for row in rows:
        if not isinstance(row, dict):
            continue
        province_id = row.get("IDProvincia")
        if isinstance(province_id, str) and province_id in grouped:
            grouped[province_id].append(row)
    fecha = payload.get("Fecha")
    responses: dict[str, Any] = {
        province_id: {
            "Fecha": fecha,
            "ListaEESSPrecio": grouped[province_id],
        }
        for province_id in sorted(grouped)
        if grouped[province_id]
    }
    if not responses:
        raise FeedValidationError("MITECO payload has no stations for target provinces")
    return {"responses": responses}


class MitecoFuelClient(BaseFeedClient[ProvinceFuelPrice]):
    """Fetch and aggregate provincial Gasoleo A prices from MITECO."""

    feed_name = FEED_NAME
    snapshot_filename = SNAPSHOT_FILENAME

    def __init__(
        self,
        *,
        base_urls: tuple[str, ...] = DEFAULT_BASE_URLS,
        snapshot_dir: Path = DEFAULT_SNAPSHOT_DIR,
        transport: httpx.BaseTransport | None = None,
        timeout_seconds: float = 60.0,
        max_attempts: int = 3,
        backoff_base_seconds: float = 0.25,
        sleep: Callable[[float], None] = time.sleep,
        persist_snapshots: bool = True,
    ) -> None:
        """Configure MITECO endpoint fallbacks and snapshot storage."""
        if not base_urls:
            raise ValueError("base_urls must contain at least one endpoint")
        super().__init__(
            snapshot_dir=snapshot_dir,
            transport=transport,
            timeout_seconds=timeout_seconds,
            max_attempts=max_attempts,
            backoff_base_seconds=backoff_base_seconds,
            sleep=sleep,
            persist_snapshots=persist_snapshots,
        )
        self._base_urls = base_urls

    def _snapshot_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return group_target_province_responses(payload)

    def _snapshot_source_date(self, payload: dict[str, Any]) -> str | None:
        raw_date: Any = None
        if "ListaEESSPrecio" in payload:
            raw_date = payload.get("Fecha")
        else:
            responses = payload.get("responses", payload)
            if isinstance(responses, dict):
                for response in responses.values():
                    if isinstance(response, dict):
                        raw_date = response.get("Fecha")
                        break
        try:
            observed_at = _parse_observed_at(raw_date)
        except FeedValidationError:
            return None
        return observed_at.astimezone(_MADRID_TZ).date().isoformat()

    def _fetch_live_payload(
        self, client: httpx.Client
    ) -> tuple[dict[str, Any], str, int]:
        attempts_total = 0
        errors: list[str] = []
        for base_url in self._base_urls:
            url = f"{base_url.rstrip('/')}/EstacionesTerrestres/"
            try:
                payload, attempts = self._fetcher.get_json(client, url)
            except FeedFetchError as exc:
                attempts_total += exc.attempts
                errors.append(f"{base_url}: {exc}")
                continue
            attempts_total += attempts
            try:
                self._normalize_payload(payload, fetched_at=datetime.now(tz=UTC))
            except (
                FeedValidationError,
                ValidationError,
                ValueError,
                KeyError,
                TypeError,
            ) as exc:
                errors.append(f"{base_url}: invalid payload: {exc}")
                continue
            return payload, url, attempts_total
        raise FeedFetchError(
            "MITECO live fetch failed across "
            f"{len(self._base_urls)} endpoints: {'; '.join(errors)}",
            attempts=attempts_total or 1,
        )

    def _normalize_payload(
        self, payload: dict[str, Any], *, fetched_at: datetime
    ) -> tuple[ProvinceFuelPrice, ...]:
        prices_by_province: dict[str, list[float]] = {}
        observed_by_province: dict[str, datetime] = {}
        for province_key, response in _iter_province_responses(payload):
            raw_date = response.get("Fecha")
            observed_at: datetime | None
            try:
                observed_at = _parse_observed_at(raw_date)
            except FeedValidationError:
                observed_at = None
            rows = response.get("ListaEESSPrecio")
            if not isinstance(rows, list):
                raise FeedValidationError("MITECO ListaEESSPrecio must be a list")
            for row in rows:
                if not isinstance(row, dict):
                    continue
                province_id = row.get("IDProvincia")
                if not isinstance(province_id, str) or province_id not in (
                    _TARGET_PROVINCE_IDS
                ):
                    if province_key in _TARGET_PROVINCE_IDS:
                        province_id = province_key
                    else:
                        continue
                price = _parse_price(row.get(PRODUCT_FIELD))
                if price is None:
                    continue
                prices_by_province.setdefault(province_id, []).append(price)
                if observed_at is not None:
                    observed_by_province[province_id] = observed_at
        missing = sorted(_TARGET_PROVINCE_IDS - set(prices_by_province))
        if missing:
            raise FeedValidationError(
                "MITECO payload has no Gasoleo A prices for provinces: "
                + ", ".join(missing)
            )
        records: list[ProvinceFuelPrice] = []
        for province_id in sorted(prices_by_province):
            prices = prices_by_province[province_id]
            records.append(
                ProvinceFuelPrice(
                    province_id=province_id,
                    province_name=_PROVINCE_NAMES[province_id],
                    product_id=PRODUCT_ID,
                    product_name=PRODUCT_NAME,
                    price_eur_per_l=round(sum(prices) / len(prices), 4),
                    min_price_eur_per_l=round(min(prices), 4),
                    max_price_eur_per_l=round(max(prices), 4),
                    station_count=len(prices),
                    observed_at=observed_by_province.get(province_id, fetched_at),
                )
            )
        return tuple(records)
