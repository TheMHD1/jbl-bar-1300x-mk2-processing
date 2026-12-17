"""Read-only JBL master-level reference for an enhanced Kodi stream.

Only active while playing through the local DSP. This code issues no writes to
the soundbar. If several reads fail, the processor transitions to unity caps.
"""

import http.client
import os
import time
from xml.etree import ElementTree as ET

BAR = (os.environ.get("JBL_HOST", ""), 59152)
SERVICE = "urn:schemas-upnp-org:service:RenderingControl:1"
BODY = (
    '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
    's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
    f'<s:Body><u:GetVolume xmlns:u="{SERVICE}"><InstanceID>0</InstanceID>'
    "<Channel>Master</Channel></u:GetVolume></s:Body></s:Envelope>"
).encode()
HEADERS = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{SERVICE}#GetVolume"'}


def decode(raw):
    if len(raw) > 8192 or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError("Invalid volume reply")
    root = ET.fromstring(raw).find(f".//{{{SERVICE}}}GetVolumeResponse")
    if root is None:
        raise ValueError("Invalid response for the volume query")
    value = root.findtext("{*}CurrentVolume", "")
    if not value.isascii() or not value.isdecimal() or len(value) > 3 or int(value) > 100:
        raise ValueError("Invalid master reading")
    # JBL One returns 0..32. RenderingControl supplies an integer percent.
    # Zero has no audible reference. Use the no-boost end of the curve.
    return min(32, max(1, (32 * int(value) + 50) // 100)) if int(value) else 24


def current():
    connection = http.client.HTTPConnection(*BAR, timeout=0.65)
    try:
        connection.request("POST", "/upnp/control/rendercontrol1", BODY, HEADERS)
        response = connection.getresponse()
        if response.status != 200:
            raise OSError("Master level not available")
        return decode(response.read(8193))
    finally:
        connection.close()


class Follow:
    def __init__(self, meta):
        self.fd = self.writer = None
        self.next = 0
        self.errors = 0
        self.last = meta["volume"]
        self.enabled = meta["mode"] in (
            "cinema-plus",
            "surround-plus",
            "voice",
            "clear",
            "details",
            "night-cinema",
            "rear-clarity",
        )

    def __enter__(self):
        if self.enabled:
            self.fd, self.writer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        return self

    def __exit__(self, *exc):
        for fd in (self.fd, self.writer):
            if fd is not None:
                os.close(fd)

    def update(self):
        if self.writer is None or time.monotonic() < self.next:
            return None
        self.next = time.monotonic() + 3
        try:
            level = current()
            self.errors = 0
        except (ValueError, ET.ParseError, OSError, http.client.HTTPException):
            self.errors += 1
            if self.errors < 3:
                return None
            level = 24
        if level == self.last:
            return None
        try:
            os.write(self.writer, bytes([level]))
        except OSError:
            return None
        self.last = level
        return level
