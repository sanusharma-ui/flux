# FLUX Windows Settings Engine

Self-contained Python package for catalog discovery, typed inspection and official Windows Settings handoffs. Copy this directory as a unit. No FLUX imports, external libraries, commands, arbitrary registry access or system service are needed. Use standard desktop CPython 3.10+ with SQLite. Offline verification used 3.12.

## Minimal integration

```python
from backend.windows_settings_engine import WindowsSettingsEngine

engine = WindowsSettingsEngine()
matches = engine.execute({"operation": "search", "query": "awaz badhao", "limit": 3})
details = engine.execute({"operation": "explain", "setting": "master_volume"})
current = engine.execute({"operation": "read", "setting": "apps_theme"})
```

To open a page after selecting a reviewed ID, send the following through the same dispatcher.

```python
result = engine.execute({"operation": "open_page", "setting": "sound"})
```

Navigation success means dispatched only. If the route is manual, return the subpath to the user. Check the route kind even when a URI exists. No arbitrary URI input is accepted. A search suggestion is never action authorization. Only exact lower-case IDs and exact typed value strings are accepted for actions.

## Interface and intentional changes

- Export only `execute(dict)` to the planner. Use one engine per authenticated desktop task. Cap the serialized request before parsing. Reject duplicate JSON keys in the host. Never pass planner data into constructors, callbacks, a journal path or policy objects.
- Operations are `categories`, `search`, `explain`, `open_page`, `read`, `apply`, `restore`. Search accepts a query up to 256 characters, a category up to 80, and an integer limit from 1 to 25. The direct `search` helper raises ValueError for invalid arguments. The JSON dispatcher returns a structured reason.
- `confirmed` and additional fields are rejected. `safe_read` permits inspection only. `restricted_handoff` permits metadata and passive official page navigation with no control interaction. `sensitive_confirm` needs a trusted host approval for a real change, including restore. Opening a page never grants authority to change the setting.
- `supports_direct_api` denotes a schema. Check `supports_read`, `write_backend_available` and `supports_restore` for provider capabilities. Windows uses eight fixed read paths with policy vetoes. Successful reading verifies only the named source. `ui_verified` is false. `reduce_animations=on` means animation is enabled.
- Native writes are disabled. There is no write-enabling environment variable. A real change returns `ownership_unavailable` or a more specific read or policy error. A verified no-op can succeed without creating ownership. Native `restore` has no live lease. `WindowsRegistryProvider(write_enabled=True)` fails deliberately.
- `SettingsSafetyPolicy` passed as an extra policy is a veto only. A custom policy returning a challenge is treated as a veto. Leave it unset for the mandatory built-in checks alone. An injected launcher is trusted code for tests. Do not expose its configuration.
- `ApprovalRequest` binds session, operation, setting, current state, target and revision. Only the trusted host may construct `Approval` after an actual user decision on that exact request. Do not connect an automated approval callback. This package does not authenticate a human. See the report's host contract.
- `RecoveryJournal` is optional. Pass a host-owned private local database path if using the conditional provider. It records review hints only, never grants authority on restart, and stores no clipboard text. One-shot engine instances cannot resume another instance's lease.
- Unidentified builds and non-Windows hosts can still search and explain. The build-aware route is blank there. The full static catalog remains available to trusted Python code. Target release families are listed in `routes.py`. Build numbers are routing hints, not hardware detection.

## Offline example

```python
from backend.windows_settings_engine import FakeSettingsProvider, WindowsSettingsEngine

fake = FakeSettingsProvider(propagation_reads=1)
engine = WindowsSettingsEngine(fake, open_uri_fn=lambda uri: None)
applied = engine.execute({"operation": "apply", "setting": "apps_theme", "value": "dark"})
assert applied["verified"] and applied["source"] == "simulation"
fake.simulate_user_change("apps_theme", "light")
fake.simulate_user_change("apps_theme", "dark")
result = engine.execute({"operation": "restore", "setting": "apps_theme"})
assert result["reason"] == "user_modified" and fake.read("apps_theme") == "dark"
```

Never install the fake as the desktop provider. The fake has a single lock around every writer and a monotonic revision. Windows registry values do not supply that guarantee. A third-party provider must implement snapshot and a genuine conditional commit with policy and ownership validation. A sequential read followed by a write is insufficient.
