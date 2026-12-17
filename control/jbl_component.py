"""Local compatibility adapter for the installed JBL Integration component. No server."""

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
import sys
from status_upnp import HOST, identity

COMPONENT_ROOT = Path(os.environ.get("JBL_COMPONENT_ROOT", str(Path.home() / ".local/share/jbl-bar1300/JBL_Soundbar")))
sys.path.insert(0, str(COMPONENT_ROOT))
from custom_components.jbl_integration.coordinator import Coordinator
from homeassistant.core import HomeAssistant
from homeassistant.const import CONF_ADDRESS


def require_target(values):
    if (values.get("hm_product_name"), values.get("hardware"), values.get("firmware")) != (
        "JBL BAR 1300",
        "MT8518",
        "25.52.31.80.00",
    ):
        raise ValueError("Soundbar identity or firmware differs from the evaluated target")


async def connect():
    values = await asyncio.to_thread(identity)
    require_target(values)
    ha = HomeAssistant(str(COMPONENT_ROOT))
    device = Coordinator(HOST, 30)
    device.hass = ha
    device._entry = SimpleNamespace(entry_id="bar1300", data={CONF_ADDRESS: HOST})
    await asyncio.wait_for(device._SetupDeviceInfo(), 15)
    info = device.device_info
    if info["sw_version"] != values["firmware"] or info["model"] != values["hm_product_name"]:
        raise ValueError("Component returned a different model or firmware")
    return device


if __name__ == "__main__":

    async def main():
        d = await connect()
        data = await d._async_update_data()
        for k in (
            "eq_active_id",
            "eq_preset_data",
            "Rears",
            "SmartMode",
            "NightMode",
            "PureVoice",
            "play_medium",
            "volume_level",
            "mute",
        ):
            print(k, data.get(k))

    asyncio.run(main())
