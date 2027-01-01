"""EDF Energy UK (Kraken) sensors."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass as DC,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass as SC,
)
from homeassistant.const import EntityCategory, UnitOfMass, UnitOfPower
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .bright import cost, rows_on
from .const import BRIGHT, HALF_HOUR, HOURLY
from .coordinator import EdfConfigEntry, Point, Runtime
from .entity import EdfDescription, EdfEntity, add_when_known, device, now
from .parse import (
    agreement, as_date, as_datetime, charge_days, current_slot, days_from_consumption,
    days_from_measurements, dig, last_days, latest_reading, live, meters, month_days, next_change,
    nodes, number, pounds, rate_slots, tidy, total,
)

GBP = "GBP"
GBP_KWH = "GBP/kWh"
DIAG = EntityCategory.DIAGNOSTIC


@dataclass(frozen=True, kw_only=True)
class EdfSensorDescription(EdfDescription, SensorEntityDescription):
    """Sensor whose unit may come from EDF."""

    unit: Any = None


D = EdfSensorDescription


def _money(key: str, name: str, feed: str, value, **kw) -> D:
    kw.setdefault("state_class", SC.TOTAL)
    return D(key=key, name=name, feed=feed, value=value, device_class=DC.MONETARY,
             native_unit_of_measurement=GBP, suggested_display_precision=2, **kw)


def _date(key: str, name: str, feed: str, value, **kw) -> D:
    return D(key=key, name=name, feed=feed, value=value, device_class=DC.DATE, **kw)


def _account(data, _point):
    return dig(data, "account")


def _statements(account) -> list[dict]:
    return sorted(nodes(dig(account, "bills")), key=lambda b: b.get("issuedDate") or "", reverse=True)


def _bill_details(bill: dict) -> dict:
    return {
        "from": bill.get("fromDate"), "to": bill.get("toDate"), "issued": bill.get("issuedDate"),
        "charges": pounds(dig(bill, "totalCharges", "grossTotal")),
        "credits": pounds(dig(bill, "totalCredits", "grossTotal")),
        "opening_balance": pounds(bill.get("openingBalance")),
        "closing_balance": pounds(bill.get("closingBalance")),
    }


def _latest_statement(data, _point):
    return next((b for b in _statements(_account(data, None)) if dig(b, "totalCharges")), None)


def _schedule(data, _point):
    found = nodes(dig(data, "account", "paymentSchedules"))
    return next((s for s in found if s.get("reason") == "GENERAL_ACCOUNT_PAYMENT"), found[0] if found else None)


def _forecast(data, _point):
    today = now().date()
    rows = [f for f in nodes(dig(data, "account", "paginatedPaymentForecast"))
            if as_date(f.get("date")) and as_date(f["date"]) >= today]
    return sorted(rows, key=lambda f: f["date"]) or None


def _transactions(kind: str):
    def pick(data, _point):
        rows = [t for t in nodes(dig(data, "account", "transactions"))
                if t.get("__typename") == kind and not t.get("isReversed")]
        return sorted(rows, key=lambda t: t.get("postedDate") or "", reverse=True) or None
    return pick


def _transaction_rows(rows: list[dict]) -> dict:
    return {"date": rows[0].get("postedDate"), "description": rows[0].get("title"), "recent": [
        {"date": t.get("postedDate"), "description": t.get("title"), "amount": pounds(t.get("amountDetails"))}
        for t in rows[:10]]}


ACCOUNT = [
    _money("balance", "Balance", "account", lambda a: pounds(a.get("balanceDetails")), pick=_account,
           attrs=lambda a: {"ledgers": [
               {"name": x.get("name"), "balance": pounds(x.get("balanceDetails")),
                "counts_towards_balance": x.get("affectsAccountBalance")} for x in a.get("ledgers") or []]}),
    _money("overdue", "Overdue balance", "account", lambda a: pounds(a.get("overdueBalanceDetails")), pick=_account),
    _money("projected", "Projected balance in a year", "account", lambda a: pounds(a.get("projectedBalanceDetails")), pick=_account),
    _money("top_up", "Recommended top-up", "account", lambda a: pounds(a.get("recommendedBalanceAdjustment")), pick=_account),
    _money("max_refund", "Maximum refund", "account", lambda a: pounds(dig(a, "maximumRefund", "amountDetails")), pick=_account,
           attrs=lambda a: {"reason": tidy(dig(a, "maximumRefund", "reasonToRecommendAmount")),
                            "recommended_balance": pounds(dig(a, "maximumRefund", "recommendedBalance"))}),
    D(key="status", name="Status", feed="account", pick=_account, value=lambda a: tidy(a.get("status")),
      entity_category=DIAG, attrs=lambda a: {"type": tidy(a.get("accountType")), "customer_since": a.get("createdAt"),
                                          "contact_preference": tidy(a.get("commsDeliveryPreference"))}),
    _date("next_bill", "Next bill date", "billing", lambda a: as_date(dig(a, "billingOptions", "nextBillingDate")), pick=_account,
          attrs=lambda a: {"period_start": dig(a, "billingOptions", "currentBillingPeriodStartDate"),
                           "period_end": dig(a, "billingOptions", "currentBillingPeriodEndDate"),
                           "frequency": tidy(dig(a, "billingOptions", "periodLength")),
                           "every": dig(a, "billingOptions", "periodLengthMultiplier"),
                           "fixed_day": dig(a, "billingOptions", "isFixed")}),
    _money("last_bill", "Last bill", "billing", lambda b: pounds(dig(b, "totalCharges", "grossTotal")), pick=_latest_statement,
           attrs=lambda b: {**_bill_details(b), "vat": pounds(dig(b, "totalCharges", "taxTotal")),
                            "usage_from": b.get("consumptionStartDate"), "usage_to": b.get("consumptionEndDate"),
                            "payment_due": b.get("paymentDueDate"), "final_bill": b.get("isFinal")}),
    D(key="bills", name="Bills on record", feed="billing", pick=_account, entity_category=DIAG,
      value=lambda a: len(_statements(a)) if a.get("bills") else None,
      attrs=lambda a: {"bills": [_bill_details(b) for b in _statements(a)], "note": "Newest 12 at most"}),
    _money("regular_payment", "Regular payment", "payments", lambda s: pounds(s.get("paymentAmount")), pick=_schedule,
           attrs=lambda s: {"day": s.get("paymentDay"), "frequency": s.get("paymentFrequency"),
                            "every": s.get("paymentFrequencyMultiplier"), "method": tidy(s.get("scheduleType")),
                            "variable": s.get("isVariablePaymentAmount"), "holiday": s.get("isPaymentHoliday"),
                            "since": s.get("validFrom"), "until": s.get("validTo")}),
    _money("next_payment", "Next payment", "payments", lambda f: pounds(f[0].get("amount")), pick=_forecast,
           attrs=lambda f: {"date": f[0]["date"], "method": tidy(f[0].get("method")), "upcoming": [
               {"date": x["date"], "amount": pounds(x.get("amount"))} for x in f]}),
    _date("next_payment_date", "Next payment date", "payments", lambda f: as_date(f[0]["date"]), pick=_forecast),
    D(key="direct_debit", name="Direct Debit status", feed="payments", entity_category=DIAG,
      value=lambda d: tidy(dig(nodes(dig(d, "account", "directDebitInstructions")), 0, "status"))),
    _money("last_payment", "Last payment", "payments", lambda r: pounds(r[0].get("amountDetails")),
           pick=_transactions("Payment"), attrs=_transaction_rows),
    _money("last_charge", "Last charge", "payments", lambda r: pounds(r[0].get("amountDetails")),
           pick=_transactions("Charge"), attrs=_transaction_rows),
    _money("last_credit", "Last credit", "payments", lambda r: pounds(r[0].get("amountDetails")),
           pick=_transactions("Credit"), attrs=_transaction_rows),
    _money("suggested_payment", "Suggested monthly payment", "payment_review",
           lambda p: pounds(p.get("suggestedDirectDebitAmountDetails")), pick=lambda d, _: dig(d, "account", "paymentAdequacy"),
           attrs=lambda p: {"minimum": pounds(p.get("minimumDirectDebitAmountDetails")),
                            "adjustment": pounds(p.get("balanceAdjustmentDetails")),
                            "target_balance": pounds(p.get("targetBalance")), "reviewed": p.get("reviewedAt")}),
    _money("live_suggested_payment", "Suggested monthly payment today", "live_payment_review",
           lambda p: pounds(dig(p, "recommendedPayment", "totalDetails")), pick=lambda d, _: dig(d, "livePaymentAdequacy"),
           attrs=lambda p: {"for_usage": pounds(dig(p, "recommendedPayment", "ongoing")),
                            "adjustment": pounds(dig(p, "recommendedPayment", "adjustment")),
                            "target_balance": pounds(p.get("targetBalance")), "reviewed": p.get("reviewedOn"),
                            "expected_monthly_cost_jan_to_dec": [
                                {"source": c.get("sourceName"), "months": [pounds(m) for m in c.get("usage") or []]}
                                for c in p.get("estimatedConsumption") or []]}),
    D(key="co2_saved", name="CO2 saved", feed="extras", pick=_account, device_class=DC.WEIGHT, state_class=SC.MEASUREMENT,
      native_unit_of_measurement=UnitOfMass.KILOGRAMS, value=lambda a: dig(a, "greenAccomplishments", "savedCo2InKgs"),
      attrs=lambda a: {"equivalent_trees": dig(a, "greenAccomplishments", "savedTrees")}),
    _money("rewards", "Rewards", "extras",
           lambda a: pounds(sum(r.get("rewardAmount") or 0 for r in a["rewards"])) if a.get("rewards") else None,
           pick=_account, attrs=lambda a: {"rewards": [
               {"date": r.get("paymentDate"), "amount": pounds(r.get("rewardAmount")),
                "scheme": tidy(r.get("schemeType")), "status": tidy(r.get("paymentStatus"))} for r in a["rewards"]]}),
    D(key="offers", name="Offers available", feed="extras",
      value=lambda d: len(d["activeCampaignOffers"]) if d.get("activeCampaignOffers") is not None else None,
      attrs=lambda d: {"offers": [{"name": o["name"], "expires": o.get("expiryDate")} for o in d["activeCampaignOffers"]],
                       "joined": [{"name": c.get("name"), "expires": c.get("expiryDate")}
                                  for c in dig(d, "account", "campaigns") or []]}),
    D(key="flex_devices", name="Smart charging devices", feed="devices", entity_category=DIAG,
      value=lambda d: len(d["devices"]) if d.get("devices") is not None else None,
      attrs=lambda d: {"devices": [{"name": x.get("name"), "type": tidy(x.get("deviceType")),
                                    "state": tidy(dig(x, "status", "currentState"))} for x in d["devices"]]}),
    D(key="reading_frequency", name="Smart reading frequency", feed="smart_meter", entity_category=DIAG,
      value=lambda d: tidy(dig(d, "smartMeterDataPreferences", "readingFrequency")),
      attrs=lambda d: {"analysis_consent": dig(d, "smartMeterDataPreferences", "readingsAnalysisConsentProvided")}),
    D(key="wan", name="Smart meter signal likelihood", feed="smart_meter", entity_category=DIAG,
      value=lambda d: tidy(dig(d, "property", "wanCoverage"))),
    D(key="api_points", name="API allowance left", feed="rate_limit", entity_category=DIAG, state_class=SC.MEASUREMENT,
      pick=lambda d, _: dig(d, "rateLimitInfo", "pointsAllowanceRateLimit"), value=lambda r: r.get("remainingPoints"),
      attrs=lambda r: {"hourly_limit": r.get("limit"), "used": r.get("usedPoints"), "blocked": r.get("isBlocked")}),
]


def _supply(data, point: Point):
    return agreement(data, point.fuel, point.id, now())


def _slots(item) -> list[dict]:
    return rate_slots(item.get("tariff"))


def _price(item) -> float | None:
    tariff = item.get("tariff") or {}
    if tariff.get("unitRate") is not None:
        return pounds(tariff["unitRate"])
    return dig(current_slot(_slots(item), now()), "price")


def _slot_rows(item) -> dict:
    return {"rates": [{"start": s["start"], "end": s["end"], "price": s["price"], "type": tidy(s["type"])}
                      for s in _slots(item) if s["end"] is None or s["end"] > now()][:48]}


def _annual(item) -> float | None:
    values = [number(r.get("eac")) for m in meters(item) for r in m.get("registers") or [] if r]
    values = [v for v in values if v is not None]
    return round(sum(values), 1) if values else None


def _smart(meter: dict) -> dict:
    return meter.get("smartImportElectricityMeter") or meter.get("smartGasMeter") or {}


def _meter_state(item) -> str | None:
    if not (found := meters(item)):
        return None
    if status := tidy(_smart(found[0]).get("status")):
        return status
    # EDF can list a supply as smart without sending any smart meter record.
    return "Smart" if item["meterPoint"].get("smartStartDate") else "Not smart"


def _meter_details(item) -> dict:
    point = item["meterPoint"]
    out = {
        "energisation": point.get("energisationStatus"), "network_region": point.get("gspGroupId") or point.get("ldz"),
        "profile_class": point.get("profileClass"), "smart_since": point.get("smartStartDate"),
        "half_hourly_settlement": point.get("isMhhsEnabled"),
        "supplied_since": dig(point, "latestSupplyPeriod", "supplyStartAt"),
    }
    for meter in meters(item)[:1]:
        smart = _smart(meter)
        out |= {
            "make": meter.get("makeAndType") or meter.get("modelName"), "type": meter.get("meterType") or meter.get("mechanism"),
            "installed": meter.get("installationDate"), "certified_until": meter.get("certifiedUntil"),
            "last_inspected": meter.get("lastInspectionDate"), "units": meter.get("consumptionUnits"),
            "half_hourly_readings_allowed": meter.get("hasAndAllowsHhReadings"),
            "manufacturer": smart.get("manufacturer"), "model": smart.get("model"),
            "firmware": smart.get("firmwareVersion"), "payment_mode": tidy(smart.get("paymentMode")),
        }
    return out


def _reading_value(reading) -> float | None:
    # Several registers (day and night) add up to the whole meter.
    return round(sum(float(r["value"]) for r in reading["registers"]), 3)


def _day_attrs(days) -> dict:
    return {"date": days[-1]["date"], "by_rate": days[-1]["bands"], "history": [
        {"date": d["date"], "usage": d["usage"], "cost": d["cost"]} for d in days[-35:]]}


def _usage_sensors(feed: str, pick, source: str) -> list[D]:
    unit = lambda days: days[-1]["unit"]  # noqa: E731
    today = lambda: now().date()  # noqa: E731
    energy = {"feed": feed, "pick": pick, "unit": unit, "suggested_display_precision": 2}
    return [
        D(key="latest_day", name=f"Latest day usage{source}", value=lambda d: d[-1]["usage"], attrs=_day_attrs, **energy),
        D(key="week", name=f"Last 7 days usage{source}", value=lambda d: total(last_days(d, 7, today()), "usage"),
          attrs=lambda d: {"days_with_data": len(last_days(d, 7, today()))}, **energy),
        D(key="month", name=f"This month usage{source}", value=lambda d: total(month_days(d, today()), "usage"),
          attrs=lambda d: {"days_with_data": len(month_days(d, today()))}, **energy),
    ]


def _cost_sensors(feed: str, pick) -> list[D]:
    today = lambda: now().date()  # noqa: E731
    return [
        _money("latest_day_cost", "Latest day cost", feed, lambda d: d[-1]["cost"], pick=pick, state_class=None,
               attrs=lambda d: {"date": d[-1]["date"]}),
        _money("week_cost", "Last 7 days cost", feed, lambda d: total(last_days(d, 7, today()), "cost"), pick=pick, state_class=None),
        _money("month_cost", "This month cost", feed, lambda d: total(month_days(d, today()), "cost"), pick=pick, state_class=None),
    ]


def _by_day(rows: list[dict]) -> dict[str, float]:
    """Usage Bright has for each local day, which may not be complete."""
    days: dict[str, float] = {}
    for row in rows:
        day = dt_util.as_local(row["start"]).date().isoformat()
        days[day] = round(days.get(day, 0) + row["usage"], 4)
    return days


def _bright_sensors(point: Point) -> list[D]:
    """Delayed half-hourly usage from the optional Bright login."""
    rows = lambda d, p: d.get(p.id) or None  # noqa: E731
    today = lambda r: rows_on(r, now().date())  # noqa: E731
    until = lambda r: r[-1]["start"] + HALF_HOUR  # noqa: E731
    shared = {"feed": BRIGHT, "pick": rows}
    energy = {**shared, "device_class": DC.ENERGY, "native_unit_of_measurement": "kWh", "suggested_display_precision": 2}
    out = [
        D(key="today", name="Today so far usage", state_class=SC.TOTAL_INCREASING, timed=True,
          value=lambda r: round(sum(x["usage"] for x in today(r)), 4) if today(r) else None,
          attrs=lambda r: {"up_to": until(r), "half_hours": [
              {"start": x["start"], "usage": x["usage"]} for x in today(r)]}, **energy),
        _money("today_cost", "Today so far cost", BRIGHT, lambda r: cost(today(r)), pick=rows, state_class=None, timed=True,
               attrs=lambda r: {"up_to": until(r), "includes_standing_charge": False}),
        D(key="half_hour", name="Latest half hour usage", value=lambda r: r[-1]["usage"],
          attrs=lambda r: {"from": r[-1]["start"], "up_to": until(r)}, **energy),
        D(key="up_to", name="Usage received up to", device_class=DC.TIMESTAMP, entity_category=DIAG, value=until,
          attrs=lambda r: {"usage_by_day": _by_day(r)}, **shared),
    ]
    if point.fuel == "electricity":
        out.append(D(key="average_power", name="Average power in latest half hour", device_class=DC.POWER,
                     state_class=SC.MEASUREMENT, native_unit_of_measurement=UnitOfPower.WATT, suggested_display_precision=0,
                     value=lambda r: round(r[-1]["usage"] * 2000) if today(r) else None, attrs=lambda r: {"up_to": until(r)}, **shared))
    return out


def point_sensors(point: Point) -> list[D]:
    """Every sensor for one supply point."""
    fuel = point.fuel
    supply, reading, use = f"{fuel}_supply", f"{fuel}_readings", f"usage_{point.id}"
    out = [
        D(key="tariff", name="Tariff", feed=supply, pick=_supply, value=lambda i: dig(i, "tariff", "displayName"),
          attrs=lambda i: {"full_name": dig(i, "tariff", "fullName"), "description": dig(i, "tariff", "description"),
                           "product_code": dig(i, "tariff", "productCode"), "tariff_code": dig(i, "tariff", "tariffCode"),
                           "kind": dig(i, "tariff", "__typename"), "tags": dig(i, "tariff", "tags"),
                           "agreed": i.get("agreedFrom"), "started": i.get("validFrom"), "ends": i.get("validTo"),
                           "cancel_by": i.get("rescissionDeadlineAt")}),
        _date("contract_end", "Contract end", supply, lambda i: as_date(i.get("validTo")), pick=_supply),
        D(key="standing_charge", name="Standing charge", feed=supply, pick=_supply, state_class=SC.MEASUREMENT,
          native_unit_of_measurement="GBP/day", suggested_display_precision=4,
          value=lambda i: pounds(dig(i, "tariff", "standingCharge")),
          attrs=lambda i: {"before_vat": pounds(dig(i, "tariff", "preVatStandingCharge"))}),
        D(key="unit_rate", name="Current rate", feed=supply, pick=_supply, state_class=SC.MEASUREMENT, timed=True,
          native_unit_of_measurement=GBP_KWH, suggested_display_precision=4, value=_price, attrs=_slot_rows),
        D(key="next_change", name="Next rate change", feed=supply, pick=_supply, device_class=DC.TIMESTAMP, timed=True,
          value=lambda i: dig(next_change(_slots(i), now()), "start"),
          attrs=lambda i: {"new_rate": dig(next_change(_slots(i), now()), "price")}),
        D(key="annual", name="Estimated annual usage", feed=supply, pick=_supply, device_class=DC.ENERGY,
          native_unit_of_measurement="kWh", suggested_display_precision=0,
          value=_annual if fuel == "electricity" else lambda i: dig(i, "meterPoint", "formulaYearSmpAq")),
        D(key="meter", name="Meter", feed=supply, pick=_supply, entity_category=DIAG,
          value=lambda i: _meter_state(i),
          attrs=_meter_details),
        D(key="supply_status", name="Supply status", feed=supply, pick=_supply, entity_category=DIAG,
          value=lambda i: tidy(dig(i, "meterPoint", "status"))),
        D(key="last_validated", name="Last validated reading date", feed=supply, pick=_supply, device_class=DC.DATE,
          entity_category=DIAG, value=lambda i: as_date(dig(i, "meterPoint", "lastValidatedReadingDate"))),
        D(key="reading", name="Meter reading", feed=reading, state_class=SC.TOTAL_INCREASING, value=_reading_value,
          pick=lambda d, p: latest_reading(agreement(d, p.fuel, p.id, now())),
          attrs=lambda r: {"read_at": r["readAt"], "source": tidy(r.get("readingSource")), "type": tidy(r.get("readingType")),
                           "registers": {(x.get("name") or x.get("identifier") or "register"): x["value"] for x in r["registers"]}}),
        _date("reading_date", "Meter reading date", reading, lambda r: as_date(r["readAt"]),
              pick=lambda d, p: latest_reading(agreement(d, p.fuel, p.id, now()))),
    ]
    out += _usage_sensors(use, lambda d, _: days_from_measurements(d) or None, "")
    out += _cost_sensors(use, lambda d, _: days_from_measurements(d) or None)
    # The second route stays off by default, as it normally repeats the first.
    out += [replace(d, entity_registry_enabled_default=False, translation_key=f"{d.key}_record") for d in _usage_sensors(
        f"{fuel}_consumption",
        lambda d, p: days_from_consumption(agreement(d, p.fuel, p.id, now()), p.fuel) or None, " (meter record)")]

    def charged(which):
        return lambda d, p: charge_days(agreement(d, p.fuel, p.id, now()), which) or None
    for which, name in (("usage", "energy charges"), ("standing", "standing charges")):
        out.append(_money(
            f"{which}_charged", f"This month {name} listed so far, before VAT", f"{fuel}_charges",
            lambda d: total(month_days(d, now().date()), "amount"), pick=charged(which), state_class=None,
            entity_registry_enabled_default=False,  # EDF often lists only a few days
            attrs=lambda d: {"days_with_data": len(month_days(d, now().date())), "latest_day": d[-1]["date"], "latest_amount": d[-1]["amount"], "history": [
                {"date": x["date"], "amount": x["amount"], "units": x["units"]} for x in d[-35:]]}))
    if not point.export:
        out += _bright_sensors(point)
    for index, device in enumerate(point.device_ids):
        feed, suffix = f"live_{point.id}_{device}", f" {index + 1}" if index else ""
        pick = lambda d, _: live(d)  # noqa: E731
        out += [
            D(key="demand", name=f"Live power{suffix}", feed=feed, pick=pick, device_class=DC.POWER, state_class=SC.MEASUREMENT,
              native_unit_of_measurement=UnitOfPower.WATT, value=lambda r: number(r.get("demand")), attrs=lambda r: {"read_at": r["readAt"]}),
            D(key="total", name=f"Live meter total{suffix}", feed=feed, pick=pick, device_class=DC.ENERGY,
              state_class=SC.TOTAL_INCREASING, native_unit_of_measurement="kWh",
              value=lambda r: None if r.get("consumption") is None else number(r["consumption"]) / 1000,
              attrs=lambda r: {"read_at": r["readAt"]}),
            D(key="export", name=f"Live export total{suffix}", feed=feed, pick=pick, device_class=DC.ENERGY,
              state_class=SC.TOTAL_INCREASING, native_unit_of_measurement="kWh", entity_registry_enabled_default=False,
              value=lambda r: None if r.get("export") is None else number(r["export"]) / 1000),
        ]
    return out


async def async_setup_entry(
    hass: HomeAssistant, entry: EdfConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add sensors as EDF supplies values for them."""
    runtime = entry.runtime_data
    async_add_entities([
        EdfFeedSensor(runtime),
        EdfNumberSensor(runtime, None),
        *(EdfNumberSensor(runtime, point) for point in runtime.points),
    ])
    wanted: list = [(d, None) for d in ACCOUNT]
    for point in runtime.points:
        wanted += [(d, point) for d in point_sensors(point)]
    add_when_known(entry, async_add_entities, EdfSensor, wanted)


class EdfSensor(EdfEntity, SensorEntity):
    """One value from EDF."""

    entity_description: EdfSensorDescription

    @property
    def native_value(self) -> Any:
        """Current value."""
        picked = self.picked if self.coordinator.data else None
        return None if picked is None else self.entity_description.value(picked)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Fixed unit, or the one EDF sent."""
        if self.entity_description.unit is None:
            return self.entity_description.native_unit_of_measurement
        picked = self.picked if self.coordinator.data else None
        return self.entity_description.unit(picked) if picked else None

    @property
    def device_class(self) -> DC | None:
        """Usage is energy or gas volume, depending on EDF's unit."""
        if self.entity_description.unit is None:
            return self.entity_description.device_class
        unit = self.native_unit_of_measurement
        return DC.GAS if unit in ("m³", "ft³") else DC.ENERGY if unit else None


class EdfNumberSensor(SensorEntity):
    """An account, MPAN or MPRN number."""

    _attr_has_entity_name = True
    _attr_name = "Number"
    _attr_entity_category = DIAG
    _attr_icon = "mdi:identifier"
    _attr_should_poll = False

    def __init__(self, runtime: Runtime, point: Point | None) -> None:
        value = point.id if point else runtime.account
        self._attr_native_value = value
        self._attr_unique_id = f"{value}_number"
        self._attr_device_info = device(runtime, point)


class EdfFeedSensor(SensorEntity):
    """How many of EDF's queries are answering, and why the others are not."""

    _attr_has_entity_name = True
    _attr_name = "Data feeds working"
    _attr_entity_category = DIAG
    _attr_icon = "mdi:cloud-check-outline"
    _attr_should_poll = False

    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime
        self._attr_unique_id = f"{runtime.account}_feeds"
        self._attr_device_info = device(runtime)

    async def async_added_to_hass(self) -> None:
        """Follow every feed."""
        for feed in self._runtime.feeds.values():
            self.async_on_remove(feed.async_add_listener(self._changed))
        self.async_on_remove(async_track_time_interval(self.hass, self._changed, HOURLY))

    @callback
    def _changed(self, _now: Any = None) -> None:
        self.async_write_ha_state()

    def _label(self, key: str) -> str:
        """Feed name without meter or device numbers."""
        kind = key.split("_")[0]
        for point in self._runtime.points:
            if kind in ("live", "usage") and point.id in key:
                return f"{point.fuel}{'_export' if point.export else ''}_{kind}"
        return key

    @property
    def native_value(self) -> int:
        """Feeds giving at least some data."""
        return sum(f.status in ("working", "partial") for f in self._runtime.feeds.values())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Status of each feed."""
        out: dict[str, Any] = {"total": len(self._runtime.feeds)}
        for key, feed in self._runtime.feeds.items():
            codes = sorted({e["code"] or e["message"] for e in feed.errors})
            out[self._label(key)] = f"{feed.status} ({', '.join(codes)})" if codes else feed.status
        return out
