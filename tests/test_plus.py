"""Runs the integration in a real Home Assistant core against a fake EDF that follows EDF's schema."""
from datetime import timedelta
from functools import lru_cache
import json
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from graphql import (GraphQLError, get_named_type, graphql_sync, is_abstract_type, is_enum_type, is_list_type,
                     is_non_null_type, is_scalar_type)
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from check_queries import load
from custom_components.edf_energy_plus.api import EdfAuthError, EdfClient, EdfError
from custom_components.edf_energy_plus.const import DOMAIN

schema = lru_cache(load)
MPAN, MPRN, ACC = "1111111111111", "2222222222", "A-TEST0001"
SECRETS = {"email": "someone@example.com", "password": 'p"w\\d', "account_id": ACC}
NOW = "2026-12-31 11:00:00+00:00"


class Edf:
    """Fake EDF. `refuse` maps a field name to an error code."""

    def __init__(self, refuse=None, gas_empty=False):
        self.refuse, self.gas_empty = refuse or {}, gas_empty
        self.logins, self.calls, self.dead_tokens, self.down = [], [], set(), False

    def resolve(self, src, info, **args):
        name = info.field_name
        if name in self.refuse:
            raise GraphQLError("Refused", extensions={"errorCode": self.refuse[name]})
        if isinstance(src, dict) and name in src:
            return src[name]
        t = info.return_type
        if is_non_null_type(t): t = t.of_type
        n = get_named_type(t)
        today = dt_util.start_of_local_day()
        fixed = {
            "mpan": MPAN, "mprn": MPRN, "deviceId": "00-AA", "direction": "IMPORT", "validFrom": "2026-01-01T00:00:00+00:00",
            "validTo": "2028-05-18T00:00:00+00:00", "serialNumber": "SER", "name": "Label", "amountAsMinorUnits": "1234",
            "reason": "GENERAL_ACCOUNT_PAYMENT", "isReversed": False, "isQuarantined": False,
        }
        if name in fixed and not (name == "reason" and not is_enum_type(n)): return fixed[name]
        if name == "unitRates":
            return [{"validFrom": (today + timedelta(minutes=30*i)).isoformat(), "validTo": (today + timedelta(minutes=30*i+30)).isoformat(),
                     "value": 6.66 if i < 12 or i >= 46 else 36.487, "rateType": "STANDARD"} for i in range(48)]
        if name == "measurements":
            gas = bool(args["utilityFilters"][0].get("gasFilters"))
            if gas and self.gas_empty: return {"edges": []}
            return {"edges": [{"node": {"__typename": "IntervalMeasurementType", "value": "10.5", "unit": "m³" if gas else "kWh",
                "startAt": (today - timedelta(days=d)).isoformat(), "endAt": (today - timedelta(days=d-1)).isoformat(), "readAt": today.isoformat(),
                "metaData": {"statistics": [
                    {"type": "CONSUMPTION_COST", "label": None, "costInclTax": {"estimatedAmount": "200", "costCurrency": "GBP"}},
                    {"type": "STANDING_CHARGE_COST", "label": None, "costInclTax": {"estimatedAmount": "48", "costCurrency": "GBP"}},
                    {"type": "TOU_BUCKET_COST", "label": "OFF_PEAK", "value": "4", "costInclTax": {"estimatedAmount": "50", "costCurrency": "GBP"}}]}}}
                for d in range(2, 31)]}
        if name == "readings":
            rows = [{"node": {"readAt": f"2026-12-{d:02d}T00:00:00+00:00", "registers": [{"value": str(1000 + d), "identifier": "1"}]}} for d in (1, 20, 10)]
            return {"edges": rows}
        if name in ("consumption", "lineItems") and "edges" in {f for f in getattr(n, "fields", {})}:
            return {"edges": [{"node": {"startAt": (today - timedelta(days=d)).isoformat(), "endAt": today.isoformat(), "value": "9", "numberOfUnits": "9"}} for d in range(2, 5)]}
        if name == "smartMeterTelemetry":
            return [{"readAt": today.isoformat(), "consumption": "1500000", "export": "0", "demand": "432"}]
        if name == "obtainKrakenToken": return {}
        if is_scalar_type(n):
            v = {"String": "SOME_TEXT", "ID": "1", "Int": 5, "Boolean": True, "Float": 7.5, "Decimal": "7.5", "BigInt": "500",
                 "Date": "2027-01-15", "DateTime": "2027-01-15T00:00:00+00:00", "Time": "23:00:00"}.get(n.name, "x")
        elif is_enum_type(n): v = next(iter(n.values))
        elif is_abstract_type(n):
            v = {"__typename": {"ElectricityTariffType": "HalfHourlyTariff", "BillInterface": "StatementType"}.get(n.name) or info.schema.get_possible_types(n)[0].name}
            if n.name == "TransactionType": v = {"__typename": "Payment"}
        else: v = {}
        return [v] if is_list_type(t) else v

    async def post(self, client, query, variables, token):
        if self.down: raise EdfError("down")
        if "obtainKrakenToken" in query:
            self.logins.append(variables["input"]); n = len(self.logins)
            return {"data": {"obtainKrakenToken": {"token": f"t{n}", "refreshToken": f"r{n}", "refreshExpiresIn": 4102444800}}}
        assert token
        if token in self.dead_tokens:
            return {"data": None, "errors": [{"message": "expired", "extensions": {"errorCode": "KT-CT-1124"}}]}
        self.calls.append(query)
        res = graphql_sync(schema(), query, variable_values=variables, field_resolver=self.resolve,
                           type_resolver=lambda v, i, t: v["__typename"])
        out = {"data": json.loads(json.dumps(res.data, default=str))}
        if res.errors: out["errors"] = [e.formatted for e in res.errors]
        for e in out.get("errors", []):
            assert "errorCode" in e.get("extensions", {}), e  # a bug in this fake, not a refusal
        return out


async def start(hass, freezer, edf):
    freezer.move_to(NOW); await hass.config.async_set_time_zone("Europe/London")
    entry = MockConfigEntry(domain=DOMAIN, data=dict(SECRETS), unique_id=ACC); entry.add_to_hass(hass)
    p = patch.object(EdfClient, "_post", lambda self, q, v, t: edf.post(self, q, v, t)); p.start()
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry, p


@pytest.fixture
async def run(hass, freezer: FrozenDateTimeFactory):
    patches = []
    async def go(edf):
        entry, p = await start(hass, freezer, edf); patches.append(p); return entry
    yield go
    for e in hass.config_entries.async_entries(DOMAIN): await hass.config_entries.async_unload(e.entry_id)
    for p in patches: p.stop()


async def test_everything(hass, run, freezer, caplog):
    await run(Edf())
    s = {x.entity_id: x for x in hass.states.async_all()}
    v = lambda i: s["sensor.edf_" + i].state
    assert v("account_balance") == "12.34"
    assert v("electricity_mpan_current_rate") == "0.3649"
    assert s["sensor.edf_electricity_mpan_next_rate_change"].state == "2026-12-31T23:00:00+00:00"
    assert float(v("electricity_mpan_latest_day_cost")) == 2.48  # the band split isn't counted twice
    assert float(v("electricity_mpan_last_7_days_usage")) == 63 and s["sensor.edf_electricity_mpan_last_7_days_usage"].attributes["days_with_data"] == 6
    assert s["sensor.edf_gas_mprn_latest_day_usage"].attributes["device_class"] == "gas"
    assert s["sensor.edf_electricity_mpan_latest_day_usage"].attributes["device_class"] == "energy"
    assert v("electricity_mpan_meter_reading") == "1020.0"
    assert v("electricity_mpan_live_meter_total") == "1500.0"
    assert v("electricity_mpan_contract_end") == "2028-05-18"
    assert s["binary_sensor.edf_electricity_mpan_cheapest_rate_now"].state == "off"
    assert not [r for r in caplog.records if r.levelname in ("ERROR", "WARNING") and "edf" in r.getMessage().lower() and "has not been tested" not in r.getMessage()]
    assert not [x for x in s.values() if x.state in ("unknown", "unavailable")]
    for x in s.values(): assert len(json.dumps(dict(x.attributes), default=str)) < 16000, x.entity_id
    text = " ".join(f"{k}{x.state}{dict(x.attributes)}" for k, x in s.items() if x.state not in (MPAN, MPRN, ACC))
    assert (v("electricity_mpan_number"), v("gas_mprn_number"), v("account_number")) == (MPAN, MPRN, ACC)
    names = {d.id: d.name for d in dr.async_get(hass).devices}
    assert {(d.name, d.model) for d in dr.async_get(hass).devices} == {
        ("EDF Account", f"Account {ACC}"), ("EDF Electricity MPAN", f"MPAN {MPAN}"), ("EDF Gas MPRN", f"MPRN {MPRN}")}
    assert all(e.entity_category for e in er.async_get(hass).entities.values() if e.domain == "binary_sensor")  # kept out of HomeKit
    for i, x in s.items():  # every label on screen starts with the device it sits on
        assert x.name.startswith(names[er.async_get(hass).async_get(i).device_id] + " "), x.name
    for secret in (MPAN, MPRN, ACC, SECRETS["email"], SECRETS["password"], "00-AA"): assert secret not in text


async def test_rate_follows_the_clock(hass, run, freezer):
    await run(Edf())
    freezer.move_to("2026-12-31 23:00:02+00:00"); async_fire_time_changed(hass); await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.edf_electricity_mpan_current_rate").state == "0.0666"
    assert hass.states.get("binary_sensor.edf_electricity_mpan_cheapest_rate_now").state == "on"


async def test_refused_parts_do_not_break_the_rest(hass, run):
    entry = await run(Edf({"smartMeterTelemetry": "KT-GB-4039", "paymentAdequacy": "KT-CT-1111", "livePaymentAdequacy": "KT-GB-3916"}, gas_empty=True))
    ids = hass.states.async_entity_ids()
    assert not [i for i in ids if "live_power" in i or "suggested" in i or "gas_latest_day" in i]
    assert "sensor.edf_account_balance" in ids and "sensor.edf_electricity_mpan_latest_day_usage" in ids
    a = hass.states.get("sensor.edf_account_data_feeds_working").attributes
    assert "KT-GB-4039" in a["electricity_live"] and a["gas_usage"] == "no data"
    live = next(f for k, f in entry.runtime_data.feeds.items() if k.startswith("live"))
    assert live.update_interval == timedelta(hours=6)


async def test_late_value_gets_an_entity(hass, run):
    edf = Edf(gas_empty=True); entry = await run(edf)
    assert not hass.states.get("sensor.edf_gas_mprn_latest_day_usage")
    edf.gas_empty = False; await entry.runtime_data.feeds["usage_" + MPRN].async_refresh(); await hass.async_block_till_done()
    assert hass.states.get("sensor.edf_gas_mprn_latest_day_usage").state == "10.5"


async def test_tokens(hass, run, freezer):
    edf = Edf(); entry = await run(edf)
    assert edf.logins == [{"email": SECRETS["email"], "password": SECRETS["password"]}]
    assert entry.data["refresh_token"] == "r1"
    edf.dead_tokens.add("t1"); await entry.runtime_data.feeds["account"].async_refresh()
    assert edf.logins[-1] == {"refreshToken": "r1"} and len(edf.logins) == 2  # no password needed
    assert entry.runtime_data.feeds["account"].last_update_success
    edf.down = True; await entry.runtime_data.feeds["account"].async_refresh(); await hass.async_block_till_done()
    assert hass.states.get("sensor.edf_account_balance").state == "unavailable"
    edf.down = False; await entry.runtime_data.feeds["account"].async_refresh(); await hass.async_block_till_done()
    assert hass.states.get("sensor.edf_account_balance").state == "12.34"


async def test_no_writes_to_edf():
    from check_queries import queries
    assert [n for n, q in queries().items() if q.strip().startswith("mutation")] == ["LOGIN"]


async def test_setup_screen(hass):
    edf = Edf()
    async def refuse(self, q, v): raise EdfAuthError("no")
    f = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert (f["type"], f["step_id"]) == ("form", "user")  # straight to the login, no menu
    assert {str(k) for k in f["data_schema"].schema} == {"email", "password", "account_id"}
    with patch.object(EdfClient, "query", refuse):
        f = await hass.config_entries.flow.async_configure(f["flow_id"], dict(SECRETS))
    assert f["type"] == "form" and f["errors"] == {"base": "invalid_auth"}
    with patch.object(EdfClient, "_post", lambda self, q, v, t: edf.post(self, q, v, t)), \
         patch("custom_components.edf_energy_plus.async_setup_entry", return_value=True):
        f = await hass.config_entries.flow.async_configure(f["flow_id"], dict(SECRETS))
    assert f["type"] == "create_entry" and f["data"] == SECRETS and f["title"] == "EDF Energy UK (Kraken)"


async def test_diagnostics_hide_ids(hass, run):
    from custom_components.edf_energy_plus.diagnostics import async_get_config_entry_diagnostics as d
    text = str(await d(hass, await run(Edf({"smartMeterTelemetry": "KT-GB-4039"}))))
    assert MPAN not in text and "00-AA" not in text and ACC not in text


async def test_upgrade_from_one_device(hass, run):
    entry = await run(Edf())
    devices, entities = dr.async_get(hass), er.async_get(hass)
    main = next(d for d in dr.async_entries_for_config_entry(devices, entry.entry_id) if (DOMAIN, ACC) in d.identifiers)
    before = {e.entity_id: e.device_id for e in entities.entities.values()}
    assert len(set(before.values())) == 3
    assert await hass.config_entries.async_unload(entry.entry_id)
    for i in before: entities.async_update_entity(i, device_id=main.id)
    for d in list(dr.async_entries_for_config_entry(devices, entry.entry_id)):
        if d.id != main.id: devices.async_remove_device(d.id)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    after = {e.entity_id: e.device_id for e in entities.entities.values()}
    assert set(after) == set(before)
    assert {k for k, v in after.items() if v == main.id} == {k for k, v in before.items() if v == main.id}
    assert len(set(after.values())) == 3


async def test_part_month_charges_are_switched_off_once(hass, run):
    from custom_components.edf_energy_plus import async_migrate_entry
    entry = await run(Edf()); entities = er.async_get(hass)
    charged = next(e for e in entities.entities.values() if e.unique_id == f"{MPAN}_electricity_charges_usage_charged")
    entities.async_update_entity(charged.entity_id, disabled_by=None)
    hass.config_entries.async_update_entry(entry, minor_version=1)
    hass.config_entries.async_update_entry(entry, title="EDF Energy Plus")
    assert await async_migrate_entry(hass, entry) and entry.minor_version == 4
    assert entry.title == "EDF Energy UK (Kraken)"
    assert entities.async_get(charged.entity_id).disabled_by


async def test_new_name_reaches_existing_setups(hass, run):
    from custom_components.edf_energy_plus import async_migrate_entry
    entry = await run(Edf())
    for old, new in (("EDF Energy (Kraken)", "EDF Energy UK (Kraken)"), ("My energy", "My energy")):
        hass.config_entries.async_update_entry(entry, title=old, minor_version=3)
        assert await async_migrate_entry(hass, entry) and entry.minor_version == 4
        assert entry.title == new
