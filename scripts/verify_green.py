"""Exercise the EF1139 integration inside an offline Green image."""

import asyncio
from importlib.metadata import version
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from homeassistant import bootstrap, loader
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er


async def check(hass):
    from jura_connect.simulator import Simulator, SimulatorConfig

    from custom_components.jura_wifi import api, diagnostics
    from custom_components.jura_wifi.const import DOMAIN

    api.SESSION_GAP_SECONDS = 0
    api.READ_TIMEOUT = 2

    def frame(*bits):
        return sum(1 << (63 - b) for b in bits).to_bytes(8, "big")

    def commands():
        raw = [item.decode().strip() for item in sim.sent_commands]
        sim.sent_commands.clear()
        return [x for x in raw if x and not x.startswith("@HP:")]

    config = SimulatorConfig(
        status_interval=0.1,
        status_payload=frame(13),
        allow_brew=True,
        brew_script=(),
        require_user_accept=True,
        user_accept_delay=0.15,
    )
    sim = Simulator(config, port=51515)
    await asyncio.to_thread(sim.start)
    try:
        flow = hass.config_entries.flow
        result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        assert result.get("step_id") == "user"
        result = await flow.async_configure(result["flow_id"], {"host": "127.0.0.1"})
        for _ in range(10):
            if result["type"] != FlowResultType.SHOW_PROGRESS:
                break
            await hass.async_block_till_done()
            result = await flow.async_configure(result["flow_id"])
        assert result["step_id"] == "article"
        result = await flow.async_configure(
            result["flow_id"], {"article_number": "15794"}
        )
        assert result["step_id"] == "options"
        result = await flow.async_configure(result["flow_id"], {})
        entry = result["result"]
        await hass.async_block_till_done()
        assert (
            entry.state == ConfigEntryState.LOADED
            and entry.data["machine_type"] == "EF1139"
        )
        coord = entry.runtime_data
        reg = er.async_get(hass)

        def entities():
            return er.async_entries_for_config_entry(reg, entry.entry_id)

        def getkey(key):
            return next(
                e.entity_id
                for e in entities()
                if e.unique_id == f"{entry.entry_id}_{key}"
            )

        def state(key):
            return hass.states.get(getkey(key)).state

        assert {e.domain for e in entities()} == {"sensor", "binary_sensor"}
        assert state("status") == "ready" and state("total_brews") == "3229"
        diag = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
        print(diag["versions"], diag["profile"], dict(entry.options))
        assert not any(
            entry.data[k] in json.dumps(diag) for k in ("host", "conn_id", "auth_hash")
        )
        for bits, key in [
            ((1, 2, 34), "cleaning_due"),
            ((49,), "left_beans_empty"),
            ((50,), "right_beans_empty"),
            ((56, 13), "cup_detected"),
            ((10,), "beans_empty"),
        ]:
            config.status_payload = frame(*bits)
            await coord.async_refresh()
            assert state(key) == "on"
            assert (state("beans_empty") == "on") == bool(
                {10, 49, 50}.intersection(bits)
            )
        config.status_payload = frame(13)
        await coord.async_refresh()
        assert state("cup_detected") == "off"
        assert {c.split(",")[0] for c in commands()} == {"@TG:43", "@TG:C0", "@TR:32"}
        print("Simulated pairing, monitoring only, alerts and redaction passed")
        await asyncio.to_thread(sim.stop)
        await coord.async_refresh()
        assert state("cup_detected") == "unavailable"
        await coord.async_refresh()
        assert state("status") == "offline" and state("total_brews") == "3229"
        sim = Simulator(config, port=51515)
        await asyncio.to_thread(sim.start)
        await coord.async_refresh()
        assert state("status") == "ready"
        print("Offline cache and recovery passed")

        options = hass.config_entries.options
        opt = await options.async_init(entry.entry_id)
        await options.async_configure(
            opt["flow_id"],
            {
                **entry.options,
                "enable_brewing": True,
                "enable_maintenance": True,
                "enable_settings": True,
            },
        )
        await hass.async_block_till_done()
        assert entry.state == ConfigEntryState.LOADED
        assert not any(e.unique_id.endswith("_start_coffee_rinse") for e in entities())
        coord = entry.runtime_data

        async def expect_refusal(domain, action, key, **kwargs):
            commands()
            try:
                await hass.services.async_call(
                    domain, action, {"entity_id": getkey(key), **kwargs}, blocking=True
                )
            except HomeAssistantError:
                return commands()
            raise AssertionError(f"{key} succeeded unexpectedly")

        for name, ratio in [
            ("espresso", "50_50"),
            ("cappuccino", "100_0"),
            ("coffee", "0_100"),
        ]:
            prod = next(p for p in coord.profile.products if p.name == name)
            stored = prod.build_recipe_hex({"grinder_ratio": ratio, "water_amount": 60})
            stored = stored[:2] + ("1" if name == "coffee" else "5") + stored[3:]
            config.pmode_products = {prod.code: stored}
            config.status_payload = frame(13, 56)
            await coord.async_refresh()
            commands()
            await hass.services.async_call(
                "button", "press", {"entity_id": getkey("brew_" + name)}, blocking=True
            )
            await hass.async_block_till_done()
            assert [c[4:] for c in commands() if c.startswith("@TP:")] == [stored]

        for bits in [(13,), (13, 56, 1), (13, 56, 0), (13, 56, 49)]:
            config.status_payload = frame(13, 56)
            await coord.async_refresh()
            config.status_payload = frame(*bits)
            assert await expect_refusal("button", "press", "brew_coffee") == [
                "@TM:41,03"
            ]
        config.status_payload = frame(13, 0)
        assert await expect_refusal("button", "press", "start_cappu_rinse") == []
        config.status_payload = frame(13, 56)
        config.pmode_products = None
        assert await expect_refusal("button", "press", "brew_coffee") == ["@TM:41,03"]
        normal = sim._handle_command

        def ack_only(cmd):
            return "@tm:02" if cmd.startswith("@TM:02") else normal(cmd)

        with patch.object(sim, "_handle_command", side_effect=ack_only):
            await expect_refusal("number", "set_value", "setting_hardness", value=11)
            assert state("setting_hardness") == "unavailable"
        await coord.async_refresh()
        assert float(state("setting_hardness")) == 16
        print("Simulator only: grinder, cup, tray, recipe and setting guards passed")
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state == ConfigEntryState.NOT_LOADED
        print("Unload passed")
    finally:
        await asyncio.to_thread(sim.stop)


async def main():
    sys.path[:0] = ["/review", "/review/lib"]
    assert version("homeassistant") == "2026.12.4"
    assert version("jura-connect") == "0.14.0"
    print("Green Core", version("homeassistant"))
    with (
        TemporaryDirectory() as config,
        patch(
            "custom_components.jura_wifi.config_flow.discover_machine",
            return_value=None,
        ),
        patch(
            "custom_components.jura_wifi.coordinator.discover_machine",
            return_value=None,
        ),
    ):
        await asyncio.to_thread(
            Path(config, "custom_components").symlink_to, "/review/custom_components"
        )
        hass = HomeAssistant(config)
        loader.async_setup(hass)
        try:
            assert await bootstrap.async_from_config_dict(
                {
                    "homeassistant": {
                        "name": "Offline test",
                        "time_zone": "UTC",
                        "latitude": 0,
                        "longitude": 0,
                        "elevation": 0,
                        "unit_system": "metric",
                    }
                },
                hass,
            )
            await hass.async_start()
            await asyncio.wait_for(check(hass), timeout=70)
        finally:
            await hass.async_stop(force=True)


asyncio.run(main())
