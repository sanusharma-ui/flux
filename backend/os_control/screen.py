"""DPI-aware primary-display screen capture, normalized coordinate mapping, and frame diffing."""

from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
import time
from typing import Callable, Optional, Tuple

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
        max_edge: int = 1024,
        jpeg_quality: int = 68,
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

    def _grab_pil(self) -> Image.Image:
        if self._grabber is not None:
            return self._grabber()
        if _mss is not None:
            with _mss.mss() as sct:
                monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                shot = sct.grab(monitor)
                return Image.frombytes("RGB", shot.size, shot.rgb)
        img = ImageGrab.grab(all_screens=False)
        return img.convert("RGB") if img.mode != "RGB" else img

    def reset_diff(self) -> None:
        self._prev_thumb = None

    def capture(self, draw_grid: Optional[bool] = None) -> CapturedFrame:
        img = self._grab_pil()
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

        encoded = img
        if max(screen_w, screen_h) > self.max_edge:
            scale = self.max_edge / float(max(screen_w, screen_h))
            new_size = (max(1, int(round(screen_w * scale))), max(1, int(round(screen_h * scale))))
            encoded = img.resize(new_size, Image.Resampling.BILINEAR)

        use_grid = self.draw_grid if draw_grid is None else bool(draw_grid)
        if use_grid:
            encoded = draw_coordinate_grid(encoded)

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
        )
