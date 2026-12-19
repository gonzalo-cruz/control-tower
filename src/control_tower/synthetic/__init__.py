"""Deterministic seeded synthetic data, contracts and network topology."""

from .network import (
    NETWORK,
    IberianNetwork,
    build_network,
)

__all__ = ["NETWORK", "IberianNetwork", "build_network"]
