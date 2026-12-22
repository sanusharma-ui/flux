"""Low-level localhost HTTP and WebSocket CDP transport."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

import requests


def cdp_http_get(port: int, path: str, *, timeout_s: float = 0.25) -> Any:
    """Query a localhost CDP /json/<path> endpoint without following redirects."""
    response = requests.get(
        f"http://127.0.0.1:{int(port)}/json/{path}",
        timeout=timeout_s,
        allow_redirects=False,
    )
    response.raise_for_status()
    return response.json()


def cdp_ws_eval(
    ws_url: str,
    expression: str,
    timeout_s: float = 1.0,
    *,
    expected: Any = None,
    guard: Optional[Callable[[], Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Evaluate JS in a top-frame isolated world bound to the current page loader."""
    parsed = urlparse(ws_url)
    host = parsed.hostname or "127.0.0.1"
    if host not in {"127.0.0.1", "localhost", "::1"}:
        return None
    port = parsed.port or 9222
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query

    sock = socket.create_connection((host, port), timeout=timeout_s)
    try:
        sock.settimeout(timeout_s)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode("ascii"))

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                return None
            buf += chunk
        header_part, leftover = buf.split(b"\r\n\r\n", 1)
        if b"101" not in header_part.splitlines()[0]:
            return None

        accept_key = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if accept_key.encode("ascii") not in header_part:
            return None

        data_buf = bytearray(leftover)
        deadline = time.monotonic() + timeout_s

        def _recv_exact(count: int) -> Optional[bytes]:
            while len(data_buf) < count:
                if time.monotonic() >= deadline:
                    return None
                chunk = sock.recv(8192)
                if not chunk:
                    return None
                data_buf.extend(chunk)
            out = bytes(data_buf[:count])
            del data_buf[:count]
            return out

        def call(seq: int, method: str, **params: Any) -> Any:
            payload = json.dumps(dict(id=seq, method=method, params=params)).encode("utf-8")
            mask = os.urandom(4)
            masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            n = len(payload)
            if n < 126:
                frame = bytes([0x81, 0x80 | n]) + mask + masked
            elif n < 65536:
                frame = bytes([0x81, 0x80 | 126]) + struct.pack("!H", n) + mask + masked
            else:
                frame = bytes([0x81, 0x80 | 127]) + struct.pack("!Q", n) + mask + masked
            sock.sendall(frame)

            while time.monotonic() < deadline:
                hdr = _recv_exact(2)
                if not hdr:
                    return None
                opcode = hdr[0] & 0x0F
                length = hdr[1] & 0x7F
                if length == 126:
                    ext = _recv_exact(2)
                    if not ext:
                        return None
                    length = struct.unpack("!H", ext)[0]
                elif length == 127:
                    ext = _recv_exact(8)
                    if not ext:
                        return None
                    length = struct.unpack("!Q", ext)[0]
                body = _recv_exact(length)
                if body is None:
                    return None
                if opcode == 0x8:
                    return None
                if opcode != 0x1:
                    continue
                msg = json.loads(body.decode("utf-8", errors="replace"))
                if msg.get("id") == seq:
                    return msg.get("result")
            return None

        def identity():
            frame = call(1, "Page.getFrameTree")["frameTree"]["frame"]
            return frame["id"], frame["loaderId"], frame["url"]

        stamp = identity()
        if expected and stamp != expected:
            return None
        context = call(2, "Page.createIsolatedWorld", frameId=stamp[0], worldName="FLUX")
        if identity() != stamp:
            return None
        if guard:
            guard()
        result = call(
            3,
            "Runtime.evaluate",
            expression=expression,
            returnByValue=True,
            contextId=context["executionContextId"],
            timeout=500,
        )
        value = result["result"]["value"]
        if isinstance(value, dict):
            value["frame"] = stamp
            return value
        return None
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return None
    finally:
        try:
            sock.close()
        except Exception:
            pass
