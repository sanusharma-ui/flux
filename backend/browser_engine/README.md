# FLUX Browser Engine (`backend/browser_engine`)

Self-contained multi-browser perception & safe action module. It has **zero internal dependencies** on `backend.os_control`, `backend.ai`, or `backend.services` (only Python stdlib + `requests`), so the entire folder can be shared or reused independently.

## Architecture

- `models.py` — Typed data contracts (`BrowserDescriptor`, `BrowserTarget`, `PageControl`, `PageMap`, `BrowserSafetyError`).
- `browsers.py` — Multi-browser registry & discovery (`chrome`, `edge`, `brave`, `vivaldi`, `opera`, `chromium`, plus `firefox` detection) and `DevToolsActivePort` scanning.
  - Note: All Chromium-family browsers share the same CDP protocol; Firefox does not support Chrome CDP and uses Normal Mode UIA region grounding.
- `normal_sensor.py` — Current Normal-Mode region enrichment helper over legacy UIA + OCR dicts.
- `normal_v2.py` — Next-gen physical-coordinate Normal-Mode `PageMap` builder (`Capture`, `build_normal`, `resolve`) with multi-monitor LTRB support, strict scope/modal gating, sensitive/password masking, OCR fusion, and readiness/gap reporting.
- `structural.py` — Pure perception hints (`propose_band`, `Sample`, `settled`, `surface`) for group-level layout bands, SPA settling, and surface classification (never grants action rights or login confirmation).
- `guardrails.py` — Defensive CDP containment primitives (`verify_policy`, `frame_identity`, `remaining`, `metadata`, `Binding`, `OneShot`) with `trust_env=False`, HTTP 200-only bounded reads, and strict HTTPS origin gating.
- `dom_semantics.js` — Standalone WAI-ARIA role/tri-state helper expression.
- `cdp_client.py` — Low-level localhost HTTP (`/json/*`) and WebSocket isolated-world CDP evaluation (`cdp_ws_eval`).
- `dom_pagemap.js` — Universal in-page DOM/landmark extractor (`modal`, `nav`, `header`, `aside`, `form`, `main`, `footer`), interactive roles, `aria-expanded` / `selected` / `current` / `checked` states, visible headings, and scroll state.
- `browser_bridge.py` — `BrowserCdpBridge` facade exposing `inspect_active_tab()` and `inspect_pagemap()`.
- `browser_actions.py` + `browser_form.js` — Guarded, opt-in in-page form inspection & activation (`FLUX_CDP_SESSION`, `FLUX_CDP_ORIGIN`, `FLUX_CDP_ACTIONS=1`).

## Modes

- **Universal Read-Only PageMap (`FLUX_CDP_READONLY=1`)**: Inspects the focused Chromium tab across any origin without mutating the page.
- **Strict Authorized Form Mode (`FLUX_CDP_SESSION` + `FLUX_CDP_ORIGIN`)**: Locks CDP to one authorized browser process and origin, with mutations gated behind `FLUX_CDP_ACTIONS=1`.
