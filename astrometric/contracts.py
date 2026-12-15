from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal, Protocol, TypeVar


Goal = Literal["pass", "high"]
Result = Literal["needs_work", "ready"]
GOALS = ("pass", "high")
RESULTS = ("needs_work", "ready")

Request = TypeVar("Request", contravariant=True)
Response = TypeVar("Response", covariant=True)


class Skill(Protocol[Request, Response]):
    def __call__(self, request: Request, /) -> Response: ...


class InputError(ValueError):
    """An input or domain constraint that the caller can correct."""


class SkillError(RuntimeError):
    """A local module failed to complete its operation."""


@dataclass(frozen=True)
class MaterialRequest:
    path: Path
    review: Path | None = None


@dataclass(frozen=True)
class Focus:
    id: str
    label: str
    evidence: Literal["human_review", "structural_group"]
    unit_ids: tuple[str, ...]


@dataclass(frozen=True)
class Material:
    raw: bytes = field(repr=False)
    raw_review: bytes | None = field(repr=False)
    analysis: dict = field(repr=False)
    review: dict | None = field(repr=False)
    focuses: tuple[Focus, ...]


@dataclass(frozen=True)
class StartRequest:
    material_id: str
    title: str
    goal: Goal
    on: date
    exam_date: date
    daily_minutes: int

    def validate(self) -> None:
        if not self.title.strip():
            raise InputError("考试名称不能为空")
        if self.goal not in GOALS:
            raise InputError("目标须为 pass 或 high")
        if self.exam_date <= self.on:
            raise InputError("考试日须晚于建档日")
        if type(self.daily_minutes) is not int or not 1 <= self.daily_minutes <= 1440:
            raise InputError("每日可用时间须为 1 到 1440 分钟")


@dataclass(frozen=True)
class ExamProfile:
    id: str
    material_id: str
    title: str
    goal: Goal
    start_date: date
    exam_date: date
    daily_minutes: int
    focuses: tuple[Focus, ...]


@dataclass(frozen=True)
class StudyEvent:
    id: str
    on: date
    focus_id: str
    result: Result
    minutes: int
    source: Literal["self_report"] = field(default="self_report", init=False)

    def validate(self, profile: ExamProfile) -> None:
        if not self.id.strip():
            raise InputError("学习事件 ID 不能为空")
        if not profile.start_date <= self.on < profile.exam_date:
            raise InputError("学习日期须在建档日至考试日前的区间内")
        if self.focus_id not in {focus.id for focus in profile.focuses}:
            raise InputError("学习范围 ID 不属于此考试档案")
        if self.result not in RESULTS:
            raise InputError("反馈须为 needs_work 或 ready")
        if type(self.minutes) is not int or not 0 <= self.minutes <= 1440:
            raise InputError("反馈用时须为 0 到 1440 分钟")


@dataclass(frozen=True)
class Ability:
    latest_self_report: Result
    reports: int
    last_on: date


@dataclass(frozen=True)
class LearnerState:
    abilities: dict[str, Ability] = field(default_factory=dict)
    minutes_by_day: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class FeedbackRequest:
    state: LearnerState
    event: StudyEvent


@dataclass(frozen=True)
class PlanRequest:
    profile: ExamProfile
    state: LearnerState
    on: date
    version: int
    reason: Literal["initial", "feedback", "date_advanced"]


@dataclass(frozen=True)
class StudyTask:
    on: date
    focus_id: str
    label: str
    minutes: int
    basis: Literal["unknown", "needs_work", "ready"]


@dataclass(frozen=True)
class StudyPlan:
    version: int
    as_of: date
    reason: str
    remaining_days: int
    remaining_minutes: int
    tasks: tuple[StudyTask, ...]
