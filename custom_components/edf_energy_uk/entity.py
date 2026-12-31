"""Shared entity code. An entity is only created once EDF has a value for it."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import BRIGHT, DOMAIN
from .coordinator import EdfConfigEntry, Feed, Point, Runtime


@dataclass(frozen=True, kw_only=True)
class EdfDescription(EntityDescription):
    """Where a value comes from. `pick` narrows the feed once for value and attrs."""

    feed: str
    pick: Callable[[dict, Point | None], Any] = lambda data, point: data
    value: Callable[[Any], Any]
    attrs: Callable[[Any], dict[str, Any]] | None = None
    timed: bool = False  # also changes with the clock, not only when EDF is polled


class EdfEntity(CoordinatorEntity[Feed]):
    """Base entity."""

    entity_description: EdfDescription
    _attr_has_entity_name = True  # shown as "EDF Electricity MPAN Current rate"
    _attr_attribution = "Data from EDF"

    def __init__(self, feed: Feed, runtime: Runtime, description: EdfDescription, point: Point | None) -> None:
        super().__init__(feed)
        self.entity_description = description
        self.point = point
        # Lets a dashboard find a value without depending on its entity id.
        self._attr_translation_key = description.translation_key or description.key
        owner = point.id if point else runtime.account
        self._attr_unique_id = f"{owner}_{feed.key}_{description.key}"
        self._attr_device_info = device(runtime, point)
        if feed.key == BRIGHT:
            self._attr_attribution = "Usage from Bright by Hildebrand, rates from EDF"

    @property
    def picked(self) -> Any:
        """The part of the feed this entity reads."""
        return self.entity_description.pick(self.coordinator.data, self.point)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Extra details, leaving out blanks."""
        if not self.entity_description.attrs or not self.coordinator.data:
            return None
        picked = self.picked
        if picked is None:
            return None
        return {k: v for k, v in self.entity_description.attrs(picked).items() if v not in (None, [], {})}

    async def async_added_to_hass(self) -> None:
        """Also refresh on the half hour when the value depends on the time."""
        await super().async_added_to_hass()
        if self.entity_description.timed:
            self.async_on_remove(
                async_track_time_change(self.hass, self._tick, minute=(0, 30), second=1)
            )

    @callback
    def _tick(self, _now: Any) -> None:
        self.async_write_ha_state()


def point_label(runtime: Runtime, point: Point) -> str:
    """Electricity, Gas or Electricity export, numbered when there are several."""
    label = f"{point.fuel.capitalize()}{' export' if point.export else ''}"
    same = [p for p in runtime.points if (p.fuel, p.export) == (point.fuel, point.export)]
    return f"{label} {same.index(point) + 1}" if len(same) > 1 else label


def number_kind(point: Point) -> str:
    """What the supply point's number is called."""
    return "MPAN" if point.fuel == "electricity" else "MPRN"


def device(runtime: Runtime, point: Point | None = None) -> DeviceInfo:
    """The account, or one supply point.

    Home Assistant puts the device name in front of every sensor name, so the number goes in the model.
    """
    if point:
        return DeviceInfo(
            identifiers={(DOMAIN, point.id)}, manufacturer="EDF Energy",
            name=f"EDF {point_label(runtime, point)} {number_kind(point)}",
            model=f"{number_kind(point)} {point.id}",
        )
    return DeviceInfo(
        identifiers={(DOMAIN, runtime.account)}, name="EDF Account", model=f"Account {runtime.account}",
        manufacturer="EDF Energy", entry_type=DeviceEntryType.SERVICE,
    )


@callback
def add_when_known(
    entry: EdfConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    factory: type[EdfEntity],
    wanted: list[tuple[EdfDescription, Point | None]],
) -> None:
    """Create each entity the first time its feed holds a value for it."""
    runtime = entry.runtime_data
    by_feed: dict[str, list[tuple[EdfDescription, Point | None]]] = {}
    for description, point in wanted:
        if description.feed in runtime.feeds:
            by_feed.setdefault(description.feed, []).append((description, point))

    for key, pending in by_feed.items():
        feed = runtime.feeds[key]

        @callback
        def check(feed: Feed = feed, pending: list = pending) -> None:
            if not feed.data:
                return
            ready = []
            for item in list(pending):
                description, point = item
                picked = description.pick(feed.data, point)
                if picked is not None and description.value(picked) is not None:
                    pending.remove(item)
                    ready.append(factory(feed, runtime, description, point))
            if ready:
                async_add_entities(ready)

        entry.async_on_unload(feed.async_add_listener(check))
        check()


def now():
    """Current time, in one place for tests."""
    return dt_util.now()
