"""SQLite persistence layer for PassPoint.agent (Projects, Sessions, Drafts & Evidence)."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime
import json
from pathlib import Path
import sqlite3
from threading import RLock
from typing import Any, Iterator
from uuid import uuid4

from .memory import CognitiveMemory


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    project_subject_id TEXT REFERENCES subjects(id) ON DELETE SET NULL,
    pinned INTEGER NOT NULL DEFAULT 0,
    active_window TEXT NOT NULL DEFAULT 'plan',
    active_subject_id TEXT,
    active_node_id TEXT,
    active_batch_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    tool_calls_json TEXT,
    tool_call_id TEXT,
    tool_name TEXT,
    action_log_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS learner_profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    default_daily_minutes INTEGER NOT NULL DEFAULT 120,
    current_level_note TEXT NOT NULL DEFAULT '',
    preferences_json TEXT NOT NULL DEFAULT '{}',
    day_budget_overrides_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subjects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    exam_date TEXT NOT NULL,
    target_goal TEXT NOT NULL DEFAULT 'pass',
    target_score_note TEXT NOT NULL DEFAULT '',
    foundation_level TEXT NOT NULL DEFAULT 'zero',
    priority_weight REAL NOT NULL DEFAULT 1.0,
    status TEXT NOT NULL DEFAULT 'active',
    syllabus_summary TEXT NOT NULL DEFAULT '',
    strategy_note TEXT NOT NULL DEFAULT '',
    evidence_basis TEXT NOT NULL DEFAULT 'ai_general_reference',
    exam_info_note TEXT NOT NULL DEFAULT '',
    color_token TEXT NOT NULL DEFAULT '#2447C8',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_nodes (
    id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    code TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    key_points_json TEXT NOT NULL DEFAULT '[]',
    formulas_json TEXT NOT NULL DEFAULT '[]',
    study_guide_md TEXT NOT NULL DEFAULT '',
    exam_weight TEXT NOT NULL DEFAULT 'high',
    pass_critical INTEGER NOT NULL DEFAULT 1,
    evidence_source TEXT NOT NULL DEFAULT 'ai_general_reference',
    difficulty INTEGER NOT NULL DEFAULT 3,
    estimated_minutes INTEGER NOT NULL DEFAULT 60,
    prerequisites_json TEXT NOT NULL DEFAULT '[]',
    mastery_status TEXT NOT NULL DEFAULT 'unknown',
    mastery_score REAL,
    self_report TEXT,
    independent_correct INTEGER NOT NULL DEFAULT 0,
    independent_total INTEGER NOT NULL DEFAULT 0,
    study_minutes_logged INTEGER NOT NULL DEFAULT 0,
    order_index INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    UNIQUE(subject_id, code)
);

CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    subject_id TEXT REFERENCES subjects(id) ON DELETE SET NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    query TEXT NOT NULL DEFAULT '',
    snippet TEXT NOT NULL DEFAULT '',
    extracted_content TEXT NOT NULL DEFAULT '',
    verified_notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assessment_batches (
    id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    session_id TEXT,
    title TEXT NOT NULL,
    purpose TEXT NOT NULL DEFAULT 'diagnostic',
    evidence_basis TEXT NOT NULL DEFAULT 'ai_generated_practice',
    status TEXT NOT NULL DEFAULT 'open',
    score_points INTEGER NOT NULL DEFAULT 0,
    max_points INTEGER NOT NULL DEFAULT 0,
    draft_answers_json TEXT NOT NULL DEFAULT '{}',
    summary_feedback TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS questions (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES assessment_batches(id) ON DELETE CASCADE,
    subject_id TEXT NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    node_id TEXT REFERENCES knowledge_nodes(id) ON DELETE SET NULL,
    qtype TEXT NOT NULL DEFAULT 'choice',
    stem TEXT NOT NULL,
    options_json TEXT NOT NULL DEFAULT '[]',
    correct_answer TEXT NOT NULL DEFAULT '',
    explanation TEXT NOT NULL DEFAULT '',
    difficulty INTEGER NOT NULL DEFAULT 2,
    points INTEGER NOT NULL DEFAULT 1,
    user_answer TEXT,
    is_correct INTEGER,
    earned_points INTEGER,
    ai_feedback TEXT NOT NULL DEFAULT '',
    answered_at TEXT,
    order_index INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS study_plans (
    version INTEGER PRIMARY KEY AUTOINCREMENT,
    as_of TEXT NOT NULL,
    trigger_reason TEXT NOT NULL,
    explanation TEXT NOT NULL DEFAULT '',
    total_minutes INTEGER NOT NULL DEFAULT 0,
    daily_budget_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS study_tasks (
    id TEXT PRIMARY KEY,
    plan_version INTEGER NOT NULL REFERENCES study_plans(version) ON DELETE CASCADE,
    subject_id TEXT NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    node_id TEXT REFERENCES knowledge_nodes(id) ON DELETE SET NULL,
    scheduled_date TEXT NOT NULL,
    title TEXT NOT NULL,
    task_type TEXT NOT NULL DEFAULT 'learn',
    minutes INTEGER NOT NULL,
    basis TEXT NOT NULL DEFAULT 'unknown',
    status TEXT NOT NULL DEFAULT 'pending',
    actual_minutes INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    order_index INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS study_events (
    id TEXT PRIMARY KEY,
    event_date TEXT NOT NULL,
    subject_id TEXT REFERENCES subjects(id) ON DELETE SET NULL,
    node_id TEXT REFERENCES knowledge_nodes(id) ON DELETE SET NULL,
    kind TEXT NOT NULL,
    minutes INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
"""

MIGRATIONS: list[tuple[str, str, str]] = [
    ("sessions", "project_subject_id", "TEXT"),
    ("sessions", "pinned", "INTEGER NOT NULL DEFAULT 0"),
    ("subjects", "evidence_basis", "TEXT NOT NULL DEFAULT 'ai_general_reference'"),
    ("subjects", "exam_info_note", "TEXT NOT NULL DEFAULT ''"),
    ("knowledge_nodes", "evidence_source", "TEXT NOT NULL DEFAULT 'ai_general_reference'"),
    ("assessment_batches", "session_id", "TEXT"),
    ("assessment_batches", "evidence_basis", "TEXT NOT NULL DEFAULT 'ai_generated_practice'"),
    ("assessment_batches", "draft_answers_json", "TEXT NOT NULL DEFAULT '{}'"),
]

SUBJECT_COLORS = [
    "#2447C8",  # Academic Cobalt
    "#0F766E",  # Deep Teal
    "#B45309",  # Warm Ochre
    "#7C3AED",  # Royal Indigo
    "#BE123C",  # Crimson Ink
    "#1D4ED8",  # Classic Blue
]

VALID_EVIDENCE_SOURCES = {"user_material", "web_reference", "ai_general_reference"}


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self.memory = CognitiveMemory(self.path.parent / "memory")
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)
            self._run_migrations()
            self._ensure_learner_profile()

    def _run_migrations(self) -> None:
        for table, col, ddl in MIGRATIONS:
            cols = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if col not in cols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _ensure_learner_profile(self) -> None:
        row = self._conn.execute("SELECT id FROM learner_profile WHERE id = 1").fetchone()
        if not row:
            self._conn.execute(
                "INSERT INTO learner_profile (id, default_daily_minutes, current_level_note, preferences_json, day_budget_overrides_json, updated_at) "
                "VALUES (1, 120, '', '{}', '{}', ?)",
                (_now_iso(),),
            )
            self._conn.commit()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ---------- Sessions & Messages ----------

    def create_session(
        self,
        title: str = "新的备考对话",
        *,
        project_subject_id: str | None = None,
    ) -> dict[str, Any]:
        sid = uuid4().hex[:12]
        now = _now_iso()
        if project_subject_id:
            subj = self.find_subject(project_subject_id)
            if subj and title == "新的备考对话":
                title = f"{subj['name']} · 新对话"
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO sessions (id, title, project_subject_id, pinned, active_window, active_subject_id, created_at, updated_at) "
                "VALUES (?, ?, ?, 0, 'plan', ?, ?, ?)",
                (sid, title[:80], project_subject_id, project_subject_id, now, now),
            )
        return self.get_session(sid)  # type: ignore[return-value]

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            return dict(row) if row else None

    def get_or_create_default_session(self, project_subject_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            if project_subject_id:
                row = self._conn.execute(
                    "SELECT * FROM sessions WHERE project_subject_id = ? ORDER BY pinned DESC, updated_at DESC LIMIT 1",
                    (project_subject_id,),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM sessions ORDER BY pinned DESC, updated_at DESC LIMIT 1"
                ).fetchone()
            if row:
                return dict(row)
        return self.create_session(project_subject_id=project_subject_id)

    def list_sessions(self, *, project_subject_id: str | None = ..., limit: int = 80) -> list[dict[str, Any]]:  # type: ignore[assignment]
        with self._lock:
            if project_subject_id is ...:
                rows = self._conn.execute(
                    "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id AND m.role IN ('user','assistant')) AS message_count "
                    "FROM sessions s ORDER BY s.pinned DESC, s.updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            elif project_subject_id is None:
                rows = self._conn.execute(
                    "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id AND m.role IN ('user','assistant')) AS message_count "
                    "FROM sessions s WHERE s.project_subject_id IS NULL ORDER BY s.pinned DESC, s.updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id AND m.role IN ('user','assistant')) AS message_count "
                    "FROM sessions s WHERE s.project_subject_id = ? ORDER BY s.pinned DESC, s.updated_at DESC LIMIT ?",
                    (project_subject_id, limit),
                ).fetchall()
            return [dict(r) for r in rows]

    def delete_session(self, session_id: str) -> bool:
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            return cur.rowcount > 0

    def update_session_view(
        self,
        session_id: str,
        *,
        title: str | None = None,
        project_subject_id: str | None = ...,  # type: ignore[assignment]
        pinned: bool | None = None,
        active_window: str | None = None,
        active_subject_id: str | None = ...,  # type: ignore[assignment]
        active_node_id: str | None = ...,     # type: ignore[assignment]
        active_batch_id: str | None = ...,    # type: ignore[assignment]
    ) -> None:
        fields: list[str] = ["updated_at = ?"]
        vals: list[Any] = [_now_iso()]
        if title is not None:
            fields.append("title = ?")
            vals.append(title[:80])
        if project_subject_id is not ...:
            fields.append("project_subject_id = ?")
            vals.append(project_subject_id)
        if pinned is not None:
            fields.append("pinned = ?")
            vals.append(1 if pinned else 0)
        if active_window is not None:
            fields.append("active_window = ?")
            vals.append(active_window)
        if active_subject_id is not ...:
            fields.append("active_subject_id = ?")
            vals.append(active_subject_id)
        if active_node_id is not ...:
            fields.append("active_node_id = ?")
            vals.append(active_node_id)
        if active_batch_id is not ...:
            fields.append("active_batch_id = ?")
            vals.append(active_batch_id)
        vals.append(session_id)
        with self.transaction() as conn:
            conn.execute(f"UPDATE sessions SET {', '.join(fields)} WHERE id = ?", vals)

    def add_message(
        self,
        session_id: str,
        role: str,
        content: str = "",
        *,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_call_id: str | None = None,
        tool_name: str | None = None,
        action_log: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        mid = uuid4().hex[:14]
        now = _now_iso()
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO messages (id, session_id, role, content, tool_calls_json, tool_call_id, tool_name, action_log_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    mid, session_id, role, content,
                    json.dumps(tool_calls, ensure_ascii=False) if tool_calls else None,
                    tool_call_id, tool_name,
                    json.dumps(action_log, ensure_ascii=False) if action_log else None,
                    now,
                ),
            )
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
        return {
            "id": mid,
            "session_id": session_id,
            "role": role,
            "content": content,
            "tool_calls": tool_calls,
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
            "action_log": action_log or [],
            "created_at": now,
        }

    def list_messages(self, session_id: str, *, include_tool_rows: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            if include_tool_rows:
                rows = self._conn.execute(
                    "SELECT * FROM messages WHERE session_id = ? ORDER BY rowid ASC", (session_id,)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM messages WHERE session_id = ? AND role IN ('user', 'assistant') "
                    "AND (content != '' OR action_log_json IS NOT NULL) ORDER BY rowid ASC",
                    (session_id,),
                ).fetchall()
        result = []
        for r in rows:
            item = dict(r)
            item["tool_calls"] = _json_loads(item.pop("tool_calls_json", None), None)
            item["action_log"] = _json_loads(item.pop("action_log_json", None), [])
            result.append(item)
        return result

    # ---------- Learner Profile ----------

    def get_learner_profile(self) -> dict[str, Any]:
        with self._lock:
            row = dict(self._conn.execute("SELECT * FROM learner_profile WHERE id = 1").fetchone())
        row["preferences"] = _json_loads(row.pop("preferences_json", "{}"), {})
        row["day_budget_overrides"] = _json_loads(row.pop("day_budget_overrides_json", "{}"), {})
        return row

    def get_consent(self) -> dict[str, Any]:
        prefs = self.get_learner_profile().get("preferences") or {}
        return {
            "accepted": bool(prefs.get("consent_accepted")),
            "accepted_at": prefs.get("consent_accepted_at"),
        }

    def accept_consent(self) -> dict[str, Any]:
        now = _now_iso()
        self.update_learner_profile(preferences={"consent_accepted": True, "consent_accepted_at": now})
        return self.get_consent()

    def update_learner_profile(
        self,
        *,
        default_daily_minutes: int | None = None,
        current_level_note: str | None = None,
        day_budget_overrides: dict[str, int] | None = None,
        preferences: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        current = self.get_learner_profile()
        daily = current["default_daily_minutes"] if default_daily_minutes is None else max(15, min(960, int(default_daily_minutes)))
        level = current["current_level_note"] if current_level_note is None else str(current_level_note)
        overrides = dict(current["day_budget_overrides"])
        if day_budget_overrides:
            for k, v in day_budget_overrides.items():
                overrides[str(k)] = max(0, min(960, int(v)))
        prefs = dict(current["preferences"])
        if preferences:
            prefs.update(preferences)
        with self.transaction() as conn:
            conn.execute(
                "UPDATE learner_profile SET default_daily_minutes = ?, current_level_note = ?, "
                "preferences_json = ?, day_budget_overrides_json = ?, updated_at = ? WHERE id = 1",
                (daily, level, json.dumps(prefs, ensure_ascii=False), json.dumps(overrides, ensure_ascii=False), _now_iso()),
            )
        return self.get_learner_profile()

    # ---------- Subjects (Learning Projects) ----------

    def list_subjects(self, *, active_only: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            sql = "SELECT * FROM subjects"
            if active_only:
                sql += " WHERE status = 'active'"
            sql += " ORDER BY exam_date ASC, created_at ASC"
            rows = self._conn.execute(sql).fetchall()
            return [dict(r) for r in rows]

    def find_subject(self, name_or_id: str) -> dict[str, Any] | None:
        if not name_or_id:
            return None
        key = name_or_id.strip()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM subjects WHERE id = ? OR lower(name) = lower(?)", (key, key)
            ).fetchone()
            if row:
                return dict(row)
            rows = self._conn.execute("SELECT * FROM subjects ORDER BY exam_date ASC").fetchall()
            for r in rows:
                if key.lower() in r["name"].lower() or r["name"].lower() in key.lower():
                    return dict(r)
        return None

    def upsert_subject(
        self,
        *,
        name: str,
        exam_date: str,
        target_goal: str = "pass",
        target_score_note: str = "",
        foundation_level: str = "zero",
        priority_weight: float = 1.0,
        status: str = "active",
        syllabus_summary: str | None = None,
        strategy_note: str | None = None,
        evidence_basis: str | None = None,
        exam_info_note: str | None = None,
    ) -> dict[str, Any]:
        clean_name = name.strip()
        goal = target_goal if target_goal in ("pass", "high") else "pass"
        ev = evidence_basis if evidence_basis in VALID_EVIDENCE_SOURCES else None
        now = _now_iso()
        with self._lock:
            existing_row = self._conn.execute(
                "SELECT * FROM subjects WHERE lower(name) = lower(?)", (clean_name,)
            ).fetchone()
            existing = dict(existing_row) if existing_row else None
        with self.transaction() as conn:
            if existing:
                conn.execute(
                    "UPDATE subjects SET name = ?, exam_date = ?, target_goal = ?, target_score_note = ?, "
                    "foundation_level = ?, priority_weight = ?, status = ?, "
                    "syllabus_summary = COALESCE(?, syllabus_summary), "
                    "strategy_note = COALESCE(?, strategy_note), "
                    "evidence_basis = COALESCE(?, evidence_basis), "
                    "exam_info_note = COALESCE(?, exam_info_note), updated_at = ? WHERE id = ?",
                    (
                        clean_name, exam_date, goal, target_score_note or existing["target_score_note"],
                        foundation_level or existing["foundation_level"], float(priority_weight),
                        status, syllabus_summary, strategy_note, ev, exam_info_note, now, existing["id"],
                    ),
                )
                sid = existing["id"]
            else:
                count = conn.execute("SELECT COUNT(*) FROM subjects").fetchone()[0]
                color = SUBJECT_COLORS[count % len(SUBJECT_COLORS)]
                sid = f"subj_{uuid4().hex[:8]}"
                conn.execute(
                    "INSERT INTO subjects (id, name, exam_date, target_goal, target_score_note, foundation_level, "
                    "priority_weight, status, syllabus_summary, strategy_note, evidence_basis, exam_info_note, color_token, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        sid, clean_name, exam_date, goal, target_score_note, foundation_level,
                        float(priority_weight), status, syllabus_summary or "", strategy_note or "",
                        ev or "ai_general_reference", exam_info_note or "", color, now, now,
                    ),
                )
        return self.find_subject(sid)  # type: ignore[return-value]

    def delete_subject(self, subject_id: str) -> bool:
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM subjects WHERE id = ?", (subject_id,))
            return cur.rowcount > 0

    # ---------- Knowledge Nodes ----------

    def list_nodes(self, subject_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if subject_id:
                rows = self._conn.execute(
                    "SELECT * FROM knowledge_nodes WHERE subject_id = ? ORDER BY order_index ASC, code ASC",
                    (subject_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM knowledge_nodes ORDER BY subject_id ASC, order_index ASC, code ASC"
                ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["key_points"] = _json_loads(d.pop("key_points_json", "[]"), [])
            d["formulas"] = _json_loads(d.pop("formulas_json", "[]"), [])
            d["prerequisites"] = _json_loads(d.pop("prerequisites_json", "[]"), [])
            d["pass_critical"] = bool(d["pass_critical"])
            out.append(d)
        return out

    def find_node(self, subject_id: str, node_ref: str) -> dict[str, Any] | None:
        if not node_ref:
            return None
        key = node_ref.strip().lower()
        nodes = self.list_nodes(subject_id)
        for n in nodes:
            if n["id"].lower() == key or n["code"].lower() == key or n["title"].lower() == key:
                return n
        for n in nodes:
            if key in n["title"].lower() or n["title"].lower() in key:
                return n
        return None

    def infer_subject_evidence_basis(self, subject_id: str) -> str:
        """Compute honest evidence basis from actual stored sources (never exaggerating)."""
        sources = self.list_sources(subject_id)
        if any(s["kind"] == "uploaded_file" for s in sources):
            return "user_material"
        if any(s["kind"] in ("webpage", "wikipedia", "web_search") for s in sources):
            return "web_reference"
        return "ai_general_reference"

    def upsert_knowledge_nodes(
        self,
        subject_id: str,
        nodes: list[dict[str, Any]],
        *,
        syllabus_summary: str | None = None,
        strategy_note: str | None = None,
        evidence_basis: str | None = None,
    ) -> list[dict[str, Any]]:
        now = _now_iso()
        inferred = self.infer_subject_evidence_basis(subject_id)
        # Never allow claiming user_material unless user actually uploaded a file for this subject!
        if evidence_basis == "user_material" and inferred != "user_material":
            actual_basis = inferred
        elif evidence_basis in VALID_EVIDENCE_SOURCES:
            actual_basis = evidence_basis
        else:
            actual_basis = inferred

        with self.transaction() as conn:
            conn.execute(
                "UPDATE subjects SET syllabus_summary = COALESCE(?, syllabus_summary), "
                "strategy_note = COALESCE(?, strategy_note), evidence_basis = ?, updated_at = ? WHERE id = ?",
                (syllabus_summary, strategy_note, actual_basis, now, subject_id),
            )
            for idx, item in enumerate(nodes):
                code = str(item.get("code") or f"M{idx + 1:02d}").strip()
                title = str(item.get("title") or f"模块 {idx + 1}").strip()
                desc = str(item.get("description") or "").strip()
                key_points = item.get("key_points") or []
                if isinstance(key_points, str):
                    key_points = [key_points]
                formulas = item.get("formulas") or []
                if isinstance(formulas, str):
                    formulas = [formulas]
                prereqs = item.get("prerequisites") or []
                if isinstance(prereqs, str):
                    prereqs = [prereqs]
                exam_weight = str(item.get("exam_weight") or "high").lower()
                if exam_weight not in ("core", "high", "medium", "optional"):
                    exam_weight = "high"
                pass_critical = 1 if item.get("pass_critical", exam_weight in ("core", "high")) else 0
                node_ev = str(item.get("evidence_source") or actual_basis)
                if node_ev not in VALID_EVIDENCE_SOURCES or (node_ev == "user_material" and inferred != "user_material"):
                    node_ev = actual_basis
                difficulty = max(1, min(5, int(item.get("difficulty") or 3)))
                est_min = max(15, min(600, int(item.get("estimated_minutes") or 60)))
                study_guide_md = str(item.get("study_guide_md") or "").strip()

                existing = conn.execute(
                    "SELECT id FROM knowledge_nodes WHERE subject_id = ? AND code = ?",
                    (subject_id, code),
                ).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE knowledge_nodes SET title = ?, description = ?, key_points_json = ?, "
                        "formulas_json = ?, study_guide_md = CASE WHEN ? != '' THEN ? ELSE study_guide_md END, "
                        "exam_weight = ?, pass_critical = ?, evidence_source = ?, difficulty = ?, estimated_minutes = ?, "
                        "prerequisites_json = ?, order_index = ?, updated_at = ? WHERE id = ?",
                        (
                            title, desc, json.dumps(key_points, ensure_ascii=False),
                            json.dumps(formulas, ensure_ascii=False), study_guide_md, study_guide_md,
                            exam_weight, pass_critical, node_ev, difficulty, est_min,
                            json.dumps(prereqs, ensure_ascii=False), idx, now, existing["id"],
                        ),
                    )
                else:
                    nid = f"node_{uuid4().hex[:8]}"
                    conn.execute(
                        "INSERT INTO knowledge_nodes (id, subject_id, code, title, description, key_points_json, "
                        "formulas_json, study_guide_md, exam_weight, pass_critical, evidence_source, difficulty, estimated_minutes, "
                        "prerequisites_json, order_index, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            nid, subject_id, code, title, desc, json.dumps(key_points, ensure_ascii=False),
                            json.dumps(formulas, ensure_ascii=False), study_guide_md, exam_weight, pass_critical,
                            node_ev, difficulty, est_min, json.dumps(prereqs, ensure_ascii=False), idx, now,
                        ),
                    )
        return self.list_nodes(subject_id)

    def update_node_study_guide(self, node_id: str, guide_md: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE knowledge_nodes SET study_guide_md = ?, updated_at = ? WHERE id = ?",
                (guide_md, _now_iso(), node_id),
            )

    def update_node_mastery(
        self,
        node_id: str,
        *,
        self_report: str | None = None,
        mastery_status: str | None = None,
        add_minutes: int = 0,
        correct_delta: int = 0,
        total_delta: int = 0,
        event_date: str | None = None,
        note: str = "",
    ) -> dict[str, Any] | None:
        now = _now_iso()
        day = event_date or date.today().isoformat()
        prev_status = None
        subj_name = ""
        node_code = ""
        node_title = ""
        final_status = None
        score_summary = ""
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM knowledge_nodes WHERE id = ?", (node_id,)).fetchone()
            if not row:
                return None
            prev_status = str(row["mastery_status"])
            node_code = str(row["code"])
            node_title = str(row["title"])
            srow = conn.execute("SELECT name FROM subjects WHERE id = ?", (row["subject_id"],)).fetchone()
            subj_name = str(srow["name"]) if srow else ""
            new_correct = int(row["independent_correct"]) + int(correct_delta)
            new_total = int(row["independent_total"]) + int(total_delta)
            new_minutes = int(row["study_minutes_logged"]) + max(0, int(add_minutes))
            new_self_report = self_report if self_report in ("needs_work", "ready") else row["self_report"]
            score = row["mastery_score"]
            if new_total > 0:
                score = round(new_correct / new_total, 4)

            status = mastery_status
            if status is None:
                if new_total > 0 and score is not None:
                    if score >= 0.75:
                        status = "mastered"
                    elif score >= 0.5:
                        status = "learning"
                    else:
                        status = "weak"
                elif new_self_report == "needs_work":
                    status = "weak"
                elif new_self_report == "ready":
                    status = "learning"
                elif new_minutes > 0 and row["mastery_status"] == "unknown":
                    status = "learning"
                else:
                    status = row["mastery_status"]
            final_status = status
            if total_delta > 0:
                score_summary = f"独立测评实测 {new_correct}/{new_total}"
            elif note:
                score_summary = note

            conn.execute(
                "UPDATE knowledge_nodes SET mastery_status = ?, mastery_score = ?, self_report = ?, "
                "independent_correct = ?, independent_total = ?, study_minutes_logged = ?, updated_at = ? WHERE id = ?",
                (status, score, new_self_report, new_correct, new_total, new_minutes, now, node_id),
            )
            conn.execute(
                "INSERT INTO study_events (id, event_date, subject_id, node_id, kind, minutes, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    f"evt_{uuid4().hex[:8]}", day, row["subject_id"], node_id,
                    "assessment" if total_delta > 0 else "feedback",
                    max(0, int(add_minutes)),
                    json.dumps({"self_report": new_self_report, "status": status, "note": note}, ensure_ascii=False),
                    now,
                ),
            )
        if subj_name and final_status and (final_status != prev_status or total_delta > 0):
            try:
                self.memory.record_mastery_transition(
                    subject_name=subj_name,
                    node_code=node_code,
                    node_title=node_title,
                    prev_status=prev_status or "unknown",
                    new_status=final_status,
                    evidence_note=score_summary,
                )
            except Exception:
                pass
        nodes = [n for n in self.list_nodes(row["subject_id"]) if n["id"] == node_id]
        return nodes[0] if nodes else None

    # ---------- Sources ----------

    def add_source(
        self,
        *,
        subject_id: str | None,
        kind: str,
        title: str,
        url: str = "",
        query: str = "",
        snippet: str = "",
        extracted_content: str = "",
        verified_notes: str = "",
    ) -> dict[str, Any]:
        sid = f"src_{uuid4().hex[:8]}"
        now = _now_iso()
        with self.transaction() as conn:
            if url:
                existing = conn.execute(
                    "SELECT id FROM sources WHERE url = ? AND COALESCE(subject_id, '') = COALESCE(?, '')",
                    (url, subject_id),
                ).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE sources SET title = ?, snippet = CASE WHEN ? != '' THEN ? ELSE snippet END, "
                        "extracted_content = CASE WHEN ? != '' THEN ? ELSE extracted_content END, "
                        "verified_notes = CASE WHEN ? != '' THEN ? ELSE verified_notes END WHERE id = ?",
                        (title, snippet, snippet, extracted_content, extracted_content, verified_notes, verified_notes, existing["id"]),
                    )
                    sid = existing["id"]
                    return dict(conn.execute("SELECT * FROM sources WHERE id = ?", (sid,)).fetchone())
            conn.execute(
                "INSERT INTO sources (id, subject_id, kind, title, url, query, snippet, extracted_content, verified_notes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (sid, subject_id, kind, title, url, query, snippet, extracted_content, verified_notes, now),
            )
            return dict(conn.execute("SELECT * FROM sources WHERE id = ?", (sid,)).fetchone())

    def assign_source_to_subject(self, source_ref: str, subject_id: str | None) -> dict[str, Any] | None:
        key = source_ref.strip()
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM sources WHERE id = ? OR lower(title) = lower(?)", (key, key)
            ).fetchone()
            if not row:
                rows = conn.execute("SELECT * FROM sources ORDER BY created_at DESC").fetchall()
                for r in rows:
                    if key.lower() in r["title"].lower():
                        row = r
                        break
            if not row:
                return None
            conn.execute("UPDATE sources SET subject_id = ? WHERE id = ?", (subject_id, row["id"]))
            updated = dict(conn.execute("SELECT * FROM sources WHERE id = ?", (row["id"],)).fetchone())
        if subject_id and updated["kind"] == "uploaded_file":
            with self.transaction() as conn:
                conn.execute("UPDATE subjects SET evidence_basis = 'user_material' WHERE id = ?", (subject_id,))
        return updated

    def list_sources(self, subject_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if subject_id:
                rows = self._conn.execute(
                    "SELECT * FROM sources WHERE subject_id = ? ORDER BY created_at DESC LIMIT 80", (subject_id,)
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM sources ORDER BY created_at DESC LIMIT 120").fetchall()
            return [dict(r) for r in rows]

    # ---------- Assessments, Drafts & Questions ----------

    def create_assessment_batch(
        self,
        *,
        subject_id: str,
        title: str,
        purpose: str,
        questions: list[dict[str, Any]],
        session_id: str | None = None,
        evidence_basis: str | None = None,
    ) -> dict[str, Any]:
        bid = f"batch_{uuid4().hex[:8]}"
        now = _now_iso()
        max_pts = sum(max(1, int(q.get("points") or 1)) for q in questions)
        inferred = self.infer_subject_evidence_basis(subject_id)
        basis = evidence_basis or ("user_material_based" if inferred == "user_material" else "ai_generated_practice")
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO assessment_batches (id, subject_id, session_id, title, purpose, evidence_basis, status, score_points, max_points, draft_answers_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'open', 0, ?, '{}', ?)",
                (bid, subject_id, session_id, title, purpose, basis, max_pts, now),
            )
            for idx, q in enumerate(questions):
                qid = f"q_{uuid4().hex[:8]}"
                opts = q.get("options") or []
                if isinstance(opts, str):
                    opts = [opts]
                conn.execute(
                    "INSERT INTO questions (id, batch_id, subject_id, node_id, qtype, stem, options_json, "
                    "correct_answer, explanation, difficulty, points, order_index) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        qid, bid, subject_id, q.get("node_id"),
                        str(q.get("qtype") or "choice"),
                        str(q.get("stem") or ""),
                        json.dumps(opts, ensure_ascii=False),
                        str(q.get("correct_answer") or ""),
                        str(q.get("explanation") or ""),
                        max(1, min(5, int(q.get("difficulty") or 2))),
                        max(1, int(q.get("points") or 1)),
                        idx,
                    ),
                )
        return self.get_assessment_batch(bid)  # type: ignore[return-value]

    def get_assessment_batch(self, batch_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM assessment_batches WHERE id = ?", (batch_id,)).fetchone()
            if not row:
                return None
            batch = dict(row)
            batch["draft_answers"] = _json_loads(batch.pop("draft_answers_json", "{}"), {})
            qrows = self._conn.execute(
                "SELECT * FROM questions WHERE batch_id = ? ORDER BY order_index ASC", (batch_id,)
            ).fetchall()
        qs = []
        for qr in qrows:
            qd = dict(qr)
            qd["options"] = _json_loads(qd.pop("options_json", "[]"), [])
            qd["is_correct"] = None if qd["is_correct"] is None else bool(qd["is_correct"])
            qs.append(qd)
        batch["questions"] = qs
        return batch

    def save_assessment_draft(self, batch_id: str, answers: dict[str, str]) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT id, status FROM assessment_batches WHERE id = ?", (batch_id,)).fetchone()
            if not row:
                return None
            if row["status"] == "completed":
                return self.get_assessment_batch(batch_id)
            clean = {str(k): str(v) for k, v in (answers or {}).items()}
            conn.execute(
                "UPDATE assessment_batches SET draft_answers_json = ? WHERE id = ?",
                (json.dumps(clean, ensure_ascii=False), batch_id),
            )
        return self.get_assessment_batch(batch_id)

    def list_assessment_batches(self, subject_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if subject_id:
                rows = self._conn.execute(
                    "SELECT id FROM assessment_batches WHERE subject_id = ? ORDER BY created_at DESC LIMIT 40",
                    (subject_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id FROM assessment_batches ORDER BY created_at DESC LIMIT 60"
                ).fetchall()
        return [b for b in (self.get_assessment_batch(r["id"]) for r in rows) if b is not None]

    def record_question_answers(
        self,
        batch_id: str,
        graded_items: list[dict[str, Any]],
        summary_feedback: str = "",
    ) -> dict[str, Any] | None:
        now = _now_iso()
        total_earned = 0
        total_max = 0
        node_tallies: dict[str, list[int]] = {}
        has_ungraded = False
        with self.transaction() as conn:
            for item in graded_items:
                qid = item["question_id"]
                qrow = conn.execute("SELECT * FROM questions WHERE id = ? AND batch_id = ?", (qid, batch_id)).fetchone()
                if not qrow:
                    continue
                if item.get("grading_failed") or item.get("is_correct") is None:
                    has_ungraded = True
                    continue
                is_correct = 1 if item.get("is_correct") else 0
                earned = int(item.get("earned_points", qrow["points"] if is_correct else 0))
                total_earned += earned
                total_max += int(qrow["points"])
                conn.execute(
                    "UPDATE questions SET user_answer = ?, is_correct = ?, earned_points = ?, ai_feedback = ?, answered_at = ? WHERE id = ?",
                    (
                        str(item.get("user_answer") or ""),
                        is_correct,
                        earned,
                        str(item.get("ai_feedback") or ""),
                        now,
                        qid,
                    ),
                )
                if qrow["node_id"]:
                    pair = node_tallies.setdefault(qrow["node_id"], [0, 0])
                    pair[0] += is_correct
                    pair[1] += 1
            if not has_ungraded:
                conn.execute(
                    "UPDATE assessment_batches SET status = 'completed', score_points = ?, max_points = ?, "
                    "summary_feedback = ?, draft_answers_json = '{}', completed_at = ? WHERE id = ?",
                    (total_earned, max(1, total_max), summary_feedback, now, batch_id),
                )
        for nid, (corr, tot) in node_tallies.items():
            self.update_node_mastery(nid, correct_delta=corr, total_delta=tot, note=f"独立测评批次 {batch_id} 实测 {corr}/{tot}")
        return self.get_assessment_batch(batch_id)

    # ---------- Study Plans & Tasks ----------

    def save_study_plan(
        self,
        *,
        as_of: str,
        trigger_reason: str,
        explanation: str,
        daily_budget: dict[str, int],
        tasks: list[dict[str, Any]],
    ) -> dict[str, Any]:
        now = _now_iso()
        total_min = sum(int(t["minutes"]) for t in tasks)
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO study_plans (as_of, trigger_reason, explanation, total_minutes, daily_budget_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (as_of, trigger_reason, explanation, total_min, json.dumps(daily_budget, ensure_ascii=False), now),
            )
            version = cur.lastrowid
            for idx, t in enumerate(tasks):
                tid = f"task_{uuid4().hex[:8]}"
                conn.execute(
                    "INSERT INTO study_tasks (id, plan_version, subject_id, node_id, scheduled_date, title, "
                    "task_type, minutes, basis, status, actual_minutes, notes, order_index) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        tid, version, t["subject_id"], t.get("node_id"), t["scheduled_date"],
                        t["title"], t.get("task_type", "learn"), int(t["minutes"]),
                        t.get("basis", "unknown"), t.get("status", "pending"),
                        int(t.get("actual_minutes", 0)), str(t.get("notes") or ""), idx,
                    ),
                )
        return self.get_study_plan(version)  # type: ignore[return-value]

    def get_study_plan(self, version: int | None = None) -> dict[str, Any] | None:
        with self._lock:
            if version is None:
                row = self._conn.execute("SELECT * FROM study_plans ORDER BY version DESC LIMIT 1").fetchone()
            else:
                row = self._conn.execute("SELECT * FROM study_plans WHERE version = ?", (version,)).fetchone()
            if not row:
                return None
            plan = dict(row)
            plan["daily_budget"] = _json_loads(plan.pop("daily_budget_json", "{}"), {})
            trows = self._conn.execute(
                "SELECT * FROM study_tasks WHERE plan_version = ? ORDER BY scheduled_date ASC, order_index ASC",
                (plan["version"],),
            ).fetchall()
            plan["tasks"] = [dict(tr) for tr in trows]
            return plan

    def list_study_plans(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT version, as_of, trigger_reason, explanation, total_minutes, created_at "
                "FROM study_plans ORDER BY version DESC LIMIT 25"
            ).fetchall()
            return [dict(r) for r in rows]

    def update_task_status(
        self, task_id: str, *, status: str, actual_minutes: int | None = None, notes: str = ""
    ) -> dict[str, Any] | None:
        today_str = date.today().isoformat()
        was_already_completed = False
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return None
            was_already_completed = str(row["status"]) == "completed"
            if status == "completed" and str(row["scheduled_date"]) > today_str:
                raise ValueError(f"还没到 {row['scheduled_date']}，只能对今天的任务进行完成打卡！")
            mins = row["minutes"] if (actual_minutes is None and status == "completed") else (actual_minutes or 0)
            conn.execute(
                "UPDATE study_tasks SET status = ?, actual_minutes = ?, notes = CASE WHEN ? != '' THEN ? ELSE notes END WHERE id = ?",
                (status, int(mins), notes, notes, task_id),
            )
            updated = dict(conn.execute("SELECT * FROM study_tasks WHERE id = ?", (task_id,)).fetchone())
        if status == "completed" and not was_already_completed and updated.get("node_id"):
            self.update_node_mastery(
                updated["node_id"],
                add_minutes=int(updated["actual_minutes"] or updated["minutes"]),
                event_date=today_str,
                note=f"完成计划任务：{updated['title']}",
            )
        return updated

    def logged_minutes_by_day(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT event_date, SUM(minutes) AS total FROM study_events WHERE minutes > 0 GROUP BY event_date"
            ).fetchall()
            return {r["event_date"]: int(r["total"]) for r in rows}

    def list_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM study_events ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = _json_loads(d.pop("payload_json", "{}"), {})
            out.append(d)
        return out

    # ---------- Full Workspace Snapshot ----------

    def workspace_snapshot(self, session_id: str | None = None) -> dict[str, Any]:
        today = date.today().isoformat()
        profile = self.get_learner_profile()
        subjects = self.list_subjects()
        nodes = self.list_nodes()
        sources = self.list_sources()
        batches = self.list_assessment_batches()
        latest_plan = self.get_study_plan()
        plan_history = self.list_study_plans()
        events = self.list_events(40)
        sessions = self.list_sessions()
        session = self.get_session(session_id) if session_id else (sessions[0] if sessions else None)

        nodes_by_subject: dict[str, list[dict[str, Any]]] = {}
        for n in nodes:
            nodes_by_subject.setdefault(n["subject_id"], []).append(n)
        sources_by_subject: dict[str, list[dict[str, Any]]] = {}
        for src in sources:
            if src.get("subject_id"):
                sources_by_subject.setdefault(src["subject_id"], []).append(src)
        batches_by_subject: dict[str, list[dict[str, Any]]] = {}
        for b in batches:
            batches_by_subject.setdefault(b["subject_id"], []).append(b)
        sessions_by_subject: dict[str, int] = {}
        for sess in sessions:
            psid = sess.get("project_subject_id")
            if psid:
                sessions_by_subject[psid] = sessions_by_subject.get(psid, 0) + 1

        enriched_subjects = []
        for s in subjects:
            snodes = nodes_by_subject.get(s["id"], [])
            ssrcs = sources_by_subject.get(s["id"], [])
            sbatches = batches_by_subject.get(s["id"], [])
            try:
                days_left = (date.fromisoformat(s["exam_date"]) - date.today()).days
            except Exception:
                days_left = 0
            pass_nodes = [n for n in snodes if n["pass_critical"]]
            mastered = sum(1 for n in snodes if n["mastery_status"] == "mastered")
            learning = sum(1 for n in snodes if n["mastery_status"] == "learning")
            weak = sum(1 for n in snodes if n["mastery_status"] == "weak")
            unknown = sum(1 for n in snodes if n["mastery_status"] == "unknown")
            indep_tested = sum(1 for n in snodes if int(n["independent_total"]) > 0)
            open_batches = sum(1 for b in sbatches if b["status"] == "open")
            enriched_subjects.append({
                **s,
                "days_left": days_left,
                "node_count": len(snodes),
                "pass_critical_count": len(pass_nodes),
                "source_count": len(ssrcs),
                "uploaded_count": sum(1 for x in ssrcs if x["kind"] == "uploaded_file"),
                "assessment_count": len(sbatches),
                "open_assessment_count": open_batches,
                "session_count": sessions_by_subject.get(s["id"], 0),
                "stats": {
                    "mastered": mastered,
                    "learning": learning,
                    "weak": weak,
                    "unknown": unknown,
                    "independent_tested": indep_tested,
                    "total_minutes_logged": sum(int(n["study_minutes_logged"]) for n in snodes),
                },
            })

        # Detect past missed days automatically (scheduled_date < today with pending tasks & zero logged activity)
        logged_map = self.logged_minutes_by_day()
        missed_days: list[dict[str, Any]] = []
        if latest_plan and latest_plan.get("tasks"):
            by_past_day: dict[str, list[dict[str, Any]]] = {}
            for t in latest_plan["tasks"]:
                d = str(t["scheduled_date"])
                if d < today:
                    by_past_day.setdefault(d, []).append(t)
            for d in sorted(by_past_day.keys()):
                day_tasks = by_past_day[d]
                pending_tasks = [t for t in day_tasks if t["status"] != "completed"]
                done_tasks = [t for t in day_tasks if t["status"] == "completed"]
                if pending_tasks and not done_tasks and int(logged_map.get(d, 0)) == 0:
                    missed_days.append({
                        "date": d,
                        "pending_count": len(pending_tasks),
                        "pending_minutes": sum(int(t["minutes"]) for t in pending_tasks),
                        "titles": [t["title"] for t in pending_tasks[:4]],
                    })

        return {
            "today": today,
            "session": session,
            "sessions": sessions,
            "learner": profile,
            "subjects": enriched_subjects,
            "knowledge_nodes": nodes,
            "sources": sources,
            "assessments": batches,
            "plan": latest_plan,
            "plan_history": plan_history,
            "missed_days": missed_days,
            "events": events,
            "logged_minutes_by_day": logged_map,
            "memory": self.memory.read_all(),
            "consent": self.get_consent(),
        }

    def reset_workspace(self) -> None:
        consent = self.get_consent()
        preserved_prefs = {}
        if consent["accepted"]:
            preserved_prefs = {"consent_accepted": True, "consent_accepted_at": consent["accepted_at"]}
        with self.transaction() as conn:
            for tbl in (
                "study_tasks", "study_plans", "questions", "assessment_batches",
                "sources", "knowledge_nodes", "study_events", "subjects", "sessions",
            ):
                conn.execute(f"DELETE FROM {tbl}")
            conn.execute(
                "UPDATE learner_profile SET default_daily_minutes = 120, current_level_note = '', "
                "preferences_json = ?, day_budget_overrides_json = '{}', updated_at = ? WHERE id = 1",
                (json.dumps(preserved_prefs, ensure_ascii=False), _now_iso()),
            )
        self.memory.reset()
