"""Start real Home Assistant 2026.12.2 on this Mac (localhost only) against a local fake EDF over HTTP."""
import asyncio, json, pathlib, shutil, sys, tempfile, time, re
ROOT = pathlib.Path(__file__).parent.parent
sys.path[:0] = [str(ROOT/"tests"), str(ROOT)]
import types
import homeassistant  # noqa
for m in ("pytest", "freezegun.api", "pytest_homeassistant_custom_component.common"):  # only needed by the unit tests
    parts = m.split(".")
    for i in range(1, len(parts)+1): sys.modules.setdefault(".".join(parts[:i]), types.ModuleType(".".join(parts[:i])))
sys.modules["pytest"].fixture = lambda f: f
sys.modules["freezegun.api"].FrozenDateTimeFactory = object
c = sys.modules["pytest_homeassistant_custom_component.common"]; c.MockConfigEntry = c.async_fire_time_changed = None
from aiohttp import web
from test_plus import Edf, SECRETS, ACC
async def main():
    edf = Edf(refuse={"smartMeterTelemetry": "KT-GB-4039"}, gas_empty=True)
    async def handle(req):
        b = await req.json(); return web.json_response(await edf.post(None, b["query"], b["variables"], req.headers.get("Authorization")))
    app = web.Application(); app.router.add_post("/v1/graphql/", handle)
    runner = web.AppRunner(app); await runner.setup(); await web.TCPSite(runner, "127.0.0.1", 18099).start()
    cfg = pathlib.Path(tempfile.mkdtemp(prefix="edfplus-ha-"))
    shutil.copytree(ROOT/"custom_components", cfg/"custom_components")
    k = cfg/"custom_components/edf_energy_plus/const.py"
    k.write_text(re.sub(r'API_URL = ".*"', 'API_URL = "http://127.0.0.1:18099/v1/graphql/"', k.read_text()))
    (cfg/"configuration.yaml").write_text("homeassistant:\n  time_zone: Europe/London\nhttp:\n  server_host: 127.0.0.1\n  server_port: 18123\nlogger:\n  default: warning\n")
    (cfg/".storage").mkdir()
    now = "2026-12-31T00:00:00+00:00"
    (cfg/".storage/core.config_entries").write_text(json.dumps({"version": 1, "minor_version": 5, "key": "core.config_entries", "data": {"entries": [{
        "created_at": now, "modified_at": now, "data": SECRETS, "disabled_by": None, "discovery_keys": {}, "domain": "edf_energy_plus", "entry_id": "test1",
        "minor_version": 1, "options": {}, "pref_disable_new_entities": False, "pref_disable_polling": False, "source": "user", "subentries": [],
        "title": "EDF Energy Plus", "unique_id": ACC, "version": 1}]}}))
    p = await asyncio.create_subprocess_exec(str(pathlib.Path(sys.executable).parent/"hass"), "-c", str(cfg), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out = []
    async def rd():
        async for l in p.stdout: out.append(l.decode(errors="replace").rstrip())
    t = asyncio.create_task(rd()); end = time.time() + 75; reg = cfg/".storage/core.entity_registry"
    while time.time() < end and p.returncode is None and not (reg.exists() and "edf_energy_plus" in reg.read_text()): await asyncio.sleep(1)
    await asyncio.sleep(2)
    if p.returncode is None: p.terminate(); await asyncio.wait_for(p.wait(), 30)
    await t; print("\n".join(l for l in out if "edf" in l.lower() and "/.venv" not in l) or "no EDF messages in the log"); print("queries served over HTTP:", len(edf.calls))
    ents = [e["entity_id"] for e in json.loads(reg.read_text())["data"]["entities"] if e["platform"] == "edf_energy_plus"] if reg.exists() else []
    print(len(ents), "entities"); shutil.rmtree(cfg); await runner.cleanup()
asyncio.run(main())
