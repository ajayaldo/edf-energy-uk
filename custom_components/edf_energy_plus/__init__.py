"""EDF Energy Plus: read-only, detailed EDF account data."""
from __future__ import annotations

import asyncio

from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import queries
from .api import EdfAuthError, EdfClient, EdfError
from .const import CONF_ACCOUNT, CONF_REFRESH_EXPIRES, CONF_REFRESH_TOKEN, DOMAIN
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
    entry.runtime_data = Runtime(client, account, points, feeds)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def first_load() -> None:
        await asyncio.gather(*(feed.async_refresh() for feed in feeds.values()))

    entry.async_create_background_task(hass, first_load(), "edf_energy_plus first load")
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: EdfConfigEntry) -> bool:
    """1.2: one device instead of three, and the part-month charge sensors off by default."""
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        devices, entities = dr.async_get(hass), er.async_get(hass)
        found = dr.async_entries_for_config_entry(devices, entry.entry_id)
        main = next((d for d in found if (DOMAIN, entry.data[CONF_ACCOUNT]) in d.identifiers), None)
        for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
            changes = {}
            if main and entity.device_id != main.id:
                changes["device_id"] = main.id
            if entity.unique_id.endswith(("_usage_charged", "_standing_charged")) and not entity.disabled_by:
                changes["disabled_by"] = er.RegistryEntryDisabler.INTEGRATION
            if changes:
                entities.async_update_entity(entity.entity_id, **changes)
        # Only once their entities have moved, as removing a device also removes its entities.
        for old in found:
            if main and old.id != main.id:
                devices.async_remove_device(old.id)
        hass.config_entries.async_update_entry(entry, minor_version=2)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EdfConfigEntry) -> bool:
    """Unload."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
