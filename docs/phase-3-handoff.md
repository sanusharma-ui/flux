# FLUX Phase 3 | Browser interaction

21 December 2026. Working tree based on c5983005d92403930938eb4b6452a508e511a81f
on origin/clickAccuracy. Phase 1 and 2 are on that branch. Phase 3 is local.

## Scope and operation

- browser_bridge.py authorizes one loopback browser process and exact origin,
  requires a unique focused title match, and checks the page target, frame,
  loader and URL before evaluation in an isolated world. No first-tab fallback.
  Missing identity leaves UIA and OCR available for fresh desktop observation.
- grounding.py and observation.py bind the document to the frame. Live and
  Vision share executor.py, browser_actions.py and browser_form.js. Include
  the JS file alongside the Python module when distributing the source.
- browser_control inspect returns up to 40 controls and capability gaps.
  A single-use reference lasts 30 seconds. Focus, fill, select and activate
  re-resolve role, name and dialog and check visibility, enabled state and
  hit testing. Local configuration supplies exact field values and the
  approved activation label. Do not put credentials or payment data there.
- ai/live_session.py, ai/vision_engine.py and ai/outcomes.py separate delivery
  from field read-back and explicit registration confirmation. An activation
  reserves one attempt before sending. Inspect again to reconcile. A timeout
  keeps desktop mutations locked across both modes. A completed activation
  or user challenge locks that window and ends browser writes for that run.
  Resolve unknown outcomes manually before starting a new session. The lock
  is in memory and does not persist across restarts.

## Reproduce with disposable data

The integration test creates a temporary Chromium profile and a loopback HTTP
server, then closes the browser. It never attaches to a personal profile.

    $env:FLUX_TEST_BROWSER = "1"
    python -m pytest -q -p no:cacheprovider tests --tb=short
    node --test flux-ui/scripts/diagnostics.test.mjs
    npm.cmd --prefix flux-ui run typecheck
    git diff --check

For an isolated manual run, launch a dedicated test profile with
`--remote-debugging-port=0`. Before starting FLUX set process environment
variables FLUX_CDP_PORT and FLUX_CDP_SESSION from that profile's
DevToolsActivePort first line and final browser path component respectively.
Set FLUX_CDP_ORIGIN to the exact test origin including the port and no trailing
slash. These settings authorize observation. To enable actions also set
FLUX_CDP_ACTIONS to 1, FLUX_CDP_FIELDS to a JSON object such as
`{"Email":"demo@example.test","Language":"Hindi"}` and FLUX_CDP_ACTIVATE
to the exact button name. Use one registration per disposable session.
Never commit these settings. Close the test profile when done.

## Evidence and limits

195 Python tests and 30 subtests passed with browser testing enabled.
Three diagnostics tests, TypeScript and diff checks passed. One Google GenAI
dependency deprecation warning remains.

tests/test_browser_actions.py and tests/browser_form.html exercise same-title
tabs, reload, re-render, duplicate buttons, overlay, invalid fields, a delayed
response, account choice and user verification. The server checks one intended
POST with the approved values, no wrong-tab submission and no challenge POST.
The real browser runs headless. Foreground Windows state is simulated.
tests/test_vision_engine.py and tests/test_live_session.py use fake providers.
Interactive GUI, voice, model performance and external accounts remain untested.

State recognition uses English cues and native top-frame controls. Custom widgets
and subframes have limited coverage. Confirmation requires explicit same-document
success for the approved email. Navigation or weaker evidence may remain unknown.

## Rollback

Unset FLUX_CDP_ACTIONS for observation only. Remove the session and origin
and restart FLUX to disable the bridge. To revert code, isolate the Phase 3
files against c598300 and preserve unrelated edits. Phase 4 awaits authorization.

