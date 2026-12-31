"""EDF Energy UK (Kraken) yes/no sensors."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass as DC,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import EdfConfigEntry, Point
from .entity import EdfDescription, EdfEntity, add_when_known, now
from .parse import agreement, current_slot, dig, rate_slots, tidy


@dataclass(frozen=True, kw_only=True)
class EdfBinaryDescription(EdfDescription, BinarySensorEntityDescription):
    """Binary sensor."""


D = EdfBinaryDescription


def _account(data, _point):
    return dig(data, "account")


def _supply(data, point: Point):
    return agreement(data, point.fuel, point.id, now())


def _cheapest_now(item) -> bool | None:
    slots = rate_slots(item.get("tariff"))
    current = current_slot(slots, now())
    prices = {s["price"] for s in slots}
    if not current or len(prices) < 2:
        return None
    return current["price"] == min(prices)


ACCOUNT = [
    D(key="review", name="Payments need review", feed="account", pick=_account, device_class=DC.PROBLEM,
      value=lambda a: a.get("shouldReviewPayments")),
    D(key="renew", name="Tariff renewal available", feed="account", pick=_account, value=lambda a: a.get("canRenewTariff")),
    D(key="refund", name="Refund available", feed="account", pick=_account, value=lambda a: a.get("canRequestRefund"),
      attrs=lambda a: {"reason": tidy(dig(a, "requestRefundEligibility", "reason"))}),
    D(key="change_payments", name="Payments can be changed", feed="account", pick=_account,
      value=lambda a: a.get("canChangePayments")),
]


def point_sensors(point: Point) -> list[D]:
    """Yes/no values for one supply point."""
    feed = f"{point.fuel}_supply"
    return [
        D(key="reading_due", name="Meter reading due", feed=feed, pick=_supply,
          value=lambda i: dig(i, "meterPoint", "isMeterReadingDue")),
        D(key="renewal_due", name="Tariff renewal due", feed=feed, pick=_supply,
          value=lambda i: dig(i, "meterPoint", "isDueTariffRenewal")),
        D(key="on_supply", name="On supply", feed=feed, pick=_supply,
          value=lambda i: dig(i, "meterPoint", "isOnSupply")),
        D(key="cheapest", name="Cheapest rate now", feed=feed, pick=_supply, timed=True, value=_cheapest_now),
    ]


async def async_setup_entry(
    hass: HomeAssistant, entry: EdfConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add binary sensors as EDF supplies values for them."""
    wanted: list = [(d, None) for d in ACCOUNT]
    for point in entry.runtime_data.points:
        wanted += [(d, point) for d in point_sensors(point)]
    add_when_known(entry, async_add_entities, EdfBinarySensor, wanted)


class EdfBinarySensor(EdfEntity, BinarySensorEntity):
    """One yes/no value from EDF."""

    # Home Assistant's HomeKit bridge holds 150 devices and skips diagnostic ones, so these take no slots.
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool | None:
        """Current value."""
        picked = self.picked if self.coordinator.data else None
        return None if picked is None else self.entity_description.value(picked)
