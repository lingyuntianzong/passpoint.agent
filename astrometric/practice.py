"""Trusted local issuance, exposure and evidence-based practice feedback."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Literal
from uuid import uuid4

from .assessment import _check_profile, _nonblank, _question, _scoring_rule, score_attempt
from .contracts import ExamProfile, InputError
from .phase2_contracts import (
    Attempt, ExamPack, PackRef, ProfileAccess, Question, RuleRef, ScoreRequest, ScoreResult, SourceRef,
)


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
class IssuanceResult:
    issues: tuple[IssuedQuestion, ...]
    available: int
    shortfall: int


@dataclass(frozen=True)
class VisibleQuestion:
    id: str
    prompt: str
    choices: tuple[str, ...]


@dataclass(frozen=True)
class PracticeFeedback:
    answer: str
    explanation: str
    next_step: str
    source: SourceRef
    review_ref: str
    rule: RuleRef
    exposure: AnswerExposure


@dataclass(frozen=True)
class ReviewedExplanation:
    pack: PackRef
    question_id: str
    source: SourceRef
    review_ref: str
    rule: RuleRef
    text: str


def _new_id() -> str:
    return uuid4().hex


def _check_access(access: ProfileAccess, profile: ExamProfile) -> None:
    if not _nonblank(access.learner_id) or access.profile_id != profile.id:
        raise InputError("学习者或考试档案绑定无效")


def _check_issue_policy(purpose: str, batch_id: str | None) -> None:
    if purpose == "practice" and batch_id is None:
        return
    if purpose in ("diagnostic", "retest") and _nonblank(batch_id):
        return
    raise InputError("练习须与独立测评分开，诊断及复测须绑定批次")


def _issued_question(
    access: ProfileAccess, profile: ExamProfile, pack: ExamPack, issue: IssuedQuestion,
) -> Question:
    _check_access(access, profile)
    if (issue.access != access or issue.pack != pack.ref or not _nonblank(issue.attempt_id)
            or type(issue.issued_on) is not date or type(issue.expires_on) is not date
            or issue.issued_on > issue.expires_on):
        raise InputError("发题记录、档案、题包版本或有效期不匹配")
    _check_issue_policy(issue.purpose, issue.batch_id)
    question = _question(pack, issue.question_id)
    if question.focus_id != issue.focus_id or _scoring_rule(pack, question) is None:
        raise InputError("发题范围不匹配或缺少已审核评分依据")
    _check_profile(profile, issue.focus_id, issue.issued_on, question.source.unit_id)
    _check_profile(profile, issue.focus_id, issue.expires_on)
    return question


def _check_day(issue: IssuedQuestion, on: date) -> None:
    if type(on) is not date or not issue.issued_on <= on <= issue.expires_on:
        raise InputError("操作日期超出发题有效期")


def _exposed_questions(
    access: ProfileAccess, pack: ExamPack, exposures: tuple[AnswerExposure, ...], on: date,
) -> set[str]:
    exposed = set()
    for exposure in exposures:
        if (exposure.access != access or exposure.pack != pack.ref
                or type(exposure.on) is not date or exposure.on > on or not _nonblank(exposure.question_id)):
            raise InputError("答案曝光记录的档案、版本或日期无效")
        exposed.add(exposure.question_id)
    return exposed


def issue_questions(
    access: ProfileAccess, profile: ExamProfile, pack: ExamPack, focus_id: str, /, *,
    purpose: Literal["practice", "diagnostic", "retest"], issued_on: date, expires_on: date, count: int,
    issued_history: tuple[IssuedQuestion, ...], exposures: tuple[AnswerExposure, ...],
    batch_id: str | None = None, retest_reserve: int = 1, new_id: Callable[[], str] = _new_id,
    question_policy: dict[str, tuple[str, str]] | None = None,
    exposed_families: set[str] | None = None,
) -> IssuanceResult:
    """Propose a fixed roster. The trusted host must persist all bindings before disclosure."""
    _check_access(access, profile)
    _check_issue_policy(purpose, batch_id)
    if type(issued_on) is not date or type(expires_on) is not date or expires_on < issued_on:
        raise InputError("发题有效期无效")
    if type(count) is not int or count < 1 or type(retest_reserve) is not int or retest_reserve < 0:
        raise InputError("发题数或复测保留数无效")
    _check_profile(profile, focus_id, issued_on)
    _check_profile(profile, focus_id, expires_on)
    policy = question_policy or {}

    def identity(question_id: str) -> tuple[str, str]:
        item = policy.get(question_id)
        return ("family", item[0]) if item else ("question", question_id)

    used = {identity(question_id) for question_id in _exposed_questions(access, pack, exposures, issued_on)}
    used.update(("family", family) for family in exposed_families or ())
    by_id = {}
    open_measurement = set()
    for old in issued_history:
        _issued_question(access, profile, pack, old)
        if old.issued_on > issued_on or by_id.setdefault(old.attempt_id, old) != old:
            raise InputError("发题历史时间或作答 ID 冲突")
        if batch_id is not None and old.batch_id == batch_id:
            raise InputError("测评批次题目已登记")
        used.add(identity(old.question_id))
        if old.purpose != "practice" and issued_on <= old.expires_on:
            open_measurement.add(identity(old.question_id))
    reusable = []
    fresh = []
    fresh_families = set()
    for item in sorted(pack.questions, key=lambda question: question.id):
        if item.focus_id != focus_id or (policy and policy.get(item.id, (None, None))[1] != purpose):
            continue
        question = _question(pack, item.id)
        _check_profile(profile, focus_id, issued_on, question.source.unit_id)
        if _scoring_rule(pack, question) is not None:
            family = identity(question.id)
            if family not in used and (purpose == "practice" or family not in fresh_families):
                fresh.append(question.id)
                fresh_families.add(family)
            elif purpose == "practice" and family not in open_measurement:
                reusable.append(question.id)
    if not policy and purpose != "retest" and retest_reserve:
        fresh = fresh[:max(0, len(fresh) - retest_reserve)]
    available = sorted(reusable) + fresh
    if len(available) < count:
        return IssuanceResult((), len(available), count - len(available))
    issues = []
    for question_id in available[:count]:
        attempt_id = new_id()
        if not _nonblank(attempt_id) or attempt_id in by_id:
            raise InputError("生成的作答 ID 为空或重复")
        issue = IssuedQuestion(access, pack.ref, focus_id, question_id, attempt_id,
                               purpose, issued_on, expires_on, batch_id)
        issues.append(issue)
        by_id[attempt_id] = issue
    return IssuanceResult(tuple(issues), len(available), 0)


def visible_question(
    access: ProfileAccess, profile: ExamProfile, pack: ExamPack, issue: IssuedQuestion, on: date, /,
) -> VisibleQuestion:
    question = _issued_question(access, profile, pack, issue)
    _check_day(issue, on)
    return VisibleQuestion(question.id, question.prompt, question.choices)


def capture_attempt(
    access: ProfileAccess, profile: ExamProfile, pack: ExamPack, issue: IssuedQuestion,
    answer: str | None, on: date, /, *, exposures: tuple[AnswerExposure, ...],
) -> Attempt:
    """Bind an answer using server activity day and its trusted capture-time exposure snapshot."""
    question = _issued_question(access, profile, pack, issue)
    _check_day(issue, on)
    if answer is not None and (not isinstance(answer, str) or answer not in question.choices):
        raise InputError("作答须为题目选项中的规范值")
    exposed = _exposed_questions(access, pack, exposures, on)
    return Attempt(issue.attempt_id, access.profile_id, pack.ref, question.id, on,
                   issue.purpose, question.id in exposed, answer)


def reveal_practice_feedback(
    access: ProfileAccess, profile: ExamProfile, pack: ExamPack, issue: IssuedQuestion,
    score: ScoreResult, on: date, /, *, reviewed_explanation: ReviewedExplanation | None = None,
) -> PracticeFeedback:
    """Return permitted practice feedback and the exposure to persist before displaying it."""
    question = _issued_question(access, profile, pack, issue)
    attempt = score.attempt
    if (issue.purpose != "practice" or attempt.purpose != "practice"
            or (attempt.id, attempt.profile_id, attempt.pack, attempt.question_id)
            != (issue.attempt_id, access.profile_id, issue.pack, issue.question_id)):
        raise InputError("只允许查看当前已提交练习的答案")
    _check_day(issue, attempt.on)
    if type(on) is not date or on < attempt.on:
        raise InputError("答案展示日不可早于实际作答日")
    _check_profile(profile, question.focus_id, on)
    rule = _scoring_rule(pack, question)
    if rule is None or score_attempt(ScoreRequest(pack, attempt), profile=profile) != score:
        raise InputError("练习缺少可追溯的实际评分依据")
    if score.status == "unanswered":
        explanation = "本次未作答。请对照审核过的标准答案。"
    elif score.points == score.max_points:
        explanation = "所选选项与审核过的标准答案一致。"
    else:
        explanation = "所选选项与审核过的标准答案不同。"
    if reviewed_explanation is not None:
        binding = (pack.ref, question.id, question.source, question.review_ref, rule.ref)
        reviewed_binding = (reviewed_explanation.pack, reviewed_explanation.question_id, reviewed_explanation.source,
                            reviewed_explanation.review_ref, reviewed_explanation.rule)
        if reviewed_binding != binding or not _nonblank(reviewed_explanation.text):
            raise InputError("讲解与当前题包、题源、审核或评分规则不匹配")
        explanation += reviewed_explanation.text.strip()
    return PracticeFeedback(rule.answer, explanation, "结合标明的资料位置复习，再尝试尚未发出的独立题。",
                            question.source, question.review_ref, rule.ref,
                            AnswerExposure(access, pack.ref, question.id, on))
