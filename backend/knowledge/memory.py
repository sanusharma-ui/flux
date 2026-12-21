"""Local SQLite Verified Experience Memory: privacy-safe, observation-checked strategy retrieval."""

from __future__ import annotations

from contextlib import closing
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence
from urllib.parse import urlparse

from backend.knowledge.playbooks import canonical_app_scope
from backend.telemetry import redact_secrets, trace


SCHEMA_VERSION = 2

_TOKEN_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)
_STOPWORDS = frozenset({
    "the", "a", "an", "to", "in", "on", "at", "for", "of", "and", "or", "my", "me", "please", "pls",
    "karo", "kar", "do", "de", "ko", "ke", "ki", "ka", "se", "aur", "mera", "meri", "mere", "hai",
})
_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_BADGE_ID_RE = re.compile(r"\[\d+\]\s*")
_COORDS_RE = re.compile(r"(?:\s*(?:at|@|->\s*px)\s*\(\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*\))+", re.IGNORECASE)
_DIGITS_RE = re.compile(r"\b\d{4,}\b")
_TYPED_STEP_RE = re.compile(r"\b(?:typed\s+\d+\s+chars?|type_text|type_into_id)\b.*", re.IGNORECASE)
_QUOTED_SECRET_VALUE_RE = re.compile(
    r"(?i)\b(email|password|passwd|pwd|otp|pin|token|secret|code|passcode)\s*(?:is|[:=])?\s*['\"]?[^\s'\"]+['\"]?"
)


def _default_db_path() -> Path:
    return Path.home() / ".flux" / "episodic_memory.sqlite3"


def _strip_url_to_origin(match: re.Match[str]) -> str:
    raw = match.group(0).rstrip(".,);]")
    try:
        parsed = urlparse(raw)
        if parsed.scheme in {"http", "https"} and parsed.hostname:
            port = f":{parsed.port}" if parsed.port else ""
            return f"{parsed.scheme.lower()}://{parsed.hostname.lower()}{port}"
    except ValueError:
        pass
    return "<origin>"


def _sanitize_text(text: str, *, max_len: int = 160) -> str:
    clean = redact_secrets(str(text or ""))
    clean = _QUOTED_SECRET_VALUE_RE.sub(r"\1 <redacted>", clean)
    clean = _URL_RE.sub(_strip_url_to_origin, clean)
    clean = _DIGITS_RE.sub("<num>", clean)
    clean = " ".join(clean.split())
    return clean[:max_len]


def _normalize_goal(text: str) -> str:
    clean = _sanitize_text(text, max_len=240)
    # Remove redaction placeholders before forming canonical intent tokens
    clean = re.sub(r"\[redacted(?:_email)?\]|<redacted>|<num>|<origin>", " ", clean, flags=re.IGNORECASE)
    tokens = [
        t.lower()
        for t in _TOKEN_RE.findall(clean)
        if t.lower() not in _STOPWORDS and not t.isdigit()
    ]
    return " ".join(tokens[:24])


def _scrub_step(step: str) -> str:
    raw = " ".join(str(step or "").split())
    if not raw or "FAILED" in raw:
        return ""
    if _TYPED_STEP_RE.search(raw):
        return "enter_text_into_verified_field"
    clean = _sanitize_text(raw, max_len=180)
    clean = _BADGE_ID_RE.sub("", clean)
    clean = _COORDS_RE.sub("", clean)
    clean = re.sub(r"\s+", " ", clean).strip(" ,;-")
    return clean[:160]


def _sanitize_preconditions(preconditions: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(preconditions, dict):
        return {}
    out: Dict[str, Any] = {}
    labels = preconditions.get("required_labels")
    if isinstance(labels, (list, tuple, set)):
        clean_labels = []
        for lbl in list(labels)[:12]:
            s = _sanitize_text(str(lbl or ""), max_len=64)
            if s and "[REDACTED" not in s and "<redacted>" not in s:
                clean_labels.append(s)
        if clean_labels:
            out["required_labels"] = clean_labels
    if isinstance(preconditions.get("dialog_visible"), bool):
        out["dialog_visible"] = preconditions["dialog_visible"]
    return out


class EpisodicMemory:
    """Stores and retrieves verified, privacy-sanitized UI strategies locally in SQLite."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        *,
        enabled: bool = True,
        auto_migrate: bool = True,
    ):
        self.db_path = Path(db_path) if db_path is not None else _default_db_path()
        self.enabled = bool(enabled)
        self._degraded = False
        if self.enabled and auto_migrate:
            try:
                self.migrate(dry_run=False)
            except Exception as exc:
                self._degraded = True
                trace("OS", "memory_fallback", f"Memory unavailable; running without hints ({exc})", level="warn")

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=2.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _detect_version(self, conn: sqlite3.Connection) -> int:
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "schema_meta" in tables:
            row = conn.execute("SELECT MAX(version) AS v FROM schema_meta").fetchone()
            if row and row["v"] is not None:
                return int(row["v"])
        if "verified_strategies" in tables:
            return SCHEMA_VERSION
        if "workflows" in tables:
            return 1
        return 0

    def migrate(self, *, dry_run: bool = False) -> Dict[str, Any]:
        """Versioned v1 -> v2 migration with dry-run support and untouched backup preservation."""
        backup_path = self.db_path.with_suffix(self.db_path.suffix + ".v1.bak")
        if dry_run:
            if not self.db_path.exists():
                return {
                    "ok": True,
                    "dry_run": True,
                    "version_from": 0,
                    "version_to": SCHEMA_VERSION,
                    "legacy_rows": 0,
                    "would_migrate_unverified": 0,
                    "backup_path": str(backup_path),
                }
            with closing(sqlite3.connect(str(self.db_path), timeout=2.0)) as conn:
                conn.row_factory = sqlite3.Row
                ver = self._detect_version(conn)
                legacy_rows = 0
                if ver == 1:
                    legacy_rows = int(conn.execute("SELECT COUNT(*) AS c FROM workflows").fetchone()["c"])
                return {
                    "ok": True,
                    "dry_run": True,
                    "version_from": ver,
                    "version_to": SCHEMA_VERSION,
                    "legacy_rows": legacy_rows,
                    "would_migrate_unverified": legacy_rows if ver == 1 else 0,
                    "backup_path": str(backup_path),
                }

        existed_before = self.db_path.exists()
        legacy_version = 0
        if existed_before:
            with closing(sqlite3.connect(str(self.db_path), timeout=2.0)) as check_conn:
                check_conn.row_factory = sqlite3.Row
                legacy_version = self._detect_version(check_conn)
            if legacy_version == 1 and not backup_path.exists():
                shutil.copy2(self.db_path, backup_path)

        migrated_count = 0
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("CREATE TABLE IF NOT EXISTS schema_meta (version INTEGER PRIMARY KEY)")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS verified_strategies (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        goal_template TEXT NOT NULL,
                        app_scope TEXT NOT NULL,
                        layout_scope TEXT NOT NULL DEFAULT 'default',
                        strategy_version INTEGER NOT NULL DEFAULT 2,
                        preconditions_json TEXT NOT NULL DEFAULT '{}',
                        semantic_steps_json TEXT NOT NULL,
                        expected_result TEXT NOT NULL DEFAULT '',
                        verified INTEGER NOT NULL DEFAULT 0,
                        verified_successes INTEGER NOT NULL DEFAULT 0,
                        failure_count INTEGER NOT NULL DEFAULT 0,
                        disabled INTEGER NOT NULL DEFAULT 0,
                        retired INTEGER NOT NULL DEFAULT 0,
                        updated_at REAL NOT NULL,
                        UNIQUE(goal_template, app_scope, layout_scope, strategy_version)
                    )
                    """
                )
                if legacy_version == 1:
                    legacy_rows = conn.execute(
                        "SELECT goal_norm, goal_sample, app_context, steps_json, updated_at FROM workflows"
                    ).fetchall()
                    for row in legacy_rows:
                        goal_tpl = _normalize_goal(str(row["goal_norm"] or row["goal_sample"] or ""))
                        if not goal_tpl:
                            continue
                        app_scope = canonical_app_scope(str(row["app_context"] or ""))
                        try:
                            raw_steps = json.loads(row["steps_json"])
                        except Exception:
                            raw_steps = []
                        clean_steps = [
                            s for s in (_scrub_step(x) for x in (raw_steps if isinstance(raw_steps, list) else [])) if s
                        ]
                        if not clean_steps:
                            continue
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO verified_strategies (
                                goal_template, app_scope, layout_scope, strategy_version,
                                preconditions_json, semantic_steps_json, expected_result,
                                verified, verified_successes, failure_count, disabled, retired, updated_at
                            ) VALUES (?, ?, 'default', 1, '{}', ?, 'unverified_legacy', 0, 0, 0, 0, 0, ?)
                            """,
                            (
                                goal_tpl,
                                app_scope,
                                json.dumps(clean_steps[:12], ensure_ascii=False),
                                float(row["updated_at"] or time.time()),
                            ),
                        )
                        migrated_count += 1
                conn.execute("INSERT OR REPLACE INTO schema_meta (version) VALUES (?)", (SCHEMA_VERSION,))
        self._degraded = False
        return {
            "ok": True,
            "dry_run": False,
            "version_from": legacy_version,
            "version_to": SCHEMA_VERSION,
            "migrated_unverified": migrated_count,
            "backup_created": bool(legacy_version == 1 and backup_path.exists()),
            "backup_path": str(backup_path) if backup_path.exists() else "",
        }

    def record_success(
        self,
        goal: str,
        *,
        app_context: str = "",
        current_url: str = "",
        layout_scope: str = "default",
        preconditions: Optional[Dict[str, Any]] = None,
        steps: Sequence[str] = (),
        expected_result: str = "",
        verified: bool = True,
        strategy_version: int = SCHEMA_VERSION,
    ) -> bool:
        """Persist a verified, sanitized semantic strategy. Unverified runs never increment success counts."""
        if not self.enabled or self._degraded or not verified:
            return False
        goal_tpl = _normalize_goal(goal)
        cleaned_steps = [s for s in (_scrub_step(item) for item in steps) if s]
        if not goal_tpl or not cleaned_steps:
            return False

        app_scope = canonical_app_scope(app_context, current_url)
        layout = _sanitize_text(layout_scope or "default", max_len=32).lower() or "default"
        pre_json = json.dumps(_sanitize_preconditions(preconditions), ensure_ascii=False)
        steps_json = json.dumps(cleaned_steps[:12], ensure_ascii=False)
        exp_res = _sanitize_text(expected_result or cleaned_steps[-1], max_len=64)
        now = time.time()
        try:
            with closing(self._connect()) as conn:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO verified_strategies (
                            goal_template, app_scope, layout_scope, strategy_version,
                            preconditions_json, semantic_steps_json, expected_result,
                            verified, verified_successes, failure_count, disabled, retired, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1, 0, 0, 0, ?)
                        ON CONFLICT(goal_template, app_scope, layout_scope, strategy_version) DO UPDATE SET
                            preconditions_json = excluded.preconditions_json,
                            semantic_steps_json = excluded.semantic_steps_json,
                            expected_result = excluded.expected_result,
                            verified = 1,
                            verified_successes = verified_strategies.verified_successes + 1,
                            retired = 0,
                            updated_at = excluded.updated_at
                        """,
                        (goal_tpl, app_scope, layout, int(strategy_version), pre_json, steps_json, exp_res, now),
                    )
            return True
        except Exception:
            return False

    def record_failure(
        self,
        strategy_id: Optional[int] = None,
        *,
        goal: str = "",
        app_context: str = "",
        current_url: str = "",
        layout_scope: str = "default",
        retire_threshold: int = 3,
    ) -> bool:
        """Increment failure count for a strategy and retire it if failures exceed reliability threshold."""
        if not self.enabled or self._degraded:
            return False
        now = time.time()
        try:
            with closing(self._connect()) as conn:
                with conn:
                    if strategy_id is not None:
                        conn.execute(
                            """
                            UPDATE verified_strategies
                            SET failure_count = failure_count + 1,
                                retired = CASE
                                    WHEN (failure_count + 1) >= ? AND (failure_count + 1) > verified_successes THEN 1
                                    ELSE retired
                                END,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (max(1, int(retire_threshold)), now, int(strategy_id)),
                        )
                    else:
                        goal_tpl = _normalize_goal(goal)
                        if not goal_tpl:
                            return False
                        app_scope = canonical_app_scope(app_context, current_url)
                        layout = _sanitize_text(layout_scope or "default", max_len=32).lower() or "default"
                        conn.execute(
                            """
                            UPDATE verified_strategies
                            SET failure_count = failure_count + 1,
                                retired = CASE
                                    WHEN (failure_count + 1) >= ? AND (failure_count + 1) > verified_successes THEN 1
                                    ELSE retired
                                END,
                                updated_at = ?
                            WHERE goal_template = ? AND app_scope = ? AND layout_scope = ?
                            """,
                            (max(1, int(retire_threshold)), now, goal_tpl, app_scope, layout),
                        )
            return True
        except Exception:
            return False

    def retire_stale(self, *, max_age_days: float = 60.0, max_failures: int = 3) -> int:
        """Retire strategies that are too old or have accumulated too many failures."""
        if not self.enabled or self._degraded:
            return 0
        cutoff = time.time() - max(0.0, float(max_age_days)) * 86400.0
        try:
            with closing(self._connect()) as conn:
                with conn:
                    cur = conn.execute(
                        """
                        UPDATE verified_strategies
                        SET retired = 1
                        WHERE retired = 0 AND (updated_at < ? OR (failure_count >= ? AND failure_count > verified_successes))
                        """,
                        (cutoff, max(1, int(max_failures)),),
                    )
                    return int(cur.rowcount or 0)
        except Exception:
            return 0

    def list_strategies(
        self,
        *,
        include_unverified: bool = True,
        include_disabled: bool = True,
        include_retired: bool = True,
    ) -> List[Dict[str, Any]]:
        """Allow users to inspect stored strategies and their verification/retirement status."""
        if not self.enabled or self._degraded:
            return []
        clauses = []
        if not include_unverified:
            clauses.append("verified = 1")
        if not include_disabled:
            clauses.append("disabled = 0")
        if not include_retired:
            clauses.append("retired = 0")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    f"SELECT * FROM verified_strategies {where} ORDER BY updated_at DESC LIMIT 200"
                ).fetchall()
        except Exception:
            return []

        out: List[Dict[str, Any]] = []
        for row in rows:
            try:
                steps = json.loads(row["semantic_steps_json"])
            except Exception:
                steps = []
            try:
                pre = json.loads(row["preconditions_json"])
            except Exception:
                pre = {}
            out.append({
                "id": int(row["id"]),
                "goal_template": str(row["goal_template"]),
                "app_scope": str(row["app_scope"]),
                "layout_scope": str(row["layout_scope"]),
                "strategy_version": int(row["strategy_version"]),
                "preconditions": pre if isinstance(pre, dict) else {},
                "steps": steps if isinstance(steps, list) else [],
                "expected_result": str(row["expected_result"]),
                "verified": bool(row["verified"]),
                "verified_successes": int(row["verified_successes"]),
                "failure_count": int(row["failure_count"]),
                "disabled": bool(row["disabled"]),
                "retired": bool(row["retired"]),
                "updated_at": float(row["updated_at"]),
            })
        return out

    def set_strategy_disabled(self, strategy_id: int, disabled: bool = True) -> bool:
        """Enable or disable a specific strategy by ID."""
        if not self.enabled or self._degraded:
            return False
        try:
            with closing(self._connect()) as conn:
                with conn:
                    cur = conn.execute(
                        "UPDATE verified_strategies SET disabled = ? WHERE id = ?",
                        (1 if disabled else 0, int(strategy_id)),
                    )
                    return int(cur.rowcount or 0) > 0
        except Exception:
            return False

    def forget_strategy(self, strategy_id: int) -> bool:
        """Permanently delete a stored strategy by ID."""
        if not self.enabled or self._degraded:
            return False
        try:
            with closing(self._connect()) as conn:
                with conn:
                    cur = conn.execute("DELETE FROM verified_strategies WHERE id = ?", (int(strategy_id),))
                    return int(cur.rowcount or 0) > 0
        except Exception:
            return False

    @staticmethod
    def _matches_observation(
        preconditions: Dict[str, Any],
        observation_labels: Optional[Iterable[str]],
        dialog_visible: bool,
    ) -> bool:
        if preconditions.get("dialog_visible") is False and dialog_visible:
            return False
        required = preconditions.get("required_labels")
        if observation_labels is not None and isinstance(required, list) and required:
            live = {" ".join(str(lbl or "").casefold().split()) for lbl in observation_labels if str(lbl or "").strip()}
            req_norm = [" ".join(str(r or "").casefold().split()) for r in required if str(r or "").strip()]
            if req_norm and not any(r in live for r in req_norm):
                return False
        return True

    def retrieve(
        self,
        goal: str,
        *,
        active_window: str = "",
        current_url: str = "",
        layout_scope: str = "default",
        observation_labels: Optional[Iterable[str]] = None,
        dialog_visible: bool = False,
        limit: int = 2,
        min_score: float = 0.28,
    ) -> List[Dict[str, Any]]:
        """Retrieve top verified, active, observation-compatible past strategies."""
        if not self.enabled or self._degraded:
            return []
        q_tokens = set(_normalize_goal(goal).split())
        if not q_tokens:
            return []
        req_scope = canonical_app_scope(active_window, current_url)
        req_layout = _sanitize_text(layout_scope or "default", max_len=32).lower() or "default"

        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    """
                    SELECT id, goal_template, app_scope, layout_scope, strategy_version,
                           preconditions_json, semantic_steps_json, expected_result,
                           verified_successes, failure_count, updated_at
                    FROM verified_strategies
                    WHERE verified = 1 AND disabled = 0 AND retired = 0
                    ORDER BY updated_at DESC
                    LIMIT 200
                    """
                ).fetchall()
        except Exception:
            return []

        now = time.time()
        scored = []
        for row in rows:
            g_tokens = set(str(row["goal_template"] or "").split())
            if not g_tokens:
                continue
            inter = q_tokens & g_tokens
            if not inter:
                continue
            try:
                pre = json.loads(row["preconditions_json"])
            except Exception:
                pre = {}
            pre = pre if isinstance(pre, dict) else {}
            if not self._matches_observation(pre, observation_labels, dialog_visible):
                continue

            row_scope = str(row["app_scope"] or "app:desktop")
            # Keep distinct apps/origins separated when a specific non-generic app/origin is active
            if req_scope != "app:desktop" and row_scope != "app:desktop" and req_scope != row_scope:
                continue

            union = q_tokens | g_tokens
            jaccard = len(inter) / float(len(union))
            recall = len(inter) / float(len(q_tokens))
            applicability = 0.6 * jaccard + 0.4 * recall
            if req_scope != "app:desktop" and row_scope == req_scope:
                applicability += 0.12
            if str(row["layout_scope"] or "default") == req_layout:
                applicability += 0.04

            v_succ = int(row["verified_successes"] or 0)
            fails = int(row["failure_count"] or 0)
            reliability = (v_succ + 1.0) / (v_succ + fails + 2.0)
            age_days = max(0.0, (now - float(row["updated_at"] or now)) / 86400.0)
            recency = math.exp(-age_days / 45.0) * 0.06
            score = applicability * (0.55 + 0.45 * reliability) + recency
            if score < min_score:
                continue

            try:
                steps = json.loads(row["semantic_steps_json"])
            except Exception:
                steps = []
            scored.append((
                score,
                v_succ,
                {
                    "id": int(row["id"]),
                    "goal": str(row["goal_template"]),
                    "goal_template": str(row["goal_template"]),
                    "app_context": row_scope,
                    "app_scope": row_scope,
                    "layout_scope": str(row["layout_scope"]),
                    "strategy_version": int(row["strategy_version"]),
                    "preconditions": pre,
                    "steps": steps if isinstance(steps, list) else [],
                    "expected_result": str(row["expected_result"]),
                    "success_count": v_succ,
                    "verified_successes": v_succ,
                    "failure_count": fails,
                    "score": round(score, 3),
                },
            ))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in scored[: max(1, int(limit))]]

    def format_hints(
        self,
        goal: str,
        *,
        active_window: str = "",
        current_url: str = "",
        layout_scope: str = "default",
        observation_labels: Optional[Iterable[str]] = None,
        dialog_visible: bool = False,
        limit: int = 2,
    ) -> str:
        matches = self.retrieve(
            goal,
            active_window=active_window,
            current_url=current_url,
            layout_scope=layout_scope,
            observation_labels=observation_labels,
            dialog_visible=dialog_visible,
            limit=limit,
        )
        if not matches:
            return ""
        lines: List[str] = []
        for m in matches:
            step_chain = " -> ".join(str(s) for s in m["steps"][:6])
            exp = f" | expected={m['expected_result']}" if m.get("expected_result") else ""
            lines.append(
                f"- Template {m['goal_template']!r} [{m['app_scope']}/{m['layout_scope']}] "
                f"(worked x{m['success_count']}): {step_chain}{exp}"
            )
        return "\n".join(lines)
