from collections import Counter
from dataclasses import replace
from datetime import timedelta
import unittest

from astrometric.adaptive_planning import describe_plan_changes, plan_study
from astrometric.contracts import Ability, FeedbackRequest, Focus, InputError, LearnerState, StudyEvent
from astrometric.phase2_contracts import (
    Assessment, CommitProgressRequest, CommitProgressResult, PlanningRequest, ProfileAccess,
    StudyConstraints,
)
from astrometric.study import record_feedback
from examples.phase2.samples import ECOLOGY, EXAM, LEARNER, REVIEW, START, ecology_pack
from examples.wp3.compare_plans import compare, replay_requests


class AdaptivePlanningTest(unittest.TestCase):
    def setUp(self):
        self.pack = ecology_pack().ref
        self.base = PlanningRequest(ECOLOGY, self.pack, StudyConstraints("pass", 30), LearnerState(), START, 1, "initial")

    def assessment(self, focus, points, *, on=START, maximum=1, attempt_id=None):
        return Assessment(ECOLOGY.id, self.pack, focus, on, (attempt_id or f"score-{focus}",), points, maximum)

    def test_s01_same_budget_different_independent_evidence_changes_first_task(self):
        profile = replace(ECOLOGY, exam_date=REVIEW)
        state = LearnerState({"roles": Ability("ready", 1, START)})
        first_request = replace(self.base, profile=profile, state=state,
                                assessments=(self.assessment("roles", 0), self.assessment("sampling", 1)))
        second_request = replace(first_request, profile=replace(profile, id="another-profile"), assessments=(
            replace(self.assessment("roles", 1), profile_id="another-profile"),
            replace(self.assessment("sampling", 0), profile_id="another-profile"),
        ))
        first, second = map(plan_study, (first_request, second_request))
        self.assertEqual(first.plan.remaining_minutes, second.plan.remaining_minutes)
        self.assertEqual((first.plan.tasks[0].focus_id, second.plan.tasks[0].focus_id), ("roles", "sampling"))
        self.assertEqual(first.plan.tasks[0].basis, "ready")
        self.assertTrue(any("独立评分 0/1（作答 score-roles）" in reason for reason in first.reasons))

    def test_s02_confirmed_miss_reflows_nine_remaining_days_with_traceable_changes(self):
        initial_request, _, confirmed_request, _, _ = replay_requests()
        initial = plan_study(initial_request)
        confirmed = plan_study(confirmed_request)
        self.assertEqual((initial.plan.remaining_days, initial.plan.remaining_minutes), (10, 300))
        self.assertEqual((confirmed.plan.remaining_days, confirmed.plan.remaining_minutes), (9, 270))
        self.assertEqual((initial.plan.version, confirmed.plan.version), (1, 3))
        self.assertEqual(confirmed.confirm_dates, ())
        self.assertTrue(all(REVIEW <= task.on < EXAM for task in confirmed.plan.tasks))
        self.assertTrue(any(f"已确认漏学 {START}" in reason for reason in confirmed.reasons))
        changes = describe_plan_changes(initial.plan, confirmed.plan, confirmed_missed=(START,))
        self.assertEqual({reason.split()[0] for reason in changes}, {"保留", "缩减", "移后"})
        self.assertEqual(initial, plan_study(initial_request))

    def test_s03_missing_record_remains_unknown_and_late_feedback_resolves_date(self):
        request = replace(self.base, on=REVIEW, version=2, trigger="review")
        review = plan_study(request)
        self.assertEqual(review.confirm_dates, (START,))
        self.assertEqual({task.basis for task in review.plan.tasks}, {"unknown"})
        self.assertFalse(any("已确认漏学" in reason for reason in review.reasons))
        state = record_feedback(FeedbackRequest(request.state, StudyEvent("late", START, "roles", "needs_work", 15)))
        filled = plan_study(replace(request, state=state, trigger="feedback", version=3))
        self.assertEqual(filled.confirm_dates, ())
        self.assertEqual(filled.plan.remaining_minutes, 270)
        self.assertEqual(filled.plan.tasks[0].basis, "needs_work")
        self.assertTrue(any("自报需练习，客观能力未知" in reason for reason in filled.reasons))

    def test_s04_effective_goal_day_override_and_recorded_time_control_schedule(self):
        profile = replace(ECOLOGY, exam_date=START + timedelta(days=3))
        state = LearnerState(minutes_by_day={START.isoformat(): 2})
        budget = StudyConstraints("pass", 5, ((REVIEW, 0), (REVIEW + timedelta(days=1), 1)))
        request = replace(self.base, profile=profile, state=state, constraints=budget, trigger="constraints_changed")
        initial = plan_study(request)
        expanded = plan_study(replace(request, constraints=replace(budget, goal="high"), version=2))
        minutes = Counter()
        for task in expanded.plan.tasks:
            minutes[task.on] += task.minutes
        self.assertEqual(minutes, {START: 3, REVIEW + timedelta(days=1): 1})
        self.assertEqual(sum(task.on == START for task in initial.plan.tasks), 1)
        self.assertEqual(sum(task.on == START for task in expanded.plan.tasks), 2)
        self.assertEqual(expanded.plan.remaining_minutes, 4)
        self.assertTrue(any("目标模式 high" in reason for reason in expanded.reasons))
        zero = plan_study(replace(request, profile=replace(profile, exam_date=REVIEW),
                                  constraints=StudyConstraints("high", 1), state=state))
        self.assertEqual(zero.plan.tasks, ())
        self.assertEqual(zero.plan.remaining_minutes, 0)

    def test_s05_new_valid_retest_changes_focus_and_late_placeholder_keeps_valid_evidence(self):
        _, _, confirmed, retest, _ = replay_requests()
        before, after = map(plan_study, (confirmed, retest))
        self.assertEqual((before.plan.tasks[0].focus_id, after.plan.tasks[0].focus_id), ("sampling", "roles"))
        self.assertTrue(any("held-out-roles" in reason for reason in after.reasons))
        self.assertFalse(any("initial-roles" in reason for reason in after.reasons))
        placeholder = Assessment(ECOLOGY.id, self.pack, "roles", REVIEW)
        self.assertEqual(after, plan_study(replace(retest, assessments=(placeholder, *retest.assessments))))

    def test_high_mode_splits_minutes_by_evidence_with_positive_time_for_each_scope(self):
        request = replace(self.base, profile=replace(ECOLOGY, exam_date=REVIEW), constraints=StudyConstraints("high", 7),
                          assessments=(self.assessment("sampling", 0), self.assessment("roles", 1)))
        decision = plan_study(request)
        self.assertEqual([(item.focus_id, item.minutes) for item in decision.plan.tasks], [("sampling", 5), ("roles", 2)])

    def test_exam_boundary_and_empty_focuses_have_no_tasks(self):
        for day in (EXAM, EXAM + timedelta(days=1)):
            with self.subTest(day=day):
                decision = plan_study(replace(self.base, on=day, trigger="review"))
                self.assertEqual((decision.plan.remaining_days, decision.plan.remaining_minutes), (0, 0))
                self.assertEqual(decision.plan.tasks, ())
                self.assertEqual(decision.confirm_dates, ())
        empty = plan_study(replace(self.base, profile=replace(ECOLOGY, focuses=())))
        self.assertEqual(empty.plan.tasks, ())
        self.assertTrue(any("300 分钟待分配" in reason for reason in empty.reasons))

    def test_assessment_cutoff_activity_logged_time_and_task_confirmation_are_distinct(self):
        review = replace(self.base, on=REVIEW, version=2, trigger="review",
                         assessments=(self.assessment("roles", 1),))
        cutoff_only = plan_study(review)
        self.assertEqual(cutoff_only.confirm_dates, (START,))
        self.assertFalse(any("独立测评活动" in reason for reason in cutoff_only.reasons))
        self.assertTrue(any("暂无可用的当天进度记录" in reason for reason in cutoff_only.reasons))

        activity = plan_study(review, assessment_activity_days=(START,))
        self.assertEqual(activity.plan, cutoff_only.plan)
        self.assertEqual(activity.confirm_dates, (START,))
        self.assertTrue(any("有独立测评活动，计划学习仍待确认" in reason for reason in activity.reasons))
        self.assertFalse(any("暂无可用的当天进度记录" in reason for reason in activity.reasons))

        for state in (LearnerState(minutes_by_day={START.isoformat(): 0}),
                      LearnerState({"roles": Ability("ready", 1, START)}),
                      record_feedback(FeedbackRequest(LearnerState(), StudyEvent("report", START, "roles", "ready", 0)))):
            with self.subTest(state=state):
                zero = replace(review, state=state)
                result = plan_study(zero, assessment_activity_days=(START,))
                self.assertEqual(result.confirm_dates, (START,))
                self.assertTrue(any("有独立测评活动、未登记正用时的记录" in reason for reason in result.reasons))
                missed = plan_study(replace(zero, confirmed_missed=(START,)), assessment_activity_days=(START,))
                self.assertEqual(missed.confirm_dates, ())
                self.assertTrue(any(f"已确认漏学 {START}" in reason for reason in missed.reasons))
                self.assertTrue(any("有独立测评活动" in reason for reason in missed.reasons))

        logged = record_feedback(FeedbackRequest(LearnerState(), StudyEvent("report", START, "roles", "ready", 4)))
        known = plan_study(replace(review, state=logged, confirmed_missed=(START,)), assessment_activity_days=(START,))
        self.assertEqual(known.confirm_dates, ())
        self.assertFalse(any("已确认漏学" in reason or "已完成" in reason for reason in known.reasons))
        self.assertEqual(known.plan.remaining_minutes, cutoff_only.plan.remaining_minutes)
        with self.assertRaisesRegex(InputError, "测评活动日期"):
            plan_study(review, assessment_activity_days=(REVIEW + timedelta(days=1),))

    def test_tight_budgets_keep_unique_daily_scopes_and_objective_priority(self):
        for size in (1, 2, 7, 19):
            focuses = tuple(Focus(f"focus-{index:02}", str(index), "structural_group", ()) for index in range(size))
            profile = replace(ECOLOGY, focuses=focuses, exam_date=START + timedelta(days=4))
            evidence = tuple(self.assessment(focus.id, 0 if index == size - 1 else 1)
                             for index, focus in enumerate(focuses) if index % 2 == 0 or index == size - 1)
            for mode in ("pass", "high"):
                with self.subTest(size=size, mode=mode):
                    constraints = StudyConstraints(mode, 2, ((START, 1), (REVIEW, 0)))
                    result = plan_study(replace(self.base, profile=profile, constraints=constraints, assessments=evidence))
                    self.assertEqual(result.plan.tasks[0].focus_id, focuses[-1].id)
                    self.assertEqual(result.plan.remaining_minutes, 5)
                    daily = Counter(task.on for task in result.plan.tasks)
                    self.assertEqual((daily[START], daily[REVIEW]), (1, 0))
                    self.assertLessEqual(max(daily.values()), 2 if mode == "high" else 1)
                    slots = {(task.on, task.focus_id) for task in result.plan.tasks}
                    self.assertEqual(len(slots), len(result.plan.tasks))
                    self.assertTrue(all(task.minutes >= 1 for task in result.plan.tasks))

    def test_reorders_equivalent_inputs_deterministically_and_does_not_mutate_sources(self):
        _, _, _, retest, _ = replay_requests()
        permuted = replace(retest, profile=replace(retest.profile, focuses=tuple(reversed(retest.profile.focuses))),
                           assessments=tuple(reversed(retest.assessments)))
        self.assertEqual(plan_study(retest), plan_study(permuted))
        self.assertEqual(retest.state, LearnerState())
        self.assertEqual(len(retest.assessments), 4)

    def test_larger_unfamiliar_exam_respects_day_budgets_and_reaches_all_scopes(self):
        focuses = tuple(Focus(f"unit-{index}", f"范围 {index}", "structural_group", (f"item-{index}",))
                        for index in range(7))
        profile = replace(ECOLOGY, focuses=focuses, exam_date=START + timedelta(days=18))
        request = replace(self.base, profile=profile, constraints=StudyConstraints("high", 11, ((REVIEW, 0),)),
                          state=LearnerState(minutes_by_day={START.isoformat(): 10}))
        plan = plan_study(request).plan
        daily = Counter()
        for task in plan.tasks:
            self.assertGreater(task.minutes, 0)
            self.assertLess(task.on, profile.exam_date)
            daily[task.on] += task.minutes
        self.assertEqual({task.focus_id for task in plan.tasks}, {focus.id for focus in focuses})
        self.assertEqual((daily[START], daily[REVIEW], plan.remaining_days), (1, 0, 18))
        self.assertTrue(all(minutes <= 11 for minutes in daily.values()))
        self.assertEqual(plan.remaining_minutes, 177)

    def test_same_cutoff_selects_cumulative_evidence_and_rejects_ambiguous_records(self):
        score = self.assessment("roles", 0, attempt_id="original")
        updated = replace(score, attempt_ids=("retest", "original"), points=1, max_points=2)
        request = replace(self.base, assessments=(score, updated))
        decision = plan_study(request)
        self.assertEqual(decision, plan_study(replace(request, assessments=(updated, score))))
        self.assertTrue(any("独立评分 1/2（作答 original、retest）" in reason for reason in decision.reasons))
        for conflict in (replace(score, points=1), replace(score, attempt_ids=("different",))):
            with self.subTest(conflict=conflict), self.assertRaisesRegex(InputError, "诊断存在冲突"):
                plan_study(replace(request, assessments=(score, conflict)))

    def test_scope_time_and_version_errors_are_input_errors(self):
        score = self.assessment("roles", 0)
        for invalid_score in (
            replace(score, profile_id="other-profile"), replace(score, pack=replace(self.pack, version="2")),
            replace(score, focus_id="other-focus"), replace(score, on=REVIEW), replace(score, attempt_ids=(" ",)),
        ):
            with self.subTest(score=invalid_score), self.assertRaises(InputError):
                plan_study(replace(self.base, assessments=(invalid_score,)))
        with self.assertRaisesRegex(InputError, "多个学习范围"):
            plan_study(replace(self.base, assessments=(score, replace(score, focus_id="sampling"))))
        for changes in (
            {"on": START - timedelta(days=1)}, {"version": True}, {"trigger": "manual"},
            {"constraints": StudyConstraints("pass", 30, ((EXAM, 10),))},
            {"confirmed_missed": (START,)}, {"state": LearnerState(minutes_by_day={"invalid": 5})},
            {"state": LearnerState(minutes_by_day={REVIEW.isoformat(): 5})},
        ):
            with self.subTest(changes=changes), self.assertRaises(InputError):
                plan_study(replace(self.base, **changes))

    def test_late_feedback_and_replay_preserve_state_with_mock_commit(self):
        previous = record_feedback(FeedbackRequest(LearnerState(), StudyEvent("recent", REVIEW, "roles", "ready", 4)))
        event = StudyEvent("earlier", START, "roles", "needs_work", 7)
        access = ProfileAccess(LEARNER, ECOLOGY.id)
        base = replace(self.base, on=REVIEW, trigger="feedback")
        current_plan = plan_study(replace(base, state=previous))
        current_state = previous
        committed = {}

        def commit_stub(request: CommitProgressRequest) -> CommitProgressResult:
            nonlocal current_plan, current_state
            seen = committed.get(request.event.id)
            if seen:
                if seen.event != request.event:
                    raise InputError("同一事件载荷冲突")
                return CommitProgressResult(seen.decision.plan.version, True)
            if request.expected_plan_version != current_plan.plan.version:
                raise InputError("已存在更新版本")
            current_plan, current_state = request.decision, request.state
            committed[request.event.id] = request
            return CommitProgressResult(current_plan.plan.version, False)

        def propose(event):
            candidate = record_feedback(FeedbackRequest(current_state, event))
            version = current_plan.plan.version
            decision = plan_study(replace(base, state=candidate, version=version + 1))
            return CommitProgressRequest(access, version, base.constraints, decision, candidate, event)

        first = propose(event)
        with self.assertRaisesRegex(InputError, "更新版本"):
            commit_stub(replace(first, expected_plan_version=0))
        self.assertEqual(commit_stub(first), CommitProgressResult(2, False))
        self.assertEqual(commit_stub(propose(event)), CommitProgressResult(2, True))
        with self.assertRaisesRegex(InputError, "载荷冲突"):
            commit_stub(propose(replace(event, minutes=9)))
        self.assertEqual(current_plan.plan.version, 2)
        self.assertEqual(current_state.abilities["roles"], Ability("ready", 2, REVIEW))
        self.assertEqual(current_state.minutes_by_day, {START.isoformat(): 7, REVIEW.isoformat(): 4})

    def test_same_budget_replay_exposes_policy_tradeoffs(self):
        results = compare()
        self.assertEqual(results, compare())
        self.assertTrue(all(results["dynamic_checks"].values()))
        self.assertEqual(results["shared_remaining_budget_minutes"], 217)
        self.assertEqual(results["adaptive"], dict(budget_exceeded_days=0, budget_exceeded_minutes=0,
                                                  planned_minutes=217, usable_priority_minutes=157))
        self.assertEqual(results["fixed_priority"]["usable_priority_minutes"], 90)
        self.assertEqual(results["no_dynamic_replanning"]["budget_exceeded_days"], 2)
        self.assertEqual(results["no_dynamic_replanning"]["budget_exceeded_minutes"], 53)


if __name__ == "__main__":
    unittest.main()
