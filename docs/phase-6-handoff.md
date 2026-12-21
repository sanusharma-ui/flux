# FLUX Phase 6 | Learn from verified experience

21 December 2026 · Local implementation, migration fixtures, privacy audit, and retrieval comparison complete.

Based on `eec9105` on `origin/clickAccuracy` (Phases 1–5). Implemented across 4 reviewable commits.

## Scope and operation

- **Commit 1 (`48d95bc`) — Unified privacy scrubbing in diagnostics**: `backend/telemetry.py` and `flux-ui/electron/pdfReport.ts` redact synthetic email addresses, JWT/generic tokens (`tok_...`, `eyJ...`), inline password/passcode/OTP/PIN/CVV/token/secret assignments, and sensitive URL query parameters before trace emission and PDF report export.
- **Commit 2 (`bfe4002`) — Versioned SQLite migration, sanitized strategy store, ranking & user controls**: `backend/knowledge/memory.py` and `backend/knowledge/playbooks.py` introduce `SCHEMA_VERSION = 2` (`schema_meta` and `verified_strategies`). `migrate(dry_run=True|False)` copies existing v1 databases untouched to `<db_path>.v1.bak` before importing legacy `workflows` rows as `verified = 0, verified_successes = 0`. Strategies store canonical `goal_template`, origin/app-only `app_scope` (never private titles or query strings), `layout_scope`, `strategy_version`, sanitized `preconditions_json`, coordinate-free/badge-free `semantic_steps_json`, and `expected_result`. Only `verified=True` workflows increment `verified_successes`; `record_failure` and `retire_stale` retire unreliable/old hints; `list_strategies`, `set_strategy_disabled`, and `forget_strategy` give users full control; corrupt or unavailable databases degrade cleanly to zero hints without disabling verification.
- **Commit 3 (`23dae2b`) — Observation-verified retrieval & ephemeral user corrections**: `backend/ai/{vision_engine,gemini_vision,nvidia_vision}.py` and `backend/services/agent.py` verify every retrieved hint against live observation labels and dialog state before prompt injection, record only independently verified workflows, and pass user follow-up corrections as `ephemeral_correction` so they update the next decision without auto-creating permanent rules.
- **Commit 4 — Acceptance suite & handoff**: `tests/test_memory_phase6.py` verifies v1 -> v2 dry-run and backup-preserving migration, zero synthetic email/token/password/OTP leaks across SQLite DB bytes, reusable prompts, telemetry traces, and PDF HTML, stale-hint rejection with zero blind writes, ephemeral user corrections, corrupt-DB fallback, and a held-out retrieval comparison (hints enabled vs disabled).

## Reproduce offline

```powershell
python -m pytest -q -p no:cacheprovider tests/test_memory_phase6.py tests/test_telemetry.py tests/test_vision_engine.py --tb=short
node --test flux-ui/scripts/diagnostics.test.mjs
npm.cmd --prefix flux-ui run typecheck
git diff --check
```

## Evidence and limits

All new Phase 6 acceptance tests (`tests/test_memory_phase6.py`), telemetry tests (`tests/test_telemetry.py`), Vision/playbook tests (`tests/test_vision_engine.py`), Node diagnostics/PDF tests (`flux-ui/scripts/diagnostics.test.mjs`), and TypeScript typechecks passed.

The held-out retrieval comparison uses deterministic local fixtures and a mock planner; live multi-session provider telemetry comparison remains part of Phase 7 rollout evaluation.

## Rollback

Instantiate `EpisodicMemory(enabled=False)` to run with zero hints while keeping task verification active. Any migrated v1 database remains preserved untouched at `<db_path>.v1.bak` until the owner explicitly approves cleanup. To revert code, revert the four Phase 6 commits against `eec9105`.
