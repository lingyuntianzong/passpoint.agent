"""Validation for the synthetic comparisons and the real-entry benchmark harness."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from examples.decision_baseline.benchmark import WORKLOADS, benchmark, summarize
from examples.decision_baseline.experiment import compare


class DecisionBaselineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = Path(cls.enterClassContext(TemporaryDirectory(prefix="passpoint-t32-test-")))
        cls.report = compare(folder)
        cls.scenarios = cls.report["scenarios"]

    def test_all_policies_use_the_same_available_budget_and_report_overruns(self):
        self.assertEqual(len(self.scenarios), 17)
        self.assertEqual(sum(item["items"] for item in self.report["focuses"]), 40)
        for name, scenario in self.scenarios.items():
            with self.subTest(name=name):
                expected = sum(scenario["daily_remaining_minutes"].values())
                self.assertEqual(expected, scenario["remaining_budget_minutes"])
                for key, policy in scenario["strategies"].items():
                    usable = sum(policy["usable_minutes_by_focus"].values())
                    self.assertEqual(usable + policy["unused_minutes"], expected)
                    self.assertEqual(policy["planned_minutes"] - usable, policy["budget_exceeded_minutes"])
                    if key != "no_dynamic_replanning":
                        self.assertEqual(policy["budget_exceeded_minutes"], 0)
                        self.assertEqual(usable, expected)
        self.assertGreater(self.scenarios["combined"]["strategies"]["no_dynamic_replanning"]["budget_exceeded_minutes"], 0)

    def test_same_exam_and_available_time_distinguish_different_learners(self):
        first = self.scenarios["reference"]
        second = self.scenarios["other_learner"]
        self.assertEqual(first["daily_remaining_minutes"], second["daily_remaining_minutes"])
        self.assertNotEqual(first["active_scores"], second["active_scores"])
        for sample in (first, second):
            self.assertEqual(sample["strategies"]["adaptive"]["first_focus"], sample["weakest_observed_focus"])
        self.assertNotEqual(first["strategies"]["adaptive"]["first_focus"],
                            second["strategies"]["adaptive"]["first_focus"])
        for baseline in ("fixed_priority", "no_dynamic_replanning"):
            self.assertEqual(first["strategies"][baseline]["tasks"], second["strategies"][baseline]["tasks"])

    def test_matched_retests_record_both_response_and_weight_plateau(self):
        control = self.scenarios["retest_control"]
        partial = self.scenarios["partial_improvement"]
        self.assertEqual(control["assessed_activity_days"], partial["assessed_activity_days"])
        self.assertEqual(partial["active_scores"]["temperature"], [2, 5])
        self.assertEqual(control["active_scores"]["temperature"], [1, 5])
        contrast = self.report["contrasts"]["partial_improvement"]
        self.assertEqual(contrast["control"], "retest_control")
        self.assertTrue(contrast["strategies"]["adaptive"]["same_schedule"])
        self.assertFalse(contrast["same_reasons"])
        for name in ("full_improvement", "regression"):
            self.assertFalse(self.report["contrasts"][name]["strategies"]["adaptive"]["same_schedule"])

    def test_horizon_budget_missed_days_and_goal_are_separate_interventions(self):
        base = self.scenarios["reference"]
        self.assertLess(self.scenarios["short_horizon"]["remaining_budget_minutes"], base["remaining_budget_minutes"])
        self.assertEqual(self.scenarios["exam_day"]["remaining_budget_minutes"], 0)
        spent = self.scenarios["spent_minutes"]
        self.assertEqual(spent["remaining_budget_minutes"], base["remaining_budget_minutes"] - 9)
        missed = self.scenarios["confirmed_missed"]
        self.assertNotEqual(missed["confirm_dates"], base["confirm_dates"])
        self.assertEqual(missed["strategies"]["adaptive"]["tasks"], base["strategies"]["adaptive"]["tasks"])
        high = self.scenarios["higher_goal"]
        self.assertEqual(high["remaining_budget_minutes"], base["remaining_budget_minutes"])
        self.assertGreater(high["strategies"]["adaptive"]["task_count"], base["strategies"]["adaptive"]["task_count"])

    def test_unknown_and_repeated_identical_input_are_explicit_and_stable(self):
        unknown = self.scenarios["unknown"]
        self.assertIsNone(unknown["weakest_observed_focus"])
        self.assertTrue(all(value is None for value in unknown["active_scores"].values()))
        self.assertTrue(any("缺少有效能力证据" in line for line in unknown["reasons"]))
        for name in ("repeat", "unknown_record"):
            contrast = self.report["contrasts"][name]
            self.assertTrue(contrast["same_reasons"])
            self.assertTrue(all(item["same_schedule"] for item in contrast["strategies"].values()))

    def test_latency_harness_runs_first_steady_and_real_sqlite_write(self):
        percentile = summarize([index * 1_000_000 for index in range(1, 21)])
        self.assertEqual((percentile["median_ms"], percentile["p95_ms"]), (10.5, 19))
        results = benchmark(1, 2, 2, (WORKLOADS[0],))
        result, = results["workloads"]
        self.assertEqual(results["model_calls"], 0)
        self.assertEqual(result["input"]["plan_versions"], 8)
        for path in ("core", "show", "submit_answer"):
            with self.subTest(path=path):
                self.assertEqual(result[path]["first"]["samples"], 1)
                self.assertEqual(result[path]["steady"]["samples"], 2)
                self.assertGreater(result[path]["steady"]["median_ms"], 0)
