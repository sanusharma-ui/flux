# FLUX Phase 2 | Shared screen observations

21 December 2026 · Local implementation and offline checks complete. Interactive checks pending.

Phase 1 was pushed and verified on origin/clickAccuracy at
04e3cb5979457b3d457fd5566ed5965c6da72e27 before these edits. Include the new
backend/os_control/observation.py and tests/test_observation.py in future delivery.

## Changes

- vision_engine.py and live_session.py now share observation.py. One image feeds
  optional OCR and annotations. Live retains its locks and publishes the reference
  after sending. Monitor events include observation, observation_rejected,
  target_probe and click_guard.
- screen.py and windows_input.py identify primary display and window geometry.
  browser_bridge.py checks optional CDP focus, URL and document time origin.
  Live still uses UIA for its numbered map. Without browser evidence, page
  changes retaining the same title can be invisible to Windows.
- ui_automation.py, grounding.py and executor.py preserve distinct roles, IDs
  and exposed dialog scope. Disabled targets are excluded. Exact ties need
  disambiguation. Custom overlays may lack dialog metadata.
- ocr_grounder.py maps a cropped foreground window back to desktop coordinates.
  Named recovery filters labels before the OCR list limit. No continuous
  full-page OCR was added to Live.

## Evidence

Four new regressions failed on the starting code. Final validation passed with
187 Python tests, 30 subtests, 3 diagnostics tests, TypeScript and diff checks.
One Google GenAI dependency deprecation warning remains.

    python -m pytest -q -p no:cacheprovider tests --tb=short
    node --test flux-ui/scripts/diagnostics.test.mjs
    npm.cmd --prefix flux-ui run typecheck
    git diff --check

Replays covered moved windows, duplicate labels, occlusion, changed automation IDs,
document reloads, mixed captures and simulated 100%, 125% and 150% geometry.
One native Windows OCR sample on a generated 1920 x 1080 image found Continue at
normalized (501, 480) in 1312 ms and (500, 480) in 941 ms with a crop. A single
sample cannot establish a speed or accuracy improvement.

## Pending checks

The session reported one monitor at 96 DPI and no foreground window. Repeat
interactive checks at all three scales in both modes on a disposable desktop.
Use a local form with duplicate labels and an overlay. Move the window before
press. Require zero unintended input and confirm a fresh valid target works.
No external account was created or system setting changed.

For rollback, isolate the Phase 2 diff against the checkpoint and preserve
Phase 1 input guards. Phase 3 browser actions remain outside this change.
