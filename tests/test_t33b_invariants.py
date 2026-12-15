import ast
from copy import deepcopy
from datetime import timedelta
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from astrometric.a_lite import ALite
from astrometric.a_lite_core import divisor_minutes, main
from astrometric.contracts import InputError, SkillError
from astrometric.learner_memory import AnswerSubmission, LearnerMemory
from astrometric.local_orchestration import LocalAgent
from astrometric.phase2_contracts import MissedDay, PackRef, ProfileAccess, StudyConstraints
from examples.a_lite_vectors import ON, SOURCE, edges, observation, scenario
from examples.decision_baseline.fixtures import Scope, build_catalog
from test_p0_wp3_readiness import publish_policy


class ALiteInvariantTest(unittest.TestCase):
    def setUp(self):
        self.edges = edges()

    def run_case(self, key):
        result = main(self.edges[key])
        self.assertEqual(result["status"], "ok", key)
        return result

    def test_inv01_and_ce04_daily_accounting_no_splice(self):
        for key in ("exam_day", "expired", "fragmented_41", "already_spent", "zero_override", "probe_and_known_2"):
            with self.subTest(key=key):
                result = self.run_case(key)
                day_rows = result["audit"]["by_day"]
                schedule = result["decision"]["plan"]
                self.assertEqual(schedule["remaining_minutes"], sum(task["minutes"] for task in schedule["tasks"]))
                self.assertTrue(all(task["on"] in day_rows for task in schedule["tasks"]))
                for day, row in day_rows.items():
                    output = {item["focus_id"]: item["minutes"] for item in schedule["tasks"] if item["on"] == day}
                    self.assertEqual(output, row["quota"])
                    planned = sum(output.values())
                    self.assertLessEqual(planned, row["remaining"])
                    self.assertEqual(planned + row["unallocated"], row["remaining"])
                    self.assertEqual(row["remaining"], max(0, row["budget"] - row["used"]))
                    if row["used"] <= row["budget"]:
                        self.assertEqual(row["used"] + planned + row["unallocated"], row["budget"])
        self.assertEqual([sum(row["quota"].values()) for row in self.run_case("fragmented_41")["audit"]["by_day"].values()],
                         [5, 0, 18, 18])

    def test_inv02_ce01_exact_divisor_and_monotone_pools(self):
        for weights in ({"a": Fraction("0.46"), "b": Fraction("0.46"), "c": Fraction("0.08")},
                        {"a": Fraction(6, 7), "b": Fraction(6, 7), "c": Fraction(1, 14)},
                        {"a": Fraction("0.7"), "b": Fraction("0.8"), "c": Fraction("0.5")}):
            earlier = divisor_minutes(weights, 0)
            for budget in range(1, 121):
                current = divisor_minutes(weights, budget)
                self.assertEqual(sum(current.values()), budget)
                self.assertTrue(all(current[key] >= earlier[key] for key in weights))
                earlier = current
        self.assertEqual(divisor_minutes({"z": Fraction(1), "a": Fraction(1)}, 1), {"a": 1, "z": 0})
        for budget in range(1, 51):
            self.assertEqual(divisor_minutes({"a": Fraction("0.7"), "b": Fraction("0.8"), "c": Fraction("0.5")}, budget),
                             divisor_minutes({"c": Fraction(1, 2), "b": Fraction(4, 5), "a": Fraction(7, 10)}, budget))

    def test_inv03_ce02_measurement_count_confidence_and_zero_gap(self):
        result = self.run_case("low_score_pair")
        evidence = result["audit"]["evidence"]
        self.assertEqual((evidence["a"]["measured"], evidence["b"]["measured"]), ("0", "1/10"))
        self.assertGreater(Fraction(evidence["a"]["gap"]), Fraction(evidence["b"]["gap"]))
        self.assertGreaterEqual(result["audit"]["known_minutes"]["a"], result["audit"]["known_minutes"]["b"])
        self.assertEqual(self.run_case("single_five_point")["audit"]["evidence"]["a"]["families"], 1)
        self.assertEqual(self.run_case("single_five_point")["audit"]["evidence"]["a"]["confidence"], "limited")
        self.assertEqual(self.run_case("earlier_weight")["audit"]["evidence"]["a"]["measured"], "7/16")
        strong = [observation("a", f"p{i}", 1) for i in range(3)]
        good = [observation("b", f"q{i}", int(i < 17)) for i in range(20)]
        high = main(scenario(observations=strong + good, names=("a", "b"), days=1))
        self.assertEqual(high["audit"]["evidence"]["a"]["gap"], "0")
        self.assertEqual(high["audit"]["known_minutes"], {"a": 0, "b": 30})
        self.assertEqual(self.run_case("all_at_threshold")["decision"]["plan"]["tasks"], [])
        on_threshold = [observation("a", f"threshold-{i}", int(i < 3)) for i in range(4)]
        result = main(scenario(names=("a",), observations=on_threshold, days=1, goal="pass"))
        self.assertEqual(result["audit"]["evidence"]["a"]["gap"], "0")
        self.assertEqual(result["decision"]["plan"]["tasks"], [])

    def test_inv04_ce03_unknown_probing_by_self_report_and_hard_cap(self):
        known = self.run_case("probe_and_known_2")["audit"]
        self.assertEqual(known["known_minutes"]["a"], 1)
        self.assertEqual(sum(known["probe_minutes"].values()), 1)
        self.assertIn("探测顺延", " ".join(self.run_case("probe_and_known_1")["decision"]["reasons"]))
        unknown = self.run_case("probe_unknown_only")["audit"]
        self.assertEqual(unknown["probe_minutes"], {"a": 0, "b": 5, "c": 0})
        self.assertTrue(all(record["measured"] is None for record in unknown["evidence"].values()))
        result = self.run_case("strong_and_unknown")["audit"]
        self.assertEqual(result["probe_minutes"], {"a": 5, "b": 5, "c": 0})
        self.assertEqual(sum(result["known_minutes"].values()), 0)
        self.assertFalse(self.run_case("zero_override")["decision"]["plan"]["tasks"])

    def test_inv05_ce05_chapter_split_does_not_change_priority(self):
        self.assertEqual(self.run_case("split_chapter"), self.run_case("low_score_pair"))
        for minutes in (6, 18):
            candidate = deepcopy(self.edges["split_chapter"])
            candidate["daily_minutes"] = minutes
            output = main(candidate)["decision"]["plan"]
            self.assertEqual(output["tasks"][0]["focus_id"], "a")
            self.assertEqual(set(output["tasks"][0]), {"on", "focus_id", "label", "minutes", "basis"})

    def test_inv06_ce06_permanent_exposure_and_local_conflict(self):
        kept = self.run_case("permanent_exposure")["audit"]["evidence"]["a"]
        self.assertEqual(kept["references"], ["a/prior/1/0"])
        self.assertEqual((kept["measured"], kept["families"]), ("0", 1))
        cleaned = self.run_case("localized_conflict")["audit"]["evidence"]["a"]
        self.assertEqual((cleaned["measured"], cleaned["families"]), ("1", 10))
        self.assertEqual(self.run_case("later_retest")["audit"]["evidence"]["a"]["measured"], "1")

    def test_inv07_ce07_invalid_score_budget_scope_and_duplicate_id(self):
        for key in ("negative_budget", "repeated_scope", "invalid_override", "out_of_range_score",
                    "negative_score", "score_id_conflict", "unanswered_date"):
            with self.subTest(key=key):
                self.assertEqual(main(self.edges[key])["status"], "invalid_input")
        self.assertFalse(self.run_case("empty_scopes")["decision"]["plan"]["tasks"])
        self.assertEqual(divisor_minutes({}, 29), {})
        with self.assertRaises(ValueError):
            divisor_minutes({"a": Fraction(1)}, -5)
        with self.assertRaises(InputError):
            StudyConstraints("pass", 20, ((ON, 1), (ON, 2)))

    def test_inv08_same_input_and_permutation(self):
        self.assertEqual(self.run_case("reversed_order"), self.run_case("low_score_pair"))
        tie = self.run_case("stable_equal_tie")
        self.assertEqual(tie, self.run_case("stable_equal_tie"))
        self.assertEqual(tie["audit"]["by_day"][str(ON)]["quota"], {"a": 5, "b": 5})
        self.assertEqual(divisor_minutes(dict.fromkeys(("c", "b", "a"), Fraction(1)), 10), {"a": 4, "b": 3, "c": 3})
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"), feature_version=(3, 9))
        imports = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertEqual(imports, {"datetime", "fractions", "heapq"})
        forbidden = {"today", "now", "utcnow", "open", "uuid4", "random", "connect", "read_text", "write_text"}
        calls = {node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id
                 for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, (ast.Attribute, ast.Name))}
        self.assertFalse(calls & forbidden)

    def test_adv01_explains_granularity_slot_expansion(self):
        before = self.run_case("adv01_slots_19")
        after = self.run_case("adv01_slots_20")
        self.assertEqual(before["audit"]["by_day"][str(ON)]["quota"], {"alpha": 19})
        self.assertEqual(after["audit"]["by_day"][str(ON)]["quota"], {"alpha": 14, "beta": 6})
        explanation = next(reason for reason in after["decision"]["reasons"] if "槽位" in reason)
        for detail in ("20 分钟", "10 分钟", "1 个增至 2 个", "回撤"):
            self.assertIn(detail, explanation)

    def test_adv02_one_minute_daily_cannot_fund_both_pools(self):
        result = self.run_case("adv02_probe_deferred")
        self.assertEqual(result["audit"]["known_minutes"], {"a": 5, "b": 0})
        self.assertEqual(result["audit"]["probe_minutes"], {"a": 0, "b": 0})
        self.assertEqual(sum("探测顺延" in reason for reason in result["decision"]["reasons"]), 5)

    def test_adv03_limited_weak_cannot_take_unknown_probe_slot(self):
        audit = self.run_case("adv03_limited_weak")["audit"]
        self.assertEqual(audit["evidence"]["alpha"]["confidence"], "limited")
        self.assertIsNone(audit["evidence"]["beta"]["measured"])
        self.assertEqual(audit["known_minutes"], {"alpha": 15, "beta": 0})
        self.assertEqual(audit["probe_minutes"], {"alpha": 0, "beta": 5})

    def test_adv04_limited_mastered_yields_to_unknown_without_cap(self):
        audit = self.run_case("adv04_limited_mastered")["audit"]
        self.assertEqual(audit["evidence"]["alpha"]["gap"], "0")
        self.assertEqual(audit["probe_minutes"], {"alpha": 0, "beta": 20})
        self.assertEqual(audit["by_day"][str(ON)]["unallocated"], 0)

    def test_adv05_all_unknown_uses_full_budget_in_report_and_id_order(self):
        result = self.run_case("adv05_unknown_120")
        plan = result["decision"]["plan"]
        self.assertEqual(plan["remaining_minutes"], 120)
        self.assertEqual([task["focus_id"] for task in plan["tasks"]], ["c3", "c1", "c2", "c4"])
        self.assertTrue(all(task["minutes"] > 0 for task in plan["tasks"]))
        self.assertTrue(all(item["measured"] is None for item in result["audit"]["evidence"].values()))
        self.assertEqual(result["audit"]["by_day"][str(ON)]["unallocated"], 0)

    def test_adv06_weakest_keeps_cumulative_priority_under_uneven_budgets(self):
        audit = self.run_case("adv06_uneven_budgets")["audit"]
        self.assertEqual([sum(row["quota"].values()) for row in audit["by_day"].values()], [5, 0, 18, 18])
        known = audit["known_minutes"]
        self.assertGreaterEqual(known["wind"], max(known["pressure"], known["rain"]))
        self.assertGreater(known["pressure"] + known["rain"], 0)

        # A near tie can also invert after the one-minute opening day when the next block is larger.
        inputs = scenario(names=("a", "b"), budget=18, days=2, day_budgets={str(ON): 1},
                          observations=[observation("a", "a", 0), observation("b", "b", 1, 100)])
        totals = main(inputs)["audit"]["known_minutes"]
        self.assertGreaterEqual(totals["a"], totals["b"])

    def test_p2_01_sufficient_five_of_five_with_two_unknowns_at_120(self):
        audit = self.run_case("p2_01_strong_and_two_unknown_120")["audit"]
        self.assertEqual((audit["evidence"]["c"]["measured"], audit["evidence"]["c"]["families"],
                          audit["evidence"]["c"]["confidence"]), ("1", 5, "sufficient"))
        self.assertEqual([audit["evidence"][key]["measured"] for key in ("a", "b")], [None, None])
        self.assertEqual(audit["by_day"][str(ON)]["quota"], {"a": 60, "b": 60})
        self.assertEqual(audit["by_day"][str(ON)]["unallocated"], 0)

    def test_integer_divisor_matches_fraction_reference(self):
        weights = {"z": Fraction(0), "c": Fraction(7, 17), "b": Fraction(13, 31), "a": Fraction(13, 31)}
        reference = dict.fromkeys(weights, 0)
        for budget in range(201):
            self.assertEqual(divisor_minutes(weights, budget), reference)
            key = min(weights, key=lambda key: (-weights[key] / (reference[key] + 1), key))
            reference[key] += 1


class ALiteIntegrationInvariantTest(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory(prefix="passpoint-invariants-")
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.db = self.root / "invariants.sqlite3"
        self.catalog, self.legacy = build_catalog(self.root, (Scope("wind", "风向", 6),), "invariants")
        self.reviewed = publish_policy(self.catalog, self.legacy, "2",
                                       ("practice", "diagnostic", "diagnostic", "retest", "retest", "retest"))
        self.day = ON
        self.addCleanup(self._close_store)
        self.store = LearnerMemory(self.db)

    def _close_store(self):
        self.store.close()

    def agent(self, planner=None, learner="owner"):
        config = {"planner": planner} if planner is not None else {}
        return LocalAgent.from_modules(learner_id=learner, catalog=self.catalog, store=self.store,
                                       clock=lambda: self.day, **config)

    def enroll(self, agent, profile_id, pack):
        return agent.enroll(profile_id, pack, title="合成课程", exam_date=self.day + timedelta(days=10),
                            constraints=StudyConstraints("pass", 30))

    def diagnose(self, agent, profile_id, count, purpose="diagnostic"):
        return agent.issue_assessment(profile_id, "wind", purpose=purpose, count=count, min_independent=count,
                                      closes_on=self.day)

    def test_inv06_missing_family_old_batches_and_honest_degradation(self):
        wp3 = self.agent()
        self.enroll(wp3, "legacy", self.legacy)
        old_offer = self.diagnose(wp3, "legacy", 2)
        done, pending = old_offer.items
        old_result = wp3.submit_answer("legacy", done.attempt_id, answer=done.question.choices[1])
        agent = self.agent(ALite())
        unavailable = self.diagnose(agent, "legacy", 1, "retest")
        self.assertEqual((unavailable.available, unavailable.reason), (0, "insufficient_eligible_questions"))
        self.assertTrue(agent.submit_answer("legacy", done.attempt_id, answer=done.question.choices[1]).receipt.duplicate)
        self.assertEqual(agent.show("legacy").snapshot.assessments, old_result.snapshot.assessments)
        with self.assertRaises(InputError):
            agent.submit_answer("legacy", pending.attempt_id, answer=pending.question.choices[1])

        self.enroll(agent, "reviewed", self.reviewed)
        retest = self.diagnose(agent, "reviewed", 2, "retest")
        for item in retest.items:
            independent = agent.submit_answer("reviewed", item.attempt_id, answer=item.question.choices[1])
        shortage = self.diagnose(agent, "reviewed", 2, "retest")
        self.assertEqual((shortage.items, shortage.available, shortage.shortfall, shortage.reason),
                         ((), 1, 1, "insufficient_eligible_questions"))
        self.assertEqual(agent.show("reviewed").snapshot.assessments, independent.snapshot.assessments)
        self.assertTrue(agent.issue_practice("reviewed", "wind").items)

    def test_inv09_missing_confirmation_batch_threshold_and_same_day_replay(self):
        agent = self.agent(ALite())
        enrolled = self.enroll(agent, "course", self.reviewed)
        self.day += timedelta(days=1)
        pending = agent.submit_focus_report("course", event_id="timer", on=self.day, focus_id="wind", minutes=7)
        self.assertEqual(pending.status, "pending_confirmation")
        visited = agent.show("course")
        self.assertEqual(visited.snapshot.decision.confirm_dates, (ON,))
        self.assertEqual(visited.snapshot.state.minutes_by_day, {})
        self.assertEqual(visited.snapshot.decision.plan.remaining_days, enrolled.decision.plan.remaining_days - 1)
        adjusted = agent.confirm_missed("course", MissedDay("miss", ON, self.day))
        self.assertEqual(adjusted.snapshot.decision.confirm_dates, ())
        first, second = self.diagnose(agent, "course", 2).items
        partial = agent.submit_answer("course", first.attempt_id, answer=first.question.choices[0])
        self.assertTrue(partial.diagnosis_pending)
        self.assertEqual(partial.snapshot.assessments, ())
        assessed = agent.submit_answer("course", second.attempt_id, answer=second.question.choices[1])
        self.assertEqual(assessed.snapshot.assessments[0].points, 1)
        self.assertIn("实测得分率 1/2", " ".join(assessed.snapshot.decision.reasons))
        self.assertIsNone(agent.show("course").receipt)
        self.assertGreater(assessed.snapshot.decision.plan.version, partial.snapshot.decision.plan.version)
        with self.assertRaises(InputError):
            self.agent(ALite(), learner="stranger").show("course")

    def test_inv09_late_captured_score_preserves_retest_and_fault_replay(self):
        class Unavailable(ALite):
            def plan_with_history(self, *args, **kwargs):
                raise OSError("synthetic planner outage")

        agent = self.agent(ALite())
        self.enroll(agent, "late", self.reviewed)
        close_day = ON + timedelta(days=1)
        batch = agent.issue_assessment("late", "wind", purpose="diagnostic", count=2,
                                       min_independent=1, closes_on=close_day)
        first, late = batch.items
        agent.submit_answer("late", first.attempt_id, answer=first.question.choices[0])
        self.day = close_day
        answer = late.question.choices[1]
        failing = self.agent(Unavailable())
        guard = AnswerSubmission(late.attempt_id, answer)
        access = ProfileAccess("owner", "late")
        with self.assertLogs("astrometric.agent", level="WARNING"), self.assertRaises(SkillError):
            failing.submit_answer("late", late.attempt_id, answer=answer)
        self.assertIsNone(self.store.read_receipt(access, guard))
        self.assertEqual(self.store.read_captured_answer(access, late.attempt_id).on, close_day)
        self.day += timedelta(days=1)
        self.assertEqual(agent.show("late").snapshot.assessments[0].points, 0)
        held = self.diagnose(agent, "late", 1, "retest").items[0]
        newest = agent.submit_answer("late", held.attempt_id, answer=held.question.choices[1])
        self.day += timedelta(days=1)
        corrected = agent.submit_answer("late", late.attempt_id, answer=answer)
        self.assertEqual(corrected.snapshot.assessments, newest.snapshot.assessments)
        original = self.store.read_batch_outcome(access, batch.batch_id).assessment
        self.assertEqual((original.points, original.max_points), (1, 2))
        replay = failing.submit_answer("late", late.attempt_id, answer=answer)
        self.assertTrue(replay.receipt.duplicate)
        self.assertEqual(replay.receipt.applied_plan_version, corrected.receipt.applied_plan_version)

    def test_inv10_switch_to_wp3_recovers_plans_and_receipts(self):
        agent = self.agent(ALite())
        self.enroll(agent, "rollback", self.reviewed)
        report = agent.submit_focus_report("rollback", event_id="focus", on=ON, focus_id="wind",
                                           minutes=5, self_report="needs_work").progress
        version = report.snapshot.decision.plan.version
        old_plans = [agent.plan_at("rollback", index) for index in range(1, version + 1)]
        self.store.close()
        self.store = LearnerMemory(self.db)
        fallback = self.agent()
        self.assertEqual([fallback.plan_at("rollback", index) for index in range(1, version + 1)], old_plans)
        replay = fallback.submit_focus_report("rollback", event_id="focus", on=ON, focus_id="wind",
                                              minutes=5, self_report="needs_work").progress
        self.assertTrue(replay.receipt.duplicate)
        self.assertEqual(replay.receipt.applied_plan_version, version)
        fresh = fallback.show("rollback")
        self.assertEqual(fresh.snapshot.decision.plan.version, version + 1)
        self.assertEqual(fresh.snapshot.state.minutes_by_day, {str(ON): 5})
        self.assertIsNone(fallback.show("rollback").receipt)

    def test_adv07_old_batch_late_score_is_archived_while_newer_retest_drives_plan(self):
        agent = self.agent(ALite())
        self.enroll(agent, "adv07", self.reviewed)
        access = ProfileAccess("owner", "adv07")
        old = agent.issue_assessment("adv07", "wind", purpose="diagnostic", count=2, min_independent=1,
                                     closes_on=self.day)
        first, late = old.items
        agent.submit_answer("adv07", first.attempt_id, answer=first.question.choices[0])
        self.day += timedelta(days=1)
        agent.show("adv07")
        retest = self.diagnose(agent, "adv07", 1, "retest").items[0]
        before = agent.submit_answer("adv07", retest.attempt_id, answer=retest.question.choices[1]).snapshot
        answer = late.question.choices[0]
        captured = self.store.capture_answer(access, AnswerSubmission(late.attempt_id, answer), ON)
        self.assertEqual(captured.on, ON)
        posted = agent.submit_answer("adv07", late.attempt_id, answer=answer)
        after = agent.show("adv07").snapshot
        archived = self.store.read_batch_outcome(access, old.batch_id).assessment
        self.assertEqual((archived.points, archived.max_points), (0, 2))
        self.assertEqual(set(archived.attempt_ids), {first.attempt_id, late.attempt_id})
        self.assertEqual(after.assessments, before.assessments)
        self.assertEqual(after.assessments[0].attempt_ids, (retest.attempt_id,))
        self.assertIn("实测得分率 1", " ".join(after.decision.reasons))
        self.assertEqual(after.decision.plan.tasks, before.decision.plan.tasks)
        self.assertEqual(after.decision.reasons, before.decision.reasons)
        self.assertEqual(agent.show("adv07").snapshot.decision.plan.version, after.decision.plan.version)
        replay = agent.submit_answer("adv07", late.attempt_id, answer=answer)
        self.assertTrue(replay.receipt.duplicate)
        self.assertEqual(replay.receipt.applied_plan_version, posted.receipt.applied_plan_version)

    def test_inv10_cross_exam_authorization_revocation_under_fallback(self):
        # Publish the second fixed exam in the same trusted catalog.
        edition = self.catalog.edition(self.reviewed)
        second_ref = PackRef("p0-second-synthetic-exam", "1")
        self.catalog.publish(second_ref, edition.sources, focuses=edition.focuses,
                             reviews=edition.reviews, rule_drafts=edition.rule_drafts)
        agent = self.agent(ALite())
        self.enroll(agent, "source", self.reviewed)
        self.enroll(agent, "target", second_ref)
        offered = self.diagnose(agent, "source", 1).items[0]
        agent.submit_answer("source", offered.attempt_id, answer=offered.question.choices[1])
        target = ProfileAccess("owner", "target")
        fallback = self.agent()
        self.assertEqual(fallback.reusable_evidence("target", source_profile_id="source", target_focus_id="wind"), ())
        self.store.grant_reuse(target, "source", "grant", (("wind", "wind"),), ON)
        self.assertEqual(len(fallback.reusable_evidence("target", source_profile_id="source", target_focus_id="wind")), 1)
        self.assertFalse(fallback.show("target").snapshot.assessments)
        self.store.revoke_reuse(target, "grant", ON)
        self.assertEqual(fallback.reusable_evidence("target", source_profile_id="source", target_focus_id="wind"), ())
