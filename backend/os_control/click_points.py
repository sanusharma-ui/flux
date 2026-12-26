"""Rank interior points from the unannotated frame. UIA must confirm each hit."""

import numpy as np

from backend.os_control.screen import norm_to_pixel, pixel_to_norm


def _runs(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return zip(edges[::2], edges[1::2])


def _checkbox_center(patch):
    """Look for a single outlined square, including controls with a wide label."""
    height = patch.shape[0]
    background = np.median(patch)
    contrast = np.abs(patch - background)
    ink = contrast > max(8, contrast.max() * 0.12)
    squares = set()
    # A square has two long horizontal strokes and a mostly empty interior.
    for left, right in _runs(ink.any(axis=0)):
        side = right - left
        if not 5 <= side <= height * 1.25:
            continue
        stripe = ink[:, left:right]
        rows = np.flatnonzero(stripe.mean(axis=1) >= 0.6)
        if len(rows) < 2:
            continue
        top, bottom = rows[0], rows[-1] + 1
        if not 0.75 * side <= bottom - top <= 1.25 * side:
            continue
        border = max(1, side // 4)
        box = stripe[top:bottom]
        if (box[:, :border].any(axis=1).mean() >= 0.75
                and box[:, -border:].any(axis=1).mean() >= 0.75
                and box[border:-border, border:-border].mean() < 0.25):
            squares.add(((left + right - 1) // 2, (top + bottom - 1) // 2))
    return list(squares) if len(squares) == 1 else []


def _link_lines(patch):
    """Prefer prominent text lines over whitespace between a title and metadata."""
    width = patch.shape[1]
    edges = np.abs(np.diff(patch, axis=1)) > 16
    lines = []
    for top, bottom in _runs(edges.sum(axis=1) >= 4):
        if bottom - top < 3 or bottom - top > width / 2:
            continue
        ys, xs = np.nonzero(edges[top:bottom])
        # Choose a real glyph edge near the middle of this line, even on a
        # short, left-aligned title inside a much wider accessible rectangle.
        centre = (bottom - top - 1) / 2
        cost = abs(ys - centre) + abs(xs - np.median(xs)) / (bottom - top)
        idx = cost.argmin()
        points = [(int(xs[idx]), int(top + ys[idx]))]
        # If the centre was already tried, stay on visible text for the retry.
        other = np.flatnonzero(abs(xs - xs[idx]) >= np.ptp(xs) / 4)
        if len(other):
            alt = other[cost[other].argmin()]
            points.append((int(xs[alt]), int(top + ys[alt])))
        lines.append((len(xs), points))
    return [point for _, points in sorted(lines, reverse=True)[:2] for point in points]


def visual_points(reference, target):
    if reference is None or target.control_type not in {"CheckBox", "Hyperlink"}:
        return []
    w, h = reference.size
    x, y, dx, dy = target.x, target.y, target.width / 2, target.height / 2
    left, top = norm_to_pixel(x - dx, y - dy, w, h)
    right, bottom = norm_to_pixel(x + dx, y + dy, w, h)
    if min(right - left, bottom - top) < 5:
        return []
    patch = np.asarray(reference.crop((left, top, right, bottom)), dtype=np.int16)
    points = _checkbox_center(patch) if target.control_type == "CheckBox" else _link_lines(patch)
    interior = [pixel_to_norm(left + px, top + py, w, h) for px, py in points]
    return [(nx, ny) for nx, ny in interior if abs(nx - x) < dx and abs(ny - y) < dy]
