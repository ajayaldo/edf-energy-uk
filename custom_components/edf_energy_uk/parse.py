"""Pure functions that turn EDF's answers into plain values."""
from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util


def dig(data: Any, *path: str | int) -> Any:
    """Walk nested dicts and lists, giving None for anything missing."""
    for step in path:
        if isinstance(step, int):
            data = data[step] if isinstance(data, list) and len(data) > step else None
        else:
            data = data.get(step) if isinstance(data, dict) else None
        if data is None:
            return None
    return data


def nodes(connection: Any) -> list[dict]:
    """Unwrap a GraphQL connection."""
    return [e["node"] for e in dig(connection, "edges") or [] if e and e.get("node")]


def pounds(value: Any) -> float | None:
    """Pence, or a money object in pence, to pounds."""
    if isinstance(value, dict):
        value = value.get("amountAsMinorUnits")
    return None if value is None else round(float(value) / 100, 4)


def number(value: Any) -> float | None:
    """EDF sends decimals as text."""
    return None if value is None else float(value)


def as_date(value: str | None) -> date | None:
    """Parse a date, or the local date of a timestamp."""
    if not value:
        return None
    if len(value) == 10:
        return dt_util.parse_date(value)
    parsed = as_datetime(value)
    return dt_util.as_local(parsed).date() if parsed else None


def as_datetime(value: str | None) -> datetime | None:
    """Parse a timestamp; one without a zone is taken as UTC."""
    parsed = dt_util.parse_datetime(value) if value else None
    if parsed and parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.UTC)
    return parsed


def tidy(value: str | None) -> str | None:
    """HALF_HOURLY to Half hourly."""
    return value.replace("_", " ").capitalize() if value else None


def agreement(data: dict | None, fuel: str, point_id: str, now: datetime) -> dict | None:
    """The agreement for a supply point that applies now."""
    id_key = "mpan" if fuel == "electricity" else "mprn"
    matches = [
        a
        for a in dig(data, "account", f"{fuel}Agreements") or []
        if a and dig(a, "meterPoint", id_key) == point_id
    ]
    for item in matches:
        start, end = as_datetime(item.get("validFrom")), as_datetime(item.get("validTo"))
        if (start is None or start <= now) and (end is None or now < end):
            return item
    # Feeds that don't request the dates still have only one entry per point.
    return matches[0] if matches else None


def meters(item: dict | None) -> list[dict]:
    """Meters on an agreement's supply point."""
    return [m for m in dig(item, "meterPoint", "meters") or [] if m]


def latest_reading(item: dict | None) -> dict | None:
    """Newest meter reading that EDF has not set aside as suspect."""
    found = []
    for meter in meters(item):
        for reading in nodes(meter.get("head")) + nodes(meter.get("tail")):
            registers = [
                r for r in reading.get("registers") or []
                if r and r.get("value") is not None and not r.get("isQuarantined")
            ]
            if registers and as_datetime(reading.get("readAt")):
                found.append({**reading, "registers": registers})
    return max(found, key=lambda r: as_datetime(r["readAt"]), default=None)


def rate_slots(tariff: dict | None) -> list[dict]:
    """Half-hourly tariff prices in time order, in pounds."""
    slots = []
    for rate in dig(tariff, "unitRates") or []:
        start = as_datetime(rate.get("validFrom"))
        if start and rate.get("value") is not None:
            slots.append({
                "start": start, "end": as_datetime(rate.get("validTo")),
                "price": pounds(rate["value"]), "type": rate.get("rateType"),
            })
    # EV tariffs can list a separate car-only price for the same half hour.
    if any(s["type"] == "STANDARD" for s in slots):
        slots = [s for s in slots if s["type"] == "STANDARD"]
    return sorted(slots, key=lambda s: s["start"])


def current_slot(slots: list[dict], now: datetime) -> dict | None:
    """The slot covering now."""
    return next((s for s in slots if s["start"] <= now and (s["end"] is None or now < s["end"])), None)


def next_change(slots: list[dict], now: datetime) -> dict | None:
    """The next slot whose price differs from the current one."""
    current = current_slot(slots, now)
    if not current:
        return None
    return next((s for s in slots if s["start"] > now and s["price"] != current["price"]), None)


_COST_PARTS = {
    "CONSUMPTION_COST", "STANDING_CHARGE_COST", "CAPACITY_CHARGE_COST",
    "DEMAND_CHARGE_COST", "ADDITIONAL_CHARGE_COST",
}


def _unit(raw: str | None) -> str | None:
    known = {"kwh": "kWh", "wh": "Wh", "mwh": "MWh", "m3": "m³", "m³": "m³", "ft3": "ft³", "ft³": "ft³"}
    return known.get((raw or "").strip().lower())


def days_from_measurements(data: dict | None) -> list[dict]:
    """Daily usage and cost including VAT, oldest first."""
    days = []
    for node in nodes(dig(data, "property", "measurements")):
        day = as_date(node.get("startAt") or node.get("readAt"))
        if day is None or node.get("value") is None:
            continue
        cost, bands = None, {}
        stats = [s for s in dig(node, "metaData", "statistics") or [] if s]
        # Only fall back to per-band prices when there is no overall price.
        wanted = set(_COST_PARTS)
        if not any(s["type"] == "CONSUMPTION_COST" for s in stats):
            wanted.add("TOU_BUCKET_COST")
        for stat in stats:
            amount = pounds(dig(stat, "costInclTax", "estimatedAmount"))
            if stat["type"] in wanted and amount is not None:
                cost = (cost or 0) + amount
            if stat["type"] == "ADDITIONAL_CREDIT_COST" and amount is not None:
                cost = (cost or 0) - abs(amount)
            if stat["type"] in ("TOU_BUCKET_COST", "CONSUMPTION_BREAKDOWN") and stat.get("label"):
                band = bands.setdefault(stat["label"], {})
                if amount is not None:
                    band["cost"] = amount
                if stat.get("value") is not None:
                    band["usage"] = number(stat["value"])
        days.append({"date": day, "usage": number(node["value"]), "unit": _unit(node.get("unit")),
                     "cost": None if cost is None else round(cost, 4), "bands": bands})
    return sorted(days, key=lambda d: d["date"])


def days_from_consumption(item: dict | None, fuel: str) -> list[dict]:
    """Daily usage recorded against the meters, oldest first."""
    totals: dict[date, dict] = {}
    for meter in meters(item):
        unit = _unit(meter.get("consumptionUnits")) or ("kWh" if fuel == "electricity" else None)
        for node in nodes(meter.get("consumption")):
            day = as_date(node.get("startAt"))
            if day is None or node.get("value") is None:
                continue
            entry = totals.setdefault(
                day, {"date": day, "usage": 0.0, "unit": unit, "cost": None, "bands": {}}
            )
            entry["usage"] = round(entry["usage"] + float(node["value"]), 4)
    return [totals[d] for d in sorted(totals)]


def month_days(days: Iterable[dict], today: date) -> list[dict]:
    """Only this calendar month."""
    return [d for d in days if (d["date"].year, d["date"].month) == (today.year, today.month)]


def total(days: Iterable[dict], key: str) -> float | None:
    """Sum the known values, or None when there are none."""
    values = [d[key] for d in days if d.get(key) is not None]
    return round(sum(values), 3) if values else None


def last_days(days: Iterable[dict], count: int, today: date) -> list[dict]:
    """The given number of full days before today."""
    return [d for d in days if today - timedelta(days=count) <= d["date"] < today]


def charge_days(item: dict | None, which: str) -> list[dict]:
    """EDF's own daily charges before VAT, oldest first."""
    days = []
    for node in nodes(dig(item, which)):
        if day := as_date(node.get("startAt")):
            days.append({"date": day, "amount": pounds(node.get("netAmountDetails")),
                         "units": number(node.get("numberOfUnits")), "unit": node.get("settlementUnit")})
    return sorted(days, key=lambda d: d["date"])


def live(data: dict | None) -> dict | None:
    """Latest live reading."""
    rows = [r for r in dig(data, "smartMeterTelemetry") or [] if r and as_datetime(r.get("readAt"))]
    return max(rows, key=lambda r: as_datetime(r["readAt"]), default=None)
