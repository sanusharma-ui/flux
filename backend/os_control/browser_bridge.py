"""Optional Chrome/Edge DevTools Protocol (CDP) DOM Grounder for near-100% Web App accuracy.

When Chrome or Edge is launched with ``--remote-debugging-port=9222`` (configurable via
``FLUX_CDP_PORT``), this bridge reads the active tab's live URL and visible interactive DOM
elements (``aria-label``, ``alt``, ``placeholder``, ``href``, ``role``, exact viewport boxes)
using pure Python stdlib (no extra pip dependencies).

When remote debugging is NOT enabled, it caches unavailability for 30 seconds and returns cleanly
in ~0ms so FLUX seamlessly falls back to Deep Windows UIA + WinRT OCR.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests


_BROWSER_HINTS = ("chrome", "edge", "brave", "chromium", "vivaldi", "opera")

_DOM_INSPECT_JS = r"""
(() => {
  const vw = window.innerWidth || 1;
  const vh = window.innerHeight || 1;
  const dpr = window.devicePixelRatio || 1;
  // Estimate viewport top-left in physical screen pixels.
  const chromeTop = Math.max(0, (window.outerHeight - window.innerHeight) - 8);
  const chromeLeft = Math.max(0, Math.round((window.outerWidth - window.innerWidth) / 2));
  const vpLeftPx = (window.screenX + chromeLeft) * dpr;
  const vpTopPx = (window.screenY + chromeTop) * dpr;
  const sw = (window.screen.width || 1920) * dpr;
  const sh = (window.screen.height || 1080) * dpr;

  const sel = 'a,button,input,textarea,select,[role="button"],[role="link"],[role="textbox"],[role="tab"],[role="menuitem"],[role="searchbox"],[contenteditable="true"]';
  const nodes = Array.from(document.querySelectorAll(sel));
  const out = [];
  for (const el of nodes) {
    if (out.length >= 200) break;
    if (el.disabled || el.getAttribute('aria-hidden') === 'true') continue;
    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') < 0.05) continue;
    const r = el.getBoundingClientRect();
    const visL = Math.max(0, r.left);
    const visT = Math.max(0, r.top);
    const visR = Math.min(vw, r.right);
    const visB = Math.min(vh, r.bottom);
    const visW = visR - visL;
    const visH = visB - visT;
    if (visW < 6 || visH < 6) continue;

    const tag = (el.tagName || '').toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    const imgAlt = el.querySelector && el.querySelector('img[alt]') ? (el.querySelector('img[alt]').getAttribute('alt') || '') : '';
    const svgAria = el.querySelector && el.querySelector('svg[aria-label]') ? (el.querySelector('svg[aria-label]').getAttribute('aria-label') || '') : '';
    const rawName = (
      el.getAttribute('aria-label') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('title') ||
      (el.innerText || '').trim().split('\n')[0] ||
      imgAlt ||
      svgAria ||
      el.getAttribute('name') ||
      ''
    ).trim().replace(/\s+/g, ' ').slice(0, 80);
    if (!rawName && tag !== 'input' && tag !== 'textarea') continue;

    let ctype = 'Button';
    if (tag === 'a' || role === 'link') ctype = 'Hyperlink';
    else if (tag === 'input' || tag === 'textarea' || role === 'textbox' || role === 'searchbox' || el.isContentEditable) ctype = 'Edit';
    else if (tag === 'select') ctype = 'ComboBox';
    else if (role === 'tab') ctype = 'TabItem';
    else if (role === 'menuitem') ctype = 'MenuItem';

    const cxPx = vpLeftPx + ((visL + visR) / 2) * dpr;
    const cyPx = vpTopPx + ((visT + visB) / 2) * dpr;
    const nx = Math.max(0, Math.min(1000, Math.round((cxPx / Math.max(1, sw - 1)) * 1000)));
    const ny = Math.max(0, Math.min(1000, Math.round((cyPx / Math.max(1, sh - 1)) * 1000)));
    const nw = Math.max(1, Math.round(((visW * dpr) / Math.max(1, sw)) * 1000));
    const nh = Math.max(1, Math.round(((visH * dpr) / Math.max(1, sh)) * 1000));
    const isPw = tag === 'input' && (el.type || '').toLowerCase() === 'password';
    const help = (el.getAttribute('title') || (tag === 'a' ? (el.getAttribute('href') || '').slice(0, 50) : '') || '').trim();
    out.push({
      name: rawName || ctype,
      control_type: ctype,
      x: nx,
      y: ny,
      width: nw,
      height: nh,
      help: help === rawName ? '' : help,
      is_password: isPw,
      source: 'cdp',
    });
  }
  return { url: location.href, title: document.title, document_id: performance.timeOrigin, focused: document.hasFocus(), elements: out };
})()
"""


def _is_browser_window(title: str) -> bool:
    low = str(title or "").lower()
    return any(hint in low for hint in _BROWSER_HINTS)


def _cdp_ws_eval(ws_url: str, expression: str, timeout_s: float = 1.0) -> Optional[Dict[str, Any]]:
    """Minimal RFC 6455 localhost-only WebSocket client for a single CDP Runtime.evaluate call."""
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

        # Validate accept header if present (sanity check)
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if expected.encode("ascii") not in header_part:
            return None

        # Send masked client text frame
        payload = json.dumps({
            "id": 1,
            "method": "Runtime.evaluate",
            "params": {"expression": expression, "returnByValue": True},
        }).encode("utf-8")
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

        # Read server text frame(s) until id == 1 arrives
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
            if opcode == 0x8:  # close
                return None
            if opcode != 0x1:  # non-text
                continue
            msg = json.loads(body.decode("utf-8", errors="replace"))
            if msg.get("id") == 1:
                val = msg.get("result", {}).get("result", {}).get("value")
                return val if isinstance(val, dict) else None
        return None
    except Exception:
        return None
    finally:
        try:
            sock.close()
        except Exception:
            pass


class BrowserCdpBridge:
    """Optional Chrome/Edge CDP bridge returning live URL and visible DOM interactive elements."""

    def __init__(
        self,
        *,
        port: Optional[int] = None,
        timeout_s: float = 0.25,
        retry_cooldown_s: float = 30.0,
        page_provider: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
    ):
        raw_port = port if port is not None else int(os.getenv("FLUX_CDP_PORT", "9222") or "9222")
        self.port = max(1, min(65535, int(raw_port)))
        self.timeout_s = max(0.08, float(timeout_s))
        self.retry_cooldown_s = max(1.0, float(retry_cooldown_s))
        self._page_provider = page_provider
        self.document_stamp = None
        self._unavailable_until: float = 0.0

    def inspect_active_tab(self, window_title: str) -> Tuple[str, List[Dict[str, Any]]]:
        """Return (current_url, dom_elements) when a browser window is active & CDP is reachable."""
        self.document_stamp = None
        if not _is_browser_window(window_title):
            return "", []

        if self._page_provider is not None:
            try:
                res = self._page_provider(window_title)
                if isinstance(res, dict):
                    url = str(res.get("url", "") or "")
                    els = [e for e in (res.get("elements") or []) if isinstance(e, dict)]
                    self.document_stamp = ("", url, res.get("document_id"))
                    return url, els
            except Exception:
                return "", []
            return "", []

        now = time.monotonic()
        if now < self._unavailable_until:
            return "", []

        try:
            resp = requests.get(
                f"http://127.0.0.1:{self.port}/json/list",
                timeout=(self.timeout_s, self.timeout_s),
            )
            resp.raise_for_status()
            targets = resp.json()
            if not isinstance(targets, list):
                return "", []
        except Exception:
            self._unavailable_until = now + self.retry_cooldown_s
            return "", []

        pages = [
            t for t in targets
            if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl")
        ]
        if not pages:
            return "", []

        win_l = window_title.lower()
        chosen = None
        for p in pages:
            ptitle = str(p.get("title") or "").strip().lower()
            if ptitle and ptitle in win_l:
                chosen = p
                break
        if chosen is None:
            chosen = pages[0]

        ws_url = str(chosen.get("webSocketDebuggerUrl", ""))
        fallback_url = str(chosen.get("url", "") or "")
        dom_res = _cdp_ws_eval(ws_url, _DOM_INSPECT_JS, timeout_s=max(0.6, self.timeout_s * 3))
        if not isinstance(dom_res, dict) or not dom_res.get("focused"):
            return "", []
        url = str(dom_res.get("url") or fallback_url)
        self.document_stamp = (ws_url, url, dom_res.get("document_id"))
        elements = [e for e in (dom_res.get("elements") or []) if isinstance(e, dict)]
        return url, elements

    def document_matches(self, window_title, stamp):
        """Check the same document without walking the DOM again."""
        try:
            if self._page_provider is not None:
                page = self._page_provider(window_title)
            else:
                page = _cdp_ws_eval(stamp[0], "({url:location.href, document_id:performance.timeOrigin,"
                                    "focused:document.hasFocus()})", timeout_s=self.timeout_s)
            return bool(page and page.get("focused", True)
                        and (page.get("url"), page.get("document_id")) == stamp[1:])
        except Exception:
            return False
