"""Local business entry point for a learner bound by a trusted host."""

from collections import Counter
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import date
import logging
from typing import Literal, Protocol

from .adaptive_planning import describe_plan_changes, plan_study
from .agent import run_skill
from .assessment import diagnose, score_attempt
from .contracts import (
    ExamProfile, FeedbackRequest, InputError, LearnerState, Result, Skill, SkillError, StudyEvent, StudyPlan,
)
from .exam_pack import ExamPackCatalog
from .learner_memory import AnswerSubmission, LearnerMemory, StoredScore
from .local_runtime import LocalPlanner, LocalRuntime, PlanningEvidence, QuestionOffers
from .model import AbilitySummary, ModelGateway, ModelRequest, TASK_KINDS, TaskSummary
from .phase2_contracts import (
    Assessment, Attempt, CommitProgress, CommitProgressRequest, CommitProgressResult,
    Diagnose, DiagnosisRequest, ExamPack, LoadExamPack, MissedDay, PackRef, PlanDecision,
    PlanningRequest, PlanStudy, ProfileAccess, ProgressSnapshot, Question, ReadProgress,
    ReadReusableEvidence, ReusableEvidence, ReuseRequest, ScoreAttempt, ScoreRequest,
    RuleRef, ScoreResult, SourceRef, StudyConstraints,
)
from .practice import PracticeFeedback, VisibleQuestion as PracticeQuestion
from .study import record_feedback


logger = logging.getLogger(__name__)
UNAVAILABLE_PROFILE = "学习档案不可访问"


@dataclass(frozen=True)
class Presentation:
    friendly: bool = False
    reminders: bool = True
    explain: bool = False


@dataclass(frozen=True)
class Reminder:
    kind: Literal["confirm_progress", "confirmed_missed"]
    day: date
    message: str


@dataclass(frozen=True)
class VisibleQuestion:
    id: str
    prompt: str
    choices: tuple[str, ...]


@dataclass(frozen=True)
class ScoreSummary:
    status: Literal["scored", "unanswered", "unscorable"]
    points: int | None
    max_points: int | None
    independent: bool


@dataclass(frozen=True)
class PracticeReview:
    answer: str
    explanation: str
    next_step: str
    source: SourceRef
    review_ref: str
    rule: RuleRef


class CommittedResultUnavailable(SkillError):
    """A valid write receipt arrived, but the committed snapshot could not be read."""

    def __init__(self, receipt: CommitProgressResult):
        super().__init__("档案已提交，暂无法读取已保存快照。重试事件请保留原 ID 与载荷。")
        self.receipt = receipt


@dataclass(frozen=True)
class PlanChange:
    previous_version: int
    current_version: int
    reasons: tuple[str, ...]
    basis_changed: bool = False


class DescribeChanges(Protocol):
    def __call__(self, previous: StudyPlan, current: StudyPlan, /, *,
                 confirmed_missed: tuple[date, ...] = ()) -> tuple[str, ...]: ...


@dataclass(frozen=True)
class LocalResult:
    snapshot: ProgressSnapshot
    receipt: CommitProgressResult | None = None
    score: ScoreSummary | None = None
    reminders: tuple[Reminder, ...] = ()
    message: str | None = None
    model: dict | None = None
    diagnosis_pending: bool = False
    plan_change: PlanChange | None = None


@dataclass(frozen=True)
class FocusReport:
    status: Literal["pending_confirmation", "recorded"]
    progress: LocalResult | None = None


class LocalAgent:
    """Compose business ports. Build this in trusted code after binding the learner.

    The host binds learner identity. Question and answer requests use opaque IDs;
    the authorized issuance reader resolves the attempt and its exposure status.
    """

    def __init__(
        self, *, learner_id: str, load_pack: LoadExamPack, score: ScoreAttempt,
        diagnose: Diagnose, plan: PlanStudy, read_progress: ReadProgress,
        commit: CommitProgress, reuse: ReadReusableEvidence,
        feedback: Skill[FeedbackRequest, LearnerState] = record_feedback,
        model: ModelGateway | None = None,
        read_issued: Callable[[ProfileAccess, str], Attempt] | None = None,
        describe_changes: DescribeChanges | None = None,
        runtime: LocalRuntime | None = None,
    ):
        if not isinstance(learner_id, str) or not learner_id.strip():
            raise InputError(UNAVAILABLE_PROFILE)
        self._learner_id = learner_id
        self._load_pack = load_pack
        self._score = score
        self._diagnose = diagnose
        self._plan = plan
        self._read_progress = read_progress
        self._commit = commit
        self._reuse = reuse
        self._feedback = feedback
        self._model = model
        self._read_issued = read_issued
        self._describe_changes = describe_changes
        self._runtime = runtime

    @classmethod
    def from_modules(
        cls, *, learner_id: str, catalog: ExamPackCatalog, store: LearnerMemory,
        clock: Callable[[], date] = date.today, planner: LocalPlanner = plan_study,
        model: ModelGateway | None = None,
    ) -> "LocalAgent":
        """Compose the real modules for one host-authenticated learner."""
        return cls(
            learner_id=learner_id, load_pack=catalog, score=score_attempt, diagnose=diagnose,
            plan=planner, read_progress=store.read_progress, commit=store.commit_progress,
            reuse=store.read_reusable_evidence, model=model, describe_changes=describe_plan_changes,
            runtime=LocalRuntime(catalog, store, clock, planner),
        )

    def enroll(self, profile_id: str, pack: PackRef, *, title: str, exam_date: date,
               constraints: StudyConstraints) -> ProgressSnapshot:
        runtime = self._require_runtime()
        if not isinstance(constraints, StudyConstraints):
            raise InputError("学习约束无效")
        return run_skill("progress_enroll", lambda access: runtime.enroll(access, pack, title, exam_date, constraints),
                         self._access(profile_id), ProgressSnapshot)

    def issue_practice(self, profile_id: str, focus_id: str, *, expires_on: date | None = None) -> QuestionOffers:
        return self._issue(profile_id, focus_id, "practice", 1, 1, expires_on)

    def issue_assessment(
        self, profile_id: str, focus_id: str, *, purpose: Literal["diagnostic", "retest"],
        count: int, min_independent: int, closes_on: date,
    ) -> QuestionOffers:
        if purpose not in ("diagnostic", "retest") or type(closes_on) is not date:
            raise InputError("独立测评须指定用途与截止日期")
        return self._issue(profile_id, focus_id, purpose, count, min_independent, closes_on)

    def _issue(self, profile_id, focus_id, purpose, count, minimum, closes_on) -> QuestionOffers:
        runtime = self._require_runtime()
        access, snapshot = self._read(profile_id)
        return run_skill("question_issue", lambda owner: runtime.issue(
            owner, snapshot, focus_id, purpose=purpose, count=count, minimum=minimum, closes_on=closes_on,
        ), access, QuestionOffers)

    def practice_feedback(self, profile_id: str, attempt_id: str) -> PracticeReview:
        runtime = self._require_runtime()
        access, snapshot = self._read(profile_id)
        self._check_attempt_id(attempt_id)
        feedback = run_skill("practice_feedback", lambda key: runtime.reveal_feedback(access, snapshot, key),
                             attempt_id, PracticeFeedback)
        return PracticeReview(feedback.answer, feedback.explanation, feedback.next_step, feedback.source,
                              feedback.review_ref, feedback.rule)

    def plan_at(self, profile_id: str, version: int) -> PlanDecision:
        runtime = self._require_runtime()
        access = self._access(profile_id)
        return run_skill("progress_history", lambda revision: runtime.store.read_plan(access, revision),
                         version, PlanDecision)

    def compare_plans(self, profile_id: str, previous_version: int, current_version: int) -> PlanChange:
        if (type(previous_version) is not int or type(current_version) is not int
                or not 0 < previous_version < current_version):
            raise InputError("计划比较须指定递增的有效版次")
        runtime = self._require_runtime()
        access = self._access(profile_id)
        previous = self.plan_at(profile_id, previous_version)
        current = self.plan_at(profile_id, current_version)
        basis_changed = (
            self._read_basis(runtime, access, previous_version) != self._read_basis(runtime, access, current_version)
        )
        return self._describe_plan_change(previous, current, basis_changed=basis_changed)

    def show(self, profile_id: str, on: date | None = None, *,
             presentation: Presentation = Presentation()) -> LocalResult:
        access, snapshot = self._read(profile_id)
        if self._runtime is not None:
            today = self._review_day(on)
            self._check_review_date(snapshot, today)
            on = max(snapshot.decision.plan.as_of, min(today, snapshot.profile.exam_date))
        self._check_review_date(snapshot, on)
        if self._runtime is None and snapshot.decision.plan.as_of >= snapshot.profile.exam_date:
            return self._present(snapshot, presentation)
        return self._update(access, snapshot, on, "review", presentation=presentation)

    def change_constraints(
        self, profile_id: str, on: date, constraints: StudyConstraints, *,
        presentation: Presentation = Presentation(),
    ) -> LocalResult:
        access, snapshot = self._read(profile_id)
        if self._runtime is not None:
            on = self._review_day(on)
        self._check_review_date(snapshot, on)
        if not isinstance(constraints, StudyConstraints) or any(
            type(day) is not date or not snapshot.profile.start_date <= day < snapshot.profile.exam_date
            for day, _ in constraints.day_budgets
        ):
            raise InputError("单日预算须在档案有效期内")
        if on >= snapshot.profile.exam_date:
            raise InputError("考试截止后不能更改学习约束")
        return self._update(access, snapshot, on, "constraints_changed",
                            constraints=constraints, presentation=presentation)

    def submit_feedback(
        self, profile_id: str, event: StudyEvent, *, presentation: Presentation = Presentation(),
    ) -> LocalResult:
        access, snapshot = self._read(profile_id)
        if (not isinstance(event, StudyEvent) or not isinstance(event.id, str)
                or not isinstance(event.focus_id, str) or type(event.on) is not date):
            raise InputError("学习反馈格式无效")
        event.validate(snapshot.profile)
        replay = self._replay(access, event, presentation)
        if replay is not None:
            return replay
        return self._update(access, snapshot, self._processing_day(snapshot, event.on), "feedback",
                            event=event, presentation=presentation)

    def submit_focus_report(
        self, profile_id: str, *, event_id: str, on: date, focus_id: str, minutes: int,
        self_report: Result | None = None,
    ) -> FocusReport:
        """Book timer minutes only alongside an explicit learner self-report."""
        if self_report is None:
            self._read(profile_id)
            return FocusReport("pending_confirmation")
        result = self.submit_feedback(profile_id, StudyEvent(event_id, on, focus_id, self_report, minutes))
        return FocusReport("recorded", result)

    def confirm_missed(
        self, profile_id: str, event: MissedDay, *, presentation: Presentation = Presentation(),
    ) -> LocalResult:
        access, snapshot = self._read(profile_id)
        if (not isinstance(event, MissedDay) or not isinstance(event.id, str) or not event.id.strip()
                or type(event.day) is not date or type(event.on) is not date
                or not snapshot.profile.start_date <= event.day < event.on < snapshot.profile.exam_date):
            raise InputError("漏学确认须指向档案内早于确认日期的一天")
        replay = self._replay(access, event, presentation)
        if replay is not None:
            return replay
        return self._update(access, snapshot, self._processing_day(snapshot, event.on), "feedback",
                            event=event, presentation=presentation)

    def question(self, profile_id: str, attempt_id: str) -> VisibleQuestion:
        access, snapshot = self._read(profile_id)
        self._check_attempt_id(attempt_id)
        if self._runtime is not None:
            selected = run_skill("question_read", lambda key: self._runtime.question(access, snapshot, key),
                                 attempt_id, PracticeQuestion)
            return VisibleQuestion(selected.id, selected.prompt, selected.choices)
        issued = self._issued_attempt(access, attempt_id)
        _, selected = self._find_question(snapshot, issued)
        return VisibleQuestion(selected.id, selected.prompt, selected.choices)

    def submit_answer(
        self, profile_id: str, attempt_id: str, *, answer: str | None,
        presentation: Presentation = Presentation(),
    ) -> LocalResult:
        access, snapshot = self._read(profile_id)
        if self._runtime is not None:
            return self._submit_bound_answer(access, snapshot, AnswerSubmission(attempt_id, answer), presentation)
        issued = self._issued_attempt(access, attempt_id)
        pack, question = self._find_question(snapshot, issued)
        if answer is not None and (not isinstance(answer, str) or answer not in question.choices):
            raise InputError("作答须为当前题目的一个规范选项")
        attempt = replace(issued, answer=answer)
        scored = run_skill("scoring", self._score, ScoreRequest(pack, attempt), ScoreResult)
        if (scored.attempt != attempt or scored.focus_id != question.focus_id or scored.source != question.source
                or (scored.status == "scored" and scored.rule != question.rule)):
            raise SkillError("评分模块返回的证据与提交题目不一致")
        on = max(issued.on, snapshot.decision.plan.as_of)
        return self._update(access, snapshot, on, "assessment", event=scored, presentation=presentation)

    def reusable_evidence(
        self, profile_id: str, *, source_profile_id: str, target_focus_id: str,
    ) -> tuple[ReusableEvidence, ...]:
        access, snapshot = self._read(profile_id)
        if (not isinstance(source_profile_id, str) or not source_profile_id.strip()
                or source_profile_id == profile_id or not isinstance(target_focus_id, str)
                or target_focus_id not in self._focus_ids(snapshot)):
            raise InputError("复用请求须指定不同的源档案和有效的目标学习范围")
        request = ReuseRequest(access, source_profile_id, target_focus_id)
        try:
            evidence = run_skill("progress_reuse", self._reuse, request, tuple)
        except InputError:
            raise InputError(UNAVAILABLE_PROFILE) from None
        if any(not isinstance(item, ReusableEvidence) or item.source_profile_id != source_profile_id
               or item.target_focus_id != target_focus_id for item in evidence):
            raise SkillError("复用模块返回的证据超出请求范围")
        return evidence

    def _access(self, profile_id: str) -> ProfileAccess:
        if not isinstance(profile_id, str) or not profile_id.strip():
            raise InputError(UNAVAILABLE_PROFILE)
        return ProfileAccess(self._learner_id, profile_id)

    def _read(self, profile_id: str) -> tuple[ProfileAccess, ProgressSnapshot]:
        access = self._access(profile_id)
        try:
            snapshot = run_skill("progress_read", self._read_progress, access, ProgressSnapshot)
        except InputError:
            raise InputError(UNAVAILABLE_PROFILE) from None
        if not isinstance(snapshot.profile, ExamProfile) or snapshot.profile.id != profile_id:
            raise SkillError("档案模块返回的快照与请求范围不一致")
        if not isinstance(snapshot.decision, PlanDecision) or not isinstance(snapshot.decision.plan, StudyPlan):
            raise SkillError("档案模块返回的计划无效")
        return access, snapshot

    def _require_runtime(self) -> LocalRuntime:
        if self._runtime is None:
            raise SkillError("实际本地业务端口尚未装配")
        return self._runtime

    def _review_day(self, on: date | None) -> date:
        today = self._require_runtime().today()
        if on is not None and (type(on) is not date or on != today):
            raise InputError("操作日期须与可信本地日期一致")
        return today

    def _processing_day(self, snapshot: ProgressSnapshot, event_on: date) -> date:
        if self._runtime is None:
            return max(event_on, snapshot.decision.plan.as_of)
        today = self._runtime.today()
        if event_on > today:
            raise InputError("事件日期不能晚于可信本地日期")
        self._check_review_date(snapshot, today)
        return today

    def _replay(self, access: ProfileAccess, event: AnswerSubmission | StudyEvent | MissedDay,
                presentation: Presentation) -> LocalResult | None:
        if self._runtime is None:
            return None
        store = self._runtime.store
        receipt = run_skill("event_receipt", lambda raw: store.read_receipt(access, raw), event,
                            (CommitProgressResult, type(None)))
        if receipt is None:
            return None
        try:
            _, current = self._read(access.profile_id)
            score, pending = (self._current_score(access, current, event.attempt_id)
                              if isinstance(event, AnswerSubmission) else (None, None))
        except (InputError, SkillError):
            raise CommittedResultUnavailable(receipt) from None
        if current.decision.plan.version < receipt.applied_plan_version:
            raise CommittedResultUnavailable(receipt)
        return self._present(current, replace(presentation, explain=False), receipt=receipt,
                             event=score, diagnosis_pending=pending)

    def _current_score(self, access: ProfileAccess, snapshot: ProgressSnapshot,
                       attempt_id: str) -> tuple[ScoreResult | None, bool | None]:
        runtime = self._require_runtime()
        accepted = run_skill("scoring_history", lambda key: runtime.store.read_score(access, key),
                             attempt_id, (StoredScore, type(None)))
        if accepted is None:
            return None, None
        pending = run_skill("batch_status", lambda item: runtime.score_is_pending(access, snapshot, item),
                            accepted, bool)
        return accepted.score, pending

    def _submit_bound_answer(self, access: ProfileAccess, snapshot: ProgressSnapshot, raw: AnswerSubmission,
                             presentation: Presentation) -> LocalResult:
        runtime = self._require_runtime()
        replay = self._replay(access, raw, presentation)
        if replay is not None:
            return replay
        on = runtime.today()
        self._check_review_date(snapshot, on)
        pack = run_skill("exam_pack", self._load_pack, snapshot.pack, ExamPack)
        attempt = run_skill("answer_capture", lambda event: runtime.capture(access, snapshot, event, on), raw, Attempt)
        scored = run_skill("scoring", lambda request: self._score(request, profile=snapshot.profile),
                           ScoreRequest(pack, attempt), ScoreResult)
        return self._update(access, snapshot, on, "assessment", event=scored, presentation=presentation)

    @staticmethod
    def _read_basis(runtime: LocalRuntime, access: ProfileAccess, version: int) -> str | None:
        return run_skill("planning_basis", lambda revision: runtime.store.read_planning_basis(access, revision),
                         version, (str, type(None)))

    @staticmethod
    def _check_review_date(snapshot: ProgressSnapshot, on: date) -> None:
        if type(on) is not date or on < max(snapshot.profile.start_date, snapshot.decision.plan.as_of):
            raise InputError("回访日期不能早于建档日或最近计划日期")

    @staticmethod
    def _focus_ids(snapshot: ProgressSnapshot) -> set[str]:
        return {focus.id for focus in snapshot.profile.focuses}

    @staticmethod
    def _check_attempt_id(attempt_id: str) -> None:
        if not isinstance(attempt_id, str) or not attempt_id.strip():
            raise InputError("发题记录不可访问")

    def _issued_attempt(self, access: ProfileAccess, attempt_id: str) -> Attempt:
        self._check_attempt_id(attempt_id)
        read_issued = self._read_issued
        if read_issued is None:
            raise SkillError("可信发题读取端口尚未装配")
        try:
            issued = run_skill("issued_attempt", lambda key: read_issued(access, key), attempt_id, Attempt)
        except InputError:
            raise InputError("发题记录不可访问") from None
        if issued.id != attempt_id:
            raise SkillError("发题模块返回了不同的作答 ID")
        return issued

    def _find_question(self, snapshot: ProgressSnapshot, issued: Attempt) -> tuple[ExamPack, Question]:
        if (not isinstance(issued, Attempt) or issued.profile_id != snapshot.profile.id
                or issued.pack != snapshot.pack or not isinstance(issued.id, str) or not issued.id.strip()
                or type(issued.on) is not date or not snapshot.profile.start_date <= issued.on < snapshot.profile.exam_date
                or issued.purpose not in ("practice", "diagnostic", "retest")
                or type(issued.answer_seen) is not bool or issued.answer is not None):
            raise InputError("发题记录无效或超出当前档案和题包版本")
        pack = run_skill("exam_pack", self._load_pack, snapshot.pack, ExamPack)
        if pack.ref != snapshot.pack:
            raise SkillError("题包模块返回的版本与已绑定版本不一致")
        selected = next((item for item in pack.questions if item.id == issued.question_id), None)
        if selected is None or selected.focus_id not in self._focus_ids(snapshot):
            raise InputError("题目不可访问或不在当前学习范围")
        return pack, selected

    def _update(
        self, access: ProfileAccess, snapshot: ProgressSnapshot, on: date,
        trigger: Literal["review", "feedback", "assessment", "constraints_changed"], *,
        event: StudyEvent | ScoreResult | MissedDay | None = None,
        constraints: StudyConstraints | None = None,
        presentation: Presentation,
    ) -> LocalResult:
        constraints = constraints or snapshot.constraints
        state = deepcopy(snapshot.state)
        assessments = snapshot.assessments
        missed = set(snapshot.confirmed_missed)
        runtime = self._runtime
        if isinstance(event, StudyEvent):
            state = run_skill("feedback", self._feedback, FeedbackRequest(state, event), LearnerState)
        elif runtime is None and isinstance(event, ScoreResult) and event.status == "scored" and event.independent:
            assessments = self._updated_assessments(snapshot, event)
        elif isinstance(event, MissedDay):
            missed.add(event.day)
        # A later report with actual minutes resolves a previously missed or unknown date.
        missed = tuple(sorted(day for day in missed if not state.minutes_by_day.get(day.isoformat(), 0)))
        current = snapshot.decision.plan
        evidence = None
        if runtime is not None:
            fresh = event if isinstance(event, ScoreResult) else None
            evidence = run_skill("assessment_history", lambda owner: runtime.evidence(owner, snapshot, on, fresh),
                                 access, PlanningEvidence)
            assessments = evidence.active
        request = PlanningRequest(snapshot.profile, snapshot.pack, constraints, deepcopy(state), on,
                                  current.version + 1, trigger, assessments, missed)
        basis = None
        basis_changed = False
        commit = self._commit
        if runtime is None:
            decision = run_skill("planning", self._plan, request, PlanDecision)
        else:
            basis = runtime.basis(request, evidence)
            basis_changed = self._read_basis(runtime, access, current.version) != basis
            decision = run_skill("planning", lambda proposal: runtime.plan(proposal, evidence), request, PlanDecision)

            def commit(update):
                return runtime.store.commit_assessed_progress(
                    update, batch_outcomes=evidence.outcomes, planning_basis=basis,
                )
        if (not isinstance(decision.plan, StudyPlan) or type(decision.plan.version) is not int
                or decision.plan.version != request.version or decision.plan.as_of != on):
            raise SkillError("规划模块返回的计划版本或基准日期不一致")
        if (event is None and constraints == snapshot.constraints and not basis_changed
                and (evidence is None or not evidence.outcomes) and self._same_schedule(snapshot.decision, decision)):
            return self._present(snapshot, presentation)

        write = CommitProgressRequest(access, current.version, constraints, decision, state, event, assessments)
        try:
            receipt = run_skill("progress_commit", commit, write, CommitProgressResult)
        except InputError:
            raise InputError("档案更新被拒绝。若计划版本已变化，请重新读取档案并计算。"
                             "重试同一事件时请保留原 ID 与载荷。") from None
        if (type(receipt.applied_plan_version) is not int or receipt.applied_plan_version < 1
                or type(receipt.duplicate) is not bool
                or (receipt.duplicate and event is None)
                or (not receipt.duplicate and receipt.applied_plan_version != request.version)):
            raise SkillError("档案模块返回的提交回执无效")
        try:
            _, committed = self._read(access.profile_id)
        except (InputError, SkillError):
            raise CommittedResultUnavailable(receipt) from None
        if committed.decision.plan.version < receipt.applied_plan_version:
            raise CommittedResultUnavailable(receipt)
        change = None
        pending = None
        if not receipt.duplicate:
            if runtime is not None:
                change = self._committed_plan_change(access, current.version, receipt.applied_plan_version,
                                                     event, committed, basis_changed=basis_changed)
            elif committed.decision.plan == decision.plan:
                change = self._plan_change(snapshot.decision, committed, event)
        elif runtime is not None:
            presentation = replace(presentation, explain=False)
        if runtime is not None and isinstance(event, ScoreResult):
            try:
                event, pending = self._current_score(access, committed, event.attempt.id)
            except (InputError, SkillError):
                raise CommittedResultUnavailable(receipt) from None
        return self._present(committed, presentation, receipt=receipt, event=event, plan_change=change,
                             diagnosis_pending=pending)

    def _updated_assessments(self, snapshot: ProgressSnapshot, event: ScoreResult) -> tuple[Assessment, ...]:
        # ReadProgress exposes assessment summaries, not the scores needed to combine a batch.
        if any(old.focus_id == event.focus_id and old.attempt_ids for old in snapshot.assessments):
            return snapshot.assessments
        request = DiagnosisRequest(snapshot.profile.id, snapshot.pack, event.focus_id, event.attempt.on, (event,))
        assessed = run_skill("diagnosis", self._diagnose, request, Assessment)
        if ((assessed.profile_id, assessed.pack, assessed.focus_id, assessed.on)
                != (request.profile_id, request.pack, request.focus_id, request.on)
                or any(attempt_id != event.attempt.id for attempt_id in assessed.attempt_ids)):
            raise SkillError("诊断模块返回的证据超出当前作答范围")
        if not assessed.attempt_ids or any(
            old.focus_id == assessed.focus_id and old.on > assessed.on for old in snapshot.assessments
        ):
            return snapshot.assessments
        other = tuple(old for old in snapshot.assessments if old.focus_id != assessed.focus_id)
        return (*other, assessed)

    def _plan_change(self, previous: PlanDecision, committed: ProgressSnapshot,
                     event: StudyEvent | ScoreResult | MissedDay | None) -> PlanChange | None:
        if self._describe_changes is None:
            return None
        missed = (event.day,) if isinstance(event, MissedDay) and event.day in committed.confirmed_missed else ()
        try:
            return self._describe_plan_change(previous, committed.decision, missed=missed)
        except Exception as error:
            logger.warning("optional_plan_change_failed error_type=%s", type(error).__name__)
            return None

    def _committed_plan_change(
        self, access: ProfileAccess, previous_version: int, applied_version: int,
        event: StudyEvent | ScoreResult | MissedDay | None, committed: ProgressSnapshot, *, basis_changed: bool,
    ) -> PlanChange | None:
        missed = (event.day,) if isinstance(event, MissedDay) and event.day in committed.confirmed_missed else ()
        try:
            previous = self.plan_at(access.profile_id, previous_version)
            applied = self.plan_at(access.profile_id, applied_version)
            return self._describe_plan_change(previous, applied, missed=missed, basis_changed=basis_changed)
        except Exception as error:
            logger.warning("optional_plan_change_failed error_type=%s", type(error).__name__)
            return None

    def _describe_plan_change(self, previous: PlanDecision, current: PlanDecision, *,
                              missed: tuple[date, ...] = (), basis_changed: bool = False) -> PlanChange:
        if self._describe_changes is None:
            raise SkillError("计划差异端口尚未装配")
        reasons = self._describe_changes(previous.plan, current.plan, confirmed_missed=missed)
        if not isinstance(reasons, tuple) or any(not isinstance(item, str) for item in reasons):
            raise TypeError("Invalid plan changes")
        if basis_changed and self._same_schedule(previous, current):
            reasons = (*reasons, "任务安排保持一致，当前版保存了更新后的决策依据。")
        return PlanChange(previous.plan.version, current.plan.version, reasons, basis_changed)

    @staticmethod
    def _same_schedule(previous: PlanDecision, proposal: PlanDecision) -> bool:
        old, new = previous.plan, proposal.plan
        return (
            (old.as_of, old.tasks, old.remaining_days, old.remaining_minutes, previous.confirm_dates)
            == (new.as_of, new.tasks, new.remaining_days, new.remaining_minutes, proposal.confirm_dates)
        )

    def _present(
        self, snapshot: ProgressSnapshot, presentation: Presentation, *,
        receipt: CommitProgressResult | None = None, event: StudyEvent | ScoreResult | MissedDay | None = None,
        plan_change: PlanChange | None = None, diagnosis_pending: bool | None = None,
    ) -> LocalResult:
        plan = snapshot.decision.plan
        reminders = []
        if presentation.reminders:
            reminders.extend(Reminder("confirm_progress", day, "当天计划学习进度待确认。可以补记或确认未执行。")
                             for day in snapshot.decision.confirm_dates)
            if (isinstance(event, MissedDay) and receipt is not None and not receipt.duplicate
                    and event.day in snapshot.confirmed_missed):
                reminders.append(Reminder("confirmed_missed", event.day, "已确认当天未执行计划学习，后续安排请看已保存的计划。"))
        score = None
        if isinstance(event, ScoreResult):
            score = ScoreSummary(event.status, event.points, event.max_points, event.independent)
            if diagnosis_pending is None:
                diagnosis_pending = event.status == "scored" and event.independent and not any(
                    assessment.focus_id == event.focus_id and event.attempt.id in assessment.attempt_ids
                    for assessment in snapshot.assessments
                )
        message = None
        if presentation.friendly:
            message = f"你可以按自己的节奏来。第 {plan.version} 版计划还安排了 {plan.remaining_minutes} 分钟。"
        model = self._explain(snapshot) if presentation.explain else None
        return LocalResult(snapshot, receipt, score, tuple(reminders), message, model, bool(diagnosis_pending), plan_change)

    def _explain(self, snapshot: ProgressSnapshot) -> dict:
        if self._model is None:
            return {"status": "unavailable", "code": "configuration"}
        try:
            plan = snapshot.decision.plan
            abilities = snapshot.state.abilities
            counts = Counter(
                abilities[focus.id].latest_self_report if focus.id in abilities else "unknown"
                for focus in snapshot.profile.focuses
            )
            tasks = tuple(TaskSummary(
                (task.on - plan.as_of).days, TASK_KINDS.get(task.focus_id, "topic"), task.minutes,
                task.basis if task.basis in ("unknown", "needs_work", "ready") else "unknown",
            ) for task in plan.tasks[:3])
            request = ModelRequest(
                snapshot.constraints.goal, plan.version, plan.remaining_days, plan.remaining_minutes,
                len(plan.tasks), tasks, abilities=AbilitySummary(counts["unknown"], counts["ready"], counts["needs_work"]),
            )
            reply = self._model.explain(request)
            if not isinstance(reply, dict) or reply.get("status") not in ("ok", "unavailable"):
                raise ValueError("Invalid explanation result")
            return reply
        except Exception as error:
            logger.warning("optional_explanation_failed error_type=%s", type(error).__name__)
            return {"status": "unavailable", "code": "adapter_error"}
