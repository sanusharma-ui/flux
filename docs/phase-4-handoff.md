# FLUX Phase 4 | Windows and desktop app settings

21 December 2026 · Local implementation and deterministic checks complete. Interactive Windows test-account validation pending.

Based on `778de25989a18aab36fc470af7fcc54c62707460` on `origin/clickAccuracy` (Phases 1–3). Include `backend/os_control/settings/` and `tests/test_settings_phase4.py` in future delivery.

## Scope and operation

- `backend/os_control/settings/catalog.py` defines a typed capability catalog (`SettingCapability`, `SettingsController`, `WindowsPersonalizeProvider`, and `FakeSettingProvider`). It exposes no unrestricted command runner. The initial Windows capability covers `apps_theme` (`dark` / `light` in scope `windows_apps`) on Windows 10 build 17763+ and Windows 11 via typed `winreg` access to `HKCU\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize`.
- `SettingsController` reads the current state before acting. If the requested state already matches, it returns `verified` with zero writes and records no ownership lease. Otherwise it records the prior value, writes once, polls bounded read-back for delayed propagation, and disables the capability automatically if read-back mismatches or turns corrupt.
- `restore` reverts only changes owned by the current controller whose prior value remains valid and whose current value still matches the applied state, preserving any user modification made during the task.
- `backend/os_control/settings/uia_settings.py`, `ui_automation.py`, and `grounding.py` surface non-sensitive UIA control states (`on`, `off`, `indeterminate`, `selected`, `unselected`) for toggles and selection items without reading password or free-text fields. `UiaSettingAdapter` navigates moved menus by intent, skips redundant toggles, detects disabled or policy-managed controls as `needs_user` handoffs, handles delayed UIA read-back, and supports verified restoration in desktop apps.
- `windows_input.py` adds static `ms-settings:` deep-link aliases (`personalization`, `color settings`, `display settings`, `bluetooth settings`, `sound settings`), `playbooks.py` retains the Windows Settings playbook as a scope-and-readback hint, and `outcomes.py` / `vision_engine.py` / `live_session.py` certify setting goals only on matching scope read-back.

## Reproduce offline and opt-in manual run

```powershell
python -m pytest -q -p no:cacheprovider tests/test_settings_phase4.py --tb=short
git diff --check
```

To expose `setting_control` to the model in an isolated Windows test account:
- Set `FLUX_SETTINGS_ADAPTER=1` for read-only inspection and ambiguous-scope handoffs.
- Also set `FLUX_SETTINGS_WRITE=1` to permit `apps_theme` writes and restoration.
- Set `FLUX_DISABLE_SETTINGS=apps_theme` to disable a specific capability at runtime without code changes.

## Evidence and limits

`tests/test_settings_phase4.py` (9 acceptance tests) plus `test_grounding.py`, `test_vision_engine.py`, and `test_os_control.py` (75 tests total) passed. Covered scenarios: already-correct no-op, single-write change + independent restoration, user-change preservation during restore, delayed read-back propagation, read-back mismatch auto-disable, access denied, Group Policy block, ambiguous scope handoff, moved menu + delayed UIA read-back in a sample desktop app, and Vision goal verification.

Real Windows registry writes were intentionally kept disabled during automated tests so the host desktop preference remained untouched. Interactive validation on an isolated Windows test account (toggling Personalization -> Colors and a third-party desktop app) remains pending.

## Rollback

Unset `FLUX_SETTINGS_WRITE` and `FLUX_SETTINGS_ADAPTER` (or set `FLUX_DISABLE_SETTINGS=apps_theme`) to disable setting writes immediately. To revert code, remove `backend/os_control/settings/` and `tests/test_settings_phase4.py` and revert the Phase 4 hunks against `778de25`.
