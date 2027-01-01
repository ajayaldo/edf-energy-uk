"""The optional Bright login, against a fake Bright that follows its API document."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.edf_energy_uk.api import EdfClient
from custom_components.edf_energy_uk import bright
from custom_components.edf_energy_uk.bright import BrightClient, BrightError
from custom_components.edf_energy_uk.const import DOMAIN
from test_edf import ACC, MPAN, MPRN, NOW, SECRETS, Edf

bright.RETRY_AFTER = 0
LOGIN = {"bright_email": "bright@example.com", "bright_password": "s3cret"}
E, G = "sensor.edf_electricity_mpan_", "sensor.edf_gas_mprn_"


class Bright:
    """Fake Bright. Half hours are 0.2 kWh and stop two hours ago."""

    def __init__(self, homes=1, kinds=("electricity", "gas")):
        self.homes, self.kinds = homes, kinds
        self.refuse = self.down = self.garbage = self.no_catchup = False; self.broken = (); self.empty, self.newest = False, None
        self.dead, self.logins, self.calls = set(), 0, []

    async def send(self, client, method, path, **kw):
        if self.down: raise BrightError("down")
        if path == "auth":
            assert method == "POST" and set(kw["json"]) == {"username", "password"}
            if self.refuse: return 401, None
            self.logins += 1
            return 200, {"valid": True, "token": f"b{self.logins}", "exp": 4102444800}
        assert method == "GET"  # nothing is ever changed
        if client._token in self.dead: return 404, None  # what the real service answers
        self.calls.append(path)
        if path == "virtualentity": return 200, [{"veId": f"h{i}"} for i in range(self.homes)]
        if path.endswith("/resources"):
            return 200, {"resources": [{"resourceId": f"{path.split('/')[1]}-{k}{c}", "classifier": f"{k}.consumption{c}"}
                                       for k in self.kinds for c in ("", ".cost")]}
        if path.endswith("/catchup"): return (429, None) if self.no_catchup else (200, {"status": "OK"})
        if path.endswith("/last-time"): return 200, {"data": {"lastTs": self.newest}}
        assert path.endswith("/readings") and not path.split("/")[1].endswith(".cost")
        if path.split("-")[1].split(".")[0].split("/")[0] in self.broken: return 500, None
        if self.garbage: return 200, {"data": [["x"]]}
        p = kw["params"]; assert (p["period"], p["offset"], p["nulls"]) == ("PT30M", 0, 1)
        t = datetime.fromisoformat(p["from"]).replace(tzinfo=timezone.utc); end = datetime.fromisoformat(p["to"]).replace(tzinfo=timezone.utc)
        rows = []
        while t < end:
            rows.append([int(t.timestamp()), 0.2 if t < end - timedelta(hours=2) and not self.empty else None]); t += timedelta(minutes=30)
        return 200, {"units": "kWh", "data": rows}


async def begin(hass, freezer, bright, options=LOGIN, now=NOW, edf=None):
    freezer.move_to(now); await hass.config.async_set_time_zone("Europe/London")
    edf = edf or Edf()
    entry = MockConfigEntry(domain=DOMAIN, data=dict(SECRETS), options=dict(options), unique_id=ACC); entry.add_to_hass(hass)
    with patch.object(EdfClient, "_post", lambda s, q, v, t: edf.post(s, q, v, t)), \
         patch.object(BrightClient, "_send", lambda s, m, p, **k: bright.send(s, m, p, **k)):
        await hass.config_entries.async_setup(entry.entry_id); await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def refresh(hass, entry, bright):
    edf = Edf()
    with patch.object(EdfClient, "_post", lambda s, q, v, t: edf.post(s, q, v, t)), \
         patch.object(BrightClient, "_send", lambda s, m, p, **k: bright.send(s, m, p, **k)):
        await entry.runtime_data.feeds["bright"].async_refresh(); await hass.async_block_till_done()


async def test_usage_today(hass, freezer: FrozenDateTimeFactory):
    b = Bright(); entry = await begin(hass, freezer, b)
    st = hass.states.get
    # 11:00 now, data up to 09:00: 18 half hours, the first 12 at the cheap rate
    assert float(st(E + "today_so_far_usage").state) == 3.6
    assert dt_util.as_utc(st(E + "today_so_far_usage").attributes["up_to"]).hour == 9
    assert abs(float(st(E + "today_so_far_cost").state) - (12 * .2 * .0666 + 6 * .2 * .36487)) < .001
    assert st(E + "average_power_in_latest_half_hour").state == "400"
    assert st(E + "usage_received_up_to").state == "2026-12-31T09:00:00+00:00"
    assert st(E + "usage_received_up_to").attributes["usage_by_day"] == {"2026-12-28": 9.6, "2026-12-29": 9.6, "2026-12-30": 9.6, "2026-12-31": 3.6}
    assert float(st(G + "today_so_far_usage").state) == 3.6
    assert not st(G + "average_power_in_latest_half_hour")
    assert "Bright" in st(E + "today_so_far_usage").attributes["attribution"]
    assert st("sensor.edf_account_data_feeds_working").attributes["bright"] == "working"
    assert [c.split("/")[-1] for c in b.calls[-4:]] == ["readings", "readings", "catchup", "catchup"]  # reads before it asks
    assert sum(c.endswith("/catchup") for c in b.calls) == 2
    await refresh(hass, entry, b)
    assert sum(c.endswith("/catchup") for c in b.calls) == 2  # at most once each half hour
    text = str([x.as_dict() for x in hass.states.async_all()])
    for secret in LOGIN.values(): assert secret not in text


async def test_summer_time_day(hass, freezer):
    await begin(hass, freezer, Bright(), now="2026-07-01 11:00:00+00:00")  # local midnight is 23:00 UTC
    assert float(hass.states.get(E + "today_so_far_usage").state) == 4.0


async def test_just_after_midnight(hass, freezer):
    entry = await begin(hass, freezer, Bright())
    freezer.move_to("2027-01-01 00:40:00+00:00"); b = Bright(); await refresh(hass, entry, b)
    assert hass.states.get(E + "today_so_far_usage").state == "unknown"  # not zero, and not yesterday's total
    assert hass.states.get(E + "usage_received_up_to").state == "2026-12-31T23:00:00+00:00"


async def test_without_bright(hass, freezer):
    entry = await begin(hass, freezer, Bright(), options={})
    assert "bright" not in entry.runtime_data.feeds and not hass.states.get(E + "today_so_far_usage")


async def test_refused_login_leaves_edf_working(hass, freezer):
    b = Bright(); b.refuse = True; entry = await begin(hass, freezer, b)
    assert hass.states.get("sensor.edf_account_balance").state == "12.34"
    assert hass.states.get("sensor.edf_account_data_feeds_working").attributes["bright"].startswith("refused")
    assert not hass.config_entries.flow.async_progress()  # doesn't ask for the EDF password
    issue = (DOMAIN, "bright_login_" + entry.entry_id); assert issue in ir.async_get(hass).issues
    b.refuse = False; await refresh(hass, entry, b)
    assert issue not in ir.async_get(hass).issues and hass.states.get(E + "today_so_far_usage")


async def test_faults(hass, freezer):
    b = Bright(); b.no_catchup = True; entry = await begin(hass, freezer, b)
    feed = entry.runtime_data.feeds["bright"]; assert feed.status == "working"
    b.dead.add("b1"); await refresh(hass, entry, b); assert b.logins == 2 and feed.last_update_success
    b.garbage = True; await refresh(hass, entry, b); assert feed.status == "unreachable"
    b.garbage, b.down = False, True; await refresh(hass, entry, b); assert feed.status == "unreachable"
    assert hass.states.get(E + "today_so_far_usage").state == "unavailable" and hass.states.get("sensor.edf_account_balance").state == "12.34"
    b.down = False; await refresh(hass, entry, b); assert feed.status == "working"


async def test_one_fuel_failing_leaves_the_other(hass, freezer):
    b = Bright(); b.broken = ("gas",); entry = await begin(hass, freezer, b)
    feed = entry.runtime_data.feeds["bright"]; assert feed.status == "partial"
    assert hass.states.get(E + "today_so_far_usage") and not hass.states.get(G + "today_so_far_usage")
    assert feed.errors[0]["message"] == "gas: Bright answered with error 500 to the readings"
    b.broken = ("gas", "electricity"); await refresh(hass, entry, b); assert feed.status == "unreachable"
    b.broken = (); await refresh(hass, entry, b); assert feed.status == "working" and hass.states.get(G + "today_so_far_usage")


async def test_says_how_old_the_newest_reading_is(hass, freezer):
    b = Bright(); b.empty, b.newest = True, 1798588800; entry = await begin(hass, freezer, b)
    feed = entry.runtime_data.feeds["bright"]; assert feed.status == "no data" and not hass.states.get(E + "today_so_far_usage")
    assert feed.errors[1]["message"].endswith("no usage in the last 3 days, the newest is from 2026-12-30 00:00"), feed.errors
    b.newest = None; await refresh(hass, entry, b); assert feed.errors[0]["message"].endswith("none before that")
    b.empty = False; await refresh(hass, entry, b); assert feed.status == "working" and hass.states.get(E + "today_so_far_usage")


async def test_tries_again_when_the_server_hiccups(hass, freezer):
    b = Bright(); real, seen = b.send, []
    async def send(client, method, path, **kw):
        seen.append(path)
        return (500, None) if path.endswith("/readings") and seen.count(path) == 1 else await real(client, method, path, **kw)
    b.send = send; entry = await begin(hass, freezer, b)
    assert entry.runtime_data.feeds["bright"].status == "working"


async def test_never_guesses_between_homes(hass, freezer):
    entry = await begin(hass, freezer, Bright(homes=2))
    assert not hass.states.get(E + "today_so_far_usage")
    assert "several_meters" in {e["code"] for e in entry.runtime_data.feeds["bright"].errors}


async def test_unknown_rate_gives_no_cost(hass, freezer):
    class NoRates(Edf):
        def resolve(self, src, info, **a): return [] if info.field_name == "unitRates" else super().resolve(src, info, **a)
    await begin(hass, freezer, Bright(), edf=NoRates())
    assert hass.states.get(E + "today_so_far_usage") and not hass.states.get(E + "today_so_far_cost")


async def test_configure_button(hass, freezer):
    b = Bright(kinds=()); entry = await begin(hass, freezer, b, options={}); edf = Edf(); flow = hass.config_entries.options
    with patch.object(EdfClient, "_post", lambda s, q, v, t: edf.post(s, q, v, t)), \
         patch.object(BrightClient, "_send", lambda s, m, p, **k: b.send(s, m, p, **k)):
        f = await flow.async_init(entry.entry_id); go = lambda d: flow.async_configure(f["flow_id"], d)
        assert f["type"] == "form"
        assert (await go({"bright_email": "bright@example.com"}))["errors"] == {"bright_password": "bright_password_needed"}
        assert (await go(LOGIN))["errors"] == {"base": "bright_no_meters"}
        b.refuse = True; assert (await go(LOGIN))["errors"] == {"base": "bright_auth"}
        b.refuse, b.down = False, True; assert (await go(LOGIN))["errors"] == {"base": "bright_connect"}
        b.down, b.kinds = False, ("electricity", "gas")
        assert (await go(LOGIN))["type"] == "create_entry" and entry.options == LOGIN
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(E + "today_so_far_usage").state == "3.6"  # reloaded by itself
        f = await flow.async_init(entry.entry_id); await flow.async_configure(f["flow_id"], {"bright_email": "bright@example.com"})
        assert entry.options == LOGIN  # blank password keeps the saved one
        f = await flow.async_init(entry.entry_id); await flow.async_configure(f["flow_id"], {})
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.options == {} and "bright" not in entry.runtime_data.feeds and entry.data["password"] == SECRETS["password"]
        await hass.config_entries.async_unload(entry.entry_id)
