from contextlib import contextmanager
from dataclasses import asdict
from datetime import date
import json
from pathlib import Path
import sqlite3

from .contracts import Ability, ExamProfile, Focus, InputError, LearnerState, Material, StudyEvent, StudyPlan


SCHEMA_VERSION = 1
APPLICATION_ID = 0x41535452
SCHEMA = """
CREATE TABLE IF NOT EXISTS materials (
    id TEXT PRIMARY KEY, raw BLOB NOT NULL, raw_review BLOB,
    analysis TEXT NOT NULL, review TEXT, focuses TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profiles (
    id TEXT PRIMARY KEY, material_id TEXT NOT NULL REFERENCES materials(id),
    title TEXT NOT NULL, goal TEXT NOT NULL, start_date TEXT NOT NULL,
    exam_date TEXT NOT NULL, daily_minutes INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS learner_states (
    profile_id TEXT PRIMARY KEY REFERENCES profiles(id), data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS study_plans (
    profile_id TEXT NOT NULL REFERENCES profiles(id), version INTEGER NOT NULL,
    data TEXT NOT NULL, PRIMARY KEY (profile_id, version)
);
CREATE TABLE IF NOT EXISTS study_events (
    profile_id TEXT NOT NULL REFERENCES profiles(id), id TEXT NOT NULL,
    plan_version INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY (profile_id, id),
    FOREIGN KEY (profile_id, plan_version) REFERENCES study_plans(profile_id, version)
);
"""


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=date.isoformat)


def decode_focus(data: dict) -> Focus:
    return Focus(data["id"], data["label"], data["evidence"], tuple(data["unit_ids"]))


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys = ON")
            with self.transaction():
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                app_id = self.db.execute("PRAGMA application_id").fetchone()[0]
                if version == 0 and app_id == 0:
                    if self.db.execute(
                        "SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 1",
                    ).fetchone():
                        raise InputError("指定的 SQLite 文件已有其他应用的数据")
                    for statement in SCHEMA.strip().split(";"):
                        if statement.strip():
                            self.db.execute(statement)
                    self.db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
                    self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                elif app_id != APPLICATION_ID or version != SCHEMA_VERSION:
                    raise InputError("SQLite 数据库版本不受此程序支持")
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def transaction(self, *, immediate: bool = True):
        self.db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def save_material(self, material_id: str, material: Material) -> None:
        self.db.execute(
            "INSERT INTO materials VALUES (?, ?, ?, ?, ?, ?)",
            (material_id, material.raw, material.raw_review, encode(material.analysis),
             encode(material.review), encode([asdict(focus) for focus in material.focuses])),
        )

    def material(self, material_id: str, evidence: bool = False) -> dict:
        row = self.db.execute(
            "SELECT analysis, review, focuses FROM materials WHERE id = ?", (material_id,),
        ).fetchone()
        if row is None:
            raise InputError("找不到考试资料 ID")
        analysis = json.loads(row["analysis"])
        review = json.loads(row["review"])
        report = {
            "id": material_id, "source": analysis["source"], "stats": analysis["stats"],
            "review_attached": review is not None, "focuses": json.loads(row["focuses"]),
        }
        if evidence:
            report.update(automatic_analysis=analysis, human_review=review)
        return report

    def focuses(self, material_id: str) -> tuple[Focus, ...]:
        row = self.db.execute("SELECT focuses FROM materials WHERE id = ?", (material_id,)).fetchone()
        if row is None:
            raise InputError("找不到考试资料 ID")
        return tuple(decode_focus(data) for data in json.loads(row["focuses"]))

    def save_profile(self, profile: ExamProfile) -> None:
        self.db.execute(
            "INSERT INTO profiles VALUES (?, ?, ?, ?, ?, ?, ?)",
            (profile.id, profile.material_id, profile.title, profile.goal,
             profile.start_date.isoformat(), profile.exam_date.isoformat(), profile.daily_minutes),
        )

    def profile(self, profile_id: str) -> ExamProfile:
        row = self.db.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
        if row is None:
            raise InputError("找不到考试档案 ID")
        return ExamProfile(
            row["id"], row["material_id"], row["title"], row["goal"],
            date.fromisoformat(row["start_date"]), date.fromisoformat(row["exam_date"]),
            row["daily_minutes"], self.focuses(row["material_id"]),
        )

    def save_state(self, profile_id: str, state: LearnerState) -> None:
        self.db.execute(
            """INSERT INTO learner_states VALUES (?, ?)
               ON CONFLICT(profile_id) DO UPDATE SET data = excluded.data""",
            (profile_id, encode(asdict(state))),
        )

    def state(self, profile_id: str) -> LearnerState:
        row = self.db.execute(
            "SELECT data FROM learner_states WHERE profile_id = ?", (profile_id,),
        ).fetchone()
        data = json.loads(row["data"])
        abilities = {
            key: Ability(value["latest_self_report"], value["reports"], date.fromisoformat(value["last_on"]))
            for key, value in data["abilities"].items()
        }
        return LearnerState(abilities, data["minutes_by_day"])

    def save_plan(self, profile_id: str, plan: StudyPlan) -> None:
        self.db.execute(
            "INSERT INTO study_plans VALUES (?, ?, ?)",
            (profile_id, plan.version, encode(asdict(plan))),
        )

    def plan(self, profile_id: str, version: int | None = None) -> dict:
        if version is None:
            row = self.db.execute(
                "SELECT data FROM study_plans WHERE profile_id = ? ORDER BY version DESC LIMIT 1",
                (profile_id,),
            ).fetchone()
        else:
            row = self.db.execute(
                "SELECT data FROM study_plans WHERE profile_id = ? AND version = ?",
                (profile_id, version),
            ).fetchone()
        if row is None:
            raise InputError("找不到计划版本")
        return json.loads(row["data"])

    def save_event(self, profile_id: str, event: StudyEvent, plan_version: int) -> None:
        self.db.execute(
            "INSERT INTO study_events VALUES (?, ?, ?, ?)",
            (profile_id, event.id, plan_version, encode(asdict(event))),
        )

    def event(self, profile_id: str, event_id: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT data, plan_version FROM study_events WHERE profile_id = ? AND id = ?",
            (profile_id, event_id),
        ).fetchone()

    def events(self, profile_id: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT data, plan_version FROM study_events WHERE profile_id = ? ORDER BY plan_version",
            (profile_id,),
        )
        return [{**json.loads(row["data"]), "plan_version": row["plan_version"]} for row in rows]
