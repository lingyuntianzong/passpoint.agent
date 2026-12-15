"""In-process work package contracts. The Phase 1 CLI and SQLite formats are independent."""

from dataclasses import dataclass, field
from datetime import date
import re
from typing import Literal

from .contracts import GOALS, ExamProfile, Goal, InputError, LearnerState, Skill, StudyEvent, StudyPlan


@dataclass(frozen=True)
class PackRef:
    id: str
    version: str


@dataclass(frozen=True)
class SourceRef:
    sha256: str
    unit_id: str
    line: int | None = None
    page: int | None = None

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256) or not self.unit_id.strip():
            raise InputError("来源须包含 SHA-256 和资料单元 ID")
        positions = (position for position in (self.line, self.page) if position is not None)
        if any(type(position) is not int or position < 1 for position in positions):
            raise InputError("原文页码和行号须从 1 开始")
        if self.line is None and self.page is None:
            raise InputError("来源须包含原文行号或页码")


@dataclass(frozen=True)
class RuleRef:
    id: str
    version: str


@dataclass(frozen=True)
class Question:
    id: str
    focus_id: str
    prompt: str
    choices: tuple[str, ...]
    source: SourceRef
    review_ref: str | None = None
    rule: RuleRef | None = None

    def __post_init__(self) -> None:
        if self.rule is not None and not self.review_ref:
            raise InputError("评分规则须关联可追溯的审核记录")


@dataclass(frozen=True)
class ScoringRule:
    ref: RuleRef
    answer: str = field(repr=False)
    max_points: int

    def __post_init__(self) -> None:
        if not self.answer.strip() or not valid_points(0, self.max_points):
            raise InputError("客观题规则须包含答案和正整数满分")


@dataclass(frozen=True)
class ExamPack:
    ref: PackRef
    use: Literal["synthetic", "authorized_local"]
    questions: tuple[Question, ...]
    rules: tuple[ScoringRule, ...] = field(repr=False)
    authorization_ref: str | None = None

    def __post_init__(self) -> None:
        if self.use not in ("synthetic", "authorized_local"):
            raise InputError("题包使用范围无效")
        if self.use == "authorized_local" and not (self.authorization_ref or "").strip():
            raise InputError("本地授权题包须提供许可记录引用")


@dataclass(frozen=True)
class Attempt:
    id: str
    profile_id: str
    pack: PackRef
    question_id: str
    on: date
    purpose: Literal["practice", "diagnostic", "retest"]
    answer_seen: bool
    answer: str | None = field(repr=False)


@dataclass(frozen=True)
class ScoreRequest:
    pack: ExamPack
    attempt: Attempt


@dataclass(frozen=True)
class ScoreResult:
    attempt: Attempt
    focus_id: str
    source: SourceRef
    status: Literal["scored", "unanswered", "unscorable"]
    rule: RuleRef | None = None
    points: int | None = None
    max_points: int | None = None

    def __post_init__(self) -> None:
        if self.status not in ("scored", "unanswered", "unscorable"):
            raise InputError("作答评分状态无效")
        if (self.status == "unanswered") != (self.attempt.answer is None):
            raise InputError("未作答状态须与作答记录一致")
        if self.status == "scored":
            if self.rule is None or not valid_points(self.points, self.max_points):
                raise InputError("评分须有规则版本及有效分值")
        elif self.points is not None or self.max_points is not None:
            raise InputError("未产生客观评分时分值须为空")

    @property
    def independent(self) -> bool:
        return self.attempt.purpose in ("diagnostic", "retest") and not self.attempt.answer_seen


def valid_points(points: int | None, max_points: int | None) -> bool:
    return type(points) is int and type(max_points) is int and 0 <= points <= max_points and max_points > 0


@dataclass(frozen=True)
class DiagnosisRequest:
    profile_id: str
    pack: PackRef
    focus_id: str
    on: date
    scores: tuple[ScoreResult, ...]


@dataclass(frozen=True)
class Assessment:
    profile_id: str
    pack: PackRef
    focus_id: str
    on: date
    attempt_ids: tuple[str, ...] = ()
    points: int | None = None
    max_points: int | None = None

    def __post_init__(self) -> None:
        if self.attempt_ids:
            if len(set(self.attempt_ids)) != len(self.attempt_ids) or not valid_points(self.points, self.max_points):
                raise InputError("客观诊断须有唯一证据引用和有效分值")
        elif self.points is not None or self.max_points is not None:
            raise InputError("缺少独立评分证据时诊断分值须为空")


@dataclass(frozen=True)
class StudyConstraints:
    goal: Goal
    daily_minutes: int
    day_budgets: tuple[tuple[date, int], ...] = ()

    def __post_init__(self) -> None:
        if self.goal not in GOALS or type(self.daily_minutes) is not int or not 1 <= self.daily_minutes <= 1440:
            raise InputError("目标模式或每日分钟预算无效")
        days = {day for day, _ in self.day_budgets}
        if len(days) != len(self.day_budgets):
            raise InputError("同一天不能设置多个预算")
        if any(type(minutes) is not int or not 0 <= minutes <= 1440 for _, minutes in self.day_budgets):
            raise InputError("单日预算须为 0 到 1440 的整数分钟")


@dataclass(frozen=True)
class PlanningRequest:
    profile: ExamProfile
    pack: PackRef
    constraints: StudyConstraints
    state: LearnerState
    on: date
    version: int
    trigger: Literal["initial", "review", "feedback", "assessment", "constraints_changed"]
    assessments: tuple[Assessment, ...] = ()
    confirmed_missed: tuple[date, ...] = ()


@dataclass(frozen=True)
class PlanDecision:
    plan: StudyPlan
    reasons: tuple[str, ...]
    confirm_dates: tuple[date, ...] = ()


@dataclass(frozen=True)
class MissedDay:
    id: str
    day: date
    on: date


@dataclass(frozen=True)
class ProfileAccess:
    learner_id: str
    profile_id: str


@dataclass(frozen=True)
class ProgressSnapshot:
    profile: ExamProfile
    pack: PackRef
    constraints: StudyConstraints
    state: LearnerState
    decision: PlanDecision
    assessments: tuple[Assessment, ...] = ()
    confirmed_missed: tuple[date, ...] = ()


@dataclass(frozen=True)
class CommitProgressRequest:
    access: ProfileAccess
    expected_plan_version: int
    constraints: StudyConstraints
    decision: PlanDecision
    state: LearnerState
    event: StudyEvent | ScoreResult | MissedDay | None = None
    assessments: tuple[Assessment, ...] = ()


@dataclass(frozen=True)
class CommitProgressResult:
    applied_plan_version: int
    duplicate: bool


@dataclass(frozen=True)
class ReuseRequest:
    target: ProfileAccess
    source_profile_id: str
    target_focus_id: str


@dataclass(frozen=True)
class ReusableEvidence:
    source_profile_id: str
    source_focus_id: str
    target_focus_id: str
    evidence_ref: str
    on: date
    points: int
    max_points: int
    grant_ref: str


LoadExamPack = Skill[PackRef, ExamPack]
ScoreAttempt = Skill[ScoreRequest, ScoreResult]
Diagnose = Skill[DiagnosisRequest, Assessment]
PlanStudy = Skill[PlanningRequest, PlanDecision]
ReadProgress = Skill[ProfileAccess, ProgressSnapshot]
CommitProgress = Skill[CommitProgressRequest, CommitProgressResult]
ReadReusableEvidence = Skill[ReuseRequest, tuple[ReusableEvidence, ...]]
