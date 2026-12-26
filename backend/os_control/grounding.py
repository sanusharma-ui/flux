"""Set-of-Mark (SoM) screen grounding.

Every visible interactive element of the foreground window (found via Windows UI Automation) gets a
stable number for the current step. The number is drawn on the screenshot next to the element and
listed in a compact text table, so the vision model can act with ``click_id(7)`` instead of guessing
pixel coordinates. The executor resolves the number back to the exact element box and re-verifies it
right before clicking.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont
from backend.browser_engine.normal_sensor import enrich_browser_elements, summarize_browser_ui
from backend.os_control.intent import matches_label

from backend.os_control.ui_automation import CONTROL_TYPE_PRIORITY


# Input-like controls get a distinct colour so the model can spot text fields quickly.
_ROLE_COLOURS: Dict[str, Tuple[int, int, int]] = {
    "Edit": (255, 176, 0),
    "ComboBox": (255, 176, 0),
    "Document": (255, 176, 0),
    "Button": (0, 200, 255),
    "SplitButton": (0, 200, 255),
    "Hyperlink": (70, 220, 110),
    "TabItem": (190, 120, 255),
    "MenuItem": (190, 120, 255),
    "ListItem": (190, 120, 255),
    "TreeItem": (190, 120, 255),
    "DataItem": (190, 120, 255),
    "CheckBox": (255, 105, 180),
    "RadioButton": (255, 105, 180),
}
_DEFAULT_COLOUR = (255, 90, 90)

# Large containers (whole web page / editor) are kept but ranked low and never drawn with a full outline.
_LARGE_AREA = 250_000  # in 0..1000 x 0..1000 units (25% of the screen)

NON_INTERACTIVE_CONTROL_TYPES = frozenset({
    "Text", "Image", "StatusBar", "Separator", "ToolTip", "Header", "TitleBar", "ProgressBar", "ScrollBar",
})

_REGION_ORDER = (
    "modal",
    "browser_chrome",
    "nav",
    "header",
    "aside",
    "form",
    "main",
    "page",
    "footer",
)
_REGION_LABELS: Dict[str, str] = {
    "modal": "MODAL / DIALOG",
    "browser_chrome": "BROWSER CHROME (Tabs / Address Bar)",
    "nav": "NAVIGATION / SIDEBAR",
    "header": "PAGE HEADER",
    "aside": "SIDEBAR / COMPLEMENTARY",
    "form": "FORM",
    "main": "MAIN CONTENT",
    "page": "PAGE CONTENT",
    "footer": "FOOTER",
}


def is_interactive_control(control_type: str, source: str = "uia") -> bool:
    """Return True if a control is actionable rather than static text/decoration."""
    if source == "ocr":
        return True
    return str(control_type or "") not in NON_INTERACTIVE_CONTROL_TYPES


@dataclass(frozen=True)
class GroundedElement:
    id: int
    name: str
    control_type: str
    x: int
    y: int
    width: int
    height: int
    help: str = ""
    is_password: bool = False
    source: str = "uia"
    automation_id: str = ""
    dialog: str = ""
    enabled: bool = True
    state: str = ""
    runtime_id: Tuple[int, ...] = ()
    region: str = ""
    expanded: Optional[bool] = None
    interactive: bool = True
    value: Optional[float] = None

    @property
    def area(self) -> int:
        return max(1, self.width) * max(1, self.height)

    def describe(self) -> str:
        label = json.dumps(self.name[:70], ensure_ascii=False)
        parts = [f"[{self.id}] {self.control_type} {label} @({self.x},{self.y}) {self.width}x{self.height}"]
        if self.value is not None:
            parts.append(f"value={self.value:g}")
        if self.state:
            parts.append(f"state={json.dumps(self.state[:24], ensure_ascii=False)}")
        if self.expanded is not None:
            parts.append(f"expanded={'true' if self.expanded else 'false'}")
        if self.dialog:
            parts.append(f"dialog={json.dumps(self.dialog[:48], ensure_ascii=False)}")
        if self.help:
            parts.append(f"hint={json.dumps(self.help[:60], ensure_ascii=False)}")
        if self.is_password:
            parts.append("(PASSWORD FIELD - never type)")
        if not self.interactive:
            parts.append("(static - not clickable)")
        return " ".join(parts)


@dataclass(frozen=True)
class GroundingSnapshot:
    elements: Tuple[GroundedElement, ...] = ()
    hwnd: int = 0
    window_title: str = ""
    current_url: str = ""
    created_at: float = field(default_factory=time.monotonic)
    context: Optional[Tuple[Any, ...]] = None
    image_size: Tuple[int, int] = (0, 0)
    truncated: bool = False
    candidates: int = 0
    dialog_visible: bool = False
    scan_ms: int = 0
    page_summary: str = ""
    browser_stamp: Optional[tuple] = field(default=None, repr=False, compare=False)
    document_valid: Optional[Callable[[], bool]] = field(default=None, repr=False, compare=False)

    def __len__(self) -> int:
        return len(self.elements)

    def get(self, element_id: Any) -> Optional[GroundedElement]:
        try:
            wanted = int(element_id)
        except (TypeError, ValueError):
            return None
        for el in self.elements:
            if el.id == wanted:
                return el
        return None

    def age_s(self) -> float:
        return max(0.0, time.monotonic() - self.created_at)

    def to_prompt_table(self, limit: int = 90) -> str:
        if not self.elements and not self.page_summary:
            return ""
        lines: List[str] = []
        if self.page_summary:
            lines.append(f"Page structure: {self.page_summary}")

        subset = list(self.elements[:limit])
        has_regions = any(el.region for el in subset)
        if not has_regions:
            lines.extend(el.describe() for el in subset)
            return "\n".join(lines)

        actionable = [el for el in subset if el.interactive]
        static_only = [el for el in subset if not el.interactive]

        buckets: Dict[str, List[GroundedElement]] = {}
        for el in actionable:
            reg = el.region or "page"
            buckets.setdefault(reg, []).append(el)

        ordered_regions = [r for r in _REGION_ORDER if r in buckets] + [
            r for r in buckets if r not in _REGION_ORDER
        ]
        for reg in ordered_regions:
            header = _REGION_LABELS.get(reg, reg.upper())
            lines.append(f"## [{header}]")
            for el in buckets[reg]:
                lines.append(el.describe())

        if static_only:
            lines.append("## [STATIC TEXT / CONTEXT]")
            for el in static_only[:10]:
                lines.append(el.describe())

        return "\n".join(lines)


EMPTY_SNAPSHOT = GroundingSnapshot()


def _box(el: Dict[str, Any]) -> Tuple[float, float, float, float]:
    x, y = float(el.get("x", 0)), float(el.get("y", 0))
    w, h = max(1.0, float(el.get("width", 1) or 1)), max(1.0, float(el.get("height", 1) or 1))
    return x - w / 2.0, y - h / 2.0, x + w / 2.0, y + h / 2.0


def _iou(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _contains(outer: Tuple[float, float, float, float], inner: Tuple[float, float, float, float]) -> bool:
    return outer[0] <= inner[0] + 1 and outer[1] <= inner[1] + 1 and outer[2] >= inner[2] - 1 and outer[3] >= inner[3] - 1


def _priority(el: Dict[str, Any], focus_terms: Sequence[str] = ()) -> float:
    ct = str(el.get("control_type", ""))
    src = str(el.get("source", "uia") or "uia")
    pr = CONTROL_TYPE_PRIORITY.get(ct, 0.5)
    if is_interactive_control(ct, src):
        pr += 4.0
    if el.get("region") in {"nav", "modal", "header"}:
        pr += 0.75
    w, h = float(el.get("width", 0) or 0), float(el.get("height", 0) or 0)
    if w * h >= _LARGE_AREA:
        pr -= 8.0  # page/editor containers: rarely the intended click target
    if w < 3 or h < 3:
        pr -= 4.0  # nearly invisible controls
    if focus_terms:
        pr += _focus_bonus(str(el.get("name", "")), focus_terms)
    return pr


_FOCUS_TOKEN_RE = re.compile(r"[\w']+", re.UNICODE)
_FOCUS_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "me", "my", "please", "pls", "open", "play",
    "click", "go", "search", "find", "show", "song", "music", "video", "karo", "kar", "do", "de", "dena",
    "chalao", "chala", "bajao", "baja", "laga", "lagao", "kholo", "khol", "par", "pe", "mein", "ko",
    "ka", "ki", "ke", "aur", "se", "ek", "wala", "wali", "hai", "na", "bhai", "yaar", "flux",
})


def focus_terms_from_goal(goal: str, max_terms: int = 12) -> Tuple[str, ...]:
    """Distinctive lowercase words from the user goal (e.g. song/artist names) used to rank elements."""
    seen: List[str] = []
    for tok in _FOCUS_TOKEN_RE.findall(str(goal or "").casefold()):
        if len(tok) < 3 or tok in _FOCUS_STOPWORDS or tok in seen:
            continue
        seen.append(tok)
        if len(seen) >= max_terms:
            break
    return tuple(seen)


def _focus_bonus(name: str, focus_terms: Sequence[str]) -> float:
    """Up to +6 priority for elements whose label mentions words from the user's goal."""
    if not name or not focus_terms:
        return 0.0
    words = set(_FOCUS_TOKEN_RE.findall(name.casefold()))
    hits = sum(1 for t in focus_terms if t in words)
    if not hits:
        return 0.0
    return min(6.0, 2.0 + 2.0 * hits)


def select_elements(
    raw: Iterable[Dict[str, Any]],
    max_elements: int = 80,
    focus_terms: Sequence[str] = (),
    *, reading_order: bool = True, requested_label: str = "",
) -> List[Dict[str, Any]]:
    """Deduplicate overlapping controls, keep the most useful ones, and order them in reading order.

    `focus_terms` (words from the user's goal) boost matching labels so goal-relevant targets such
    as a specific song title survive the element cap on dense pages.
    """
    items = [
        e for e in raw
        if isinstance(e, dict) and e.get("enabled", True) and str(e.get("name", "")).strip() and float(e.get("width", 0) or 0) >= 1
        and float(e.get("height", 0) or 0) >= 1
    ]
    items.sort(key=lambda e: (bool(requested_label and matches_label(requested_label, e["name"])),
                              _priority(e, focus_terms)), reverse=True)
    kept: List[Dict[str, Any]] = []
    kept_boxes: List[Tuple[float, float, float, float]] = []
    kept_interactive_names: set[Tuple[str, str]] = set()
    for el in items:
        box = _box(el)
        name_l = str(el.get("name", "")).strip().casefold()
        dlg = str(el.get("dialog") or "")
        el_interactive = is_interactive_control(str(el.get("control_type", "")), str(el.get("source", "uia")))
        if not el_interactive and (name_l, dlg) in kept_interactive_names:
            continue
        duplicate = False
        for other, obox in zip(kept, kept_boxes):
            # Distinct actions may share a rectangle. Collapse only equivalent
            # candidates or a decorative Text/Image nested under the action.
            if name_l != str(other.get("name", "")).strip().casefold():
                continue
            if el.get("dialog") != other.get("dialog"):
                continue
            if el.get("control_type") not in {"Text", "Image"} and (
                    el.get("control_type") != other.get("control_type")
                    or el.get("automation_id") != other.get("automation_id")):
                continue
            if _iou(box, obox) >= 0.7:
                duplicate = True
                break
            # e.g. Hyperlink "Profile" wrapping an Image/Text also named "Profile"
            if _contains(obox, box) or _contains(box, obox):
                duplicate = True
                break
        if duplicate:
            continue
        kept.append(el)
        kept_boxes.append(box)
        if el_interactive:
            kept_interactive_names.add((name_l, dlg))
        if len(kept) >= max(1, int(max_elements)):
            break
    if reading_order:
        kept.sort(key=lambda e: (int(e.get("y", 0)) // 25, int(e.get("x", 0))))
    return kept


def _load_font(size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def draw_marks(img: Image.Image, elements: Sequence[GroundedElement]) -> Image.Image:
    """Draw thin role-coloured outlines and numbered tags for each grounded element."""
    if not elements:
        return img
    base = img.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    W, H = base.size
    font = _load_font(max(10, min(14, W // 120)))
    placed: List[Tuple[int, int, int, int]] = []

    for el in elements:
        colour = _ROLE_COLOURS.get(el.control_type, _DEFAULT_COLOUR)
        x1 = int(round((el.x - el.width / 2.0) / 1000.0 * (W - 1)))
        y1 = int(round((el.y - el.height / 2.0) / 1000.0 * (H - 1)))
        x2 = int(round((el.x + el.width / 2.0) / 1000.0 * (W - 1)))
        y2 = int(round((el.y + el.height / 2.0) / 1000.0 * (H - 1)))
        if el.area < _LARGE_AREA:
            draw.rectangle([x1, y1, x2, y2], outline=colour + (210,), width=1)

        label = str(el.id)
        bbox = draw.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        pw, ph = tw + 6, th + 4
        # Prefer the tag just above the top-left corner so it never hides the icon/text itself.
        candidates = [(x1, y1 - ph - 1), (x1 - pw - 1, y1), (x1, y1), (x2 - pw, y2 + 1)]
        tx, ty = candidates[0]
        for cx, cy in candidates:
            cx = max(0, min(W - pw, cx))
            cy = max(0, min(H - ph, cy))
            rect = (cx, cy, cx + pw, cy + ph)
            if not any(not (rect[2] <= p[0] or rect[0] >= p[2] or rect[3] <= p[1] or rect[1] >= p[3]) for p in placed):
                tx, ty = cx, cy
                break
        else:
            tx, ty = max(0, min(W - pw, x1)), max(0, min(H - ph, y1))
        placed.append((tx, ty, tx + pw, ty + ph))
        draw.rectangle([tx, ty, tx + pw, ty + ph], fill=colour + (235,), outline=(0, 0, 0, 220), width=1)
        draw.text((tx + 3 - bbox[0], ty + 2 - bbox[1]), label, fill=(0, 0, 0, 255), font=font)

    composited = Image.alpha_composite(base, overlay)
    return composited if img.mode == "RGBA" else composited.convert("RGB")


class ScreenGrounder:
    """Builds a numbered element map of the foreground window by fusing UIA, optional CDP DOM, and OCR."""

    OCR_SPARSE_THRESHOLD = 8

    def __init__(
        self,
        inspector: Any,
        max_elements: int = 80,
        timeout_s: float = 0.9,
        ocr_grounder: Optional[Any] = None,
        browser_bridge: Optional[Any] = None,
    ):
        self.inspector = inspector
        self.max_elements = max(5, int(max_elements))
        self.timeout_s = float(timeout_s)
        self.ocr_grounder = ocr_grounder
        self.browser_bridge = browser_bridge

    def _raw_elements(self) -> List[Dict[str, Any]]:
        if self.inspector is None:
            return []
        scan = getattr(self.inspector, "scan_elements", None)
        try:
            raw = scan(timeout_s=self.timeout_s) if callable(scan) else self.inspector.find_ui_elements(limit=100)
        except Exception:
            return []
        return [e for e in raw if isinstance(e, dict)] if isinstance(raw, list) else []

    def ground(
        self,
        hwnd: int = 0,
        window_title: str = "",
        *,
        image: Optional[Image.Image] = None,
        capture_image: Optional[Callable[[], Image.Image]] = None,
        force_ocr: bool = False,
        goal: str = "",
    ) -> GroundingSnapshot:
        combined: List[Dict[str, Any]] = []
        current_url = ""

        # 1. Optional Chrome/Edge CDP DOM elements (highest fidelity for web apps when enabled)
        if self.browser_bridge is not None and window_title:
            try:
                current_url, dom_els = self.browser_bridge.inspect_active_tab(window_title)
                if isinstance(dom_els, list):
                    combined.extend(dom_els)
            except Exception:
                pass

        # 2. Deep Windows UI Automation
        ui = self._raw_elements()
        dialog = getattr(self.inspector, "dialog_visible", False) is True or any(e.get("dialog") for e in ui)
        if dialog:
            combined = [e for e in ui if e.get("dialog")]
        else:
            combined.extend(ui)

        # Capture after establishing the document identity. The observer checks
        # that identity again after encoding and uses this exact image for badges.
        if capture_image is not None:
            image = capture_image()

        # 3. Native Windows WinRT OCR fallback when UIA + CDP are sparse (or explicitly requested)
        if not dialog and self.ocr_grounder is not None and image is not None and (force_ocr or len(combined) < self.OCR_SPARSE_THRESHOLD):
            try:
                ocr_els = self.ocr_grounder.scan_image(image)
                if isinstance(ocr_els, list):
                    combined.extend(ocr_els)
            except Exception:
                pass

        # 4. Normal-Mode Browser PageMap enrichment (main engine when CDP debug port is absent)
        if not current_url and window_title:
            combined = enrich_browser_elements(window_title, combined)

        selected = select_elements(combined, max_elements=self.max_elements + 1, requested_label=goal,
                                   focus_terms=focus_terms_from_goal(goal), reading_order=False)
        truncated = len(selected) > self.max_elements or getattr(self.inspector, "scan_truncated", False) is True
        selected = sorted(selected[:self.max_elements], key=lambda e: (int(e.get("y", 0)) // 25, int(e.get("x", 0))))
        elements = tuple(
            GroundedElement(
                id=idx,
                name=str(e.get("name", "")).strip(),
                control_type=str(e.get("control_type", "")),
                x=int(e.get("x", 0)),
                y=int(e.get("y", 0)),
                width=int(e.get("width", 0) or 0),
                height=int(e.get("height", 0) or 0),
                help=str(e.get("help", "") or ""),
                is_password=bool(e.get("is_password", False)),
                source=str(e.get("source", "uia") or "uia"),
                automation_id=str(e.get("automation_id") or ""),
                dialog=str(e.get("dialog") or ""),
                enabled=bool(e.get("enabled", True)),
                state=str(e.get("state") or ""),
                runtime_id=tuple(e.get("runtime_id") or ()),
                region=str(e.get("region") or ""),
                expanded=e.get("expanded") if isinstance(e.get("expanded"), bool) else None,
                interactive=(
                    bool(e["interactive"])
                    if "interactive" in e
                    else is_interactive_control(str(e.get("control_type", "")), str(e.get("source", "uia")))
                ),
                value=(float(e["value"]) if isinstance(e.get("value"), (int, float)) and not isinstance(e.get("value"), bool) else None),
            )
            for idx, e in enumerate(selected, start=1)
        )
        try:
            hwnd_i = int(hwnd or 0)
        except (TypeError, ValueError):
            hwnd_i = 0
        page_summary = (
            str(getattr(self.browser_bridge, "last_page_summary", "") or "")
            if current_url
            else summarize_browser_ui(window_title, combined)
        )
        return GroundingSnapshot(
            elements=elements,
            hwnd=hwnd_i,
            window_title=str(window_title or ""),
            current_url=current_url,
            browser_stamp=getattr(self.browser_bridge, "document_stamp", None) if current_url else None,
            truncated=truncated,
            candidates=len(combined),
            dialog_visible=dialog,
            page_summary=page_summary,
        )

    @staticmethod
    def annotate(img: Image.Image, snapshot: GroundingSnapshot) -> Image.Image:
        return draw_marks(img, snapshot.elements)
