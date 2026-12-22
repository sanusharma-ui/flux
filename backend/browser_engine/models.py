"""Typed data models and exceptions for the standalone Browser Engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple


class BrowserSafetyError(ValueError):
    """Raised when a browser inspection or action violates safety or binding invariants."""


@dataclass(frozen=True)
class BrowserDescriptor:
    """Metadata for a supported desktop browser family."""

    id: str
    display_name: str
    title_hints: Tuple[str, ...]
    supports_cdp: bool
    user_data_rel_paths: Tuple[str, ...] = ()
    executable_names: Tuple[str, ...] = ()


@dataclass(frozen=True)
class BrowserTarget:
    """A verified, focused browser tab/document target."""

    browser_id: str
    ws_url: str
    frame_id: str
    loader_id: str
    url: str
    title: str
    port: int = 9222

    @property
    def stamp(self) -> Tuple[str, Tuple[str, str, str]]:
        return (self.ws_url, (self.frame_id, self.loader_id, self.url))


@dataclass(frozen=True)
class PageControl:
    """A single UI element extracted from a live web page."""

    name: str
    control_type: str
    x: int
    y: int
    width: int
    height: int
    region: str = "page"
    help: str = ""
    is_password: bool = False
    source: str = "cdp"
    expanded: Optional[bool] = None
    state: str = ""
    interactive: bool = True

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "name": self.name,
            "control_type": self.control_type,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "help": self.help,
            "is_password": self.is_password,
            "source": self.source,
            "region": self.region,
            "interactive": self.interactive,
        }
        if self.expanded is not None:
            out["expanded"] = self.expanded
        if self.state:
            out["state"] = self.state
        return out


@dataclass(frozen=True)
class PageMap:
    """Universal structured snapshot of any web page."""

    url: str
    title: str
    document_id: Any = None
    focused: bool = True
    headings: Tuple[str, ...] = ()
    scrollable: bool = False
    scroll_pct: int = 0
    controls: Tuple[PageControl, ...] = ()
    browser_id: str = ""
    summary: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)
