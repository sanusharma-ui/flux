"""Opt-in CDP for one explicitly authorized disposable browser and origin."""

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


def _cdp_ws_eval(ws_url: str, expression: str, timeout_s: float = 1.0, *, expected=None, guard=None) -> Optional[Dict[str, Any]]:
    """Evaluate in a top-frame isolated world bound to the current loader."""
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
        accept_key = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if accept_key.encode("ascii") not in header_part:
            return None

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

        def call(seq, method, **params):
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
                if opcode == 0x8:  # close
                    return None
                if opcode != 0x1:  # non-text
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
        result = call(3, "Runtime.evaluate", expression=expression, returnByValue=True,
                      contextId=context["executionContextId"], timeout=500)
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
        try:
            self.port = int(port if port is not None else os.getenv("FLUX_CDP_PORT", "9222"))
        except ValueError:
            self.port = 0
        self.timeout_s = max(0.08, float(timeout_s))
        self.retry_cooldown_s = max(1.0, float(retry_cooldown_s))
        self.session = os.getenv("FLUX_CDP_SESSION", "")
        self.origin = os.getenv("FLUX_CDP_ORIGIN", "")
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

        page = self.foreground(window_title)
        if not page:
            return "", []
        _, frame = page
        dom = self.evaluate(page, _DOM_INSPECT_JS)
        if not dom or not dom.get("focused") or dom.get("url") != frame[2]:
            return "", []
        self.document_stamp = page
        return frame[2], dom["elements"]

    def _get(self, path):
        response = requests.get(f"http://127.0.0.1:{self.port}/json/{path}",
                                timeout=self.timeout_s, allow_redirects=False)
        response.raise_for_status()
        return response.json()

    def foreground(self, title):
        """Require one focused page. A title alone never selects a tab."""
        if not 1 <= self.port <= 65535 or not self.session or not self.origin or not _is_browser_window(title):
            return None
        if time.monotonic() < self._unavailable_until:
            return None
        try:
            base = f"ws://127.0.0.1:{self.port}/devtools/"
            if self._get("version")["webSocketDebuggerUrl"] != base + "browser/" + self.session:
                return None
            pages = [p for p in self._get("list") if p["type"] == "page"]
            deadline = time.monotonic() + max(1.0, self.timeout_s * 2)
            if len(pages) > 32:
                return None
            matches = []
            for page in pages:
                if time.monotonic() > deadline:
                    return None
                url = urlparse(page["url"])
                if url.scheme not in ("http", "https") or f"{url.scheme}://{url.netloc}" != self.origin:
                    continue
                ws = base + "page/" + page["id"]
                if ws != page["webSocketDebuggerUrl"]:
                    return None
                probe = _cdp_ws_eval(ws, "({focused:document.hasFocus() && !document.hidden,"
                                      "url:location.href,origin:location.origin,title:document.title})",
                                      timeout_s=self.timeout_s)
                if not probe:
                    return None
                if probe["focused"]:
                    if (not probe["title"] or not title.startswith(probe["title"])
                            or probe["origin"] != self.origin
                            or probe["url"] != page["url"] or probe["frame"][2] != probe["url"]):
                        return None
                    matches.append((ws, probe["frame"]))
            return matches[0] if len(matches) == 1 else None
        except (OSError, KeyError, TypeError, IndexError, ValueError):
            self._unavailable_until = time.monotonic() + self.retry_cooldown_s
            return None

    def evaluate(self, stamp, expression, guard=None):
        try:
            return _cdp_ws_eval(stamp[0], expression, max(0.6, self.timeout_s),
                                expected=stamp[1], guard=guard)
        except OSError:
            return None

    def document_matches(self, window_title, stamp):
        if self._page_provider is None:
            return self.foreground(window_title) == stamp
        try:
            page = self._page_provider(window_title)
            return bool(page and page.get("focused", True)
                        and (page.get("url"), page.get("document_id")) == stamp[1:])
        except Exception:
            return False
