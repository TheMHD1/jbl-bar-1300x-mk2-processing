"""Render a stereo FLAC through the installed MK2 stages. Serve one track to one JBL.

This transient process accepts a length-prefixed file over its own stdin,
never accepts a URL, and removes its anonymous audio buffers on exit.
"""

import contextlib
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import subprocess
import sys
import tempfile
import threading

BASE = Path(__file__).resolve().parent
ADDRESS = os.environ.get("JBL_CAST_HOST") or os.environ.get("UGOOS_HOST", "")
BAR = os.environ.get("JBL_HOST", "")
MODES = ("details", "voice", "clear", "night-cinema", "bass-focus")
MAX_AUDIO = 512 * 1024 * 1024


def render(source, target, mode, step):
    if mode not in MODES or type(step) != int or not 1 <= step <= 32:
        raise ValueError("Invalid track settings")
    filters = (
        "aresample=48000,barpcm=input=2:output=6,"
        "pan=stereo|FL=FL+0.7071067812*FC|FR=FR+0.7071067812*FC,"
        "alimiter=limit=.79:attack=4:release=100:level=0:latency=1"
    )
    with contextlib.ExitStack() as stack:
        mixer_socket, filter_socket = socket.socketpair()
        stack.enter_context(mixer_socket)
        stack.enter_context(filter_socket)
        mixer = subprocess.Popen(
            [str(BASE / "mix"), mode, str(step), "2"],
            stdin=mixer_socket,
            stdout=mixer_socket,
            stderr=subprocess.DEVNULL,
        )
        try:
            mixer_socket.close()
            subprocess.run(
                [
                    str(BASE / "remix"),
                    "-nostdin",
                    "-v",
                    "error",
                    "-protocol_whitelist",
                    "pipe",
                    "-format_whitelist",
                    "flac",
                    "-f",
                    "flac",
                    "-i",
                    "pipe:0",
                    "-map",
                    "0:a:0",
                    "-af",
                    filters,
                    "-map_metadata",
                    "-1",
                    "-c:a",
                    "flac",
                    "-compression_level",
                    "2",
                    "-sample_fmt",
                    "s32",
                    "-bits_per_raw_sample:a",
                    "24",
                    "-f",
                    "flac",
                    "pipe:1",
                ],
                stdin=source,
                stdout=target,
                stderr=subprocess.DEVNULL,
                pass_fds=(filter_socket.fileno(),),
                env={**os.environ, "JBL_PCM_SOCKET": str(filter_socket.fileno())},
                timeout=900,
                check=True,
            )
            filter_socket.close()
            if mixer.wait(3):
                raise ValueError("Mix failed")
        finally:
            if mixer.poll() is None:
                mixer.terminate()
                try:
                    mixer.wait(1)
                except subprocess.TimeoutExpired:
                    mixer.kill()
                    mixer.wait()
    size = target.tell()
    if size < 100 or size > MAX_AUDIO:
        raise ValueError("Invalid audio length")
    target.seek(0)
    info = target.read(42)
    if info[:4] != b"fLaC" or (info[4] & 127) != 0:
        raise ValueError("Expected FLAC stream")
    field = int.from_bytes(info[18:26], "big")
    if (field >> 44, ((field >> 41) & 7) + 1, ((field >> 36) & 31) + 1) != (48000, 2, 24):
        raise ValueError("Unexpected Cast format")
    return size


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.serve(False)

    def do_GET(self):
        self.serve(True)

    def serve(self, body):
        if self.client_address[0] != BAR or self.path != self.server.track:
            return self.send_error(404)
        self.connection.settimeout(10)
        size = self.server.size
        start, end = 0, size - 1
        partial = self.headers.get("Range")
        if partial is not None:
            match = re.fullmatch(r"bytes=([0-9]{1,10})-([0-9]{0,10})", partial)
            if not match:
                return self.send_error(416)
            start = int(match[1])
            if match[2]:
                end = min(int(match[2]), end)
            if start > end:
                return self.send_error(416)
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", "audio/flac")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "private, no-store")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Connection", "close")
        self.end_headers()
        if not body:
            return
        try:
            while start <= end:
                buf = os.pread(self.server.fd, min(65536, end - start + 1), start)
                if not buf:
                    break
                self.wfile.write(buf)
                self.server.sent += len(buf)
                start += len(buf)
        except OSError:
            pass


class Receiver(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def verify_request(self, request, addr):
        request.settimeout(5)
        return addr[0] == BAR


def main():
    if not ADDRESS or not BAR:
        raise SystemExit("Set JBL_CAST_HOST (or UGOOS_HOST) and JBL_HOST for Cast playback")
    os.umask(0o077)
    spec = json.loads(sys.stdin.buffer.readline(768))
    size, mode, step = spec["bytes"], spec["mode"], spec["volume"]
    if type(size) != int or not 64 <= size <= MAX_AUDIO:
        raise ValueError("Unsupported file size")
    folder = os.environ.get("JBL_KODI_TEMP", "/storage/.kodi/temp")
    with (
        tempfile.TemporaryFile(dir=folder, buffering=0) as inp,
        tempfile.TemporaryFile(dir=folder, buffering=0) as out,
    ):
        while size:
            buf = sys.stdin.buffer.read(min(65536, size))
            if not buf:
                raise ValueError("Truncated upload")
            inp.write(buf)
            size -= len(buf)
        inp.seek(0)
        length = render(inp, out, mode, step)
        report = dict(bytes=length, rate=48000, bits=24, channels=2)
        if spec.get("verify"):
            out.seek(0)
            p = subprocess.run(
                [
                    str(BASE / "remix"),
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    "pipe:0",
                    "-map",
                    "0:a:0",
                    "-c:a",
                    "pcm_f32le",
                    "-f",
                    "f32le",
                    "pipe:1",
                ],
                stdin=out,
                stdout=subprocess.PIPE,
                timeout=25,
                check=True,
            )
            import array, math

            data = array.array("f")
            data.frombytes(p.stdout)
            peak = max(abs(f) for f in data)
            assert math.isfinite(peak) and peak < 0.015 and len(data) == 48000 * 2 * 12
            print(json.dumps({**report, "peak": peak, "frames": len(data) // 2}), flush=True)
            return
        with Receiver((ADDRESS, 0), Handler) as http:
            http.track = "/" + secrets.token_hex(20) + ".flac"
            http.size = length
            http.fd = out.fileno()
            http.sent = 0
            task = threading.Thread(target=http.serve_forever, kwargs=dict(poll_interval=0.2), daemon=True)
            task.start()
            print(
                json.dumps({**report, "url": f"http://{ADDRESS}:{http.server_port}{http.track}"}), flush=True
            )
            try:
                # Stop as soon as the owner closes the SSH channel.
                select.select([sys.stdin], [], [], 14400)
            finally:
                http.shutdown()
            print(json.dumps({"bytes_sent": http.sent}), flush=True)


if __name__ == "__main__":
    main()
