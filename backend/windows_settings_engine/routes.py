"""Build-aware destination hints. A listed page is not a guarantee of activation."""
from dataclasses import dataclass
from .catalog import ENTRIES

# Closed set of release families, not Insider build ranges.
BUILDS = (17763, 18362, 18363, 19041, 19042, 19043, 19044, 19045,
          22000, 22621, 22631, 26100, 26200)


@dataclass(frozen=True)
class Route:
    uri: str
    path: str
    kind: str
    note: str = ""


_PARENTS = frozenset("""
brightness display_scale multiple_displays hdr default_audio_input default_audio_output
master_volume app_notifications energy_saver battery_usage temporary_files studio_effects
dns_https metered_connection network_reset background_apps dynamic_lock region_format
game_gpu game_focus voice_access recall ai_privacy core_isolation defender firewall sudo
apps_theme system_theme transparency_effects clipboard_history data_usage
""".split())
_CONDITIONAL = frozenset("""
screen_rotation graphics graphics_defaults night_light projecting bluetooth wifi
ethernet touchpad touch pen mobile_hotspot airplane_mode usb cameras cellular
sound_devices audio_output_properties audio_input_properties remote_desktop
energy_recommendations presence_sensing hearing_devices eye_control dynamic_lighting
device_encryption update_restart optional_updates kiosk activity_history hdr
""".split())
_RELATED = frozenset("focus_sessions uac bitlocker reduce_animations family".split())
_WIN10 = {
    "bluetooth": "Devices > Bluetooth & other devices",
    "connected_devices": "Devices > Bluetooth & other devices",
    "delivery_activity": "Update & Security > Delivery Optimization > Activity monitor",
    "delivery_limits": "Update & Security > Delivery Optimization > Advanced options",
    "kiosk": "Accounts > Family & other users > Kiosk",
    "search_permissions": "Search > Permissions & History",
    "a11y_mouse_pointer": "Ease of Access > Cursor & pointer",
    "advanced_keyboard": "Devices > Typing > Advanced keyboard settings",
    "focus_dnd": "System > Focus assist",
    "app_volume": "System > Sound > App volume and device preferences",
    "sound_devices": "System > Sound > Manage sound devices",
    "audio_input_properties": "System > Sound > Input > Device properties",
    "audio_output_properties": "System > Sound > Output > Device properties",
    "advanced_display": "System > Display > Advanced display settings",
    "power_sleep": "System > Power & sleep", "battery_saver": "System > Battery",
    "battery_usage": "System > Battery > Battery usage",
    "activation": "Update & Security > Activation",
    "troubleshoot": "Update & Security > Troubleshoot",
    "recovery": "Update & Security > Recovery",
    "developers": "Update & Security > For developers",
    "find_my_device": "Update & Security > Find my device",
    "windows_security": "Update & Security > Windows Security",
    "game_focus": "System > Focus assist > Automatic rules",
    "advanced_network": "Network & Internet > Status",
    "network_reset": "Network & Internet > Status > Network reset",
    "installed_apps": "Apps > Apps & features",
    "optional_features": "Apps > Apps & features > Optional features",
    "background_apps": "Privacy > Background apps",
    "other_users": "Accounts > Family & other users",
    "family": "Accounts > Family & other users",
    "windows_backup": "Accounts > Sync your settings",
    "typing": "Devices > Typing",
    "a11y_visual_effects": "Ease of Access > Display > Show animations",
    "reduce_animations": "Ease of Access > Display (related controls only)",
    "a11y_text_size": "Ease of Access > Display > Make text bigger",
    "a11y_contrast": "Ease of Access > High contrast",
    "show_hidden_files": "File Explorer > View > Hidden items",
    "show_file_extensions": "File Explorer > View > File name extensions",
    "explorer_options": "File Explorer > View > Options > View",
    "device_encryption": "Update & Security > Device encryption",
    "bitlocker": "Update & Security > Device encryption (related only)",
    "region_format": "Time & Language > Region",
    "language_region": "Time & Language > Language or Region",
    "active_hours": "Update & Security > Windows Update > Change active hours",
    "optional_updates": "Update & Security > Windows Update > View optional updates",
    "delivery_optimization": "Update & Security > Delivery Optimization",
    "storage_sense": "System > Storage > Configure Storage Sense",
    "app_notifications": "System > Notifications & actions > Apps",
    "notifications": "System > Notifications & actions",
}
# Conservative parent choices where exact page landing is not established.
_OLD_LINK = {
    "advanced_display": "display-advanced", "focus_dnd": "quiethours",
    "game_focus": "quiethours", "battery_saver": "batterysaver",
    "battery_usage": "batterysaver-usagedetails", "background_apps": "privacy-backgroundapps",
    "region_format": "regionformatting",
}
_OLD_PARENT = {
    "advanced_network": "network-status", "network_reset": "network-status",
    "audio_input_properties": "sound", "audio_output_properties": "sound",
    "a11y_visual_effects": "easeofaccess-display", "reduce_animations": "easeofaccess-display",
    "sound_devices": "sound", "storage_sense": "storagesense",
}
_ALT = frozenset("ms-settings:" + v for v in (*_OLD_LINK.values(), *_OLD_PARENT.values()))
ALLOWED_URIS = _ALT | frozenset(e.ms_settings_uri for e in ENTRIES if e.ms_settings_uri)


def resolve(entry, build):
    k, path, uri = entry.id, entry.sub_path, entry.ms_settings_uri
    if type(build) is not int or build not in BUILDS:
        return Route("", path, "unknown_build", "Offline discovery only. Path is a general hint.")
    if build < entry.min_os_build:
        return Route("", "", "unavailable", "Below the review floor. No equivalent is assumed.")
    kind = "parent" if k in _PARENTS else "listed"
    note = "Check hardware, SKU, policy and servicing." if k in _CONDITIONAL else ""
    if build < 22000:
        path = _WIN10.get(k, path.replace("Accessibility >", "Ease of Access >")
                          .replace("Bluetooth & devices", "Devices")
                          .replace("Privacy & security > Windows Security", "Update & Security > Windows Security")
                          .replace("Privacy & security", "Privacy")
                          .replace("Windows Update", "Update & Security > Windows Update"))
        if k in _OLD_LINK:
            uri, kind = "ms-settings:" + _OLD_LINK[k], "listed"
        if k in _OLD_PARENT:
            uri, kind = "ms-settings:" + _OLD_PARENT[k], "parent"
        if k == "apps_theme" and build == 17763:
            path = "Personalization > Colors > Choose your default app mode"
        if k in {"battery_usage", "battery_saver"}:
            note = "Requires a battery."
        if k in {"core_isolation", "defender", "firewall", "uac"}:
            path = "Update & Security > Windows Security" + path.partition("Windows Security")[2]
    else:
        if k == "advanced_display":
            kind, note = "parent", "Use Display. display-advanced lands on Display on Windows 11."
        if k == "battery_saver" and build < 26100:
            path = "System > Power & battery > Battery saver"
            note = "Requires a battery."
        if k == "developers" and build < 26200:
            path = "System > For developers"
            if build <= 22621:
                path = "Privacy & security > For developers (or System after the 2023 move)"
        if k == "sudo" and build == 26100:
            path = "System > For developers > Sudo"
        if k == "optional_features":
            path = "System > Optional features (or Apps on earlier layouts)"
        if k in {"energy_recommendations", "presence_sensing", "dynamic_lighting"} and build == 22621:
            uri = "ms-settings:personalization" if k == "dynamic_lighting" else "ms-settings:powersleep"
            kind, note = "parent", "Servicing-dependent. Do not infer feature presence from 22621."
        if k == "focus_dnd" and build == 22000:
            uri, path = "ms-settings:quiethours", "System > Focus assist"
        if k == "game_focus" and build == 22000:
            uri, path = "ms-settings:quiethours", "System > Focus assist > Automatic rules"
        if k == "data_usage":
            path = "Network & internet > Advanced network settings or connection > Data usage"
    if k == "developers" and build == 26200:
        path = "System > Advanced > For developers"
        note = "Advanced replaces the old layout. Check landing manually."
    if k in _RELATED:
        kind = "related"
    if k == "data_usage":
        note = "network-datausage is unlisted. Use network overview."
    if k in {"recall", "ai_privacy"}:
        note = "General privacy entry only. Verify feature rollout, device and organizational policy."
    if k == "family" and build >= 22000:
        note = "Manually select Family in Accounts if separate."
    if not uri:
        return Route("", path, "manual", "No Settings URI. Follow the File Explorer path.")
    return Route(uri, path, kind, note)
