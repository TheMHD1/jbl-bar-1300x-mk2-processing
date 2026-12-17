"""Limited public media state for the configured JBL Bar."""

import http.client, json, os, xml.etree.ElementTree as ET

HOST = os.environ.get("JBL_HOST", "")


def media_read(action):
    if not HOST:
        raise RuntimeError("Set JBL_HOST to the soundbar address")
    service, path = {
        "GetControlDeviceInfo": ("RenderingControl", "rendercontrol1"),
        "GetInfoEx": ("AVTransport", "rendertransport1"),
    }[action]
    uri = f"urn:schemas-upnp-org:service:{service}:1"
    req = f'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:{action} xmlns:u="{uri}"><InstanceID>0</InstanceID></u:{action}></s:Body></s:Envelope>'
    conn = http.client.HTTPConnection(HOST, 59152, timeout=4)
    try:
        conn.request(
            "POST",
            "/upnp/control/" + path,
            req,
            {"Content-Type": "text/xml;charset=utf-8", "SOAPACTION": f'"{uri}#{action}"'},
        )
        r = conn.getresponse()
        if r.status != 200:
            raise RuntimeError(action + " unavailable " + str(r.status))
        el = ET.fromstring(r.read(262144)).find(".//{" + uri + "}" + action + "Response")
        return {e.tag.split("}")[-1]: e.text for e in el}
    finally:
        conn.close()


def identity():
    values = json.loads(media_read("GetControlDeviceInfo")["Status"])
    return {
        k: v
        for k, v in values.items()
        if k
        in [
            "hm_product_name",
            "hardware",
            "firmware",
            "mcu_ver",
            "mcu_version",
            "model",
            "project",
            "dsp_ver",
            "dsp_version",
            "product_name",
            "fw_version",
            "feature_support",
            "cast_version",
            "device_name",
        ]
    }


def transport():
    x = media_read("GetInfoEx")
    return {
        k: x[k]
        for k in (
            "PlayMedium",
            "CurrentVolume",
            "CurrentTransportState",
            "CurrentTransportStatus",
            "CurrentMute",
            "CurrentChannel",
        )
        if k in x
    }


if __name__ == "__main__":
    print(identity())
    print(transport())
