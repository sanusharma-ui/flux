"""Universal Web PageMap tests: region grouping, interactive-first ranking, and semantic disambiguation."""

from unittest.mock import patch

from PIL import Image

from backend.browser_engine.browser_bridge import BrowserCdpBridge
from backend.os_control.grounding import GroundedElement, GroundingSnapshot, ScreenGrounder, select_elements
from backend.os_control.intent import check_click


def test_short_label_cannot_bypass_ambiguity_or_choose_an_unrelated_action():
    first = GroundedElement(1, "Studio Lens Plus", "Hyperlink", 400, 240, 160, 45)
    second = GroundedElement(2, "Studio Lens Mini", "Hyperlink", 400, 350, 160, 45)
    button = GroundedElement(3, "Remove Lens", "Button", 400, 460, 160, 45)
    assert check_click("Lens", "click_id", {"id": 1}, GroundingSnapshot((first,))) is None
    for snap, args in [(GroundingSnapshot((first, second)), {"id": 1}),
                       (GroundingSnapshot((first,), truncated=True), {"id": 1}),
                       (GroundingSnapshot((button,)), {"id": 3}),
                       (GroundingSnapshot((first, button)), {"id": 3})]:
        assert not check_click("Lens", "click_id", args, snap)["ok"]
    assert not check_click("Lens", "click", {"x": 400, "y": 240}, GroundingSnapshot((first,)))["ok"]
    link = GroundedElement(4, "Save as", "Hyperlink", 200, 180, 90, 30)
    assert not check_click("Save", "click_id", {"id": 4}, GroundingSnapshot((link,)))["ok"]


def test_select_elements_prefers_interactive_and_drops_static_duplicate():
    raw = [
        {"name": "Activity", "control_type": "Text", "x": 400, "y": 120, "width": 140, "height": 28, "region": "main"},
        {"name": "Activity", "control_type": "Hyperlink", "x": 80, "y": 310, "width": 110, "height": 26, "region": "nav"},
        {"name": "Menu", "control_type": "Button", "x": 35, "y": 60, "width": 28, "height": 28, "region": "header", "expanded": False},
    ]
    kept = select_elements(raw, max_elements=10)
    names_types = [(el["name"], el["control_type"]) for el in kept]
    assert ("Activity", "Hyperlink") in names_types
    assert ("Activity", "Text") not in names_types
    assert ("Menu", "Button") in names_types


def test_snapshot_to_prompt_table_groups_by_region_and_renders_state():
    snap = GroundingSnapshot(
        elements=(
            GroundedElement(1, "New Tab", "TabItem", 120, 20, 80, 22, region="browser_chrome"),
            GroundedElement(2, "Sidebar", "Button", 30, 80, 24, 24, region="header", expanded=False),
            GroundedElement(3, "Archive", "Hyperlink", 80, 260, 90, 24, region="nav", state="current"),
            GroundedElement(4, "Overview", "Text", 450, 140, 120, 24, region="main", interactive=False),
        ),
        page_summary="headings=Dashboard; scrollable=yes (12% scrolled)",
    )
    table = snap.to_prompt_table()
    assert "Page structure: headings=Dashboard; scrollable=yes (12% scrolled)" in table
    assert "## [BROWSER CHROME (Tabs / Address Bar)]" in table
    assert "## [PAGE HEADER]" in table
    assert "expanded=false" in table
    assert "## [NAVIGATION / SIDEBAR]" in table
    assert 'state="current"' in table
    assert "## [STATIC TEXT / CONTEXT]" in table
    assert "(static - not clickable)" in table


def test_check_click_prefers_interactive_control_over_static_text():
    snap = GroundingSnapshot(
        elements=(
            GroundedElement(1, "Library", "Text", 400, 120, 120, 24, region="main", interactive=False),
            GroundedElement(2, "Library", "Hyperlink", 70, 340, 95, 24, region="nav", interactive=True),
        ),
        hwnd=10,
    )
    assert check_click("Library", "click_id", {"id": 2}, snap) is None
    blocked = check_click("Library", "click_id", {"id": 1}, snap)
    assert blocked is not None and blocked["ok"] is False


def test_screen_grounder_forwards_cdp_pagemap_metadata():
    class _FakeInspector:
        dialog_visible = False
        scan_truncated = False

        def scan_elements(self, timeout_s=0.9):
            return [
                {"name": "Reload", "control_type": "Button", "x": 45, "y": 55, "width": 20, "height": 20, "region": "browser_chrome"},
            ]

    bridge = BrowserCdpBridge(
        page_provider=lambda _title: {
            "url": "https://example.org/workspace",
            "document_id": 12345,
            "focused": True,
            "headings": ["Workspace"],
            "scrollable": True,
            "scroll_pct": 0,
            "elements": [
                {
                    "name": "Projects",
                    "control_type": "Hyperlink",
                    "x": 90,
                    "y": 240,
                    "width": 100,
                    "height": 24,
                    "source": "cdp",
                    "region": "nav",
                    "expanded": False,
                    "interactive": True,
                }
            ],
        }
    )
    grounder = ScreenGrounder(_FakeInspector(), browser_bridge=bridge)
    snap = grounder.ground(hwnd=11, window_title="Workspace - Google Chrome", image=Image.new("RGB", (800, 600)))
    assert snap.current_url == "https://example.org/workspace"
    assert "headings=Workspace" in snap.page_summary
    nav_el = next(el for el in snap.elements if el.name == "Projects")
    assert nav_el.region == "nav"
    assert nav_el.expanded is False
    assert nav_el.interactive is True


def test_cdp_readonly_mode_allows_universal_inspection_without_session_lock(monkeypatch):
    monkeypatch.delenv("FLUX_CDP_SESSION", raising=False)
    monkeypatch.delenv("FLUX_CDP_ORIGIN", raising=False)
    monkeypatch.setenv("FLUX_CDP_READONLY", "1")
    pages = [
        {
            "type": "page",
            "title": "Any Site",
            "id": "tab1",
            "url": "https://example.org/docs",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/tab1",
        }
    ]
    dom_payload = {
        "url": "https://example.org/docs",
        "title": "Any Site",
        "document_id": 99.0,
        "focused": True,
        "headings": ["Documentation"],
        "scrollable": True,
        "scroll_pct": 25,
        "elements": [
            {
                "name": "Guides",
                "control_type": "Hyperlink",
                "x": 80,
                "y": 200,
                "width": 90,
                "height": 24,
                "source": "cdp",
                "region": "nav",
                "interactive": True,
            }
        ],
    }
    with patch.object(BrowserCdpBridge, "_get", return_value=pages), patch(
        "backend.browser_engine.browser_bridge._cdp_ws_eval",
        side_effect=[
            {
                "focused": True,
                "url": "https://example.org/docs",
                "origin": "https://example.org",
                "title": "Any Site",
                "frame": ("f1", "l1", "https://example.org/docs"),
            },
            dom_payload,
        ],
    ):
        bridge = BrowserCdpBridge()
        url, els = bridge.inspect_active_tab("Any Site - Google Chrome")
        assert url == "https://example.org/docs"
        assert len(els) == 1
        assert els[0]["region"] == "nav"
        assert "headings=Documentation" in bridge.last_page_summary


def test_multi_browser_discovery_and_firefox_fallback():
    from backend.browser_engine import identify_browser, is_browser_window, is_cdp_capable_window

    for title, expected_id in [
        ("Docs - Google Chrome", "chrome"),
        ("Portal - Microsoft Edge", "edge"),
        ("Home - Brave", "brave"),
        ("Mail - Vivaldi", "vivaldi"),
        ("News - Opera", "opera"),
        ("App - Chromium", "chromium"),
    ]:
        desc = identify_browser(title)
        assert desc is not None and desc.id == expected_id
        assert is_browser_window(title)
        assert is_cdp_capable_window(title)

    ff = identify_browser("MDN - Mozilla Firefox")
    assert ff is not None and ff.id == "firefox"
    assert is_browser_window("MDN - Mozilla Firefox")
    assert not is_cdp_capable_window("MDN - Mozilla Firefox")


def test_inspect_pagemap_and_standalone_package_isolation():
    from pathlib import Path
    from backend.browser_engine import BrowserCdpBridge, PageMap

    bridge = BrowserCdpBridge(
        page_provider=lambda _t: {
            "url": "https://example.org/app",
            "title": "App",
            "document_id": 42,
            "focused": True,
            "headings": ["Overview"],
            "scrollable": True,
            "scroll_pct": 10,
            "elements": [
                {
                    "name": "Settings",
                    "control_type": "Hyperlink",
                    "x": 60,
                    "y": 300,
                    "width": 80,
                    "height": 22,
                    "region": "nav",
                    "interactive": True,
                }
            ],
        }
    )
    pm = bridge.inspect_pagemap("App - Brave")
    assert isinstance(pm, PageMap)
    assert pm.browser_id == "brave"
    assert pm.url == "https://example.org/app"
    assert pm.headings == ("Overview",)
    assert len(pm.controls) == 1 and pm.controls[0].region == "nav"

    pkg_dir = Path(__file__).resolve().parents[1] / "backend" / "browser_engine"
    for py_file in pkg_dir.glob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        assert "backend.os_control" not in src
        assert "backend.ai" not in src
        assert "backend.services" not in src


def test_normal_mode_browser_pagemap_without_cdp():
    """Main Normal Mode (no debug port) builds full PageMap regions and summary from UIA + OCR."""
    class _NormalInspector:
        dialog_visible = False
        scan_truncated = False

        def scan_elements(self, timeout_s=0.9):
            return [
                {"name": "Address and search bar", "control_type": "Edit", "x": 420, "y": 55, "width": 500, "height": 30, "region": "browser_chrome"},
                {"name": "Document", "control_type": "Document", "x": 500, "y": 550, "width": 980, "height": 860},
                {"name": "Menu", "control_type": "Button", "x": 40, "y": 145, "width": 32, "height": 32, "expanded": False},
                {"name": "Inbox", "control_type": "Hyperlink", "x": 80, "y": 300, "width": 110, "height": 26},
                {"name": "Feed", "control_type": "Text", "x": 500, "y": 280, "width": 120, "height": 26},
                {"name": "Feed", "control_type": "Hyperlink", "x": 90, "y": 360, "width": 110, "height": 26},
                {"name": "Help", "control_type": "Hyperlink", "x": 920, "y": 320, "width": 80, "height": 24},
                {"name": "Terms", "control_type": "Hyperlink", "x": 500, "y": 960, "width": 70, "height": 20},
            ]

    grounder = ScreenGrounder(_NormalInspector(), browser_bridge=None)
    snap = grounder.ground(hwnd=21, window_title="Dashboard - Mozilla Firefox", image=Image.new("RGB", (800, 600)))
    assert snap.current_url == ""
    assert "browser=Mozilla Firefox (normal UIA)" in snap.page_summary
    assert "collapsed_controls=1" in snap.page_summary

    by_name = {el.name: el for el in snap.elements}
    assert by_name["Address and search bar"].region == "browser_chrome"
    assert by_name["Menu"].region == "header" and by_name["Menu"].expanded is False
    assert by_name["Inbox"].region == "nav"
    assert by_name["Feed"].control_type == "Hyperlink" and by_name["Feed"].region == "nav"
    assert by_name["Help"].region == "aside"
    assert by_name["Terms"].region == "footer"

    table = snap.to_prompt_table()
    assert "## [BROWSER CHROME (Tabs / Address Bar)]" in table
    assert "## [PAGE HEADER]" in table
    assert "## [NAVIGATION / SIDEBAR]" in table
    assert "## [FOOTER]" in table


def test_identify_browser_avoids_false_substring_matches():
    from backend.browser_engine import identify_browser, is_cdp_capable_window

    assert identify_browser("Knowledge Base — Mozilla Firefox").id == "firefox"
    assert not is_cdp_capable_window("Knowledge Base — Mozilla Firefox")
    assert identify_browser("Operations Dashboard") is None
    assert identify_browser("Microsoft Edge Guide — Mozilla Firefox").id == "firefox"
    assert identify_browser("My App - Google Chrome").id == "chrome"


def test_normal_sensor_preserves_explicit_landmarks_heading_level_and_surface():
    from backend.browser_engine import enrich_browser_elements, summarize_browser_ui

    raw = [
        {"name": "Document", "control_type": "Document", "x": 500, "y": 550, "width": 980, "height": 860},
        {"name": "Bottom Nav Link", "control_type": "Hyperlink", "x": 500, "y": 950, "width": 90, "height": 24, "landmark": "navigation", "state": "current"},
        {"name": "Home", "control_type": "Hyperlink", "x": 80, "y": 240, "width": 90, "height": 24, "landmark": "navigation"},
        {"name": "Projects", "control_type": "Hyperlink", "x": 80, "y": 280, "width": 90, "height": 24, "landmark": "navigation"},
        {"name": "Editor", "control_type": "Edit", "x": 520, "y": 500, "width": 400, "height": 200, "landmark": "main"},
        {"name": "Random label", "control_type": "Text", "x": 400, "y": 200, "width": 140, "height": 22, "interactive": False},
        {"name": "Team Workspace", "control_type": "Text", "x": 400, "y": 150, "width": 200, "height": 28, "interactive": False, "heading_level": 1},
    ]
    enriched = enrich_browser_elements("Team Workspace - Google Chrome", raw)
    assert next(e for e in enriched if e["name"] == "Bottom Nav Link")["region"] == "nav"
    summary = summarize_browser_ui("Team Workspace - Google Chrome", enriched)
    assert "headings=Team Workspace" in summary
    assert "surface=workspace_like (auth=unknown)" in summary



