"""Lightweight LangGraph thread config helper (no builder/runtime imports)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig


def make_thread_config(
    thread_id: str,
    *,
    checkpoint_id: str | None = None,
) -> RunnableConfig:
    """Build a LangGraph ``RunnableConfig`` targeting ``thread_id`` (and checkpoint)."""
    configurable: dict[str, Any] = {"thread_id": thread_id}
    if checkpoint_id is not None:
        configurable["checkpoint_id"] = checkpoint_id
    return cast("RunnableConfig", {"configurable": configurable})


__all__ = ["make_thread_config"]
