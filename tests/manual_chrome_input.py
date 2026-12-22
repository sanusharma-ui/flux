"""Opt-in foreground smoke test. Playwright sets up and checks, FLUX sends the input."""
from pathlib import Path
import sys
import time
from urllib.parse import urlparse, parse_qs
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright
from backend.os_control.executor import OSExecutor
from backend.os_control.grounding import ScreenGrounder
from backend.os_control.windows_input import WindowsController


class TestWindow(WindowsController):
    hwnd = None

    def check_window(self):
        if not self.hwnd or self.get_active_window()["hwnd"] != self.hwnd:
            raise RuntimeError("Test window lost focus")

    def _send_inputs(self, items):
        self.check_window()
        super()._send_inputs(items)


def main():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=False,
                                     args=["--force-renderer-accessibility", "--start-maximized"])
        page = browser.new_page(no_viewport=True)
        title = "FLUX test " + uuid4().hex[:10]
        page.set_content(f"""<title>{title}</title>
          <style>body{{padding:120px}}input{{width:260px;height:45px}}input:focus{{width:410px}}</style>
          <form onsubmit="event.preventDefault();document.querySelector('output').textContent=this.q.value">
          <input name="q" aria-label="Catalog search"><output></output></form>
          <button onclick="this.textContent='Opened item'">Open item</button>""")
        page.bring_to_front()
        ctrl = TestWindow()
        time.sleep(.5)
        active = ctrl.get_active_window()
        if title not in active["title"]:
            raise RuntimeError("Test Chrome window not foreground")
        ctrl.hwnd = active["hwnd"]
        exe = OSExecutor(controller=ctrl)
        grounder = ScreenGrounder(exe.ui_inspector, timeout_s=2, max_elements=150)

        def action(name, **args):
            ctrl.check_window()
            res = exe.execute(name, args)
            print(name, res.get("ok"), res.get("error", ""), flush=True)
            return res["ok"]

        def search(labels, query):
            ctrl.check_window()
            exe.reset_input_binding()
            snap = grounder.ground(hwnd=ctrl.hwnd)
            exe.set_grounding(snap)
            fields = [el for el in snap.elements if el.control_type in {"Edit", "ComboBox"}]
            print("Fields", [(el.name[:32], el.control_type, el.x, el.y) for el in fields])
            match = [el for el in fields if el.name.casefold() in labels]
            if len(match) != 1:
                return False
            ok = action("type_into_id", id=match[0].id, text=query, press_enter=True)
            if not ok:
                ctrl.check_window()
                f = exe.ui_inspector.get_focused_element() or {}
                print("Focus", {k: f.get(k) for k in ("name","control_type","x","y","editable")})
            return ok

        search({"catalog search"}, "sample42")
        submitted = page.locator("output").text_content() == "sample42"
        action("click_element", query="Open item")
        clicked = page.locator("button").text_content() == "Opened item"
        action("hotkey", keys=["ctrl", "l"])
        time.sleep(.4)
        address = action("type_text", text="example.invalid")
        print("Local submit", submitted, "button", clicked, "address input", address, flush=True)
        page.goto("https://www.wikipedia.org/", wait_until="domcontentloaded", timeout=18000)
        page.wait_for_timeout(800)
        search({"search wikipedia", "search", "search wikipedia in english"}, "Saturn")
        page.wait_for_timeout(2800)
        article = page.locator("h1").all_text_contents()
        wiki = any("Saturn" in heading for heading in article)
        print("Wikipedia article", wiki, flush=True)
        page.goto("https://www.google.com/", wait_until="domcontentloaded", timeout=18000)
        page.wait_for_timeout(900)
        query = "sanusharma.dev"
        searches = []
        def record_search(request):
            url = urlparse(request.url)
            if request.is_navigation_request() and url.hostname == "www.google.com" and url.path == "/search":
                searches.append(parse_qs(url.query).get("q") == [query])
        page.on("request", record_search)
        search({"search", "खोजें", "google search"}, query)
        page.wait_for_timeout(2500)
        url = urlparse(page.url)
        sent = any(searches)
        results = page.locator("#search h3").count()
        print("Google query submitted", sent, "result headings", results, "challenge", "/sorry" in url.path)
        browser.close()
        if not (submitted and clicked and address and wiki and sent and results):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
