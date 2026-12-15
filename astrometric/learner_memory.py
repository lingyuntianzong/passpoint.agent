"""Authorized Phase 2 SQLite records. The Phase 1 tables remain separate."""

from dataclasses import asdict, dataclass
from datetime import date
import json
from pathlib import Path
from sqlite3 import Row
from typing import Literal

from .contracts import (
    RESULTS, Ability, ExamProfile, InputError, LearnerState, StartRequest, StudyEvent, StudyPlan, StudyTask,
)
from .phase2_contracts import (
    Assessment, Attempt, CommitProgressRequest, CommitProgressResult, ExamPack, MissedDay,
    PackRef, PlanDecision, ProfileAccess, ProgressSnapshot, ReusableEvidence, ReuseRequest,
    RuleRef, ScoreResult, SourceRef, StudyConstraints,
)
from .storage import Store, decode_focus, encode


SCHEMA_VERSION = 1
SCHEMA = (
    """CREATE TABLE memory_schema (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1), version INTEGER NOT NULL
    )""",
    """CREATE TABLE memory_profiles (
        id TEXT PRIMARY KEY, learner_id TEXT NOT NULL, pack_id TEXT NOT NULL, pack_version TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('active', 'stopped', 'deleted')),
        data TEXT NOT NULL, questions TEXT NOT NULL
    )""",
    """CREATE TABLE memory_progress (
        profile_id TEXT NOT NULL REFERENCES memory_profiles(id), version INTEGER NOT NULL,
        data TEXT NOT NULL, PRIMARY KEY (profile_id, version)
    )""",
    """CREATE TABLE memory_events (
        profile_id TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL,
        payload TEXT NOT NULL, data TEXT NOT NULL, plan_version INTEGER NOT NULL,
        focus_id TEXT, batch_id TEXT, invalidated_version INTEGER,
        PRIMARY KEY (profile_id, id),
        FOREIGN KEY (profile_id, plan_version) REFERENCES memory_progress(profile_id, version),
        FOREIGN KEY (profile_id, invalidated_version) REFERENCES memory_progress(profile_id, version),
        FOREIGN KEY (profile_id, batch_id) REFERENCES memory_batches(profile_id, id)
    )""",
    """CREATE INDEX memory_score_history ON memory_events (profile_id, focus_id, batch_id, plan_version)
        WHERE kind = 'answer'""",
    """CREATE TABLE memory_batches (
        profile_id TEXT NOT NULL REFERENCES memory_profiles(id), id TEXT NOT NULL, focus_id TEXT NOT NULL,
        sequence INTEGER NOT NULL, data TEXT NOT NULL,
        PRIMARY KEY (profile_id, id), UNIQUE (profile_id, focus_id, sequence)
    )""",
    """CREATE TABLE memory_issues (
        profile_id TEXT NOT NULL REFERENCES memory_profiles(id), id TEXT NOT NULL,
        question_id TEXT NOT NULL, batch_id TEXT, data TEXT NOT NULL, capture TEXT,
        PRIMARY KEY (profile_id, id),
        FOREIGN KEY (profile_id, batch_id) REFERENCES memory_batches(profile_id, id)
    )""",
    """CREATE TABLE memory_batch_outcomes (
        profile_id TEXT NOT NULL, batch_id TEXT NOT NULL, plan_version INTEGER NOT NULL, data TEXT NOT NULL,
        PRIMARY KEY (profile_id, batch_id, plan_version),
        FOREIGN KEY (profile_id, batch_id) REFERENCES memory_batches(profile_id, id),
        FOREIGN KEY (profile_id, plan_version) REFERENCES memory_progress(profile_id, version)
    )""",
    """CREATE TABLE memory_exposures (
        profile_id TEXT NOT NULL REFERENCES memory_profiles(id), question_id TEXT NOT NULL,
        first_on TEXT NOT NULL, PRIMARY KEY (profile_id, question_id)
    )""",
    """CREATE TABLE memory_grants (
        target_id TEXT NOT NULL REFERENCES memory_profiles(id), id TEXT NOT NULL,
        source_id TEXT NOT NULL REFERENCES memory_profiles(id), granted_on TEXT NOT NULL,
        revoked_on TEXT, mappings TEXT NOT NULL, PRIMARY KEY (target_id, id)
    )""",
)


@dataclass(frozen=True)
class AnswerSubmission:
    attempt_id: str
    answer: str | None


@dataclass(frozen=True)
class IssuedQuestion:
    access: ProfileAccess
    pack: PackRef
    focus_id: str
    question_id: str
    attempt_id: str
    purpose: Literal["practice", "diagnostic", "retest"]
    issued_on: date
    expires_on: date
    batch_id: str | None = None


@dataclass(frozen=True)
class AnswerExposure:
    access: ProfileAccess
    pack: PackRef
    question_id: str
    on: date


@dataclass(frozen=True)
class BatchAssignment:
    attempt_id: str
    question_id: str


@dataclass(frozen=True)
class BatchSpec:
    id: str
    profile_id: str
    pack: PackRef
    focus_id: str
    purpose: Literal["diagnostic", "retest"]
    opened_on: date
    closes_on: date
    sequence: int
    min_independent: int
    assignments: tuple[BatchAssignment, ...]


@dataclass(frozen=True)
class BatchOutcome:
    batch_id: str
    closed_on: date
    assessment: Assessment
    stale: bool = False


@dataclass(frozen=True)
class StoredScore:
    score: ScoreResult
    batch_id: str | None
    plan_version: int


def _token(value: str) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _in_exam(profile: ExamProfile, on: date) -> bool:
    return type(on) is date and profile.start_date <= on < profile.exam_date


def _pack(row: Row) -> PackRef:
    return PackRef(row["pack_id"], row["pack_version"])


def _profile(row: Row) -> ExamProfile:
    data = json.loads(row["data"])
    data["start_date"] = date.fromisoformat(data["start_date"])
    data["exam_date"] = date.fromisoformat(data["exam_date"])
    data["focuses"] = tuple(decode_focus(focus) for focus in data["focuses"])
    return ExamProfile(**data)


def _decision(data: dict) -> PlanDecision:
    plan = data["plan"]
    plan["as_of"] = date.fromisoformat(plan["as_of"])
    plan["tasks"] = tuple(StudyTask(**{**task, "on": date.fromisoformat(task["on"])}) for task in plan["tasks"])
    return PlanDecision(StudyPlan(**plan), tuple(data["reasons"]), tuple(map(date.fromisoformat, data["confirm_dates"])))


def _assessment(data: dict) -> Assessment:
    return Assessment(**{**data, "pack": PackRef(**data["pack"]), "on": date.fromisoformat(data["on"]),
                         "attempt_ids": tuple(data["attempt_ids"])})


def _attempt(data: dict) -> Attempt:
    return Attempt(**{**data, "pack": PackRef(**data["pack"]), "on": date.fromisoformat(data["on"])})


def _score(data: dict) -> ScoreResult:
    return ScoreResult(**{**data, "attempt": _attempt(data["attempt"]), "source": SourceRef(**data["source"]),
                          "rule": RuleRef(**data["rule"]) if data["rule"] else None})


def _issue(data: dict) -> IssuedQuestion:
    return IssuedQuestion(**{**data, "access": ProfileAccess(**data["access"]), "pack": PackRef(**data["pack"]),
                             "issued_on": date.fromisoformat(data["issued_on"]),
                             "expires_on": date.fromisoformat(data["expires_on"])})


def _batch(data: dict) -> BatchSpec:
    return BatchSpec(**{**data, "pack": PackRef(**data["pack"]), "opened_on": date.fromisoformat(data["opened_on"]),
                        "closes_on": date.fromisoformat(data["closes_on"]),
                        "assignments": tuple(BatchAssignment(**x) for x in data["assignments"])})


def _canonical(event: AnswerSubmission | StudyEvent | MissedDay) -> tuple[str, str, str]:
    if type(event) is AnswerSubmission:
        kind, event_id = "answer", event.attempt_id
        if event.answer is not None and not _token(event.answer):
            raise InputError("作答须为非空选项或显式未作答")
    elif type(event) is StudyEvent:
        kind, event_id = "study", event.id
    elif type(event) is MissedDay:
        kind, event_id = "missed", event.id
    else:
        raise InputError("学习事件类型无效")
    if not _token(event_id):
        raise InputError("学习事件 ID 不能为空")
    if type(event) in (StudyEvent, MissedDay) and type(event.on) is not date:
        raise InputError("学习事件须绑定实际日期")
    if type(event) is MissedDay and type(event.day) is not date:
        raise InputError("漏学事件须指向日期")
    return event_id, kind, json.dumps(asdict(event), default=date.isoformat, ensure_ascii=False, sort_keys=True)


class LearnerMemory:
    """Trusted in-process port. Callers bind the learner before passing ProfileAccess."""

    def __init__(self, path: Path):
        self._store = Store(path)
        self._db = self._store.db
        try:
            with self._store.transaction():
                tables = {row[0] for row in self._db.execute(
                    "SELECT name FROM sqlite_schema WHERE type = 'table' AND name GLOB 'memory_*'"
                )}
                if not tables:
                    for statement in SCHEMA:
                        self._db.execute(statement)
                    self._db.execute("INSERT INTO memory_schema VALUES (1, ?)", (SCHEMA_VERSION,))
                else:
                    expected = {statement.split()[2] for statement in SCHEMA if statement.startswith("CREATE TABLE")}
                    row = self._db.execute(
                        "SELECT version FROM memory_schema WHERE singleton = 1",
                    ).fetchone() if tables == expected else None
                    if row is None or row[0] != SCHEMA_VERSION:
                        raise InputError("学习档案扩展版本不受支持")
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._store.close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def _owned(self, access: ProfileAccess, *, active: bool = True) -> Row:
        if not _token(access.learner_id) or not _token(access.profile_id):
            raise InputError("档案不可访问")
        row = self._db.execute(
            "SELECT * FROM memory_profiles WHERE id = ? AND learner_id = ?",
            (access.profile_id, access.learner_id),
        ).fetchone()
        if row is None or (active and row["status"] != "active"):
            raise InputError("档案不可访问")
        return row

    def _revision(self, profile_id: str, version: int | None = None) -> Row:
        if version is None:
            row = self._db.execute(
                "SELECT * FROM memory_progress WHERE profile_id = ? ORDER BY version DESC LIMIT 1", (profile_id,),
            ).fetchone()
        else:
            if type(version) is not int or version < 1:
                raise InputError("找不到计划版本")
            row = self._db.execute(
                "SELECT * FROM memory_progress WHERE profile_id = ? AND version = ?", (profile_id, version),
            ).fetchone()
        if row is None:
            raise InputError("找不到计划版本")
        return row

    def _save_revision(self, profile_id, constraints, decision, state, assessments, invalidated=(), *,
                       planning_basis: str | None = None) -> None:
        data = {"constraints": asdict(constraints), "decision": asdict(decision), "state": asdict(state),
                "assessments": [asdict(item) for item in assessments], "invalidated_attempt_ids": invalidated}
        if planning_basis is not None:
            data["planning_basis"] = planning_basis
        self._db.execute(
            "INSERT INTO memory_progress VALUES (?, ?, ?)", (profile_id, decision.plan.version, encode(data)),
        )

    @staticmethod
    def _check_progress(profile, constraints, decision, state) -> None:
        focus_ids = {item.id for item in profile.focuses}
        on = decision.plan.as_of
        if type(on) is not date or on < profile.start_date:
            raise InputError("计划日期不能早于建档")
        if any(not _in_exam(profile, day) for day, _ in constraints.day_budgets):
            raise InputError("单日预算超出考试范围")
        if any(not _in_exam(profile, task.on) or task.on < on or task.focus_id not in focus_ids
               or type(task.minutes) is not int or task.minutes < 1 for task in decision.plan.tasks):
            raise InputError("计划任务超出档案范围")
        if any(not _in_exam(profile, day) or day >= on for day in decision.confirm_dates):
            raise InputError("待确认日期超出档案范围")
        if any(key not in focus_ids or item.latest_self_report not in RESULTS or not _in_exam(profile, item.last_on)
               or item.last_on > on or type(item.reports) is not int or item.reports < 1
               for key, item in state.abilities.items()):
            raise InputError("自报状态超出档案范围")
        for day_key, minutes in state.minutes_by_day.items():
            try:
                day = date.fromisoformat(day_key)
            except (TypeError, ValueError):
                raise InputError("学习用时须关联 ISO 日期") from None
            if (day.isoformat() != day_key or not _in_exam(profile, day) or day > on
                    or type(minutes) is not int or minutes < 0):
                raise InputError("学习用时超出档案范围")

    def create_profile(
        self, access: ProfileAccess, profile: ExamProfile, pack: ExamPack, constraints: StudyConstraints,
        decision: PlanDecision, state: LearnerState | None = None, *, planning_basis: str | None = None,
        question_policy: dict[str, tuple[str, str]] | None = None,
    ) -> None:
        """Enroll a new owned profile, storing only the trusted question binding metadata."""
        if not _token(access.learner_id) or not _token(access.profile_id) or access.profile_id != profile.id:
            raise InputError("档案不可访问")
        StartRequest(profile.material_id, profile.title, profile.goal, profile.start_date, profile.exam_date,
                     profile.daily_minutes).validate()
        if not _token(pack.ref.id) or not _token(pack.ref.version):
            raise InputError("题包 ID 及版本不能为空")
        state = state if state is not None else LearnerState()
        if (type(decision.plan.version) is not int or decision.plan.version != 1
                or decision.plan.as_of != profile.start_date
                or (constraints.goal, constraints.daily_minutes) != (profile.goal, profile.daily_minutes)):
            raise InputError("建档须包含与初始档案一致的第 1 版计划")
        self._check_progress(profile, constraints, decision, state)
        focuses = {item.id: item for item in profile.focuses}
        if len(focuses) != len(profile.focuses) or any(not _token(key) for key in focuses):
            raise InputError("学习范围 ID 须非空且唯一")
        rules = {rule.ref: rule for rule in pack.rules}
        if len(rules) != len(pack.rules) or any(not _token(ref.id) or not _token(ref.version) for ref in rules):
            raise InputError("题包评分规则 ID 及版本须有效且唯一")
        questions = {}
        for item in pack.questions:
            focus = focuses.get(item.focus_id)
            if (not _token(item.id) or item.id in questions or focus is None
                    or item.source.unit_id not in focus.unit_ids
                    or not item.choices or any(not _token(choice) for choice in item.choices)
                    or len(set(item.choices)) != len(item.choices)):
                raise InputError("题目、来源或学习范围与档案不一致")
            rule = rules.get(item.rule)
            if item.rule is not None and (rule is None or not _token(item.review_ref) or rule.answer not in item.choices):
                raise InputError("题目缺少有效评分规则绑定")
            questions[item.id] = {"focus": item.focus_id, "source": asdict(item.source), "choices": item.choices,
                                  "rule": asdict(item.rule) if item.rule else None,
                                  "max_points": rule.max_points if rule else None}
        if question_policy:
            if (not question_policy.keys() <= questions.keys()
                    or any(item["rule"] is not None and key not in question_policy for key, item in questions.items())):
                raise InputError("可评题目缺少题族或用途审核")
            family_purposes = {}
            for key, (family, purpose) in question_policy.items():
                if (not _token(family) or purpose not in ("practice", "diagnostic", "retest")
                        or family_purposes.setdefault(family, purpose) != purpose):
                    raise InputError("题族与用途不匹配")
                questions[key].update(family=family, purpose=purpose)
        with self._store.transaction():
            if self._db.execute("SELECT 1 FROM memory_profiles WHERE id = ?", (profile.id,)).fetchone():
                raise InputError("档案不可创建")
            self._db.execute(
                "INSERT INTO memory_profiles VALUES (?, ?, ?, ?, 'active', ?, ?)",
                (profile.id, access.learner_id, pack.ref.id, pack.ref.version, encode(asdict(profile)), encode(questions)),
            )
            self._save_revision(profile.id, constraints, decision, state, (), planning_basis=planning_basis)

    def read_progress(self, access: ProfileAccess) -> ProgressSnapshot:
        with self._store.transaction(immediate=False):
            row = self._owned(access)
            current = self._revision(access.profile_id)
            data = json.loads(current["data"])
            decisions = self._db.execute(
                "SELECT data FROM memory_events WHERE profile_id = ? AND kind = 'missed' ORDER BY plan_version",
                (access.profile_id,),
            )
            constraints = data["constraints"]
            constraints["day_budgets"] = tuple((date.fromisoformat(day), minutes)
                                               for day, minutes in constraints["day_budgets"])
            state = data["state"]
            recorded_missed = {json.loads(item["data"])["day"] for item in decisions}
            missed = tuple(date.fromisoformat(day) for day in sorted(recorded_missed)
                           if not state["minutes_by_day"].get(day, 0))
            state["abilities"] = {
                key: Ability(**{**item, "last_on": date.fromisoformat(item["last_on"])})
                for key, item in state["abilities"].items()
            }
            return ProgressSnapshot(
                _profile(row), _pack(row), StudyConstraints(**constraints), LearnerState(**state),
                _decision(data["decision"]), tuple(map(_assessment, data["assessments"])), missed,
            )

    def read_plan(self, access: ProfileAccess, version: int) -> PlanDecision:
        with self._store.transaction(immediate=False):
            self._owned(access)
            if version is None:
                raise InputError("找不到计划版本")
            return _decision(json.loads(self._revision(access.profile_id, version)["data"])["decision"])

    def read_planning_basis(self, access: ProfileAccess, version: int) -> str | None:
        """Read the input fingerprint saved with this plan revision, when available."""
        with self._store.transaction(immediate=False):
            self._owned(access)
            return json.loads(self._revision(access.profile_id, version)["data"]).get("planning_basis")

    def _check_scope(self, row, pack: PackRef, focus_id: str) -> None:
        if _pack(row) != pack or focus_id not in {item.id for item in _profile(row).focuses}:
            raise InputError("题包版本或学习范围与档案不符")

    def _question(self, row: Row, question_id: str) -> dict:
        question = json.loads(row["questions"]).get(question_id)
        if question is None:
            raise InputError("题目与档案不符")
        return question

    def _exposed_families(self, row: Row, on: date | None = None) -> set[str]:
        # The same learner and exam ID can appear in more than one fixed edition.
        exposed = self._db.execute(
            """SELECT p.questions, e.question_id, e.first_on FROM memory_exposures e
               JOIN memory_profiles p ON p.id = e.profile_id
               WHERE p.learner_id = ? AND p.pack_id = ?""",
            (row["learner_id"], row["pack_id"]),
        )
        families = set()
        for item in exposed:
            if on is not None and date.fromisoformat(item["first_on"]) > on:
                continue
            family = json.loads(item["questions"]).get(item["question_id"], {}).get("family")
            if family is not None:
                families.add(family)
        return families

    def read_exposed_families(self, access: ProfileAccess) -> set[str]:
        with self._store.transaction(immediate=False):
            return self._exposed_families(self._owned(access))

    def _save_issue(self, row: Row, access: ProfileAccess, issue: IssuedQuestion) -> None:
        profile = _profile(row)
        self._check_scope(row, issue.pack, issue.focus_id)
        question = self._question(row, issue.question_id)
        if (issue.access != access or not _token(issue.attempt_id) or question["focus"] != issue.focus_id
                or not _in_exam(profile, issue.issued_on) or not _in_exam(profile, issue.expires_on)
                or issue.issued_on > issue.expires_on):
            raise InputError("发题归属、时间或题目范围无效")
        if question["rule"] is None:
            raise InputError("发题须使用已审核的评分规则")
        family = question.get("family")
        if family is not None and question["purpose"] != issue.purpose:
            raise InputError("发题用途与审核的题族用途不匹配")
        if family is None:
            old = self._db.execute("SELECT data FROM memory_issues WHERE profile_id = ? AND question_id = ?",
                                   (access.profile_id, issue.question_id))
        else:
            old = self._db.execute(
                """SELECT i.data FROM memory_issues i
                   JOIN json_each(?) AS q ON q.key = i.question_id
                   WHERE i.profile_id = ? AND json_extract(q.value, '$.family') = ?""",
                (row["questions"], access.profile_id, family),
            )
        old_issues = tuple(_issue(json.loads(item["data"])) for item in old)
        exposed = self._db.execute(
            "SELECT 1 FROM memory_exposures WHERE profile_id = ? AND question_id = ?",
            (access.profile_id, issue.question_id),
        ).fetchone()
        if issue.purpose != "practice" and (old_issues or exposed
                                             or family is not None and family in self._exposed_families(row)):
            raise InputError("独立测评须使用从未发出或曝光的独立题目")
        if issue.purpose == "practice" and any(
            item.purpose != "practice" and issue.issued_on <= item.expires_on for item in old_issues
        ):
            raise InputError("独立测评有效期内不能把保留题发为练习")
        if self._event(access.profile_id, issue.attempt_id) or self._db.execute(
            "SELECT 1 FROM memory_issues WHERE profile_id = ? AND id = ?", (access.profile_id, issue.attempt_id),
        ).fetchone():
            raise InputError("作答 ID 已被占用")
        self._db.execute(
            "INSERT INTO memory_issues VALUES (?, ?, ?, ?, ?, NULL)",
            (access.profile_id, issue.attempt_id, issue.question_id, issue.batch_id, encode(asdict(issue))),
        )

    def register_practice(self, access: ProfileAccess, issue: IssuedQuestion) -> None:
        with self._store.transaction():
            row = self._owned(access)
            if issue.purpose != "practice" or issue.batch_id is not None:
                raise InputError("独立测评发题须通过批次登记")
            self._save_issue(row, access, issue)

    def register_batch(self, access: ProfileAccess, batch: BatchSpec, issues: tuple[IssuedQuestion, ...]) -> None:
        with self._store.transaction():
            row = self._owned(access)
            profile = _profile(row)
            self._check_scope(row, batch.pack, batch.focus_id)
            roster = {(item.attempt_id, item.question_id) for item in batch.assignments}
            if (batch.profile_id != access.profile_id or not _token(batch.id) or batch.purpose not in ("diagnostic", "retest")
                    or not _in_exam(profile, batch.opened_on) or not _in_exam(profile, batch.closes_on)
                    or batch.opened_on > batch.closes_on or type(batch.sequence) is not int or batch.sequence < 1
                    or type(batch.min_independent) is not int or not 1 <= batch.min_independent <= len(roster)
                    or len({item.attempt_id for item in batch.assignments}) != len(batch.assignments)
                    or len({item.question_id for item in batch.assignments}) != len(batch.assignments)
                    or len(issues) != len(roster) or {(item.attempt_id, item.question_id) for item in issues} != roster):
                raise InputError("诊断批次或固定题目名单无效")
            if self._db.execute(
                "SELECT 1 FROM memory_batches WHERE profile_id = ? AND (id = ? OR (focus_id = ? AND sequence = ?))",
                (access.profile_id, batch.id, batch.focus_id, batch.sequence),
            ).fetchone():
                raise InputError("诊断批次 ID 或范围次序已存在")
            self._db.execute(
                "INSERT INTO memory_batches VALUES (?, ?, ?, ?, ?)",
                (access.profile_id, batch.id, batch.focus_id, batch.sequence, encode(asdict(batch))),
            )
            for item in issues:
                if ((item.batch_id, item.pack, item.focus_id, item.purpose) !=
                        (batch.id, batch.pack, batch.focus_id, batch.purpose)
                        or not _in_exam(profile, item.issued_on) or not _in_exam(profile, item.expires_on)
                        or not batch.opened_on <= item.issued_on <= item.expires_on <= batch.closes_on):
                    raise InputError("发题与诊断批次不符")
                self._save_issue(row, access, item)

    def _get_batch(self, profile_id: str, batch_id: str) -> BatchSpec:
        row = self._db.execute(
            "SELECT data FROM memory_batches WHERE profile_id = ? AND id = ?", (profile_id, batch_id),
        ).fetchone()
        if row is None:
            raise InputError("找不到档案的诊断批次")
        return _batch(json.loads(row["data"]))

    def read_batch(self, access: ProfileAccess, batch_id: str) -> BatchSpec:
        with self._store.transaction(immediate=False):
            self._owned(access)
            return self._get_batch(access.profile_id, batch_id)

    def read_batches(self, access: ProfileAccess, pack: PackRef) -> tuple[BatchSpec, ...]:
        with self._store.transaction(immediate=False):
            row = self._owned(access)
            if pack != _pack(row):
                raise InputError("题包版本与档案不符")
            rows = self._db.execute(
                "SELECT data FROM memory_batches WHERE profile_id = ? ORDER BY focus_id, sequence",
                (access.profile_id,),
            )
            return tuple(_batch(json.loads(item["data"])) for item in rows)

    def _issued(self, profile_id: str, attempt_id: str) -> Row:
        row = self._db.execute(
            "SELECT * FROM memory_issues WHERE profile_id = ? AND id = ?", (profile_id, attempt_id),
        ).fetchone()
        if row is None:
            raise InputError("找不到档案的发题记录")
        return row

    def read_issue(self, access: ProfileAccess, attempt_id: str) -> IssuedQuestion:
        with self._store.transaction(immediate=False):
            self._owned(access)
            return _issue(json.loads(self._issued(access.profile_id, attempt_id)["data"]))

    def read_question_history(
        self, access: ProfileAccess, pack: PackRef,
    ) -> tuple[tuple[IssuedQuestion, ...], tuple[AnswerExposure, ...]]:
        with self._store.transaction(immediate=False):
            row = self._owned(access)
            if pack != _pack(row):
                raise InputError("题包版本与档案不符")
            issued = tuple(_issue(json.loads(item["data"])) for item in self._db.execute(
                "SELECT data FROM memory_issues WHERE profile_id = ? ORDER BY id", (access.profile_id,),
            ))
            exposures = tuple(AnswerExposure(access, pack, item["question_id"], date.fromisoformat(item["first_on"]))
                              for item in self._db.execute(
                                  "SELECT question_id, first_on FROM memory_exposures WHERE profile_id = ? ORDER BY question_id",
                                  (access.profile_id,),
                              ))
            return issued, exposures

    def record_exposure(self, access: ProfileAccess, attempt_id: str, on: date) -> None:
        """Record exposure before disclosing feedback for a committed practice answer."""
        with self._store.transaction():
            profile = _profile(self._owned(access))
            issue = _issue(json.loads(self._issued(access.profile_id, attempt_id)["data"]))
            event = self._event(access.profile_id, attempt_id)
            if issue.purpose != "practice" or event is None or event["kind"] != "answer":
                raise InputError("只可披露已提交练习的答案")
            attempt = _score(json.loads(event["data"])).attempt
            saved = self._db.execute(
                """SELECT first_on FROM memory_exposures WHERE profile_id = ? AND question_id = ?""",
                (access.profile_id, issue.question_id),
            ).fetchone()
            if not _in_exam(profile, on) or on < attempt.on:
                raise InputError("答案曝光日期无效")
            if saved and date.fromisoformat(saved["first_on"]) <= on:
                return
            later_capture = self._db.execute(
                "SELECT capture FROM memory_issues WHERE profile_id = ? AND question_id = ? AND capture IS NOT NULL",
                (access.profile_id, issue.question_id),
            )
            if any(date.fromisoformat(json.loads(item["capture"])["on"]) > on for item in later_capture):
                raise InputError("不能回写与已冻结作答记录冲突的答案曝光")
            self._db.execute(
                """INSERT INTO memory_exposures VALUES (?, ?, ?)
                   ON CONFLICT(profile_id, question_id) DO UPDATE SET first_on = excluded.first_on""",
                (access.profile_id, issue.question_id, on.isoformat()),
            )

    def capture_answer(self, access: ProfileAccess, event: AnswerSubmission, on: date) -> Attempt:
        """Freeze actual response day and exposure before scoring. Unscored captures have no receipt."""
        with self._store.transaction():
            row = self._owned(access)
            attempt_id, kind, payload = _canonical(event)
            if kind != "answer":
                raise InputError("需要规范作答事件")
            self._receipt(access.profile_id, attempt_id, kind, payload)
            stored = self._issued(access.profile_id, attempt_id)
            if stored["capture"] is not None:
                attempt = _attempt(json.loads(stored["capture"]))
                if attempt.answer != event.answer:
                    raise InputError("同一事件 ID 的类型或载荷不同")
                return attempt
            issue = _issue(json.loads(stored["data"]))
            if not _in_exam(_profile(row), on) or not issue.issued_on <= on <= issue.expires_on:
                raise InputError("作答超出发题有效期")
            if event.answer is not None and event.answer not in self._question(row, issue.question_id)["choices"]:
                raise InputError("作答不在出题选项内")
            exposure = self._db.execute(
                "SELECT 1 FROM memory_exposures WHERE profile_id = ? AND question_id = ? AND first_on <= ?",
                (access.profile_id, issue.question_id, on.isoformat()),
            ).fetchone()
            family = self._question(row, issue.question_id).get("family")
            answer_seen = exposure is not None or family is not None and family in self._exposed_families(row, on)
            attempt = Attempt(attempt_id, access.profile_id, issue.pack, issue.question_id, on, issue.purpose,
                              answer_seen, event.answer)
            self._db.execute(
                "UPDATE memory_issues SET capture = ? WHERE profile_id = ? AND id = ?",
                (encode(asdict(attempt)), access.profile_id, attempt_id),
            )
            return attempt

    def read_captured_answer(self, access: ProfileAccess, attempt_id: str) -> Attempt | None:
        with self._store.transaction(immediate=False):
            self._owned(access)
            data = self._issued(access.profile_id, attempt_id)["capture"]
            return _attempt(json.loads(data)) if data is not None else None

    def _event(self, profile_id, event_id) -> Row | None:
        return self._db.execute(
            "SELECT * FROM memory_events WHERE profile_id = ? AND id = ?", (profile_id, event_id),
        ).fetchone()

    def _receipt(self, profile_id, event_id, kind, payload) -> CommitProgressResult | None:
        row = self._event(profile_id, event_id)
        if row is None:
            return None
        if (row["kind"], row["payload"]) != (kind, payload):
            raise InputError("同一事件 ID 的类型或载荷不同")
        return CommitProgressResult(row["plan_version"], duplicate=True)

    def read_receipt(
        self, access: ProfileAccess, event: AnswerSubmission | StudyEvent | MissedDay,
    ) -> CommitProgressResult | None:
        with self._store.transaction(immediate=False):
            self._owned(access)
            event_id, kind, payload = _canonical(event)
            receipt = self._receipt(access.profile_id, event_id, kind, payload)
            pending = self._db.execute(
                "SELECT capture FROM memory_issues WHERE profile_id = ? AND id = ?", (access.profile_id, event_id),
            ).fetchone()
            if pending is not None and (kind != "answer" or (
                pending["capture"] is not None and json.loads(pending["capture"])["answer"] != event.answer
            )):
                raise InputError("同一事件 ID 的类型或载荷不同")
            return receipt


    def _score_commit(self, row: Row, event: ScoreResult, plan_on: date) -> str | None:
        attempt = event.attempt
        profile_id = row["id"]
        self._check_scope(row, attempt.pack, event.focus_id)
        issue = self._issued(profile_id, attempt.id)
        capture = issue["capture"]
        if capture is None or _attempt(json.loads(capture)) != attempt or attempt.on > plan_on:
            raise InputError("评分与可信作答记录或计划截至日不符")
        question = self._question(row, attempt.question_id)
        if question["focus"] != event.focus_id or SourceRef(**question["source"]) != event.source:
            raise InputError("评分与固定题包的范围或来源不符")
        if event.rule is not None and asdict(event.rule) != question["rule"]:
            raise InputError("评分规则与固定题包版本不符")
        if event.status == "scored" and event.max_points != question["max_points"]:
            raise InputError("评分满分与固定规则不符")
        return issue["batch_id"]

    def _check_assessment(
        self, row: Row, item: Assessment, on: date, version: int, *, batch_id: str | None = None,
    ) -> None:
        profile_id = row["id"]
        self._check_scope(row, item.pack, item.focus_id)
        if item.profile_id != profile_id or not _in_exam(_profile(row), item.on) or item.on > on:
            raise InputError("诊断证据与档案或计划截至日不符")
        scores = []
        question_ids = set()
        found_batches = set()
        for event_id in item.attempt_ids:
            event = self._event(profile_id, event_id)
            if (event is None or event["kind"] != "answer" or event["focus_id"] != item.focus_id
                    or event["plan_version"] > version
                    or (event["invalidated_version"] is not None and event["invalidated_version"] <= version)
                    or (batch_id is not None and event["batch_id"] != batch_id)):
                raise InputError("诊断引用不存在、已更正或不在原有批次内的评分")
            result = _score(json.loads(event["data"]))
            if (result.status != "scored" or not result.independent or result.attempt.on > item.on
                    or result.attempt.question_id in question_ids):
                raise InputError("诊断须由截至日内不同题目的独立评分支持")
            question_ids.add(result.attempt.question_id)
            found_batches.add(event["batch_id"])
            scores.append(result)
        if scores and ((item.points, item.max_points) != (
            sum(score.points for score in scores), sum(score.max_points for score in scores)
        ) or len(found_batches) > 1):
            raise InputError("诊断分值或批次与保存的独立评分不一致")

    def _save_outcome(self, row: Row, item: BatchOutcome, on: date, version: int) -> None:
        profile_id = row["id"]
        batch = self._get_batch(profile_id, item.batch_id)
        if (item.stale or type(item.closed_on) is not date or not batch.opened_on <= item.closed_on <= on
                or item.assessment.focus_id != batch.focus_id):
            raise InputError("诊断完成记录与原有批次不符")
        self._check_assessment(row, item.assessment, on, version, batch_id=item.batch_id)
        previous = self._db.execute(
            """SELECT data FROM memory_batch_outcomes WHERE profile_id = ? AND batch_id = ?
               ORDER BY plan_version DESC LIMIT 1""", (profile_id, item.batch_id),
        ).fetchone()
        if previous and json.loads(previous["data"])["closed_on"] != item.closed_on.isoformat():
            raise InputError("批次完成日期不可重写")
        if item.assessment.attempt_ids and len(item.assessment.attempt_ids) < batch.min_independent:
            raise InputError("批次证据未达到最低独立题数")
        if item.closed_on <= batch.closes_on and not all(
            (event := self._event(profile_id, assignment.attempt_id))
            and event["kind"] == "answer"
            and date.fromisoformat(json.loads(event["data"])["attempt"]["on"]) <= item.closed_on
            for assignment in batch.assignments
        ):
            raise InputError("批次未到截止日且题目尚未全部入库")
        self._db.execute(
            "INSERT INTO memory_batch_outcomes VALUES (?, ?, ?, ?)",
            (profile_id, item.batch_id, version, encode(asdict(item))),
        )

    def read_batch_outcome(
        self, access: ProfileAccess, batch_id: str, *, through_version: int | None = None,
    ) -> BatchOutcome | None:
        with self._store.transaction(immediate=False):
            self._owned(access)
            self._get_batch(access.profile_id, batch_id)
            version = self._revision(access.profile_id, through_version)["version"]
            row = self._db.execute(
                """SELECT data FROM memory_batch_outcomes WHERE profile_id = ? AND batch_id = ? AND plan_version <= ?
                   ORDER BY plan_version DESC LIMIT 1""", (access.profile_id, batch_id, version),
            ).fetchone()
            if row is None:
                return None
            data = json.loads(row["data"])
            assessment = _assessment(data["assessment"])
            stale = any((invalid := self._event(access.profile_id, event_id)["invalidated_version"])
                        is not None and invalid <= version for event_id in assessment.attempt_ids)
            if stale:
                assessment = Assessment(assessment.profile_id, assessment.pack, assessment.focus_id, assessment.on)
            return BatchOutcome(batch_id, date.fromisoformat(data["closed_on"]), assessment, stale)

    def commit_progress(self, request: CommitProgressRequest) -> CommitProgressResult:
        return self._commit(request, (), ())

    def commit_assessed_progress(
        self, request: CommitProgressRequest, *, batch_outcomes: tuple[BatchOutcome, ...],
        planning_basis: str | None = None,
    ) -> CommitProgressResult:
        """Module-local extension for atomic batch outcomes alongside the shared commit."""
        return self._commit(request, batch_outcomes, (), planning_basis=planning_basis)

    def correct_progress(
        self, request: CommitProgressRequest, *, invalidate_attempt_ids: tuple[str, ...] = (),
        batch_outcomes: tuple[BatchOutcome, ...] = (),
    ) -> CommitProgressResult:
        if request.event is not None:
            raise InputError("更正须单独提交并保留旧版")
        return self._commit(request, batch_outcomes, invalidate_attempt_ids)

    def _commit(self, request, batch_outcomes, invalidate_attempt_ids, *,
                planning_basis: str | None = None) -> CommitProgressResult:
        access, event = request.access, request.event
        with self._store.transaction():
            row = self._owned(access)
            profile = _profile(row)
            profile_id = access.profile_id
            part = None
            if event is not None:
                raw = AnswerSubmission(event.attempt.id, event.attempt.answer) if type(event) is ScoreResult else event
                event_id, kind, payload = _canonical(raw)
                existing = self._receipt(profile_id, event_id, kind, payload)
                if existing is not None:
                    if kind == "answer" and (type(event) is not ScoreResult or
                            event != _score(json.loads(self._event(profile_id, event_id)["data"]))):
                        raise InputError("同一评分事件与原有可信记录不符")
                    return existing
                part = event_id, kind, payload

            latest = self._revision(profile_id)
            version = request.decision.plan.version
            if (type(request.expected_plan_version) is not int or request.expected_plan_version != latest["version"]
                    or type(version) is not int or version != latest["version"] + 1):
                raise InputError("计划版本冲突，请重新读取")
            on = request.decision.plan.as_of
            if type(on) is not date or on < date.fromisoformat(json.loads(latest["data"])["decision"]["plan"]["as_of"]):
                raise InputError("计划日期不能回退")
            self._check_progress(profile, request.constraints, request.decision, request.state)
            if len({item.focus_id for item in request.assessments}) != len(request.assessments):
                raise InputError("每个学习范围最多有一个活跃诊断")
            if len({item.batch_id for item in batch_outcomes}) != len(batch_outcomes):
                raise InputError("同一批次不能在同一版重复提交")

            self._save_revision(profile_id, request.constraints, request.decision, request.state, request.assessments,
                                invalidate_attempt_ids, planning_basis=planning_basis)
            if part is not None:
                event_id, kind, payload = part
                focus_id = None
                batch_id = None
                if kind == "answer":
                    if type(event) is not ScoreResult:
                        raise InputError("须提供与可信作答记录一致的评分")
                    focus_id = event.focus_id
                    batch_id = self._score_commit(row, event, on)
                else:
                    if self._db.execute(
                        "SELECT 1 FROM memory_issues WHERE profile_id = ? AND id = ?", (profile_id, event_id),
                    ).fetchone():
                        raise InputError("同一事件 ID 的类型或载荷不同")
                    if kind == "study":
                        event.validate(profile)
                        if event.on > on:
                            raise InputError("学习事件晚于计划截至日")
                    elif not _in_exam(profile, event.day) or not event.day < event.on <= on:
                        raise InputError("漏学确认须指向档案内已过去的日期")
                self._db.execute(
                    """INSERT INTO memory_events
                       (profile_id, id, kind, payload, data, plan_version, focus_id, batch_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (profile_id, event_id, kind, payload, encode(asdict(event)), version, focus_id, batch_id),
                )
            for event_id in invalidate_attempt_ids:
                updated = self._db.execute(
                    """UPDATE memory_events SET invalidated_version = ?
                       WHERE profile_id = ? AND id = ? AND kind = 'answer' AND invalidated_version IS NULL""",
                    (version, profile_id, event_id),
                )
                if updated.rowcount != 1:
                    raise InputError("无法更正不存在或已更正的评分")
            for item in request.assessments:
                self._check_assessment(row, item, on, version)
            for outcome in batch_outcomes:
                self._save_outcome(row, outcome, on, version)
            return CommitProgressResult(version, duplicate=False)

    def _scores(self, profile_id: str, version: int, focus_id: str, batch_id: str | None = None):
        statement = """SELECT data, batch_id, plan_version FROM memory_events
                       WHERE profile_id = ? AND kind = 'answer' AND focus_id = ? AND plan_version <= ?
                          AND (invalidated_version IS NULL OR invalidated_version > ?)"""
        params = (profile_id, focus_id, version, version)
        if batch_id is not None:
            statement += " AND batch_id = ?"
            params += (batch_id,)
        rows = self._db.execute(statement + " ORDER BY plan_version, id", params)
        return tuple(StoredScore(_score(json.loads(row["data"])), row["batch_id"], row["plan_version"]) for row in rows)

    def read_scoring_history(
        self, access: ProfileAccess, pack: PackRef, focus_id: str, *, batch_id: str | None = None,
        through_version: int | None = None,
    ) -> tuple[StoredScore, ...]:
        with self._store.transaction(immediate=False):
            row = self._owned(access)
            self._check_scope(row, pack, focus_id)
            if batch_id is not None and self._get_batch(access.profile_id, batch_id).focus_id != focus_id:
                raise InputError("诊断批次与学习范围不符")
            version = self._revision(access.profile_id, through_version)["version"]
            return self._scores(access.profile_id, version, focus_id, batch_id)

    def read_score(self, access: ProfileAccess, attempt_id: str) -> StoredScore | None:
        with self._store.transaction(immediate=False):
            self._owned(access)
            row = self._event(access.profile_id, attempt_id)
            if row is None or row["kind"] != "answer" or row["invalidated_version"] is not None:
                return None
            return StoredScore(_score(json.loads(row["data"])), row["batch_id"], row["plan_version"])

    def read_assessment_activity_days(
        self, access: ProfileAccess, pack: PackRef, *, through_version: int | None = None,
    ) -> tuple[date, ...]:
        with self._store.transaction(immediate=False):
            row = self._owned(access)
            if _pack(row) != pack:
                raise InputError("题包版本与档案不符")
            version = self._revision(access.profile_id, through_version)["version"]
            scores = (record.score for focus in _profile(row).focuses
                      for record in self._scores(access.profile_id, version, focus.id))
            return tuple(sorted({score.attempt.on for score in scores if score.independent and score.status == "scored"}))

    def read_study_history(
        self, access: ProfileAccess, *, through_version: int | None = None,
    ) -> tuple[StudyEvent | MissedDay, ...]:
        with self._store.transaction(immediate=False):
            self._owned(access)
            version = self._revision(access.profile_id, through_version)["version"]
            rows = self._db.execute(
                """SELECT data, kind FROM memory_events WHERE profile_id = ? AND kind IN ('study', 'missed')
                   AND plan_version <= ? ORDER BY plan_version, id""", (access.profile_id, version),
            )
            result = []
            for row in rows:
                data = json.loads(row["data"])
                data["on"] = date.fromisoformat(data["on"])
                if row["kind"] == "study":
                    data.pop("source")
                    result.append(StudyEvent(**data))
                else:
                    result.append(MissedDay(**{**data, "day": date.fromisoformat(data["day"])}))
            return tuple(result)

    def grant_reuse(
        self, target: ProfileAccess, source_profile_id: str, grant_id: str,
        mappings: tuple[tuple[str, str], ...], on: date,
    ) -> None:
        with self._store.transaction():
            target_row = self._owned(target)
            source_row = self._owned(ProfileAccess(target.learner_id, source_profile_id))
            source_ids = {item.id for item in _profile(source_row).focuses}
            target_ids = {item.id for item in _profile(target_row).focuses}
            if (source_row["pack_id"] == target_row["pack_id"] or not _token(grant_id) or type(on) is not date
                    or not mappings or len(set(mappings)) != len(mappings)
                    or any(source not in source_ids or destination not in target_ids for source, destination in mappings)):
                raise InputError("授权须绑定同一学习者的不同考试及明确相关范围")
            if self._db.execute(
                "SELECT 1 FROM memory_grants WHERE target_id = ? AND id = ?", (target.profile_id, grant_id),
            ).fetchone():
                raise InputError("授权 ID 已存在")
            self._db.execute(
                "INSERT INTO memory_grants VALUES (?, ?, ?, ?, NULL, ?)",
                (target.profile_id, grant_id, source_profile_id, on.isoformat(), encode(mappings)),
            )

    def revoke_reuse(self, target: ProfileAccess, grant_id: str, on: date) -> None:
        with self._store.transaction():
            self._owned(target, active=False)
            revoked = self._db.execute(
                """UPDATE memory_grants SET revoked_on = ? WHERE target_id = ? AND id = ? AND revoked_on IS NULL
                   AND granted_on <= ?""",
                (on.isoformat(), target.profile_id, grant_id, on.isoformat()),
            ) if type(on) is date else None
            if revoked is None or revoked.rowcount != 1:
                raise InputError("找不到可撤销的授权")

    def read_reusable_evidence(self, request: ReuseRequest) -> tuple[ReusableEvidence, ...]:
        access = request.target
        with self._store.transaction(immediate=False):
            target = self._owned(access)
            source = self._owned(ProfileAccess(access.learner_id, request.source_profile_id), active=False)
            self._check_scope(target, _pack(target), request.target_focus_id)
            if source["status"] != "active" or target["pack_id"] == source["pack_id"]:
                return ()
            grants = self._db.execute(
                """SELECT id, mappings FROM memory_grants WHERE target_id = ? AND source_id = ? AND revoked_on IS NULL
                   ORDER BY granted_on DESC, id""", (access.profile_id, request.source_profile_id),
            )
            version = self._revision(source["id"])["version"]
            evidence = {}
            for grant in grants:
                for focus_id, destination in json.loads(grant["mappings"]):
                    if destination != request.target_focus_id:
                        continue
                    for record in self._scores(source["id"], version, focus_id):
                        score = record.score
                        if score.independent and score.status == "scored":
                            attempt = score.attempt
                            evidence.setdefault((focus_id, attempt.question_id), ReusableEvidence(
                                source["id"], focus_id, destination, attempt.id, attempt.on,
                                score.points, score.max_points, grant["id"],
                            ))
            return tuple(evidence.values())

    def set_profile_status(
        self, access: ProfileAccess, status: Literal["active", "stopped", "deleted"], on: date,
    ) -> None:
        """Logical deletion immediately disables use and revokes reuse, while preserving rollback data."""
        with self._store.transaction():
            row = self._owned(access, active=False)
            if status not in ("active", "stopped", "deleted") or type(on) is not date:
                raise InputError("档案访问状态或日期无效")
            if row["status"] == "deleted" and status == "stopped":
                raise InputError("已删除档案须先明确恢复")
            if status == "deleted":
                self._db.execute(
                    """UPDATE memory_grants SET revoked_on = MAX(granted_on, ?)
                       WHERE revoked_on IS NULL AND (target_id = ? OR source_id = ?)""",
                    (on.isoformat(), access.profile_id, access.profile_id),
                )
            self._db.execute("UPDATE memory_profiles SET status = ? WHERE id = ?", (status, access.profile_id))
