"""Browser authorization, targeting and local Chromium acceptance tests."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests


from unittest.mock import patch

from backend.browser_engine.browser_bridge import BrowserCdpBridge


def test_unapproved_session_never_reads_tabs(monkeypatch):
    monkeypatch.delenv("FLUX_CDP_SESSION", raising=False)
    with patch("backend.browser_engine.browser_bridge.metadata") as get:
        assert BrowserCdpBridge().inspect_active_tab("Test - Chrome") == ("", [])
        get.assert_not_called()


def test_ambiguous_foreground_rejected(monkeypatch):
    monkeypatch.setenv("FLUX_CDP_SESSION", "fixture")
    monkeypatch.setenv("FLUX_CDP_ORIGIN", "http://localhost")
    pages = [dict(type="page", title="Test", id=i, url="http://localhost/",
                  webSocketDebuggerUrl=f"ws://127.0.0.1:9222/devtools/page/{i}") for i in ("a", "b")]
    with patch.object(BrowserCdpBridge, "_get", side_effect=[
        {"webSocketDebuggerUrl":"ws://127.0.0.1:9222/devtools/browser/fixture"}, pages
    ]), patch(
        "backend.browser_engine.browser_bridge._cdp_ws_eval",
        return_value=dict(focused=True, url="http://localhost/", origin="http://localhost",
                          frame=("id","loader","http://localhost/"), title="Test")
    ):
        assert BrowserCdpBridge().inspect_active_tab("Test - Chrome") == ("", [])


@pytest.fixture
def browser(monkeypatch):
    if os.getenv("FLUX_TEST_BROWSER") != "1":
        pytest.skip("Set FLUX_TEST_BROWSER=1 for disposable Chromium tests")
    exe = next((x for x in (
        shutil.which("chromium"), shutil.which("google-chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    ) if x and Path(x).exists()), None)
    if not exe:
        pytest.skip("Chromium unavailable")
    writes = []
    release = threading.Event()

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(Path(__file__).with_name("browser_form.html").read_bytes())

        def do_POST(self):
            writes.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            release.wait(8)
            self.send_response(200)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    origin = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        proc = subprocess.Popen([exe, "--headless=new", "--no-first-run", "--disable-extensions",
                                 "--disable-background-networking", "--remote-debugging-port=0",
                                 "--user-data-dir=" + profile, origin + "/wrong"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            marker = Path(profile) / "DevToolsActivePort"
            for _ in range(150):
                if marker.exists() and len(marker.read_text().splitlines()) == 2:
                    break
                time.sleep(.1)
            port, path = marker.read_text().splitlines()
            endpoint = f"http://127.0.0.1:{port}/json"
            monkeypatch.setenv("FLUX_CDP_PORT", port)
            monkeypatch.setenv("FLUX_CDP_SESSION", path.split("/")[-1])
            monkeypatch.setenv("FLUX_CDP_ORIGIN", origin)
            wrong = requests.get(endpoint + "/list", timeout=3).json()[0]["id"]
            right = requests.put(endpoint + "/new?" + origin + "/right", timeout=3).json()["id"]
            def activate(tab):
                requests.get(endpoint + "/activate/" + tab, timeout=3).raise_for_status()
                time.sleep(.8)
            activate(right)
            yield BrowserCdpBridge(timeout_s=1), writes, activate, right, wrong, release
        finally:
            release.set()
            proc.terminate()
            proc.wait(timeout=10)
            server.shutdown()
            server.server_close()


TITLE = "Test - Google Chrome"


def test_real_tabs(browser):
    bridge, writes, activate, right, wrong, release = browser
    url, elements = bridge.inspect_active_tab(TITLE)
    assert url.endswith("/right") and elements
    old = bridge.document_stamp
    activate(wrong)
    assert not bridge.document_matches(TITLE, old)
    assert bridge.inspect_active_tab(TITLE)[0].endswith("/wrong")
    before = bridge.document_stamp
    bridge.evaluate(before, "({reloaded:location.reload()})")
    time.sleep(.5)
    after = bridge.foreground(TITLE)
    assert after and before[0] == after[0] and before[1][1] != after[1][1]
    assert not bridge.document_matches(TITLE, before)
    bridge.origin = "http://localhost"
    assert bridge.inspect_active_tab(TITLE) == ("", [])
    assert not writes


def test_real_form(browser, monkeypatch):
    from unittest.mock import Mock
    from backend.os_control import OSExecutor, SafetyGuard, GroundingSnapshot

    bridge, writes, activate, right, wrong, release = browser
    email = "demo@example.test"
    monkeypatch.setenv("FLUX_CDP_FIELDS", json.dumps({"Email": email, "Language": "Hindi"}))
    monkeypatch.setenv("FLUX_CDP_ACTIVATE", "Create account")
    controller = Mock()
    controller.get_active_window.return_value = {"hwnd": 17, "title": TITLE}
    executor = OSExecutor(controller=controller, safety=SafetyGuard(mouse_takeover_enabled=False))
    executor.browser.bridge = bridge
    stamp = bridge.foreground(TITLE)
    assert stamp

    def step(op="inspect", ref=None):
        executor.set_grounding(GroundingSnapshot(hwnd=17, window_title=TITLE, browser_stamp=stamp,
                                                 context=(17, TITLE, None, None, None)))
        return executor.execute("browser_control", {"operation": op, "ref": ref})

    def change(js):
        assert bridge.evaluate(stamp, "(() => {" + js + ";return {ok:true}})()")["ok"]

    def ref(label):
        view = step()
        assert view["ok"], view
        return next(c["ref"] for c in view["controls"] if c["name"] == label)

    button = "Create account"
    monkeypatch.delenv("FLUX_CDP_ACTIONS", raising=False)
    assert step()["state"] == "registration"
    assert not step("fill", ref("Email"))["ok"]
    monkeypatch.setenv("FLUX_CDP_ACTIONS", "1")
    target = ref("Email")
    activate(wrong)
    assert not step("fill", target)["ok"]
    assert bridge.evaluate(bridge.foreground(TITLE), "({empty:!document.querySelector('input').value})")["empty"]
    activate(right)
    assert step("activate", ref(button))["state"] == "validation"
    assert not writes
    target = ref("Email")
    change("document.querySelector('form').outerHTML=document.querySelector('form').outerHTML")
    assert step("focus", target)["state"] == "focused"
    assert step("fill", ref("Email"))["state"] == "value_verified"
    assert step("select", ref("Language"))["state"] == "value_verified"
    target = ref(button)
    change("document.body.append(document.querySelector('button').cloneNode(true))")
    assert step("activate", target)["state"] == "ambiguous_or_missing"
    change("document.body.lastChild.remove()")
    target = ref(button)
    change("document.body.insertAdjacentHTML('beforeend','<div style=position:fixed;inset:0></div>')")
    assert step("activate", target)["state"] == "occluded"
    change("document.body.lastChild.remove()")
    assert step("activate", ref(button))["state"] == "pending"
    assert not executor.for_screen(None).execute("click", {"x": 4, "y": 6})["ok"]
    assert not step("activate", "again")["ok"]
    assert step()["state"] == "loading"
    release.set()
    for _ in range(20):
        time.sleep(.1)
        result = step()
        if result.get("confirmed"):
            break
    assert result["confirmed"] and not result["pending"]
    assert not step("activate", "again")["ok"]
    assert writes == [("/right", b"demo@example.test/Hindi")]
    controller.click.assert_not_called()


def test_real_challenge(browser, monkeypatch):
    from backend.browser_engine.browser_actions import BrowserActions
    from backend.browser_engine.models import BrowserSafetyError
    from backend.os_control import GroundingSnapshot
    bridge, writes, *_ = browser
    monkeypatch.setenv("FLUX_CDP_ACTIONS", "1")
    monkeypatch.setenv("FLUX_CDP_ACTIVATE", "Create account")
    adapter = BrowserActions(bridge)
    stamp = bridge.foreground(TITLE)
    snap = GroundingSnapshot(window_title=TITLE, browser_stamp=stamp)
    def inspect():
        return adapter.run({"operation": "inspect"}, snap, lambda: None)

    bridge.evaluate(stamp, """({text:document.querySelector('h1').innerText='Continue as Sample'})""")
    assert inspect()["state"] == "existing_account"
    bridge.evaluate(stamp, """({text:document.querySelector('h1').innerText='Sign in'})""")
    assert inspect()["state"] == "sign_in"
    bridge.evaluate(stamp, """({text:document.querySelector('h1').innerText='Register'})""")
    adapter = BrowserActions(bridge)
    button = inspect()["controls"][-1]["ref"]
    bridge.evaluate(stamp, "({text:document.querySelector('h1').innerText='Verify your email'})")
    result = adapter.run({"operation":"activate", "ref":button}, snap, lambda: None)
    assert result["state"] == "needs_user"
    assert adapter.handoff
    with pytest.raises(BrowserSafetyError):
        adapter.run({"operation":"activate", "ref":button}, snap, lambda: None)
    assert not writes

def test_lost_activation_response_keeps_lock(monkeypatch):
    from unittest.mock import Mock
    from backend.os_control import GroundingSnapshot
    from backend.browser_engine.browser_actions import BrowserActions
    from backend.browser_engine.models import BrowserSafetyError

    origin = "https://example.invalid"
    monkeypatch.setenv("FLUX_CDP_ACTIONS", "1")
    monkeypatch.setenv("FLUX_CDP_READONLY", "0")
    monkeypatch.setenv("FLUX_CDP_SESSION", "sess")
    monkeypatch.setenv("FLUX_CDP_ORIGIN", origin)
    monkeypatch.setenv("FLUX_CDP_PORT", "9222")
    monkeypatch.setenv("FLUX_CDP_ACTIVATE", "Submit")
    bridge = Mock(origin=origin, session="sess", port=9222, readonly_enabled=False)
    stamp = ("ws://127.0.0.1:9222/devtools/page/t", ("frame", "loader", origin + "/"))
    bridge.foreground.return_value = stamp
    adapter = BrowserActions(bridge)
    snap = GroundingSnapshot(hwnd=1, window_title=TITLE, browser_stamp=stamp)
    adapter.refs["once"] = (stamp, time.monotonic()+5, {"name": "Submit"}, 1)

    def lose_reply(document, expression, guard):
        guard()
        assert adapter.pending == stamp
        return None

    bridge.evaluate.side_effect = lose_reply
    params = {"operation": "activate", "ref": "once"}
    assert adapter.run(params, snap, lambda: True)["pending"]
    with pytest.raises(BrowserSafetyError):
        adapter.run(params, snap, lambda: True)
    bridge.evaluate.assert_called_once()
