"""High-level multi-browser CDP bridge returning live URL, structured PageMap, and DOM controls."""

from __future__ import annotations

import os
from pathlib import Path
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

from backend.browser_engine.browsers import (
    discover_active_cdp_ports,
    identify_browser,
    is_browser_window as _is_browser_window,
    is_cdp_capable_window,
)
from backend.browser_engine.cdp_client import cdp_http_get, cdp_ws_eval
from backend.browser_engine.models import PageControl, PageMap

_DOM_INSPECT_JS = Path(__file__).with_name("dom_pagemap.js").read_text(encoding="utf-8")


def _cdp_ws_eval(
    ws_url: str,
    expression: str,
    timeout_s: float = 1.0,
    *,
    expected: Any = None,
    guard: Optional[Callable[[], Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Evaluate JS in an isolated world bound to the active loader (patch-friendly wrapper)."""
    return cdp_ws_eval(ws_url, expression, timeout_s=timeout_s, expected=expected, guard=guard)


class BrowserCdpBridge:
    """Multi-browser CDP bridge (Chrome, Edge, Brave, Vivaldi, Opera, Chromium) with PageMap support."""

    def __init__(
        self,
        *,
        port: Optional[int] = None,
        timeout_s: float = 0.25,
        retry_cooldown_s: float = 30.0,
        page_provider: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
    ):
        env_port = os.getenv("FLUX_CDP_PORT", "").strip()
        if port is not None:
            try:
                self.port = int(port)
            except ValueError:
                self.port = 0
        elif env_port:
            try:
                self.port = int(env_port)
            except ValueError:
                self.port = 0
        else:
            self.port = 9222
        self._explicit_port = port is not None or bool(env_port)
        self.timeout_s = max(0.08, float(timeout_s))
        self.retry_cooldown_s = max(1.0, float(retry_cooldown_s))
        self.session = os.getenv("FLUX_CDP_SESSION", "")
        self.origin = os.getenv("FLUX_CDP_ORIGIN", "")
        self.readonly_enabled = os.getenv("FLUX_CDP_READONLY", "0") == "1"
        self._page_provider = page_provider
        self.document_stamp = None
        self.last_page_summary = ""
        self.last_page_map: Optional[PageMap] = None
        self._unavailable_until: float = 0.0

    @staticmethod
    def _format_page_summary(dom: Dict[str, Any]) -> str:
        parts: List[str] = []
        headings = dom.get("headings")
        if isinstance(headings, list):
            clean_h = [str(h).strip() for h in headings if str(h).strip()][:3]
            if clean_h:
                parts.append("headings=" + " | ".join(clean_h))
        if dom.get("scrollable"):
            pct = dom.get("scroll_pct", 0)
            parts.append(f"scrollable=yes ({pct}% scrolled)")
        return "; ".join(parts)

    @staticmethod
    def _build_page_map(
        dom: Dict[str, Any],
        *,
        url: str,
        browser_id: str,
        summary: str,
    ) -> PageMap:
        controls: List[PageControl] = []
        for raw in dom.get("elements") or []:
            if not isinstance(raw, dict):
                continue
            controls.append(
                PageControl(
                    name=str(raw.get("name") or ""),
                    control_type=str(raw.get("control_type") or "Button"),
                    x=int(raw.get("x", 0) or 0),
                    y=int(raw.get("y", 0) or 0),
                    width=int(raw.get("width", 1) or 1),
                    height=int(raw.get("height", 1) or 1),
                    region=str(raw.get("region") or "page"),
                    help=str(raw.get("help") or ""),
                    is_password=bool(raw.get("is_password", False)),
                    source=str(raw.get("source") or "cdp"),
                    expanded=raw.get("expanded") if isinstance(raw.get("expanded"), bool) else None,
                    state=str(raw.get("state") or ""),
                    interactive=bool(raw.get("interactive", True)),
                )
            )
        headings = tuple(str(h).strip() for h in (dom.get("headings") or []) if str(h).strip())
        return PageMap(
            url=url,
            title=str(dom.get("title") or ""),
            document_id=dom.get("document_id"),
            focused=bool(dom.get("focused", True)),
            headings=headings,
            scrollable=bool(dom.get("scrollable", False)),
            scroll_pct=int(dom.get("scroll_pct", 0) or 0),
            controls=tuple(controls),
            browser_id=browser_id,
            summary=summary,
        )

    def inspect_pagemap(self, window_title: str) -> Optional[PageMap]:
        """Inspect the active browser tab and return a structured PageMap (or None)."""
        self.inspect_active_tab(window_title)
        return self.last_page_map

    def inspect_active_tab(self, window_title: str) -> Tuple[str, List[Dict[str, Any]]]:
        """Return (current_url, dom_elements) when a browser window is active & CDP is reachable."""
        self.document_stamp = None
        self.last_page_summary = ""
        self.last_page_map = None
        if not is_cdp_capable_window(window_title):
            return "", []

        browser_desc = identify_browser(window_title)
        browser_id = browser_desc.id if browser_desc else ""

        if self._page_provider is not None:
            try:
                res = self._page_provider(window_title)
                if isinstance(res, dict):
                    url = str(res.get("url", "") or "")
                    els = [e for e in (res.get("elements") or []) if isinstance(e, dict)]
                    self.document_stamp = ("", url, res.get("document_id"))
                    self.last_page_summary = self._format_page_summary(res)
                    self.last_page_map = self._build_page_map(
                        res, url=url, browser_id=browser_id, summary=self.last_page_summary
                    )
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
        self.last_page_summary = self._format_page_summary(dom)
        self.last_page_map = self._build_page_map(
            dom, url=frame[2], browser_id=browser_id, summary=self.last_page_summary
        )
        return frame[2], dom["elements"]

    def _get(self, path: str, *, port: Optional[int] = None) -> Any:
        target_port = self.port if port is None else int(port)
        response = requests.get(
            f"http://127.0.0.1:{target_port}/json/{path}",
            timeout=self.timeout_s,
            allow_redirects=False,
        )
        response.raise_for_status()
        return response.json()

    def _candidate_ports(self, browser_id: Optional[str]) -> List[int]:
        if self._explicit_port or self.session:
            return [self.port] if 1 <= self.port <= 65535 else []
        return discover_active_cdp_ports(preferred_port=self.port, browser_id=browser_id)

    def foreground(self, title: str):
        """Require one focused page. A title alone never selects a tab."""
        strict_auth = bool(self.session and self.origin)
        if not 1 <= self.port <= 65535 or (not strict_auth and not self.readonly_enabled) or not is_cdp_capable_window(title):
            return None
        if time.monotonic() < self._unavailable_until:
            return None

        desc = identify_browser(title)
        browser_id = desc.id if desc else None
        ports = self._candidate_ports(browser_id)
        if not ports:
            return None

        for port in ports:
            try:
                base = f"ws://127.0.0.1:{port}/devtools/"
                if strict_auth and self._get("version", port=port)["webSocketDebuggerUrl"] != base + "browser/" + self.session:
                    continue
                pages = [p for p in self._get("list", port=port) if p["type"] == "page"]
                deadline = time.monotonic() + max(1.0, self.timeout_s * 2)
                if len(pages) > 32:
                    return None
                matches = []
                for page in pages:
                    if time.monotonic() > deadline:
                        return None
                    url = urlparse(page["url"])
                    if url.scheme not in ("http", "https"):
                        continue
                    if strict_auth and f"{url.scheme}://{url.netloc}" != self.origin:
                        continue
                    ws = base + "page/" + page["id"]
                    if ws != page["webSocketDebuggerUrl"]:
                        return None
                    probe = _cdp_ws_eval(
                        ws,
                        "({focused:document.hasFocus() && !document.hidden,"
                        "url:location.href,origin:location.origin,title:document.title})",
                        timeout_s=self.timeout_s,
                    )
                    if not probe:
                        return None
                    if probe["focused"]:
                        if (
                            not probe["title"]
                            or not title.startswith(probe["title"])
                            or (strict_auth and probe["origin"] != self.origin)
                            or probe["url"] != page["url"]
                            or probe["frame"][2] != probe["url"]
                        ):
                            return None
                        matches.append((ws, probe["frame"]))
                if len(matches) == 1:
                    self.port = port
                    return matches[0]
            except (OSError, KeyError, TypeError, IndexError, ValueError):
                continue

        self._unavailable_until = time.monotonic() + self.retry_cooldown_s
        return None

    def evaluate(self, stamp, expression, guard=None):
        try:
            return _cdp_ws_eval(stamp[0], expression, max(0.6, self.timeout_s), expected=stamp[1], guard=guard)
        except OSError:
            return None

    def document_matches(self, window_title, stamp):
        if self._page_provider is None:
            return self.foreground(window_title) == stamp
        try:
            page = self._page_provider(window_title)
            return bool(
                page and page.get("focused", True) and (page.get("url"), page.get("document_id")) == stamp[1:]
            )
        except Exception:
            return False
