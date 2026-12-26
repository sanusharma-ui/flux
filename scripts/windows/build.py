"""Build and test an NSIS installer without changing the development environment."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import venv

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "flux-ui"
WORK = ROOT / ".build/windows"
STAGE = WORK / "ui"
ARTIFACTS = WORK / "artifacts"
PYTHON = WORK / "venv/Scripts/python.exe"
LOCK = ROOT / "scripts/windows/requirements.lock"


def run(*args, cwd=ROOT, env=None):
    print(">", *args, flush=True)
    subprocess.run(args, cwd=cwd, env=env, check=True)


def prepare():
    if sys.platform != "win32" or sys.version_info[:2] != (3, 13) or sys.maxsize <= 2**32:
        raise RuntimeError("Use 64-bit Python 3.13 on Windows.")
    if not shutil.which("npm.cmd") or not shutil.which("node"):
        raise RuntimeError("Install Node.js 24 x64 with npm, then open a new terminal.")
    run("node", "-e", "if(process.arch!=='x64'||Number(process.versions.node.split('.')[0])<24)process.exit(1)")
    if WORK.resolve() != ROOT / ".build/windows":
        raise RuntimeError("Build directory must be inside the project.")
    WORK.mkdir(parents=True, exist_ok=True)
    if not PYTHON.is_file():
        venv.create(WORK / "venv", with_pip=True)
    run(PYTHON, "-m", "pip", "install", "--disable-pip-version-check", "--only-binary=:all:",
        "--quiet", "-r", LOCK, "-r", ROOT / "requirements.txt")
    run(PYTHON, "-m", "pip", "check")


def test_backend():
    # Even a broken settings path must never reach the developer's .env.
    with TemporaryDirectory(dir=WORK, prefix="test-") as tmp:
        root = Path(tmp)
        for name in ("backend", "tests"):
            for path in (ROOT / name).rglob("*"):
                if path.suffix in {".py", ".js", ".html"} and path.is_file():
                    dest = root / path.relative_to(ROOT)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, dest)
        env = dict(os.environ, PYTHONPATH=tmp, USERPROFILE=tmp, HOME=tmp,
                   APPDATA=tmp, LOCALAPPDATA=tmp, FLUX_DATA_DIR=tmp)
        run(PYTHON, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider", cwd=root, env=env)
        if (root / ".env").exists():
            raise RuntimeError("A test wrote settings outside its fixture")


def stage_ui(version):
    STAGE.mkdir(exist_ok=True)
    for name in ("src", "public", "electron", "scripts"):
        dest = STAGE / name
        if dest.resolve() != dest:
            raise RuntimeError(f"Unsafe staging directory: {dest}")
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(SOURCE / name, dest, ignore=shutil.ignore_patterns(".env*", "*.pfx", "*.p12"))
    for name in ("index.html", "vite.config.ts", "tsconfig.json", "package-lock.json", "electron-builder.yml"):
        shutil.copyfile(SOURCE / name, STAGE / name)
    package = json.loads((SOURCE / "package.json").read_text(encoding="utf-8"))
    package["version"] = version
    (STAGE / "package.json").write_text(json.dumps(package, indent=2), encoding="utf-8")
    npm = shutil.which("npm.cmd")
    run(npm, "ci", "--no-fund", "--no-audit", cwd=STAGE)
    for script in ("install:electron", "test", "build"):
        run(npm, "run", script, cwd=STAGE)


def verify(version, signed):
    import yaml
    from smoke import check_backend

    resources = ARTIFACTS / "win-unpacked/resources"
    feed = yaml.safe_load((resources / "app-update.yml").read_text(encoding="utf-8"))
    expected = yaml.safe_load((SOURCE / "electron-builder.yml").read_text(encoding="utf-8"))["publish"]
    if any(feed.get(key) != expected[key] for key in ("provider", "owner", "repo")):
        raise RuntimeError("Packaged updater points at a different release feed.")
    if signed and not feed.get("publisherName"):
        raise RuntimeError("Signed installer requires a pinned publisher name.")
    for item in resources.rglob("*"):
        if item.name.startswith(".env") or item.suffix.lower() in {".sqlite", ".sqlite3", ".pfx", ".p12"}:
            raise RuntimeError(f"Private file in package: {item.name}")
    check_backend(resources / "backend")

    manifest = ARTIFACTS / "latest.yml"
    info = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    installer = ARTIFACTS / f"FLUX-Setup-{version}-x64.exe"
    blockmap = installer.with_suffix(".exe.blockmap")
    with installer.open("rb") as handle:
        digest = base64.b64encode(hashlib.file_digest(handle, "sha512").digest()).decode()
    if (info["version"] != version or info["path"] != installer.name or info["sha512"] != digest
            or not any(entry["url"] == installer.name and entry["sha512"] == digest for entry in info["files"])
            or not blockmap.stat().st_size):
        raise RuntimeError("Release metadata does not match the installer.")
    output = ROOT / "release" / version
    output.mkdir(parents=True, exist_ok=True)
    for path in (installer, blockmap, manifest):
        shutil.copy2(path, output / path.name)
    print(f"Verified installer: {output / installer.name}", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default=json.loads((SOURCE / "package.json").read_text(encoding="utf-8"))["version"])
    parser.add_argument("--ci", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}", args.version):
        parser.error("Expected numeric major.minor.patch version")
    # Never load developer credentials during tests or freezing.
    os.environ.update(PYTHON_DOTENV_DISABLED="1", FLUX_TEST_BROWSER="0", WAKE_WORD_ENABLED="false",
                      TELEGRAM_ENABLED="false", GROQ_API_KEY="", GEMINI_API_KEY="", NVIDIA_API_KEY="",
                      OPENWEATHER_API_KEY="", TELEGRAM_BOT_TOKEN="", HF_HOME=str(WORK / "hf"), HF_HUB_OFFLINE="1")
    for key in ("ELECTRON_RUN_AS_NODE", "GH_TOKEN", "GITHUB_TOKEN", "FLUX_DEV_URL"):
        os.environ.pop(key, None)
    signing = {k: os.environ.pop(k, "") for k in ("WIN_CSC_LINK", "WIN_CSC_KEY_PASSWORD")}
    signed = bool(signing["WIN_CSC_LINK"])
    if not signed and os.getenv("FLUX_REQUIRE_SIGNING", "").lower() == "true":
        raise RuntimeError("Signing required but WIN_CSC_LINK is missing")
    prepare()
    if args.ci:
        test_backend()
    stage_ui(args.version)
    run(PYTHON, ROOT / "scripts/windows/freeze.py")
    env = dict(os.environ)
    if signed:
        env.update(signing)
    else:
        env["CSC_IDENTITY_AUTO_DISCOVERY"] = "false"
    run("node", "node_modules/electron-builder/cli.js", "--win", "nsis", "--x64",
        "--config", "electron-builder.yml", "--publish", "never",
        *(["--config.forceCodeSigning=true"] if signed else []), cwd=STAGE, env=env)
    run(PYTHON, ROOT / "scripts/windows/verify.py", args.version, str(int(signed)))


if __name__ == "__main__":
    main()
