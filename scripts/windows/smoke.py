"""Check the bundled host with an empty profile and no provider calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def check_backend(folder):
    host = Path(folder).resolve() / "flux-backend.exe"
    for script in ("browser_form.js", "dom_pagemap.js"):
        if not (host.parent / "_internal/backend/browser_engine" / script).is_file():
            raise RuntimeError(f"Missing browser resource: {script}")
    with TemporaryDirectory(prefix="flux-smoke-") as tmp:
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "SYSTEMDRIVE", "NUMBER_OF_PROCESSORS",
        }}
        env.update(FLUX_DATA_DIR=tmp, USERPROFILE=tmp, APPDATA=tmp, LOCALAPPDATA=tmp,
                   QT_QPA_PLATFORM="offscreen", HF_HUB_OFFLINE="1",
                   PATH=str(Path(env["SYSTEMROOT"]) / "System32"))

        def run(args=(), data=b""):
            process = subprocess.run([str(host), *args], input=data, capture_output=True,
                                     cwd=tmp, env=env, timeout=90)
            if process.returncode:
                raise RuntimeError(process.stderr.decode("utf-8", "replace")[-2000:])
            return [json.loads(line) for line in process.stdout.splitlines()]

        run(["--check-imports"])
        # Deliberately invalid input must return a structured error without a model download.
        for args in (["--whisper-worker"], ["--telegram-worker", "missing.ogg", "base", ""]):
            events = run(args, b"x")
            if len(events) != 1 or not events[0].get("error"):
                raise RuntimeError("Voice worker dispatch failed")
        saved = run(data=b'{"type":"save_config","values":{"defaultCity":"BuildCheck"}}\n')
        if not any(e.get("type") == "config_saved" and e.get("ok") for e in saved):
            raise RuntimeError("Profile write failed")
        events = run(data=b'{"type":"get_config"}\n{"type":"shutdown"}\n')
        if not events or events[0].get("type") != "ready":
            raise RuntimeError("No backend ready event")
        if not any(e.get("config", {}).get("defaultCity") == "BuildCheck" for e in events):
            raise RuntimeError("Settings did not survive a backend restart")
        print("Backend OK: imports, workers, IPC, config persistence and shutdown.")


if __name__ == "__main__":
    check_backend(sys.argv[1])
