"""DPI-aware primary-display screen capture, normalized coordinate mapping, and frame diffing."""

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re
import time
from typing import Any, Callable, Dict, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageGrab

try:
    import mss as _mss
except ImportError:
    _mss = None


@dataclass(frozen=True)
class CapturedFrame:
    """In-memory JPEG desktop frame with original physical resolution & diff metadata."""

    jpeg_bytes: bytes
    screen_width: int
    screen_height: int
    encoded_width: int
    encoded_height: int
    timestamp: float
    changed: bool
    diff_score: float
    # Deferred references are published only after a Live frame actually goes out.
    reference: Optional[Image.Image] = field(default=None, compare=False, repr=False)
    # Small grayscale copy of the raw (un-annotated) frame for local before/after verification.
    gray: Optional[np.ndarray] = field(default=None, compare=False, repr=False)


_GRAY_WIDTH = 480


def _to_gray_small(img: Image.Image) -> np.ndarray:
    w, h = img.size
    gw = _GRAY_WIDTH
    gh = max(1, int(round(h * (gw / float(max(1, w))))))
    return np.asarray(img.resize((gw, gh), Image.Resampling.BILINEAR).convert("L"), dtype=np.float32)


def region_diff(
    before: Optional[np.ndarray],
    after: Optional[np.ndarray],
    nx: float,
    ny: float,
    radius: float = 60.0,
) -> Optional[float]:
    """Mean absolute grayscale difference in a box of `radius` (0..1000 units) around (nx, ny).

    Returns None when either frame is missing or shapes differ (e.g. resolution changed).
    """
    if before is None or after is None or before.shape != after.shape:
        return None
    h, w = before.shape
    cx = max(0.0, min(1000.0, float(nx))) / 1000.0 * (w - 1)
    cy = max(0.0, min(1000.0, float(ny))) / 1000.0 * (h - 1)
    rx = max(2.0, radius / 1000.0 * w)
    ry = max(2.0, radius / 1000.0 * h)
    x1, x2 = int(max(0, cx - rx)), int(min(w, cx + rx + 1))
    y1, y2 = int(max(0, cy - ry)), int(min(h, cy + ry + 1))
    if x2 <= x1 or y2 <= y1:
        return None
    return float(np.mean(np.abs(after[y1:y2, x1:x2] - before[y1:y2, x1:x2])))


def vertical_motion(before: np.ndarray, after: np.ndarray, nx: float, ny: float, notches: int) -> bool:
    """Match textured rows near the pointer in the requested wheel direction."""
    h, w = before.shape
    x, y = round(nx * (w - 1) / 1000), round(ny * (h - 1) / 1000)
    columns = slice(max(0, x - w // 9), min(w, x + w // 9), 2)
    # Positive wheel input scrolls up: existing content travels down on screen.
    a, b = (before, after) if notches > 0 else (after, before)
    for offset in range(2, int(h * .72)):
        start = max(0, y - h // 5 - offset // 2)
        end = min(h - offset, y + h // 5 - offset // 2)
        if end - start < 16:
            continue
        source = a[start:end:2, columns]
        dest = b[start + offset:end + offset:2, columns]
        # A floating toolbar or a fixed button can obscure part of a row.
        # Require agreement across multiple rows in at least one textured strip.
        error = np.abs(source - dest)
        baseline = np.abs(source - b[start:end:2, columns])
        for section in (slice(None), slice(0, 18), slice(-18, None)):
            residual = error[:, section].mean(axis=1)
            if np.count_nonzero(residual < 13) < 7:
                continue
            original = baseline[:, section].mean(axis=1)
            textured = source[:, section].std(axis=1) > 10
            matches = (residual < 13) & (residual < original * .5) & textured
            if np.count_nonzero(matches) >= max(7, len(residual) // 5):
                return True
    return False


def norm_to_pixel(nx: float, ny: float, screen_width: int, screen_height: int) -> Tuple[int, int]:
    """Convert normalized [0..1000] coordinates into clamped desktop pixel coordinates."""
    if screen_width <= 0 or screen_height <= 0:
        raise ValueError("Screen dimensions must be positive.")
    clamped_x = max(0.0, min(1000.0, float(nx)))
    clamped_y = max(0.0, min(1000.0, float(ny)))
    px = int(round((clamped_x / 1000.0) * (screen_width - 1)))
    py = int(round((clamped_y / 1000.0) * (screen_height - 1)))
    return px, py


def pixel_to_norm(px: int, py: int, screen_width: int, screen_height: int) -> Tuple[float, float]:
    """Convert desktop pixel coordinates into normalized [0..1000] coordinates."""
    if screen_width <= 1 or screen_height <= 1:
        return 0.0, 0.0
    nx = max(0.0, min(1000.0, (px / (screen_width - 1)) * 1000.0))
    ny = max(0.0, min(1000.0, (py / (screen_height - 1)) * 1000.0))
    return round(nx, 2), round(ny, 2)


_GRID_TICKS: Tuple[int, ...] = (100, 200, 300, 400, 500, 600, 700, 800, 900)


def _load_grid_font(size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


@lru_cache(maxsize=8)
def _build_grid_overlay(width: int, height: int) -> Image.Image:
    """Build and cache a transparent RGBA 100..900 coordinate grid overlay for a given frame size."""
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font_size = max(10, min(13, width // 88))
    font = _load_grid_font(font_size)

    max_x = max(1, width - 1)
    max_y = max(1, height - 1)

    for tick in _GRID_TICKS:
        gx = int(round((tick / 1000.0) * max_x))
        gy = int(round((tick / 1000.0) * max_y))
        is_mid = tick == 500
        line_color = (0, 235, 255, 100) if is_mid else (0, 220, 255, 72)
        shadow_color = (0, 0, 0, 48) if is_mid else (0, 0, 0, 36)

        # Vertical line + subtle 1px contrast shadow for bright backgrounds
        if gx + 1 < width:
            draw.line([(gx + 1, 0), (gx + 1, max_y)], fill=shadow_color, width=1)
        draw.line([(gx, 0), (gx, max_y)], fill=line_color, width=1)

        # Horizontal line + subtle 1px contrast shadow
        if gy + 1 < height:
            draw.line([(0, gy + 1), (max_x, gy + 1)], fill=shadow_color, width=1)
        draw.line([(0, gy), (max_x, gy)], fill=line_color, width=1)

    # Draw dark-pill labels along the top edge (X ticks) and left edge (Y ticks)
    pill_fill = (10, 14, 24, 198)
    pill_outline = (0, 225, 255, 165)
    text_fill = (236, 252, 255, 245)

    for tick in _GRID_TICKS:
        label = str(tick)
        bbox = draw.textbbox((0, 0), label, font=font)
        tw = max(1, bbox[2] - bbox[0])
        th = max(1, bbox[3] - bbox[1])
        pad_x = 4
        pad_y = 2

        # Top edge label (X axis)
        gx = int(round((tick / 1000.0) * max_x))
        x1 = max(2, min(width - tw - 2 * pad_x - 2, gx - (tw // 2) - pad_x))
        y1 = 3
        x2 = x1 + tw + 2 * pad_x
        y2 = y1 + th + 2 * pad_y
        draw.rounded_rectangle([x1, y1, x2, y2], radius=3, fill=pill_fill, outline=pill_outline, width=1)
        draw.text((x1 + pad_x - bbox[0], y1 + pad_y - bbox[1]), label, fill=text_fill, font=font)

        # Left edge label (Y axis)
        gy = int(round((tick / 1000.0) * max_y))
        lx1 = 3
        ly1 = max(2, min(height - th - 2 * pad_y - 2, gy - (th // 2) - pad_y))
        lx2 = lx1 + tw + 2 * pad_x
        ly2 = ly1 + th + 2 * pad_y
        draw.rounded_rectangle([lx1, ly1, lx2, ly2], radius=3, fill=pill_fill, outline=pill_outline, width=1)
        draw.text((lx1 + pad_x - bbox[0], ly1 + pad_y - bbox[1]), label, fill=text_fill, font=font)

    return overlay


def draw_coordinate_grid(img: Image.Image) -> Image.Image:
    """Return a copy of `img` with a translucent 100..900 normalized coordinate grid overlay."""
    w, h = img.size
    if w < 32 or h < 32:
        return img.copy()
    base = img.convert("RGBA")
    overlay = _build_grid_overlay(w, h)
    composited = Image.alpha_composite(base, overlay)
    return composited if img.mode == "RGBA" else composited.convert("RGB")


class ScreenCapture:
    """Captures the primary display quickly as resized JPEG bytes and detects visual changes."""

    def __init__(
        self,
        max_edge: int = 1600,
        jpeg_quality: int = 80,
        diff_threshold: float = 2.0,
        grabber: Optional[Callable[[], Image.Image]] = None,
        draw_grid: bool = False,
    ):
        self.max_edge = max(320, int(max_edge))
        self.jpeg_quality = max(30, min(95, int(jpeg_quality)))
        self.diff_threshold = float(diff_threshold)
        self._grabber = grabber
        self.draw_grid = bool(draw_grid)
        self._prev_thumb: Optional[np.ndarray] = None
        self._last_view: Optional[Image.Image] = None

    def _grab_pil(self) -> Image.Image:
        if self._grabber is not None:
            return self._grabber()
        if _mss is not None:
            with _mss.mss() as sct:
                monitor = next((m for m in sct.monitors[1:] if m["left"] == 0 and m["top"] == 0), None)
                if monitor is None:
                    raise RuntimeError("Unsupported display: cannot identify the primary screen.")
                shot = sct.grab(monitor)
                return Image.frombytes("RGB", shot.size, shot.rgb)
        img = ImageGrab.grab(all_screens=False)
        return img.convert("RGB") if img.mode != "RGB" else img

    def reset_diff(self) -> None:
        self._prev_thumb = None
        self._last_view = None

    def publish_reference(self, frame: CapturedFrame) -> None:
        self._last_view = frame.reference

    @property
    def reference(self) -> Optional[Image.Image]:
        """Unannotated full-resolution grayscale view from the published observation."""
        return self._last_view

    def unchanged_detail(self, nx: float, ny: float) -> bool:
        """Require a nonblank, unchanged patch for icons with no accessible label."""
        previous = self._last_view
        if previous is None:
            return False
        current = self._grab_pil()
        if previous.size != current.size:
            return False
        w, h = previous.size
        x, y = norm_to_pixel(nx, ny, w, h)
        box = (max(0, x - 12), max(0, y - 12), min(w, x + 13), min(h, y + 13))
        patch = previous.crop(box)
        low, high = patch.getextrema()
        if high - low < 20:
            return False
        # Ignore small rendering noise, but reject moved edges or replaced icons.
        delta = np.abs(np.asarray(patch, dtype=np.int16) -
                       np.asarray(current.crop(box).convert("L"), dtype=np.int16))
        return bool(delta.mean() <= 3 and delta.max() <= 24)

    def capture(
        self,
        draw_grid: Optional[bool] = None,
        annotate: Optional[Callable[[Image.Image], Image.Image]] = None,
        defer_reference: bool = False,
        image: Optional[Image.Image] = None,
    ) -> CapturedFrame:
        img = self._grab_pil() if image is None else image
        if img.mode != "RGB":
            img = img.convert("RGB")
        screen_w, screen_h = img.size
        if screen_w <= 0 or screen_h <= 0:
            raise RuntimeError("Captured screen image has invalid dimensions.")

        # Fast 16x16 grayscale thumbnail mean-absolute-difference computed on RAW image BEFORE grid overlay.
        thumb = np.asarray(img.resize((16, 16), Image.Resampling.BILINEAR).convert("L"), dtype=np.float32)
        if self._prev_thumb is None:
            diff_score = 255.0
            changed = True
        else:
            diff_score = float(np.mean(np.abs(thumb - self._prev_thumb)))
            changed = diff_score >= self.diff_threshold
        self._prev_thumb = thumb
        gray = _to_gray_small(img)
        reference = img.convert("L")
        if not defer_reference:
            self._last_view = reference

        encoded = img
        if max(screen_w, screen_h) > self.max_edge:
            scale = self.max_edge / float(max(screen_w, screen_h))
            new_size = (max(1, int(round(screen_w * scale))), max(1, int(round(screen_h * scale))))
            encoded = img.resize(new_size, Image.Resampling.BILINEAR)

        use_grid = self.draw_grid if draw_grid is None else bool(draw_grid)
        if use_grid:
            encoded = draw_coordinate_grid(encoded)
        if annotate is not None:
            try:
                marked = annotate(encoded)
                if isinstance(marked, Image.Image):
                    encoded = marked.convert("RGB") if marked.mode != "RGB" else marked
            except Exception:
                pass

        buf = BytesIO()
        encoded.save(buf, format="JPEG", quality=self.jpeg_quality, optimize=False)
        return CapturedFrame(
            jpeg_bytes=buf.getvalue(),
            screen_width=screen_w,
            screen_height=screen_h,
            encoded_width=encoded.size[0],
            encoded_height=encoded.size[1],
            timestamp=time.time(),
            changed=changed,
            diff_score=round(diff_score, 3),
            gray=gray,
            reference=reference if defer_reference else None,
        )

    def capture_zoom(
        self,
        nx: float,
        ny: float,
        width: float = 240.0,
        height: float = 240.0,
        out_edge: int = 900,
    ) -> Tuple[bytes, Tuple[float, float, float, float]]:
        """Capture a high-resolution crop centred on (nx, ny) with a fine grid labelled in GLOBAL 0..1000 coords.

        Does not touch the change-detection state. Returns (jpeg_bytes, (x1, y1, x2, y2) normalized bounds).
        """
        img = self._grab_pil()
        if img.mode != "RGB":
            img = img.convert("RGB")
        sw, sh = img.size
        w = max(40.0, min(600.0, float(width)))
        h = max(40.0, min(600.0, float(height)))
        x1 = max(0.0, min(1000.0 - w, float(nx) - w / 2.0))
        y1 = max(0.0, min(1000.0 - h, float(ny) - h / 2.0))
        x2, y2 = x1 + w, y1 + h
        box_px = (
            int(round(x1 / 1000.0 * sw)),
            int(round(y1 / 1000.0 * sh)),
            max(int(round(x1 / 1000.0 * sw)) + 2, int(round(x2 / 1000.0 * sw))),
            max(int(round(y1 / 1000.0 * sh)) + 2, int(round(y2 / 1000.0 * sh))),
        )
        crop = img.crop(box_px)
        cw, ch = crop.size
        scale = out_edge / float(max(cw, ch, 1))
        crop = crop.resize((max(1, int(cw * scale)), max(1, int(ch * scale))), Image.Resampling.LANCZOS)
        crop = _draw_zoom_grid(crop, (x1, y1, x2, y2))
        buf = BytesIO()
        crop.save(buf, format="JPEG", quality=88, optimize=False)
        return buf.getvalue(), (round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1))

    def save_screenshot(
        self,
        filename: Optional[str] = None,
        directory: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Capture the full-resolution primary display and save it as a PNG file."""
        img = self._grab_pil()
        if img.mode != "RGB":
            img = img.convert("RGB")
        sw, sh = img.size
        if sw <= 0 or sh <= 0:
            raise RuntimeError("Captured screen image has invalid dimensions.")

        if directory:
            out_dir = Path(directory).expanduser()
            out_dir.mkdir(parents=True, exist_ok=True)
        else:
            candidates = [
                Path.home() / "Pictures" / "Screenshots",
                Path.home() / "Desktop",
                Path.home(),
            ]
            out_dir = None
            for cand in candidates:
                try:
                    cand.mkdir(parents=True, exist_ok=True)
                    out_dir = cand
                    break
                except OSError:
                    continue
            if out_dir is None:
                raise RuntimeError("Could not find a writable folder to save the screenshot.")

        clean_name = ""
        if filename:
            base = Path(str(filename)).name.strip()
            base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base).strip(" .")
            if base:
                if not base.lower().endswith((".png", ".jpg", ".jpeg")):
                    base += ".png"
                clean_name = base
        if not clean_name:
            clean_name = f"FLUX-Screenshot-{datetime.now():%Y%m%d-%H%M%S}.png"

        out_path = out_dir / clean_name
        if out_path.exists():
            stem, suffix = out_path.stem, out_path.suffix
            out_path = out_dir / f"{stem}-{int(time.time() * 1000) % 10000}{suffix}"

        fmt = "JPEG" if out_path.suffix.lower() in {".jpg", ".jpeg"} else "PNG"
        save_kwargs: Dict[str, Any] = {"quality": 92} if fmt == "JPEG" else {}
        img.save(out_path, format=fmt, **save_kwargs)
        size_bytes = out_path.stat().st_size if out_path.exists() else 0
        return {
            "path": str(out_path),
            "filename": out_path.name,
            "width": sw,
            "height": sh,
            "size_bytes": size_bytes,
        }


def _nice_step(span: float) -> float:
    for step in (5.0, 10.0, 20.0, 25.0, 50.0, 100.0):
        if span / step <= 12:
            return step
    return 100.0


def _draw_zoom_grid(img: Image.Image, bounds: Tuple[float, float, float, float]) -> Image.Image:
    """Overlay grid lines labelled with global normalized coordinates on a zoomed crop."""
    x1, y1, x2, y2 = bounds
    base = img.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = _load_grid_font(12)
    w, h = base.size
    step_x = _nice_step(x2 - x1)
    step_y = _nice_step(y2 - y1)

    def _label(pos: Tuple[int, int], text: str) -> None:
        bbox = draw.textbbox((0, 0), text, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        px, py = pos
        draw.rectangle([px, py, px + tw + 6, py + th + 4], fill=(10, 14, 24, 210))
        draw.text((px + 3 - bbox[0], py + 2 - bbox[1]), text, fill=(240, 252, 255, 255), font=font)

    gx = (int(x1 // step_x) + 1) * step_x
    while gx < x2:
        px = int(round((gx - x1) / (x2 - x1) * (w - 1)))
        draw.line([(px, 0), (px, h - 1)], fill=(255, 60, 200, 110), width=1)
        _label((min(w - 40, px + 2), 2), str(int(gx)))
        gx += step_x
    gy = (int(y1 // step_y) + 1) * step_y
    while gy < y2:
        py = int(round((gy - y1) / (y2 - y1) * (h - 1)))
        draw.line([(0, py), (w - 1, py)], fill=(255, 60, 200, 110), width=1)
        _label((2, min(h - 18, py + 2)), str(int(gy)))
        gy += step_y
    return Image.alpha_composite(base, overlay).convert("RGB")
