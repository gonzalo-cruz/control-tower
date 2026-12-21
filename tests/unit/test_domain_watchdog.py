"""Unit invariants for pure deterministic watchdog threshold/EWMA rules."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from control_tower.domain.watchdog import (
    WatchdogObservation,
    WatchdogThreshold,
    build_watchdog_alert,
    canonical_json_sha256,
    default_watchdog_policy,
    evaluate_observation,
    update_ewma,
)


def _obs(source: str, metric: str, value: float) -> WatchdogObservation:
    return WatchdogObservation(
        source=source,
        entity_id="entity-1",
        metric=metric,
        value=value,
        unit="u",
        observed_at=datetime(2026, 12, 21, 8, 0, tzinfo=UTC),
        telemetry_sha256="a" * 64,
    )


def test_default_policy_covers_five_feeds_and_erp() -> None:
    policy = default_watchdog_policy()
    sources = {rule.source for rule in policy.thresholds}
    assert {
        "miteco_fuel_prices",
        "open_meteo_weather",
        "osrm_routes",
        "dgt_datex2",
        "ree_redata_grid",
        "erp.inventory",
        "erp.orders",
    } <= sources
    assert policy.threshold_for("missing", "metric") is None
    with pytest.raises(ValueError):
        WatchdogThreshold(
            source="x",
            metric="y",
            threshold=float("nan"),
        )


def test_threshold_and_ewma_shock_are_deterministic() -> None:
    rule = WatchdogThreshold(
        source="dgt_datex2",
        metric="force_majeure_closures",
        comparison="ge",
        threshold=100.0,
        ewma_alpha=0.5,
        ewma_shock_ratio=0.5,
        min_ewma_samples=2,
    )
    first = evaluate_observation(
        _obs("dgt_datex2", "force_majeure_closures", 10.0),
        rule,
        previous_ewma=None,
        sample_count=0,
    )
    assert first.ewma_value == 10.0
    assert first.triggered is False
    assert first.breach_kind is None
    second = evaluate_observation(
        _obs("dgt_datex2", "force_majeure_closures", 12.0),
        rule,
        previous_ewma=first.ewma_value,
        sample_count=1,
    )
    assert second.triggered is False
    assert second.ewma_value == pytest.approx(11.0)
    third = evaluate_observation(
        _obs("dgt_datex2", "force_majeure_closures", 50.0),
        rule,
        previous_ewma=second.ewma_value,
        sample_count=2,
    )
    assert third.triggered is True
    assert third.threshold_breached is False
    assert third.ewma_shock is True
    assert third.breach_kind == "ewma_shock"
    assert third.ewma_value == pytest.approx(30.5)
    assert update_ewma(2.0, 4.0, 0.25) == pytest.approx(2.5)
    with pytest.raises(ValueError):
        update_ewma(1.0, 2.0, 0.0)


def test_threshold_breach_builds_typed_alert_and_sha() -> None:
    rule = WatchdogThreshold(
        source="erp.inventory",
        metric="min_available_tonnes",
        comparison="le",
        threshold=15.0,
        unit="t",
        severity="high",
        ewma_alpha=0.3,
        cooldown_minutes=30,
    )
    observation = _obs("erp.inventory", "min_available_tonnes", 11.8)
    evaluation = evaluate_observation(
        observation,
        rule,
        previous_ewma=12.0,
        sample_count=0,
    )
    assert evaluation.triggered is True
    assert evaluation.breach_kind == "threshold"
    alert = build_watchdog_alert(observation, rule, evaluation)
    assert alert.dedupe_key == "erp.inventory:min_available_tonnes:entity-1"
    assert alert.threshold == 15.0
    assert alert.comparison == "le"
    digest = canonical_json_sha256(alert.model_dump(mode="json"))
    assert len(digest) == 64
    assert digest == canonical_json_sha256(alert.model_dump(mode="json"))


def test_ewma_shock_is_directional_so_recovery_never_triggers() -> None:
    le_rule = WatchdogThreshold(
        source="erp.inventory",
        metric="min_available_tonnes",
        comparison="le",
        threshold=0.0,
        ewma_alpha=0.5,
        ewma_shock_ratio=0.5,
        min_ewma_samples=2,
    )
    recovery = evaluate_observation(
        _obs("erp.inventory", "min_available_tonnes", 20.0),
        le_rule,
        previous_ewma=10.0,
        sample_count=2,
    )
    assert recovery.triggered is False
    assert recovery.ewma_shock is False
    assert recovery.relative_deviation == pytest.approx(1.0)
    assert recovery.adverse_deviation == pytest.approx(-1.0)
    deterioration = evaluate_observation(
        _obs("erp.inventory", "min_available_tonnes", 2.0),
        le_rule,
        previous_ewma=10.0,
        sample_count=2,
    )
    assert deterioration.triggered is True
    assert deterioration.threshold_breached is False
    assert deterioration.ewma_shock is True
    assert deterioration.breach_kind == "ewma_shock"
    assert deterioration.adverse_deviation == pytest.approx(0.8)

    ge_rule = WatchdogThreshold(
        source="miteco_fuel_prices",
        metric="fuel_price_eur_per_l",
        comparison="ge",
        threshold=100.0,
        ewma_alpha=0.5,
        ewma_shock_ratio=0.5,
        min_ewma_samples=2,
    )
    price_relief = evaluate_observation(
        _obs("miteco_fuel_prices", "fuel_price_eur_per_l", 2.0),
        ge_rule,
        previous_ewma=4.0,
        sample_count=2,
    )
    assert price_relief.triggered is False
    spike = evaluate_observation(
        _obs("miteco_fuel_prices", "fuel_price_eur_per_l", 8.0),
        ge_rule,
        previous_ewma=4.0,
        sample_count=2,
    )
    assert spike.triggered is True
    assert spike.breach_kind == "ewma_shock"
