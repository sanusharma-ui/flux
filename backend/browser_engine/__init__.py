"""Dedicated, self-contained Browser Engine for FLUX and external research handoff."""

from .browsers import (
    SUPPORTED_BROWSERS,
    discover_active_cdp_ports,
    identify_browser,
    is_browser_window,
    is_cdp_capable_window,
)
from .browser_bridge import BrowserCdpBridge, _cdp_ws_eval
from .browser_actions import BROWSER_RULE, BROWSER_TOOL, BrowserActions
from .cdp_client import cdp_http_get, cdp_ws_eval
from .models import (
    BrowserDescriptor,
    BrowserSafetyError,
    BrowserTarget,
    PageControl,
    PageMap,
)
from .guardrails import Binding, OneShot, frame_identity, metadata, verify_policy
from .normal_sensor import enrich_browser_elements, summarize_browser_ui
from .normal_v2 import Capture, build_normal, resolve
from .structural import Sample, propose_band, settled, surface

__all__ = [
    "BROWSER_RULE",
    "BROWSER_TOOL",
    "Binding",
    "BrowserActions",
    "BrowserCdpBridge",
    "BrowserDescriptor",
    "BrowserSafetyError",
    "BrowserTarget",
    "Capture",
    "OneShot",
    "PageControl",
    "PageMap",
    "SUPPORTED_BROWSERS",
    "Sample",
    "_cdp_ws_eval",
    "build_normal",
    "cdp_http_get",
    "cdp_ws_eval",
    "discover_active_cdp_ports",
    "enrich_browser_elements",
    "frame_identity",
    "identify_browser",
    "is_browser_window",
    "is_cdp_capable_window",
    "metadata",
    "propose_band",
    "resolve",
    "settled",
    "summarize_browser_ui",
    "surface",
    "verify_policy",
]
