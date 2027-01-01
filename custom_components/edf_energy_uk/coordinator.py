"""One independent feed per topic, so a refused query never blanks the others."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import queries
from .api import EdfAuthError, EdfClient, EdfError
from .const import HOURLY, LIVE, SLOW

_LOGGER = logging.getLogger(__name__)


def has_values(data: Any) -> bool:
    """Whether an answer holds anything beyond empty lists and blanks."""
    if isinstance(data, dict):
        return any(has_values(v) for v in data.values())
    if isinstance(data, list):
        return any(has_values(v) for v in data)
    return data is not None


@dataclass
class Point:
    """A gas or electricity supply point."""

    fuel: str
    id: str
    property_id: str | None
    device_ids: list[str] = field(default_factory=list)
    export: bool = False


@dataclass
class Runtime:
    """Everything the platforms need."""

    client: EdfClient
    account: str
    points: list[Point]
    feeds: dict[str, Any]  # Feed, plus the optional BrightFeed


type EdfConfigEntry = ConfigEntry[Runtime]


class Feed(DataUpdateCoordinator[dict[str, Any]]):
    """Polls one query."""

    config_entry: EdfConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: EdfConfigEntry,
        client: EdfClient,
        key: str,
        query: str,
        variables: Callable[[], dict[str, Any]],
        interval: timedelta,
        retry: timedelta | None = None,
        label: str | None = None,
    ) -> None:
        # The name goes into Home Assistant's log, so a key with a meter number in it needs a label.
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"EDF {label or key}", update_interval=interval
        )
        self.key = key
        self._client = client
        self._query = query
        self._variables = variables
        self._interval = interval
        self._retry = retry or interval
        self.errors: list[dict[str, str]] = []

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            result = await self._client.query(self._query, self._variables())
        except EdfAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except EdfError as err:
            raise UpdateFailed(str(err)) from err
        self.errors = result.errors
        for err in result.errors:
            _LOGGER.debug("%s: %s %s (%s)", self.name, err["code"], err["message"], err["field"])
        has_data = any(v is not None for v in result.data.values())
        self.update_interval = self._interval if has_data else self._retry
        return result.data

    @property
    def status(self) -> str:
        """One of waiting, unreachable, working, no data, partial or refused."""
        if self.data is None:
            return "waiting" if self.last_exception is None else "unreachable"
        if not self.last_update_success:
            return "unreachable"
        if not self.errors:
            return "working" if has_values(self.data) else "no data"
        return "partial" if has_values(self.data) else "refused"


def find_points(account: dict[str, Any]) -> list[Point]:
    """Read the supply points out of the discovery answer."""
    found: dict[tuple[str, str], Point] = {}
    for prop in account.get("properties") or []:
        for raw in prop.get("electricityMeterPoints") or []:
            devices = [
                m["smartImportElectricityMeter"]["deviceId"]
                for m in raw.get("meters") or []
                if m.get("smartImportElectricityMeter")
            ]
            found["electricity", raw["mpan"]] = Point(
                "electricity", raw["mpan"], prop["id"], devices, raw.get("direction") == "EXPORT"
            )
        for raw in prop.get("gasMeterPoints") or []:
            devices = [
                m["smartGasMeter"]["deviceId"]
                for m in raw.get("meters") or []
                if m.get("smartGasMeter")
            ]
            found["gas", raw["mprn"]] = Point("gas", raw["mprn"], prop["id"], devices)
    return list(found.values())


def build_feeds(
    hass: HomeAssistant, entry: EdfConfigEntry, client: EdfClient, account: str, points: list[Point]
) -> dict[str, Feed]:
    """Create every feed that applies to this account."""
    tz = hass.config.time_zone
    feeds: dict[str, Feed] = {}

    def today() -> datetime:
        return dt_util.start_of_local_day()

    def usage_start() -> str:
        # The whole month so far, and always at least the last two weeks.
        return min(today().replace(day=1), today() - timedelta(days=14)).isoformat()

    def add(key: str, query: str, interval: timedelta, variables=None, retry=None, label=None) -> None:
        feeds[key] = Feed(
            hass, entry, client, key, query,
            variables or (lambda: {"account": account}), interval, retry, label,
        )

    add("account", queries.ACCOUNT, HOURLY)
    add("billing", queries.BILLING, SLOW)
    add("payments", queries.PAYMENTS, SLOW, lambda: {
        "account": account,
        "forecastTo": (today() + timedelta(days=95)).date().isoformat(),
    })
    add("payment_review", queries.PAYMENT_REVIEW, SLOW)
    add("live_payment_review", queries.LIVE_PAYMENT_REVIEW, SLOW)
    add("extras", queries.EXTRAS, SLOW)
    add("devices", queries.DEVICES, HOURLY)
    add("rate_limit", queries.RATE_LIMIT, HOURLY, lambda: {})

    fuels = {p.fuel for p in points}
    for fuel in sorted(fuels):
        since = lambda: {"account": account, "start": usage_start(), "tz": tz}  # noqa: E731
        supply = queries.ELECTRICITY_SUPPLY if fuel == "electricity" else queries.GAS_SUPPLY
        add(f"{fuel}_supply", supply, SLOW)
        add(f"{fuel}_readings", queries.readings(fuel), SLOW)
        add(f"{fuel}_consumption", queries.meter_consumption(fuel), HOURLY, since, SLOW)
        add(f"{fuel}_charges", queries.charges(fuel), HOURLY, since, SLOW)

    if prop := next((p.property_id for p in points if p.property_id), None):
        add("smart_meter", queries.SMART_METER, SLOW, lambda: {"account": account, "property": prop})

    for point in points:
        if point.property_id:
            direction = "GENERATION" if point.export else "CONSUMPTION"
            common = {"readingFrequencyType": "DAY_INTERVAL", "marketSupplyPointId": point.id}
            filters = (
                {"electricityFilters": {**common, "readingDirection": direction}}
                if point.fuel == "electricity"
                else {"gasFilters": common}
            )
            add(f"usage_{point.id}", queries.MEASUREMENTS, HOURLY, lambda p=point, f=filters: {
                "property": p.property_id,
                "start": usage_start(),
                "end": (today() + timedelta(days=1)).isoformat(),
                "tz": tz,
                "filters": [f],
            }, SLOW, f"{point.fuel} usage")
        for device in point.device_ids:
            # Needs an in-home data link; when EDF refuses, only ask again every six hours.
            add(f"live_{point.id}_{device}", queries.TELEMETRY, LIVE, lambda d=device: {"device": d}, SLOW, f"{point.fuel} live")
    return feeds
