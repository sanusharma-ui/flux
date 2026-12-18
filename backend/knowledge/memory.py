"""Local SQLite Episodic Memory: remembers verified UI workflows on this PC for faster, higher-accuracy reuse."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Sequence


_TOKEN_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)
_STOPWORDS = frozenset({
    "the", "a", "an", "to", "in", "on", "at", "for", "of", "and", "or", "my", "me", "please", "pls",
    "karo", "kar", "do", "de", "ko", "ke", "ki", "ka", "se", "aur", "mera", "meri", "mere", "hai",
})
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_LONG_DIGITS_RE = re.compile(r"\b\d{6,}\b")


def _default_db_path() -> Path:
    return Path.home() / ".flux" / "episodic_memory.sqlite3"


def _normalize_goal(text: str) -> str:
    tokens = [t.lower() for t in _TOKEN_RE.findall(str(text or "")) if t.lower() not in _STOPWORDS]
    return " ".join(tokens[:24])


def _scrub_step(step: str) -> str:
    clean = " ".join(str(step or "").split())
    clean = _EMAIL_RE.sub("<email>", clean)
    clean = _LONG_DIGITS_RE.sub("<number>", clean)
    return clean[:180]


class EpisodicMemory:
    """Stores and retrieves verified multi-step UI workflows locally in SQLite."""

    def __init__(self, db_path: Optional[Path] = None, *, enabled: bool = True):
        self.db_path = Path(db_path) if db_path is not None else _default_db_path()
        self.enabled = bool(enabled)
        if self.enabled:
            self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=2.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        try:
            with closing(self._connect()) as conn:
                with conn:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS workflows (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            goal_norm TEXT UNIQUE NOT NULL,
                            goal_sample TEXT NOT NULL,
                            app_context TEXT NOT NULL,
                            steps_json TEXT NOT NULL,
                            success_count INTEGER NOT NULL DEFAULT 1,
                            updated_at REAL NOT NULL
                        )
                        """
                    )
        except Exception:
            pass

    def record_success(
        self,
        goal: str,
        *,
        app_context: str = "",
        steps: Sequence[str] = (),
    ) -> bool:
        """Persist a verified successful action sequence (scrubbed of sensitive patterns)."""
        if not self.enabled:
            return False
        goal_norm = _normalize_goal(goal)
        cleaned_steps = [_scrub_step(s) for s in steps if str(s or "").strip() and "FAILED" not in str(s)]
        if not goal_norm or not cleaned_steps:
            return False

        steps_json = json.dumps(cleaned_steps[:12], ensure_ascii=False)
        now = time.time()
        try:
            with closing(self._connect()) as conn:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO workflows (goal_norm, goal_sample, app_context, steps_json, success_count, updated_at)
                        VALUES (?, ?, ?, ?, 1, ?)
                        ON CONFLICT(goal_norm) DO UPDATE SET
                            goal_sample = excluded.goal_sample,
                            app_context = excluded.app_context,
                            steps_json = excluded.steps_json,
                            success_count = workflows.success_count + 1,
                            updated_at = excluded.updated_at
                        """,
                        (goal_norm, _scrub_step(goal), str(app_context or "")[:120], steps_json, now),
                    )
            return True
        except Exception:
            return False

    def retrieve(
        self,
        goal: str,
        *,
        active_window: str = "",
        limit: int = 2,
        min_score: float = 0.28,
    ) -> List[Dict[str, Any]]:
        """Retrieve top similar verified past workflows for the given goal."""
        if not self.enabled:
            return []
        q_tokens = set(_normalize_goal(goal).split())
        if not q_tokens:
            return []
        win_tokens = set(_normalize_goal(active_window).split())

        try:
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    "SELECT goal_norm, goal_sample, app_context, steps_json, success_count, updated_at "
                    "FROM workflows ORDER BY updated_at DESC LIMIT 200"
                ).fetchall()
        except Exception:
            return []

        scored = []
        for row in rows:
            g_tokens = set(str(row["goal_norm"] or "").split())
            if not g_tokens:
                continue
            inter = q_tokens & g_tokens
            if not inter:
                continue
            union = q_tokens | g_tokens
            jaccard = len(inter) / float(len(union))
            recall = len(inter) / float(len(q_tokens))
            score = 0.6 * jaccard + 0.4 * recall
            if win_tokens and (win_tokens & set(_normalize_goal(row["app_context"]).split())):
                score += 0.08
            if score < min_score:
                continue
            try:
                steps = json.loads(row["steps_json"])
            except Exception:
                steps = []
            scored.append((
                score,
                int(row["success_count"] or 1),
                {
                    "goal": str(row["goal_sample"]),
                    "app_context": str(row["app_context"]),
                    "steps": steps if isinstance(steps, list) else [],
                    "success_count": int(row["success_count"] or 1),
                    "score": round(score, 3),
                },
            ))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [item[2] for item in scored[: max(1, int(limit))]]

    def format_hints(self, goal: str, *, active_window: str = "", limit: int = 2) -> str:
        matches = self.retrieve(goal, active_window=active_window, limit=limit)
        if not matches:
            return ""
        lines: List[str] = []
        for m in matches:
            step_chain = " -> ".join(str(s) for s in m["steps"][:6])
            lines.append(f"- Goal {m['goal']!r} (worked x{m['success_count']}): {step_chain}")
        return "\n".join(lines)
