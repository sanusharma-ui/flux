"""Zero-install Windows Built-in WinRT OCR fallback for non-UIA / canvas / custom UI apps."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Callable, Dict, List, Optional

from PIL import Image


# Inline PowerShell helper using native Windows 10/11 WinRT OCR (Windows.Media.Ocr).
_WINRT_OCR_SCRIPT = r"""
param([string]$ImgPath)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { Write-Output '[]'; exit 0 }
$res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$items = @()
foreach ($line in $res.Lines) {
    if (-not $line.Words -or $line.Words.Count -eq 0) { continue }
    $minX = [double]::PositiveInfinity; $minY = [double]::PositiveInfinity
    $maxX = 0.0; $maxY = 0.0
    foreach ($w in $line.Words) {
        $r = $w.BoundingRect
        if ($r.X -lt $minX) { $minX = $r.X }
        if ($r.Y -lt $minY) { $minY = $r.Y }
        if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
        if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
    }
    $txt = ($line.Text).Trim()
    if ($txt.Length -ge 2 -and $maxX -gt $minX -and $maxY -gt $minY) {
        $items += [PSCustomObject]@{
            text = $txt
            x = [math]::Round($minX, 1)
            y = [math]::Round($minY, 1)
            w = [math]::Round($maxX - $minX, 1)
            h = [math]::Round($maxY - $minY, 1)
        }
    }
}
ConvertTo-Json -InputObject @($items) -Compress
"""


class WindowsOcrGrounder:
    """Extracts clickable text bounding boxes using Windows 10/11 built-in WinRT OCR.

    Only invoked as a fallback when Windows UI Automation returns sparse elements (e.g., canvas,
    Flutter/Qt apps, PDFs, remote desktops, or custom webviews). Never raises.
    """

    def __init__(
        self,
        *,
        timeout_s: float = 2.5,
        max_elements: int = 45,
        ocr_provider: Optional[Callable[[Image.Image], List[Dict[str, Any]]]] = None,
    ):
        self.timeout_s = max(0.5, float(timeout_s))
        self.max_elements = max(5, int(max_elements))
        self._ocr_provider = ocr_provider

    @staticmethod
    def _normalize_items(raw_items: List[Dict[str, Any]], img_w: int, img_h: int, limit: int) -> List[Dict[str, Any]]:
        if img_w <= 1 or img_h <= 1:
            return []
        out: List[Dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            text = " ".join(str(item.get("text") or item.get("name") or "").split())
            if len(text) < 2 or len(text) > 80:
                continue
            try:
                if "x" in item and "y" in item and "w" in item and "h" in item:
                    x1 = float(item["x"])
                    y1 = float(item["y"])
                    w = float(item["w"])
                    h = float(item["h"])
                    if w < 4 or h < 4:
                        continue
                    cx = max(0.0, min(1000.0, ((x1 + w * 0.5) / (img_w - 1)) * 1000.0))
                    cy = max(0.0, min(1000.0, ((y1 + h * 0.5) / (img_h - 1)) * 1000.0))
                    nw = max(1, int(round((w / img_w) * 1000.0)))
                    nh = max(1, int(round((h / img_h) * 1000.0)))
                else:
                    # Already normalized (e.g. from test provider)
                    cx = max(0.0, min(1000.0, float(item["x"])))
                    cy = max(0.0, min(1000.0, float(item["y"])))
                    nw = max(1, int(item.get("width", 20)))
                    nh = max(1, int(item.get("height", 14)))
            except (KeyError, TypeError, ValueError):
                continue

            out.append({
                "name": text,
                "control_type": "Text",
                "x": int(round(cx)),
                "y": int(round(cy)),
                "width": nw,
                "height": nh,
                "help": "",
                "is_password": False,
                "source": "ocr",
            })
            if len(out) >= limit:
                break
        return out

    def scan_region(self, img: Image.Image, bounds, *, query: str = "") -> List[Dict[str, Any]]:
        """OCR only the visible foreground window. Return primary-screen coordinates."""
        left, top, right, bottom = bounds
        box = (max(0, left), max(0, top), min(img.width, right), min(img.height, bottom))
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            return []
        crop = img.crop(box)
        found = self.scan_image(crop, query=query)
        for item in found:
            for axis, offset, extent, total in (("x", box[0], crop.width, img.width),
                                                 ("y", box[1], crop.height, img.height)):
                item[axis] = round((offset * 1000 + item[axis] * (extent - 1)) / (total - 1))
            item["width"] = max(1, round(item["width"] * crop.width / img.width))
            item["height"] = max(1, round(item["height"] * crop.height / img.height))
        return found

    def scan_image(self, img: Image.Image, *, query: str = "") -> List[Dict[str, Any]]:
        """Run OCR on a PIL Image and return normalized interactive text elements."""
        def normalize(items):
            # Apply the exact label filter before the badge limit. A duplicate
            # near the bottom of a dense page must still veto the match.
            if query:
                want = " ".join(query.casefold().split())
                items = [e for e in items if isinstance(e, dict) and
                         " ".join(str(e.get("text") or e.get("name") or "").casefold().split()) == want]
            return self._normalize_items(items, img.width, img.height, self.max_elements)

        if img is None:
            return []
        if self._ocr_provider is not None:
            try:
                raw = self._ocr_provider(img)
                return normalize(raw if isinstance(raw, list) else [])
            except Exception:
                return []

        if os.name != "nt":
            return []

        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(prefix="flux_ocr_", suffix=".png", delete=False) as tf:
                tmp_path = Path(tf.name)
            img.save(tmp_path, format="PNG")

            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    f"& {{ {_WINRT_OCR_SCRIPT} }} -ImgPath '{str(tmp_path)}'",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_s,
                creationflags=creationflags,
            )
            if proc.returncode != 0:
                return []
            stdout = (proc.stdout or "").strip()
            if not stdout:
                return []
            parsed = json.loads(stdout)
            if isinstance(parsed, dict):
                parsed = [parsed]
            if not isinstance(parsed, list):
                return []
            return normalize(parsed)
        except Exception:
            return []
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
