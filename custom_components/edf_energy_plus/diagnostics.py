"""Downloadable report: which feeds work and their error codes, without any account data."""
from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import EdfConfigEntry


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: EdfConfigEntry) -> dict[str, Any]:
    """Return feed health only. Meter and device numbers are masked."""
    runtime = entry.runtime_data
    masks = {p.id: f"{p.fuel}_{i}" for i, p in enumerate(runtime.points)}
    masks |= {d: "device" for p in runtime.points for d in p.device_ids}

    def mask(text: str) -> str:
        for secret, label in masks.items():
            text = text.replace(secret, label)
        return text.replace(runtime.account, "account")

    return {
        mask(key): {
            "status": feed.status,
            "errors": [{k: mask(v) for k, v in err.items()} for err in feed.errors],
        }
        for key, feed in runtime.feeds.items()
    }
