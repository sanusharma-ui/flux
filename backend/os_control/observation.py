"""Capture one desktop image and bind its controls to the same foreground context."""

from dataclasses import replace
import time
from functools import lru_cache

from backend.browser_engine.browser_bridge import BrowserCdpBridge
from backend.os_control.grounding import GroundingSnapshot, ScreenGrounder
from backend.telemetry import trace


class ObservationError(RuntimeError):
    """The desktop changed or cannot be mapped to the primary display."""


class ObservationChanged(ObservationError):
    """A transition interrupted this capture. Retry only the read."""


def _badge_identity(el):
    # A focused input can expand. Use its current rectangle for the click,
    # but retain the badge only when Windows still identifies the same input.
    if el.runtime_id and el.control_type in {"Edit", "ComboBox", "CheckBox"}:
        return replace(el, id=0, x=0, y=0, width=0, height=0, help="")
    return replace(el, id=0)


def context_key(active):
    return (active.get("hwnd"), active.get("title", ""), active.get("bounds"),
            active.get("display"), active.get("document_id"))


def _check_display(active, size):
    display = active.get("display")
    if display and tuple(display) != size:
        raise ObservationError("Unsupported display: capture and input dimensions differ.")
    if "bounds" in active:
        if not active["bounds"]:
            raise ObservationError("Unsupported display: window position unavailable.")
        left, top, right, bottom = active["bounds"]
        if not (0 <= (left + right) / 2 < size[0] and 0 <= (top + bottom) / 2 < size[1]):
            raise ObservationError("Unsupported display: move the target onto the primary screen.")


def observe(executor, screen, grounder, *, active=None, goal="", force_ocr=False, live_ids=None):
    """The caller publishes the reference only after accepting or sending the frame."""
    started = time.monotonic()
    current = executor.controller.get_active_window
    active = dict(current() if active is None else active)
    key = context_key(active)
    mode = "live" if live_ids is not None else "vision"
    try:
        executor.observe_input_focus(active.get("hwnd"))
        @lru_cache(maxsize=1)
        def capture_image():
            raw = screen._grab_pil()
            _check_display(active, raw.size)
            return raw

        if grounder is None:
            snap = GroundingSnapshot(hwnd=active.get("hwnd", 0), window_title=active.get("title", ""))
        else:
            snap = grounder.ground(hwnd=active.get("hwnd", 0), window_title=active.get("title", ""),
                                   capture_image=capture_image, goal=goal, force_ocr=force_ocr)
        image = capture_image()
        elapsed = int((time.monotonic() - started) * 1000)
        snap = replace(snap, context=key, image_size=image.size, created_at=started, scan_ms=elapsed)
        if live_ids is not None:
            previous = executor.grounding
            prior = {}
            if (previous is not None and previous.context == key and previous.image_size == image.size
                    and previous.browser_stamp == snap.browser_stamp and previous.current_url == snap.current_url):
                for el in previous.elements:
                    identity = _badge_identity(el)
                    prior[identity] = el.id if identity not in prior else None
                seen = set()
                for el in snap.elements:
                    identity = _badge_identity(el)
                    if identity in seen:
                        prior.pop(identity, None)
                    seen.add(identity)
            snap = replace(snap, elements=tuple(
                replace(el, id=prior.pop(_badge_identity(el), None) or next(live_ids)) for el in snap.elements))
        frame = screen.capture(image=image, draw_grid=True, defer_reference=True,
                               annotate=lambda img: ScreenGrounder.annotate(img, snap))
        if snap.current_url and grounder.browser_bridge:
            bridge, title, url = grounder.browser_bridge, snap.window_title, snap.current_url
            if isinstance(bridge, BrowserCdpBridge) and bridge.document_stamp:
                stamp = snap.browser_stamp
                def document_valid():
                    return bridge.document_matches(title, stamp)
            else:
                def document_valid():
                    return bridge.inspect_active_tab(title)[0] == url
            if not document_valid():
                raise ObservationChanged("Browser document changed during capture.")
            snap = replace(snap, document_valid=document_valid)
        if context_key(current()) != key:
            raise ObservationChanged("Foreground window or document changed during capture.")
    except Exception as exc:
        executor.invalidate_observation()
        screen.reset_diff()
        trace("OS", "observation_rejected", str(exc) if isinstance(exc, ObservationError)
              else "Capture unavailable", level="warn", meta={"mode": mode})
        if isinstance(exc, ObservationError):
            raise
        raise ObservationError("Screen observation unavailable.") from exc
    trace("OS", "observation", "Captured foreground controls", meta={
        "mode": mode, "scan_ms": elapsed, "candidates": snap.candidates, "selected": len(snap),
        "truncated": snap.truncated, "sources": sorted({el.source for el in snap.elements}),
        "width": image.width, "height": image.height,
    })
    return frame, snap
