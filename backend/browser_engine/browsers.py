"""Multi-browser registry, window matching, and CDP endpoint discovery."""

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import List, Optional, Tuple

from .models import BrowserDescriptor


SUPPORTED_BROWSERS: Tuple[BrowserDescriptor, ...] = (
    BrowserDescriptor(
        id="chrome",
        display_name="Google Chrome",
        title_hints=("google chrome", "chrome"),
        supports_cdp=True,
        user_data_rel_paths=("Google/Chrome/User Data",),
        executable_names=("chrome.exe", "google-chrome", "chromium"),
    ),
    BrowserDescriptor(
        id="edge",
        display_name="Microsoft Edge",
        title_hints=("microsoft edge", "msedge", "edge"),
        supports_cdp=True,
        user_data_rel_paths=("Microsoft/Edge/User Data",),
        executable_names=("msedge.exe",),
    ),
    BrowserDescriptor(
        id="brave",
        display_name="Brave",
        title_hints=("brave",),
        supports_cdp=True,
        user_data_rel_paths=("BraveSoftware/Brave-Browser/User Data",),
        executable_names=("brave.exe",),
    ),
    BrowserDescriptor(
        id="vivaldi",
        display_name="Vivaldi",
        title_hints=("vivaldi",),
        supports_cdp=True,
        user_data_rel_paths=("Vivaldi/User Data",),
        executable_names=("vivaldi.exe",),
    ),
    BrowserDescriptor(
        id="opera",
        display_name="Opera",
        title_hints=("opera",),
        supports_cdp=True,
        user_data_rel_paths=("Opera Software/Opera Stable", "Opera Software/Opera GX Stable"),
        executable_names=("opera.exe",),
    ),
    BrowserDescriptor(
        id="chromium",
        display_name="Chromium",
        title_hints=("chromium",),
        supports_cdp=True,
        user_data_rel_paths=("Chromium/User Data",),
        executable_names=("chromium.exe", "chromium"),
    ),
    BrowserDescriptor(
        id="firefox",
        display_name="Mozilla Firefox",
        title_hints=("mozilla firefox", "firefox", "zen browser", "librewolf"),
        supports_cdp=False,  # Firefox uses WebDriver BiDi rather than Chrome CDP; falls back to UIA regions.
        executable_names=("firefox.exe",),
    ),
)


def identify_browser(window_title: str) -> Optional[BrowserDescriptor]:
    """Match a desktop window title to a browser using word boundaries, preferring the terminal suffix."""
    low = str(window_title or "").strip().lower()
    if not low:
        return None
    best: Optional[Tuple[int, int, BrowserDescriptor]] = None
    for desc in SUPPORTED_BROWSERS:
        for hint in desc.title_hints:
            match = None
            for m in re.finditer(rf"(?<![a-z0-9]){re.escape(hint)}(?![a-z0-9])", low):
                match = m
            if match is not None:
                score = (match.end(), len(hint))
                if best is None or score > (best[0], best[1]):
                    best = (score[0], score[1], desc)
    return best[2] if best is not None else None


def is_browser_window(window_title: str) -> bool:
    """Return True if the window title belongs to any known browser."""
    return identify_browser(window_title) is not None


def is_cdp_capable_window(window_title: str) -> bool:
    """Return True if the window belongs to a Chromium-family browser supporting CDP."""
    desc = identify_browser(window_title)
    return bool(desc and desc.supports_cdp)


def discover_active_cdp_ports(
    *,
    preferred_port: Optional[int] = None,
    browser_id: Optional[str] = None,
) -> List[int]:
    """Return candidate localhost CDP ports from explicit config and DevToolsActivePort files."""
    ports: List[int] = []
    if preferred_port is not None and 1 <= preferred_port <= 65535:
        ports.append(int(preferred_port))

    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    app_data = os.environ.get("APPDATA", "").strip()
    roots = [Path(p) for p in (local_app_data, app_data) if p]

    for desc in SUPPORTED_BROWSERS:
        if not desc.supports_cdp:
            continue
        if browser_id and desc.id != browser_id:
            continue
        for root in roots:
            for rel in desc.user_data_rel_paths:
                marker = root / rel / "DevToolsActivePort"
                try:
                    if marker.is_file():
                        first_line = marker.read_text(encoding="utf-8", errors="ignore").splitlines()[0].strip()
                        port = int(first_line)
                        if 1 <= port <= 65535 and port not in ports:
                            ports.append(port)
                except (OSError, IndexError, ValueError):
                    continue

    return ports
