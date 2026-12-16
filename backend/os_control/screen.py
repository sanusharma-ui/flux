"""DPI-aware primary-display screen capture, normalized coordinate mapping, and frame diffing."""

from dataclasses import dataclass
from io import BytesIO
import time
from typing import Callable, Optional, Tuple

import numpy as np
from PIL import Image, ImageGrab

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


class ScreenCapture:
    """Captures the primary display quickly as resized JPEG bytes and detects visual changes."""

    def __init__(
        self,
        max_edge: int = 1280,
        jpeg_quality: int = 75,
        diff_threshold: float = 2.0,
        grabber: Optional[Callable[[], Image.Image]] = None,
    ):
        self.max_edge = max(320, int(max_edge))
        self.jpeg_quality = max(30, min(95, int(jpeg_quality)))
        self.diff_threshold = float(diff_threshold)
        self._grabber = grabber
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

    def capture(self) -> CapturedFrame:
        img = self._grab_pil()
        if img.mode != "RGB":
            img = img.convert("RGB")
        screen_w, screen_h = img.size
        if screen_w <= 0 or screen_h <= 0:
            raise RuntimeError("Captured screen image has invalid dimensions.")

        # Fast 16x16 grayscale thumbnail mean-absolute-difference to skip static frames.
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
            encoded = img.resize(new_size, Image.Resampling.LANCZOS)

        buf = BytesIO()
        encoded.save(buf, format="JPEG", quality=self.jpeg_quality, optimize=True)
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
