"""Curated semantic UI playbooks (launch paths, landmarks, shortcuts, common popups).

Instead of brittle hardcoded pixel coordinates, each playbook teaches the vision model *what to
expect* in an app or website (navigation structure, reliable URLs/URIs, keyboard shortcuts, and
common blockers like login or notification modals). Only the 1-2 playbooks matching the current
goal or active window are injected into a prompt so token usage stays tiny.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable, List, Sequence, Tuple
from urllib.parse import urlparse


@dataclass(frozen=True)
class AppPlaybook:
    id: str
    title: str
    triggers: Tuple[str, ...]
    launch: str
    landmarks: Tuple[str, ...]
    shortcuts: Tuple[str, ...] = ()
    blockers: Tuple[str, ...] = ()

    def render(self) -> str:
        lines = [f"App Guide — {self.title}:"]
        if self.launch:
            lines.append(f"  Launch: {self.launch}")
        if self.landmarks:
            lines.append("  UI Landmarks: " + " | ".join(self.landmarks))
        if self.shortcuts:
            lines.append("  Shortcuts: " + "; ".join(self.shortcuts))
        if self.blockers:
            lines.append("  Blockers: " + " | ".join(self.blockers))
        return "\n".join(lines)


PLAYBOOKS: Tuple[AppPlaybook, ...] = (
    AppPlaybook(
        id="instagram",
        title="Instagram (Web / PWA)",
        triggers=("instagram", "insta", "ig reel", "ig profile", "insta profile"),
        launch=(
            "Check open windows first for an existing Instagram tab/window and focus it; "
            "otherwise call open_url('https://www.instagram.com/')."
        ),
        landmarks=(
            "Left vertical sidebar (top to bottom): Home, Search, Explore, Reels, Messages, Notifications, Create, Profile (user avatar at bottom of nav list).",
            "Narrow windows collapse sidebar to icons-only or a bottom bar; look for link labelled 'Profile' or '<username> profile picture'.",
            "Profile page shows username header, 'Edit profile' button, Posts/Followers/Following counts, and post grid.",
        ),
        shortcuts=(),
        blockers=(
            "Dismiss 'Turn on Notifications' or 'Save your login info?' modals by clicking 'Not Now'.",
            "If Instagram shows a login screen, call ask_user to let the user log in manually.",
        ),
    ),
    AppPlaybook(
        id="youtube_music",
        title="YouTube Music (Web)",
        triggers=("youtube music", "yt music", "music.youtube.com"),
        launch=(
            "To play a specific track fast, call open_url('https://music.youtube.com/search?q=<url-encoded-query>'). "
            "Otherwise focus an existing YouTube Music tab or call open_url('https://music.youtube.com/')."
        ),
        landmarks=(
            "Top bar: Search box; Main pane: 'Top result' card and 'Songs' rows; Bottom bar: Play/Pause, Previous, Next, track title.",
            "Click the exact matching song row or its Play button (use scroll_until_visible if lower down), then verify the bottom player shows Pause and the track title.",
        ),
        shortcuts=("'/' focuses search", "Space plays/pauses", "'m' mutes/unmutes"),
        blockers=("Skip or wait for ads; dismiss sign-in/cookie prompts if blocking.",),
    ),
    AppPlaybook(
        id="youtube",
        title="YouTube (Web)",
        triggers=("youtube", "yt", "youtu.be"),
        launch=(
            "To search & play a specific song/video fast with fewer clicks, call "
            "open_url('https://www.youtube.com/results?search_query=<url-encoded-query>'). "
            "Otherwise focus an existing YouTube browser tab or call open_url('https://www.youtube.com/')."
        ),
        landmarks=(
            "Top center: Search box; Left sidebar: Home, Shorts, Subscriptions, You/History/Liked videos; Top right: Profile avatar.",
            "On search results, skip Sponsored/Ad cards and Shorts shelves; click the exact matching video/song title link (use scroll_until_visible if off-screen).",
            "Verify playback on the watch page: player visible with Pause control and matching title.",
        ),
        shortcuts=(
            "'/' focuses YouTube search bar",
            "'k' or Space plays/pauses",
            "'m' mutes/unmutes",
            "'f' toggles fullscreen",
        ),
        blockers=("Click 'Skip' / 'Skip Ad' or wait briefly for ads; dismiss sign-in/cookie prompts with 'No thanks' or 'Reject all' if blocking.",),
    ),
    AppPlaybook(
        id="whatsapp",
        title="WhatsApp (Desktop / Web)",
        triggers=("whatsapp", "wp ", "watsapp"),
        launch="Focus an existing WhatsApp window or call open_app('WhatsApp') (fallback: open_url('https://web.whatsapp.com/')).",
        landmarks=(
            "Left pane: Search bar ('Search or start a new chat') above chat list.",
            "Right pane: Active chat header at top, message input ('Type a message') at bottom, Send icon on bottom-right.",
        ),
        shortcuts=("Ctrl+F searches chats", "Enter sends typed message"),
        blockers=("If QR code / Link a device screen is shown, call ask_user.",),
    ),
    AppPlaybook(
        id="gmail",
        title="Gmail (Web)",
        triggers=("gmail", "mail.google.com"),
        launch="Focus Gmail tab or call open_url('https://mail.google.com/').",
        landmarks=(
            "Top-left: 'Compose' button; Left sidebar: Inbox, Starred, Sent, Drafts; Top center: 'Search mail' box.",
        ),
        shortcuts=("'/' focuses search", "'c' opens Compose (when keyboard shortcuts enabled)"),
        blockers=("Always confirm with ask_user before clicking final Send unless user explicitly confirmed.",),
    ),
    AppPlaybook(
        id="spotify",
        title="Spotify",
        triggers=("spotify", "open.spotify.com"),
        launch=(
            "Focus an existing Spotify window or call open_app('Spotify'). "
            "If Spotify desktop is not installed, fall back to open_url('https://open.spotify.com/search/<url-encoded-query>')."
        ),
        landmarks=(
            "Top/Left: Home, Search ('What do you want to play?'), Your Library; Main pane: 'Top result' card and 'Songs' rows; Bottom bar: Play/Pause, Previous, Next, track title, Volume.",
            "After searching, click the green Play button on the matching 'Top result' or double-click the exact song row (use scroll_until_visible if needed), then verify the bottom player bar shows Pause and the track name.",
        ),
        shortcuts=("Ctrl+K focuses Spotify search", "Space plays/pauses"),
        blockers=("If a login/Premium modal appears, dismiss it or call ask_user.",),
    ),
    AppPlaybook(
        id="vscode",
        title="Visual Studio Code",
        triggers=("vs code", "vscode", "visual studio code"),
        launch="Focus VS Code window or call open_app('VS Code').",
        landmarks=(
            "Left Activity Bar: Explorer, Search, Source Control, Run & Debug, Extensions; Top/Center: Editor tabs; Bottom: Terminal panel.",
        ),
        shortcuts=(
            "Ctrl+P quick-open file",
            "Ctrl+Shift+P command palette",
            "Ctrl+` toggles terminal",
            "Ctrl+Shift+F global search",
        ),
    ),
    AppPlaybook(
        id="windows_settings",
        title="Windows Settings",
        triggers=(
            "settings", "ms-settings", "dark mode", "light mode", "night light", "display",
            "brightness", "refresh rate", "bluetooth", "wi-fi", "wifi", "airplane", "hotspot",
            "sound", "volume", "notifications", "do not disturb", "focus assist", "power",
            "battery", "game mode", "transparency", "taskbar", "privacy", "microphone",
            "camera", "clipboard", "windows update", "storage",
        ),
        launch="Call windows_settings(operation='search', ...) then windows_settings(operation='open_page', setting=...) (or open_app('Settings') / focus_window('Settings')).",
        landmarks=(
            "After open_page, find the target toggle, dropdown, slider, or link via find_ui_elements / click_id / click_element and apply it yourself — never stop at guiding unless it is restricted_handoff or blocked.",
            "Left sidebar: 'Find a setting' search box + categories (System, Bluetooth & devices, Network & internet, Personalization, Apps, Accounts, Windows Update).",
            "For Dark Mode (`apps_theme`): `setting_control` can change app mode directly; for Windows theme/other settings, open Colors/Settings UI and check UIA state ('on'/'off'/'selected') before and after clicking.",
        ),
        blockers=(
            "For sensitive_confirm settings, ask the user for brief confirmation before toggling unless already confirmed. Hand off only for restricted_handoff (Security/Account/PIN/Recovery/BitLocker/UAC), passwords, or Group Policy locks.",
        ),
    ),
    AppPlaybook(
        id="browser",
        title="Web Browser (Chrome / Edge / Firefox)",
        triggers=("chrome", "edge", "firefox", "brave", "browser", "new tab", "incognito", "bookmark"),
        launch="Focus existing browser window or call open_app('Chrome') / open_url(...).",
        landmarks=(
            "Top strip: Browser tabs + New Tab ('+'); Below tabs: Back, Forward, Reload, Address and search bar, Profile/Menu ('⋮' or '…').",
        ),
        shortcuts=(
            "Ctrl+L focuses address bar",
            "Ctrl+T opens new tab",
            "Ctrl+W closes current tab",
            "Ctrl+F finds text on page",
            "Ctrl+Shift+T reopens closed tab",
        ),
    ),
    AppPlaybook(
        id="github",
        title="GitHub (Web)",
        triggers=("github",),
        launch="Focus GitHub tab or call open_url('https://github.com/').",
        landmarks=(
            "Top-left: Navigation menu & Dashboard; Top-right: Search ('/'), Create ('+'), Issues, Pull Requests, Profile avatar menu ('Your profile', 'Your repositories').",
        ),
        shortcuts=("'/' focuses GitHub search",),
    ),
    AppPlaybook(
        id="file_explorer",
        title="Windows File Explorer",
        triggers=("file explorer", "explorer", "downloads folder", "documents folder", "desktop folder"),
        launch="Focus File Explorer or call open_app('Explorer').",
        landmarks=(
            "Left navigation pane: Quick access, Desktop, Downloads, Documents, Pictures, This PC; Top: Address bar & Search box.",
        ),
        shortcuts=("Ctrl+L focuses path bar", "Ctrl+F focuses search", "Alt+Up goes to parent folder"),
    ),
    AppPlaybook(
        id="notepad",
        title="Windows Notepad",
        triggers=("notepad",),
        launch="Check open windows first for Notepad; call open_app('Notepad') ONCE only if not open.",
        landmarks=(
            "Top tabs + menu bar (File, Edit, View); Center: main text editor area.",
            "When closing unsaved text with Alt+F4, a confirmation popup appears with 'Save', 'Don't save', and 'Cancel' buttons.",
        ),
        shortcuts=("Ctrl+N new tab", "Ctrl+S save", "Alt+F4 close window"),
        blockers=(
            "On Save / Don't save / Cancel popup, do NOT repeat Alt+F4 — click 'Don't save' / 'Save' via click_id or click_element, or ask the user.",
        ),
    ),
)


def _trigger_matches(haystack: str, trigger: str) -> bool:
    t = trigger.strip().lower()
    if not t:
        return False
    if " " in t or "." in t or "-" in t:
        return t in haystack
    return bool(re.search(rf"\b{re.escape(t)}\b", haystack))


_MUSIC_INTENT_TRIGGERS = ("song", "music", "gaana", "gana", "track", "playlist", "bajao")
_MUSIC_PLAYBOOK_IDS = frozenset({"youtube", "youtube_music", "spotify"})


_APP_SCOPE_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("app:windows_settings", ("windows settings", "settings", "ms-settings")),
    ("app:chrome", ("google chrome", "chrome")),
    ("app:edge", ("microsoft edge", "msedge", "edge")),
    ("app:firefox", ("mozilla firefox", "firefox")),
    ("app:notepad", ("notepad",)),
    ("app:vscode", ("visual studio code", "vs code", "vscode")),
    ("app:explorer", ("file explorer", "explorer")),
    ("app:spotify", ("spotify",)),
    ("app:whatsapp", ("whatsapp",)),
    ("app:calculator", ("calculator",)),
    ("app:terminal", ("windows terminal", "powershell", "command prompt")),
)


def canonical_app_scope(active_window: str = "", current_url: str = "") -> str:
    """Return a privacy-safe canonical origin or app identifier (never private titles or query strings)."""
    url_raw = str(current_url or "").strip()
    if url_raw:
        try:
            parsed = urlparse(url_raw)
            if parsed.scheme in {"http", "https"} and parsed.hostname:
                port = f":{parsed.port}" if parsed.port else ""
                return f"origin:{parsed.scheme.lower()}://{parsed.hostname.lower()}{port}"
        except ValueError:
            pass

    win_l = str(active_window or "").strip().lower()
    if not win_l or win_l == "(none)":
        return "app:desktop"
    for scope_id, cues in _APP_SCOPE_RULES:
        if any(_trigger_matches(win_l, cue) for cue in cues):
            return scope_id
    return "app:desktop"


def match_playbooks(
    goal: str,
    *,
    active_window: str = "",
    current_url: str = "",
    open_windows: Sequence[str] = (),
    max_playbooks: int = 2,
) -> List[AppPlaybook]:
    """Return up to `max_playbooks` guides relevant to the user goal, active window, and origin."""
    goal_l = str(goal or "").lower()
    active_l = f"{active_window or ''} {current_url or ''}".strip().lower()
    open_l = " ".join(str(w or "") for w in open_windows).lower()

    scored: List[Tuple[int, int, AppPlaybook]] = []
    for idx, pb in enumerate(PLAYBOOKS):
        score = 0
        for trig in pb.triggers:
            if _trigger_matches(goal_l, trig):
                score += 10
            if active_l and _trigger_matches(active_l, trig):
                score += 6
            elif open_l and _trigger_matches(open_l, trig):
                score += 1
        # Keep generic browser guide lower priority than specific web apps (Instagram, YouTube, etc.)
        if pb.id == "browser" and score > 0:
            score = max(1, score - 5)
        if score > 0:
            scored.append((score, -idx, pb))

    # If the user asked to play a song/music without naming an app, default to YouTube
    # so the model gets the direct search deep-link and playback-verification instructions.
    if not any(pb.id in _MUSIC_PLAYBOOK_IDS for _s, _n, pb in scored) and any(
        _trigger_matches(goal_l, tok) for tok in _MUSIC_INTENT_TRIGGERS
    ):
        for idx, pb in enumerate(PLAYBOOKS):
            if pb.id == "youtube":
                scored.append((5, -idx, pb))
                break

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [pb for _score, _neg, pb in scored[: max(1, int(max_playbooks))]]


def format_playbook_hints(
    goal: str,
    *,
    active_window: str = "",
    current_url: str = "",
    open_windows: Sequence[str] = (),
    max_playbooks: int = 2,
) -> str:
    """Format matched playbooks as a compact prompt block, or empty string if none match."""
    matched = match_playbooks(
        goal,
        active_window=active_window,
        current_url=current_url,
        open_windows=open_windows,
        max_playbooks=max_playbooks,
    )
    if not matched:
        return ""
    return "\n".join(pb.render() for pb in matched)
