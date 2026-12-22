"""Dedicated, self-contained Browser Engine for FLUX and external research handoff."""

from backend.browser_engine.browsers import (
    SUPPORTED_BROWSERS,
    discover_active_cdp_ports,
    identify_browser,
    is_browser_window,
    is_cdp_capable_window,
)
from backend.browser_engine.browser_bridge import BrowserCdpBridge, _cdp_ws_eval
from backend.browser_engine.browser_actions import BROWSER_RULE, BROWSER_TOOL, BrowserActions
from backend.browser_engine.cdp_client import cdp_http_get, cdp_ws_eval
from backend.browser_engine.models import (
    BrowserDescriptor,
    BrowserSafetyError,
    BrowserTarget,
    PageControl,
    PageMap,
)
from backend.browser_engine.normal_sensor import enrich_browser_elements, summarize_browser_ui

__all__ = [
    "BROWSER_RULE",
    "BROWSER_TOOL",
    "BrowserActions",
    "BrowserCdpBridge",
    "BrowserDescriptor",
    "BrowserSafetyError",
    "BrowserTarget",
    "PageControl",
    "PageMap",
    "SUPPORTED_BROWSERS",
    "_cdp_ws_eval",
    "cdp_http_get",
    "cdp_ws_eval",
    "discover_active_cdp_ports",
    "enrich_browser_elements",
    "identify_browser",
    "is_browser_window",
    "is_cdp_capable_window",
    "summarize_browser_ui",
]
