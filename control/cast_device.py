"""Use ordinary Google Cast receiver status on the already paired JBL only."""

import contextlib, json, logging
import pychromecast as cast
from pychromecast import dial
from status_upnp import identity, HOST


@contextlib.contextmanager
def receiver():
    model = identity()
    if model.get("hm_product_name") != "JBL BAR 1300" or model.get("firmware") != "25.52.31.80.00":
        raise ValueError("Expected the original JBL Bar 1300 on evaluation firmware")
    info = dial.get_device_info(HOST, timeout=5)
    if info is None or not info.uuid:
        raise RuntimeError("No Google Cast receiver information on the bar")
    cc = cast.get_chromecast_from_host(
        (HOST, 8009, info.uuid, info.model_name, info.friendly_name), tries=1, timeout=5
    )
    try:
        cc.wait(7)
        yield cc
    finally:
        cc.disconnect(4)


def summary(cc):
    mc = cc.media_controller
    return {
        "type": cc.cast_type,
        "level": round(cc.status.volume_level, 4),
        "muted": cc.status.volume_muted,
        "app_active": bool(cc.status.app_id),
        "state": mc.status.player_state,
    }


if __name__ == "__main__":
    logging.disable(logging.WARNING)
    with receiver() as cc:
        print(json.dumps(summary(cc)))
