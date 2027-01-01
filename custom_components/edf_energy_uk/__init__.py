"""EDF Energy UK (Kraken): read-only, detailed EDF account data."""
from __future__ import annotations

import asyncio

from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import queries
from .api import EdfAuthError, EdfClient, EdfError
from .bright import BrightClient, BrightFeed
from .const import (
    BRIGHT, CONF_ACCOUNT, CONF_BRIGHT_EMAIL, CONF_BRIGHT_PASSWORD, CONF_REFRESH_EXPIRES, CONF_REFRESH_TOKEN,
)
from .coordinator import EdfConfigEntry, Runtime, build_feeds, find_points

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: EdfConfigEntry) -> bool:
    """Sign in, find the meters, then load the feeds in the background."""

    def save_refresh_token(token: str, expires: int | None) -> None:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_REFRESH_TOKEN: token, CONF_REFRESH_EXPIRES: expires}
        )

    client = EdfClient(
        async_get_clientsession(hass),
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
        entry.data.get(CONF_REFRESH_TOKEN),
        entry.data.get(CONF_REFRESH_EXPIRES),
        save_refresh_token,
    )
    account = entry.data[CONF_ACCOUNT]
    try:
        found = await client.query(queries.DISCOVER, {"account": account})
    except EdfAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except EdfError as err:
        raise ConfigEntryNotReady(str(err)) from err
    if not found.data.get("account"):
        detail = "; ".join(f"{e['message']} {e['code']}" for e in found.errors)
        raise ConfigEntryNotReady(f"EDF did not return the account. {detail}")

    points = find_points(found.data["account"])
    feeds = build_feeds(hass, entry, client, account, points)
    if entry.options.get(CONF_BRIGHT_EMAIL):
        bright = BrightClient(
            async_get_clientsession(hass), entry.options[CONF_BRIGHT_EMAIL], entry.options[CONF_BRIGHT_PASSWORD]
        )
        feeds[BRIGHT] = BrightFeed(hass, entry, bright, points, feeds)
    entry.runtime_data = Runtime(client, account, points, feeds)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def first_load() -> None:
        await asyncio.gather(*(feed.async_refresh() for key, feed in feeds.items() if key != BRIGHT))
        if BRIGHT in feeds:  # last, as it uses EDF's rates
            await feeds[BRIGHT].async_refresh()

    entry.async_create_background_task(hass, first_load(), "edf_energy_uk first load")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EdfConfigEntry) -> bool:
    """Unload."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
