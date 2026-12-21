# FLUX Phase 5 | Plan, recover and resume

21 December 2026 · Local implementation and automated checks complete. Interactive multi-provider failover and Live session drill pending.

Based on `778de25989a18aab36fc470af7fcc54c62707460` on `origin/clickAccuracy` (Phases 1–4). Include `backend/control/` and `tests/test_recovery_phase5.py` in future delivery.

## Scope and operation

- `backend/control/task_state.py` implements the bounded `TaskState` machine (`observe`, `plan`, `execute`, `verify`, `recover`, `needs_user`, and terminal states `verified`, `unknown`, `failed`, `blocked`, `cancelled`). It names the expected completion check up front, tracks remaining step and time budgets, records sanitized progress, and keeps all records free of raw API keys, emails, OTPs, query strings, and inline secrets.
- `TaskState` classifies failures by cause (`missing_target`, `overlay`, `transient_wait`, `focus_lost`, and `repeated_failure`). A missing UIA target switches the next observation to `force_ocr=True`. Two identical failures on unchanged screen evidence block that strategy and fall back from automatic replanning to single-step guarded execution.
- `backend/os_control/safety.py` and `backend/runtime.py` coordinate desktop input through one revocable single-owner lease (`desktop`, `live`, `telegram:<user_id>`) with monotonic task generations. Emergency Stop and Pause advance the task generation immediately so delayed responses from cancelled threads fail `safety.check()` even after Resume clears the abort flag. Remote Telegram tasks are rejected cleanly whenever Live Mode owns desktop input.
- `backend/services/agent.py` and `backend/ai/{vision_engine,gemini_vision,nvidia_vision}.py` carry `TaskState` across provider failovers and `ask_user` follow-ups. If a provider times out after initiating a consequential activation or submit, the unresolved action stays locked on `TaskState` and blocks further mutations until read-only reconciliation (`browser_control inspect` or UI inspection) resolves it after observing fresh screen state.

## Reproduce offline

```powershell
python -m pytest -q -p no:cacheprovider tests/test_recovery_phase5.py tests/test_runtime.py tests/test_hybrid_brain.py tests/test_telegram.py tests/test_live_session.py --tb=short
git diff --check
```

## Evidence and limits

`tests/test_recovery_phase5.py`, `test_runtime.py`, `test_hybrid_brain.py`, `test_telegram.py`, and `test_live_session.py` passed. Covered scenarios: provider timeout after submit with failover reconciliation (1 submission, 0 duplicate clicks, truthful verified terminal state), late model response after Stop + Resume (0 late desktop input), remote Telegram command while Live Mode owns input (rejected cleanly without running `agent.handle`), automatic OCR recovery on a missing UIA target without prompting the user, and loop fallback after two identical failures on unchanged evidence.

Tests used mocked providers and local Qt/stdio fixtures. Interactive failover under live network latency and simultaneous voice + Telegram sessions remain pending manual checks.

## Rollback

To disable multi-step replanning at runtime, instantiate `TaskState` with `replanning_enabled=False` for single-step guarded execution while keeping generation checks and reconciliation locks active. To revert code, remove `backend/control/` and `tests/test_recovery_phase5.py` and revert the Phase 5 hunks in `safety.py`, `runtime.py`, `agent.py`, and `backend/ai/`.
