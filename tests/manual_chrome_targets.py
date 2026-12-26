"""Opt-in Chrome smoke test on a local page. Only FLUX sends pointer input."""

import sys
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright

from backend.os_control.executor import OSExecutor
from backend.os_control.grounding import ScreenGrounder
from backend.os_control.intent import check_click
from backend.os_control.observation import observe
from backend.os_control.screen import ScreenCapture
from manual_chrome_input import TestWindow


def main():
    title = f"Local FLUX pointer test {uuid4().hex}"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=False,
                                     args=["--force-renderer-accessibility", "--start-maximized"])
        page = browser.new_page(no_viewport=True)
        page.set_content(f"""<title>{title}</title>
            <style>
              body {{padding: 6vh 15vw; font: 18px sans-serif}}
              input {{width: 15px; height: 15px}}
              a {{display: block; width: 45vw; height: 105px; margin: 35px 0}}
              span {{font-size: 26px}}
              .lower {{display: flex; align-items: end}}
            </style>
            <label><input type="checkbox"> Include charts</label>
            <a href="#a"><span>Alpine Wave Mini</span></a>
            <a class="lower" href="#b"><span>Studio Lens Plus</span></a>
            <script>
              document.onclick = e => {{
                if (e.target.tagName === 'A') e.preventDefault()
              }}
            </script>""")
        page.bring_to_front()
        page.wait_for_timeout(500)
        ctrl = TestWindow()
        active = ctrl.get_active_window()
        if title not in active["title"]:
            raise RuntimeError("Local test window is not foreground")
        ctrl.hwnd = active["hwnd"]
        screen = ScreenCapture()
        exe = OSExecutor(controller=ctrl, screen=screen)
        grounder = ScreenGrounder(exe.ui_inspector, timeout_s=2)
        for label, word, destination in [
            ("Include charts", "Include charts", ""),
            ("Alpine Wave Mini", "Wave", "#a"),
            ("Studio Lens Plus", "Lens", "#b"),
        ]:
            ctrl.check_window()
            frame, snap = observe(exe, screen, grounder)
            screen.publish_reference(frame)
            exe.set_grounding(snap)
            target, = [el for el in snap.elements if el.name == label and el.interactive]
            args = {"id": target.id}
            mismatch = check_click(word, "click_id", args, snap)
            if mismatch:
                raise RuntimeError(mismatch)
            result = exe.execute("click_id", args)
            print(label, result.get("error") or result["detail"], flush=True)
            if not result["ok"]:
                raise RuntimeError(result["error"])
            if destination:
                page.wait_for_function("hash => location.hash === hash", arg=destination, timeout=2000)
            elif not page.locator("input").is_checked() or result.get("observed_state") != "on":
                raise RuntimeError("Checkbox or readback failed")
        browser.close()


if __name__ == "__main__":
    main()
