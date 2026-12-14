"""Dependency-free Chrome DevTools Protocol client (stdlib only).

Talks to a locally launched Chrome started with ``--remote-debugging-port``.
Only the handful of CDP calls this plugin needs are implemented: browser-level
websocket framing, target listing/creation, target attachment, and
``Runtime.evaluate`` with await-promise support.
"""

import base64
import json
import os
import socket
import struct
from urllib.parse import urlparse


def _ws_connect(url, timeout=20):
    """Open a raw RFC 6455 websocket to the browser-level CDP endpoint."""
    u = urlparse(url)
    s = socket.create_connection((u.hostname, u.port), timeout=timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    s.send((
        f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\n"
        f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    ).encode())
    head = s.recv(4096)
    if b"101" not in head.split(b"\r\n")[0]:
        raise RuntimeError("websocket handshake failed: " + head[:120].decode(errors="replace"))
    return s


class CDP:
    """Minimal synchronous CDP session."""

    def __init__(self, url, timeout=30):
        self.s = _ws_connect(url, timeout)
        self.next_id = 0
        self.buf = b""

    def _send(self, obj):
        data = json.dumps(obj).encode()
        mask = os.urandom(4)
        n = len(data)
        hdr = b"\x81"
        if n < 126:
            hdr += bytes([0x80 | n])
        elif n < 65536:
            hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
        self.s.send(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _recv_frame(self):
        def need(k):
            while len(self.buf) < k:
                chunk = self.s.recv(65536)
                if not chunk:
                    raise RuntimeError("socket closed")
                self.buf += chunk

        need(2)
        ln = self.buf[1] & 0x7F
        off = 2
        if ln == 126:
            need(4)
            ln = struct.unpack(">H", self.buf[2:4])[0]
            off = 4
        elif ln == 127:
            need(10)
            ln = struct.unpack(">Q", self.buf[2:10])[0]
            off = 10
        need(off + ln)
        payload = self.buf[off:off + ln]
        self.buf = self.buf[off + ln:]
        return json.loads(payload)

    def call(self, method, params=None, session_id=None, timeout=60):
        self.next_id += 1
        mid = self.next_id
        msg = {"id": mid, "method": method, "params": params or {}}
        if session_id:
            msg["sessionId"] = session_id
        self.s.settimeout(timeout)
        self._send(msg)
        while True:
            m = self._recv_frame()
            if m.get("id") == mid:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error'].get('message')}")
                return m.get("result", {})

    def attach(self, target_id):
        """Attach to a page target and return its flat session id."""
        return self.call("Target.attachToTarget", {"targetId": target_id, "flatten": True})["sessionId"]

    def evaluate(self, session_id, expression, await_promise=False):
        """Run an expression in the attached page and return its JSON value."""
        r = self.call("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": await_promise,
        }, session_id=session_id)
        if r.get("exceptionDetails"):
            raise RuntimeError(json.dumps(r["exceptionDetails"])[:400])
        return r.get("result", {}).get("value")

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass
