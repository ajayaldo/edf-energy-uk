"""Optional second source: half-hourly smart meter usage from Hildebrand's Bright service.

Bright reads the meter through the DCC, the national smart meter network. Its data is delayed, so
every value carries the time it runs up to.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
import time
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import BRIGHT, BRIGHT_APP, BRIGHT_URL, DOMAIN, HALF_HOUR
from .parse import agreement, current_slot, dig, pounds, rate_slots

_LOGGER = logging.getLogger(__name__)
FUELS = {"electricity.consumption": "electricity", "gas.consumption": "gas"}
DAYS = 3  # full days before today to read, because Bright can be more than a day behind
RETRY_AFTER = 5  # seconds


class BrightError(Exception):
    """Bright could not be reached or gave an unusable answer."""


class BrightAuthError(BrightError):
    """Bright refused the login."""


def step(path: str) -> str:
    """What a request was for, without the IDs in its address."""
    return {"auth": "the sign-in", "virtualentity": "the list of homes"}.get(path) or {
        "resources": "the list of meters", "catchup": "the catch-up", "readings": "the readings", "last-time": "the time of the newest reading",
    }.get(path.rsplit("/", 1)[-1], "a request")


class BrightClient:
    """Signs in to Bright and reads from it."""

    def __init__(self, session: aiohttp.ClientSession, email: str, password: str) -> None:
        self._session = session
        self._login = {"username": email, "password": password}
        self._token: str | None = None
        self._expires = 0.0

    async def _send(self, method: str, path: str, **kwargs) -> tuple[int, Any]:
        headers = {"applicationId": BRIGHT_APP}
        if self._token:
            headers["token"] = self._token
        try:
            async with self._session.request(
                method, BRIGHT_URL + path, headers=headers,
                timeout=aiohttp.ClientTimeout(total=60), **kwargs,
            ) as response:
                if response.status >= 400:
                    _LOGGER.debug("Bright: %s to %s: %s", response.status, step(path), (await response.text())[:300])
                    return response.status, None
                return response.status, await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise BrightError(f"Bright could not be reached: {type(err).__name__}") from err

    async def sign_in(self) -> None:
        """Get a new token. Bright's tokens last seven days."""
        self._token = None
        status, body = await self._send("POST", "auth", json=self._login)
        if status in (400, 401, 403) or (status < 400 and not dig(body, "token")):
            raise BrightAuthError("Bright refused the login")
        if status >= 400:
            raise BrightError(f"Bright answered with error {status} to the sign-in")
        self._token = body["token"]
        self._expires = float(body.get("exp") or time.time() + 6 * 86400) - 3600

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """Read one address, signing in again once if the token is refused."""
        fresh = False
        if not self._token or time.time() > self._expires:
            await self.sign_in()
            fresh = True
        status, body = await self._send("GET", path, params=params)
        if status in (401, 403, 404) and not fresh:  # Bright says 404 for a bad token
            await self.sign_in()
            status, body = await self._send("GET", path, params=params)
        if status >= 500:  # its server often fails once and then works
            await asyncio.sleep(RETRY_AFTER)
            status, body = await self._send("GET", path, params=params)
        if status >= 400:
            raise BrightError(f"Bright answered with error {status} to {step(path)}")
        return body

    async def meters(self) -> dict[str, list[str]]:
        """Bright's usage resource IDs for each fuel."""
        found: dict[str, list[str]] = {"electricity": [], "gas": []}
        homes = await self.get("virtualentity") or []
        _LOGGER.debug("Bright lists %s home(s)", len(homes))
        for home in homes:
            answer = await self.get(f"virtualentity/{home['veId']}/resources")
            _LOGGER.debug("Meters in this home: %s", [i.get("classifier") for i in dig(answer, "resources") or []])
            for item in dig(answer, "resources") or []:
                fuel = FUELS.get(item.get("classifier"))
                if fuel and item["resourceId"] not in found[fuel]:
                    found[fuel].append(item["resourceId"])
        return found

    async def catch_up(self, resource: str) -> None:
        """Ask Bright to fetch the newest data from the meter network."""
        await self.get(f"resource/{resource}/catchup")

    async def newest(self, resource: str) -> datetime | None:
        """When Bright's newest reading is from, however old it is."""
        stamp = dig(await self.get(f"resource/{resource}/last-time"), "data", "lastTs")
        return dt_util.utc_from_timestamp(float(stamp)) if stamp else None

    async def half_hours(self, resource: str, start: datetime, end: datetime) -> list[tuple[datetime, float]]:
        """Usage in kWh for each half hour Bright has, oldest first."""
        text = lambda t: dt_util.as_utc(t).strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731
        body = await self.get(f"resource/{resource}/readings", {
            "from": text(start), "to": text(end), "period": "PT30M",
            "offset": 0, "function": "sum", "nulls": 1,  # without nulls, missing data looks like zero use
        })
        if (unit := dig(body, "units")) not in (None, "kWh"):
            raise BrightError(f"Bright sent an unexpected unit: {unit}")
        rows = [(dt_util.utc_from_timestamp(r[0]), float(r[1])) for r in dig(body, "data") or [] if r[1] is not None]
        rows = sorted(r for r in rows if start <= r[0] < end)
        _LOGGER.debug("Bright sent %s half hours with %s values, the last from %s",
                      len(dig(body, "data") or []), len(rows), rows[-1][0] if rows else "never")
        return rows


class BrightFeed(DataUpdateCoordinator[dict[str, Any]]):
    """Half-hourly usage for the EDF supply points, priced with EDF's own rates."""

    def __init__(self, hass: HomeAssistant, entry, client: BrightClient, points: list, feeds: dict) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name="Bright usage", update_interval=HALF_HOUR / 2)
        self.key = BRIGHT
        self.errors: list[dict[str, str]] = []
        self._client = client
        self._points = points
        self._feeds = feeds
        self._meters: dict[str, list[str]] | None = None
        self._asked: datetime | None = None

    @property
    def status(self) -> str:
        """In the same words as the EDF feeds."""
        if self.data is None and self.last_exception is None:
            return "waiting"
        if not self.last_update_success:
            return "refused" if self.errors and self.errors[0]["code"] == "bright_login" else "unreachable"
        if not any(self.data.values()):
            return "no data"
        return "partial" if self.errors else "working"

    def _note(self, code: str, message: str) -> None:
        self.errors.append({"field": BRIGHT, "code": code, "message": message})

    def _prices(self, point) -> list[dict] | float | None:
        """EDF's rates for a supply point: one price, or a price for each time slot."""
        item = agreement(dig(self._feeds, f"{point.fuel}_supply").data, point.fuel, point.id, dt_util.now())
        flat = dig(item, "tariff", "unitRate")
        return pounds(flat) if flat is not None else rate_slots(dig(item, "tariff"))

    async def _async_update_data(self) -> dict[str, Any]:
        self.errors = []
        issue = f"bright_login_{self.config_entry.entry_id}"
        try:
            out = await self._load()
        except BrightAuthError as err:
            # EDF keeps working, so this asks for the Bright login only.
            self._note("bright_login", str(err))
            ir.async_create_issue(
                self.hass, DOMAIN, issue, is_fixable=False, severity=ir.IssueSeverity.WARNING,
                translation_key="bright_login",
            )
            raise UpdateFailed(str(err)) from err
        except BrightError as err:
            raise UpdateFailed(str(err)) from err
        except (KeyError, TypeError, ValueError, IndexError) as err:
            raise UpdateFailed("Bright gave an answer in an unexpected form") from err
        ir.async_delete_issue(self.hass, DOMAIN, issue)
        return out

    async def _explain(self, fuel: str, resource: str) -> None:
        """Note how old Bright's newest reading is when there is no recent one."""
        try:
            newest = await self._client.newest(resource)
        except BrightError as err:
            _LOGGER.debug("Newest reading for %s: %s", fuel, err)
            return
        when = f"the newest is from {dt_util.as_local(newest):%Y-%m-%d %H:%M}" if newest else "and none before that"
        self._note("no_recent_usage", f"{fuel}: no usage in the last {DAYS} days, {when}")
        _LOGGER.debug("Bright: %s", self.errors[-1]["message"])

    async def _catch_up(self, resources: list[str], now: datetime) -> None:
        """Ask for newer data, for the next round.

        This comes after reading, because Bright's server can fail to answer while it fetches.
        """
        if self._asked is not None and now - self._asked < HALF_HOUR:
            return
        self._asked = now
        for resource in resources:
            try:
                await self._client.catch_up(resource)
            except BrightAuthError:
                raise
            except BrightError as err:
                _LOGGER.debug("Catch-up: %s", err)

    async def _load(self) -> dict[str, Any]:
        if not self._meters or not any(self._meters.values()):
            self._meters = await self._client.meters()
        now = dt_util.now()
        out: dict[str, Any] = {}
        failed: BrightError | None = None
        used: list[str] = []
        for fuel, resources in self._meters.items():
            points = [p for p in self._points if p.fuel == fuel and not p.export]
            if not points or not resources:
                continue
            if len(points) > 1 or len(resources) > 1:
                # Bright doesn't give the MPAN or MPRN, so guessing could show the wrong home.
                self._note("several_meters", f"More than one {fuel} meter, so they can't be matched")
                continue
            used.append(resources[0])
            start = dt_util.start_of_local_day()
            before = dt_util.start_of_local_day(start.date() - timedelta(days=DAYS))
            try:
                rows = await self._client.half_hours(resources[0], before, now)
            except BrightAuthError:
                raise
            except BrightError as err:  # one fuel can fail while the other works
                self._note("bright_error", f"{fuel}: {err}")
                _LOGGER.debug("Readings for %s: %s", fuel, err)
                failed = err
                continue
            if not rows:
                await self._explain(fuel, resources[0])
                continue
            prices = self._prices(points[0])
            out[points[0].id] = [
                {"start": t, "usage": kwh,
                 "price": dig(current_slot(prices, t), "price") if isinstance(prices, list) else prices}
                for t, kwh in rows
            ]
        await self._catch_up(used, now)
        if failed and not out:
            raise failed
        return out


def rows_on(rows: list[dict], day) -> list[dict]:
    """The half hours that started on a local day."""
    return [r for r in rows if dt_util.as_local(r["start"]).date() == day]


def cost(rows: list[dict]) -> float | None:
    """Usage at EDF's rates, or nothing when any half hour has no known rate."""
    if not rows or any(r["price"] is None for r in rows):
        return None
    return round(sum(r["usage"] * r["price"] for r in rows), 4)
