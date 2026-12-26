"""Build FLUX's private stdio host from an isolated Windows environment."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / ".build" / "windows"
VC_RUNTIME_DLLS = ("msvcp140.dll", "msvcp140_1.dll", "vcruntime140.dll", "vcruntime140_1.dll")


def _normalize_vc_runtime(internal_dir: Path) -> None:
    """Remove older PyQt5-bundled VC++ DLLs so onnxruntime and Qt share one modern runtime."""
    qt_bin = internal_dir / "PyQt5" / "Qt5" / "bin"
    if qt_bin.is_dir():
        for name in VC_RUNTIME_DLLS:
            for candidate in qt_bin.glob(name):
                candidate.unlink()
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    for name in VC_RUNTIME_DLLS:
        dest = internal_dir / name
        if not dest.is_file():
            src = system32 / name
            if src.is_file():
                shutil.copy2(src, dest)


if __name__ == "__main__":
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--console",
        "--noupx", "--log-level", "WARN", "--name", "flux-backend",
        "--distpath", str(BUILD / "frozen"), "--workpath", str(BUILD / "work"),
        "--specpath", str(BUILD), "--paths", str(ROOT),
        "--add-data", f"{ROOT / 'backend/browser_engine/*.js'}:backend/browser_engine",
        "--collect-data", "faster_whisper", "--collect-binaries", "ctranslate2",
        "--collect-binaries", "onnxruntime", "--collect-data", "certifi",
        "--copy-metadata", "google-genai", "--copy-metadata", "faster-whisper",
        "--copy-metadata", "huggingface-hub", "--hidden-import", "sounddevice",
        "--hidden-import", "google.genai", "--hidden-import", "websockets.asyncio.client",
        str(ROOT / "scripts/windows/backend_entry.py"),
    ], cwd=ROOT, check=True)
    _normalize_vc_runtime(BUILD / "frozen" / "flux-backend" / "_internal")
