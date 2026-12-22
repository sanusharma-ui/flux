"""Normal-mode (no debug port) universal browser PageMap enrichment over UIA + OCR."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from backend.browser_engine.browsers import identify_browser

_TEXT_LIKE = frozenset({"Text", "Image", "StatusBar", "Separator", "ToolTip", "Header", "TitleBar"})


def _find_document_bounds(elements: Iterable[Dict[str, Any]]) -> Tuple[int, int, int, int]:
    """Locate the main web Document viewport in 0..1000 coordinates, or estimate it below browser chrome."""
    best_area = 0
    best_box: Optional[Tuple[int, int, int, int]] = None
    max_chrome_y = 0
    for el in elements:
        if not isinstance(el, dict):
            continue
        ct = str(el.get("control_type") or "")
        x = int(el.get("x", 0) or 0)
        y = int(el.get("y", 0) or 0)
        w = int(el.get("width", 0) or 0)
        h = int(el.get("height", 0) or 0)
        if ct == "Document" and w >= 200 and h >= 200:
            area = w * h
            if area > best_area:
                best_area = area
                best_box = (
                    max(0, x - w // 2),
                    max(0, y - h // 2),
                    min(1000, x + w // 2),
                    min(1000, y + h // 2),
                )
        elif el.get("region") == "browser_chrome":
            bottom = min(220, y + h // 2)
            if bottom > max_chrome_y:
                max_chrome_y = bottom

    if best_box is not None:
        return best_box
    top = max(95, max_chrome_y + 4) if max_chrome_y else 110
    return (0, min(220, top), 1000, 995)


def enrich_browser_elements(window_title: str, elements: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Assign semantic web regions (browser_chrome, header, nav, aside, footer, main, modal) without CDP."""
    if not elements or identify_browser(window_title) is None:
        return elements

    doc_l, doc_t, doc_r, doc_b = _find_document_bounds(elements)
    doc_w = max(1, doc_r - doc_l)
    doc_h = max(1, doc_b - doc_t)
    header_y = doc_t + int(doc_h * 0.14)
    footer_y = doc_b - int(doc_h * 0.10)
    nav_x = doc_l + int(doc_w * 0.22)
    aside_x = doc_r - int(doc_w * 0.22)

    enriched: List[Dict[str, Any]] = []
    for raw in elements:
        if not isinstance(raw, dict):
            continue
        el = dict(raw)
        if el.get("source") == "cdp":
            enriched.append(el)
            continue

        ct = str(el.get("control_type") or "")
        if "interactive" not in el:
            el["interactive"] = ct not in _TEXT_LIKE or el.get("source") == "ocr"

        if el.get("dialog") or el.get("region") == "modal":
            el["region"] = "modal"
            enriched.append(el)
            continue

        y = int(el.get("y", 0) or 0)
        x = int(el.get("x", 0) or 0)
        w = int(el.get("width", 0) or 0)

        if el.get("region") == "browser_chrome" or (y < doc_t and ct != "Document"):
            el["region"] = "browser_chrome"
        elif ct == "Document":
            el["region"] = "main"
        elif ct in {"MenuItem", "TreeItem"}:
            el["region"] = "nav"
        elif y <= header_y:
            el["region"] = "header"
        elif x <= nav_x and w <= int(doc_w * 0.35):
            el["region"] = "nav"
        elif x >= aside_x and w <= int(doc_w * 0.35):
            el["region"] = "aside"
        elif y >= footer_y:
            el["region"] = "footer"
        else:
            el["region"] = "main"

        enriched.append(el)
    return enriched


def summarize_browser_ui(window_title: str, elements: Iterable[Dict[str, Any]]) -> str:
    """Build a concise Normal-Mode PageMap summary (browser, regions, collapsed menus, headings)."""
    desc = identify_browser(window_title)
    if desc is None:
        return ""

    regions_seen: List[str] = []
    collapsed_count = 0
    headings: List[str] = []
    for el in elements:
        if not isinstance(el, dict):
            continue
        reg = str(el.get("region") or "")
        if reg and reg not in regions_seen:
            regions_seen.append(reg)
        if el.get("expanded") is False:
            collapsed_count += 1
        if el.get("interactive") is False and reg in {"header", "main", "page"}:
            name = str(el.get("name") or "").strip()
            if name and len(name) >= 3 and name not in headings and len(headings) < 3:
                headings.append(name[:50])

    parts = [f"browser={desc.display_name} (normal UIA)"]
    if regions_seen:
        parts.append("regions=" + ",".join(regions_seen))
    if collapsed_count:
        parts.append(f"collapsed_menus={collapsed_count}")
    if headings:
        parts.append("headings=" + " | ".join(headings))
    return "; ".join(parts)
