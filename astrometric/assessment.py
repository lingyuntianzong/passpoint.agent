"""Deterministic objective scoring and diagnosis from trusted in-process records."""

from dataclasses import dataclass, replace
from datetime import date
from typing import Literal

from .contracts import ExamProfile, InputError
from .phase2_contracts import (
    Assessment, Attempt, DiagnosisRequest, ExamPack, PackRef, Question, RuleRef,
    ScoreRequest, ScoreResult, ScoringRule, SourceRef, valid_points,
)


def _nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _validate_pack_ref(ref: PackRef) -> None:
    if not isinstance(ref, PackRef) or not _nonblank(ref.id) or not _nonblank(ref.version):
        raise InputError("题包 ID 和版本不能为空")


def _valid_rule_ref(ref: RuleRef | None) -> bool:
    return isinstance(ref, RuleRef) and _nonblank(ref.id) and _nonblank(ref.version)


def _validate_attempt(attempt: Attempt) -> None:
    if not isinstance(attempt, Attempt) or not all(
        _nonblank(value) for value in (attempt.id, attempt.profile_id, attempt.question_id)
    ):
        raise InputError("作答 ID、档案和题目不能为空")
    _validate_pack_ref(attempt.pack)
    if type(attempt.on) is not date or attempt.purpose not in ("practice", "diagnostic", "retest"):
        raise InputError("作答日期或用途无效")
    if type(attempt.answer_seen) is not bool or (attempt.answer is not None and not isinstance(attempt.answer, str)):
        raise InputError("作答选项或曝光状态无效")


def _check_profile(profile: ExamProfile, focus_id: str, on: date, unit_id: str | None = None) -> None:
    focus = next((focus for focus in profile.focuses if focus.id == focus_id), None)
    if focus is None or (unit_id is not None and unit_id not in focus.unit_ids):
        raise InputError("题目来源或学习范围不属于此考试档案")
    if not profile.start_date <= on < profile.exam_date:
        raise InputError("日期须在建档日至考试日前的区间内")


def _question(pack: ExamPack, question_id: str) -> Question:
    _validate_pack_ref(pack.ref)
    if not _nonblank(question_id):
        raise InputError("题目 ID 不能为空")
    matches = [question for question in pack.questions if question.id == question_id]
    if len(matches) != 1:
        raise InputError("题目不存在或 ID 重复")
    question = matches[0]
    if (not _nonblank(question.focus_id) or not _nonblank(question.prompt) or not isinstance(question.source, SourceRef)
            or not isinstance(question.choices, tuple) or not question.choices
            or any(not _nonblank(choice) for choice in question.choices)
            or len(set(question.choices)) != len(question.choices)):
        raise InputError("题目范围、题干或选项无效")
    return question


def _scoring_rule(pack: ExamPack, question: Question) -> ScoringRule | None:
    ref = question.rule
    if not _nonblank(question.review_ref) or not _valid_rule_ref(ref):
        return None
    matches = [rule for rule in pack.rules if rule.ref == ref]
    if len(matches) > 1:
        raise InputError("题包含重复评分规则版本")
    if matches and matches[0].answer in question.choices and valid_points(0, matches[0].max_points):
        return matches[0]
    return None


def score_attempt(request: ScoreRequest, /, *, profile: ExamProfile | None = None) -> ScoreResult:
    """Score an authorized attempt. Owners of the frozen port enforce profile access upstream."""
    pack, attempt = request.pack, request.attempt
    _validate_attempt(attempt)
    if attempt.pack != pack.ref:
        raise InputError("作答绑定的题包版本不匹配")
    question = _question(pack, attempt.question_id)
    if profile is not None:
        if profile.id != attempt.profile_id:
            raise InputError("作答档案不匹配")
        _check_profile(profile, question.focus_id, attempt.on, question.source.unit_id)
    rule = _scoring_rule(pack, question)
    rule_ref = rule.ref if rule is not None else None
    if attempt.answer is None:
        return ScoreResult(attempt, question.focus_id, question.source, "unanswered", rule_ref)
    if attempt.answer not in question.choices:
        raise InputError("作答须为题目选项中的规范值")
    if rule is None:
        return ScoreResult(attempt, question.focus_id, question.source, "unscorable")
    points = rule.max_points if attempt.answer == rule.answer else 0
    return ScoreResult(attempt, question.focus_id, question.source, "scored", rule.ref, points, rule.max_points)


def _unique_scores(request: DiagnosisRequest) -> tuple[ScoreResult, ...]:
    _validate_pack_ref(request.pack)
    if not _nonblank(request.profile_id) or not _nonblank(request.focus_id) or type(request.on) is not date:
        raise InputError("诊断档案、范围或截至日无效")
    scope = (request.profile_id, request.pack, request.focus_id)
    scores = {}
    for score in request.scores:
        if not isinstance(score, ScoreResult):
            raise InputError("诊断证据须为可信评分结果")
        attempt = score.attempt
        _validate_attempt(attempt)
        if (attempt.profile_id, attempt.pack, score.focus_id) != scope or attempt.on > request.on:
            raise InputError("诊断证据超出档案、题包、范围或日期")
        if not isinstance(score.source, SourceRef) or (score.status == "scored" and not _valid_rule_ref(score.rule)):
            raise InputError("诊断证据缺少有效的来源或评分规则版本")
        if scores.setdefault(attempt.id, score) != score:
            raise InputError("同一作答 ID 出现不同评分载荷")
    return tuple(scores.values())


def _summarize(request: DiagnosisRequest, scores: tuple[ScoreResult, ...]) -> Assessment:
    independent = {}
    for score in sorted(scores, key=lambda item: (item.attempt.on, item.attempt.id)):
        if score.status == "scored" and score.independent:
            independent.setdefault(score.attempt.question_id, score)
    if not independent:
        return Assessment(request.profile_id, request.pack, request.focus_id, request.on)
    attempt_ids = tuple(sorted(score.attempt.id for score in independent.values()))
    points = sum(score.points for score in independent.values())
    maximum = sum(score.max_points for score in independent.values())
    return Assessment(request.profile_id, request.pack, request.focus_id, request.on, attempt_ids, points, maximum)


def diagnose(request: DiagnosisRequest, /) -> Assessment:
    """Aggregate an authorized scope. The frozen shape does not establish a measurement batch."""
    return _summarize(request, _unique_scores(request))


@dataclass(frozen=True)
class BatchAssignment:
    attempt_id: str
    question_id: str


@dataclass(frozen=True)
class BatchSpec:
    """One trusted, fixed measurement roster in one exam profile and learning scope."""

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

    def __post_init__(self) -> None:
        _validate_pack_ref(self.pack)
        if not all(_nonblank(value) for value in (self.id, self.profile_id, self.focus_id)):
            raise InputError("批次 ID、档案和范围不能为空")
        if (self.purpose not in ("diagnostic", "retest") or type(self.opened_on) is not date
                or type(self.closes_on) is not date or self.closes_on < self.opened_on
                or type(self.sequence) is not int or self.sequence < 1):
            raise InputError("批次用途、有效期或可信顺序无效")
        if (type(self.min_independent) is not int or not isinstance(self.assignments, tuple)
                or not 1 <= self.min_independent <= len(self.assignments)):
            raise InputError("批次最少独立题数超出已登记题目数")
        attempt_ids = set()
        question_ids = set()
        for assignment in self.assignments:
            if (not isinstance(assignment, BatchAssignment) or not _nonblank(assignment.attempt_id)
                    or not _nonblank(assignment.question_id) or assignment.attempt_id in attempt_ids
                    or assignment.question_id in question_ids):
                raise InputError("批次题目和作答 ID 须非空且各自唯一")
            attempt_ids.add(assignment.attempt_id)
            question_ids.add(assignment.question_id)


@dataclass(frozen=True)
class BatchResult:
    batch: BatchSpec
    status: Literal["open", "insufficient", "complete"]
    completed_on: date | None
    received: int
    independent_count: int
    assessment: Assessment


def evaluate_batch(
    batch: BatchSpec, scores: tuple[ScoreResult, ...], as_of: date, /, *,
    pack: ExamPack, completed_on: date | None = None,
) -> BatchResult:
    """Evaluate persisted scores and optionally keep the already recorded closure day."""
    if type(as_of) is not date or as_of < batch.opened_on or pack.ref != batch.pack:
        raise InputError("批次评估日或题包版本无效")
    assignments = {item.attempt_id: item.question_id for item in batch.assignments}
    for question_id in assignments.values():
        question = _question(pack, question_id)
        if question.focus_id != batch.focus_id:
            raise InputError("批次题目超出学习范围")
    request = DiagnosisRequest(batch.profile_id, batch.pack, batch.focus_id, as_of, scores)
    unique = _unique_scores(request)
    for score in unique:
        attempt = score.attempt
        if (assignments.get(attempt.id) != attempt.question_id or attempt.purpose != batch.purpose
                or not batch.opened_on <= attempt.on <= batch.closes_on):
            raise InputError("评分不属于此批次的原发题或作答日期")
        if score_attempt(ScoreRequest(pack, attempt)) != score:
            raise InputError("评分、来源或规则与固定题包不匹配")

    all_received = len(unique) == len(assignments)
    if completed_on is not None:
        if type(completed_on) is not date or not batch.opened_on <= completed_on <= as_of:
            raise InputError("记录的批次完成日无效")
        if any(score.attempt.on > completed_on for score in unique):
            raise InputError("实际作答日不可晚于已完成的批次日期")
    elif all_received or as_of > batch.closes_on:
        completed_on = as_of

    cutoff = min(as_of if completed_on is None else completed_on, batch.closes_on)
    request = replace(request, on=cutoff)
    candidate = _summarize(request, unique)
    count = len(candidate.attempt_ids)
    status = "open"
    if completed_on is not None:
        status = "complete" if count >= batch.min_independent else "insufficient"
    assessment = candidate if status == "complete" else _summarize(request, ())
    return BatchResult(batch, status, completed_on, len(unique), count, assessment)


def active_diagnosis(results: tuple[BatchResult, ...], /) -> BatchResult | None:
    """Select the latest eligible batch for one scope, retaining its evidence and membership."""
    if not results:
        return None
    first = results[0].batch
    scope = (first.profile_id, first.pack, first.focus_id)
    by_id = {}
    sequences = {}
    attempts = {}
    questions = {}
    for result in results:
        batch = result.batch
        if (batch.profile_id, batch.pack, batch.focus_id) != scope:
            raise InputError("活跃诊断只能比较同一档案、题包版本和范围")
        if by_id.setdefault(batch.id, result) != result or sequences.setdefault(batch.sequence, batch.id) != batch.id:
            raise InputError("批次 ID 或可信顺序冲突")
        for assignment in batch.assignments:
            if (attempts.setdefault(assignment.attempt_id, batch.id) != batch.id
                    or questions.setdefault(assignment.question_id, batch.id) != batch.id):
                raise InputError("不同测评批次不能重复使用同一作答或题目")
    eligible = (result for result in by_id.values() if result.status == "complete")
    return max(eligible, key=lambda result: (result.batch.opened_on, result.batch.sequence), default=None)
