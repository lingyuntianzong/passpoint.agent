from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import date
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from astrometric.agent import Agent
from astrometric.contracts import InputError, MaterialRequest, PlanRequest, SkillError, StartRequest, StudyEvent
from astrometric.__main__ import build_parser, dispatch
from astrometric.model import ChatCompletionsAdapter, ModelError, ModelGateway, ModelSettings
from astrometric.storage import Store, encode
from astrometric.study import make_plan
from scripts.verify_model import run_workflow


ROOT = Path(__file__).resolve().parents[1]
PRIVATE_MATERIALS = Path(os.environ.get("ASTROMETRIC_TEST_MATERIALS_DIR", ROOT / "local"))
SAMPLE = PRIVATE_MATERIALS / "复习题.pdf"
REVIEW = PRIVATE_MATERIALS / "experiments" / "exam-materials" / "mechanics_review.json"
FIRST = date(2026, 11, 28)
SECOND = date(2026, 11, 29)
EXAM = date(2026, 12, 1)
TEXT = (ROOT / "examples" / "ecology.txt").read_text(encoding="utf-8")


class AgentTest(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.source = folder / "sample.txt"
        self.source.write_text(TEXT, encoding="utf-8")
        self.db = folder / "agent.sqlite3"
        self.store = self.enterContext(closing(Store(self.db)))
        self.agent = Agent(self.store)
        self.material = self.agent.import_material(MaterialRequest(self.source))

    def start(self, goal="pass", daily_minutes=30):
        return self.agent.start(StartRequest(
            self.material["id"], "生态学复习", goal, FIRST, EXAM, daily_minutes,
        ))

    def test_goal_changes_daily_distribution_and_respects_budget(self):
        steady, broad = self.start(), self.start("high")
        self.assertEqual(len(steady["plan"]["tasks"]), 3)
        self.assertEqual(len(broad["plan"]["tasks"]), 6)
        self.assertEqual(steady["plan"]["remaining_minutes"], 90)
        self.assertEqual(broad["plan"]["remaining_minutes"], 90)
        for result in steady, broad:
            for day in ("2026-11-28", "2026-11-29", "2026-11-30"):
                minutes = sum(item["minutes"] for item in result["plan"]["tasks"] if item["on"] == day)
                self.assertEqual(minutes, 30)
            self.assertTrue(all(value is None for value in result["learner_state"]["abilities"].values()))
        short = self.start("high", 1)["plan"]
        self.assertEqual(len(short["tasks"]), 3)
        self.assertTrue(all(task["minutes"] == 1 for task in short["tasks"]))

    def test_reopen_plans_remaining_days_and_preserves_unknown(self):
        initial = self.start()
        profile = initial["profile"]["id"]
        later = self.agent.show(profile, SECOND)
        self.assertEqual(later["plan"]["reason"], "date_advanced")
        self.assertEqual(later["plan"]["remaining_minutes"], 60)
        self.assertEqual(later["events"], [])
        self.assertEqual(initial["learner_state"], later["learner_state"])
        self.assertEqual(self.agent.show(profile, SECOND)["plan"]["version"], 2)
        self.assertEqual(self.agent.show(profile, FIRST, 1)["plan"], initial["plan"])
        expired = self.agent.show(profile, EXAM)
        self.assertEqual(expired["plan"]["tasks"], [])
        self.assertEqual(expired["plan"]["remaining_days"], 0)

    def test_late_feedback_keeps_newer_self_report(self):
        report = self.start()
        profile = report["profile"]["id"]
        focus = report["plan"]["tasks"][0]["focus_id"]
        self.agent.submit_feedback(profile, StudyEvent("new", SECOND, focus, "ready", 7))
        updated = self.agent.submit_feedback(profile, StudyEvent("old", FIRST, focus, "needs_work", 9))
        ability = updated["learner_state"]["abilities"][focus]
        self.assertEqual(ability["latest_self_report"], "ready")
        self.assertEqual(ability["reports"], 2)
        self.assertEqual(updated["plan"]["remaining_minutes"], 53)

    def test_repeated_event_is_idempotent_and_isolated_by_profile(self):
        first, second = self.start(), self.start()
        event = StudyEvent("same-id", FIRST, first["plan"]["tasks"][0]["focus_id"], "ready", 12)
        profile_id = first["profile"]["id"]
        applied = self.agent.submit_feedback(profile_id, event)
        duplicate = self.agent.submit_feedback(profile_id, event)
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["plan"], applied["plan"])
        self.assertEqual(duplicate["events"], applied["events"])
        with self.assertRaises(InputError):
            self.agent.submit_feedback(profile_id, StudyEvent(event.id, FIRST, event.focus_id, "ready", 13))
        separate = self.agent.submit_feedback(second["profile"]["id"], event)
        self.assertFalse(separate["duplicate"])
        self.assertEqual(len(separate["events"]), 1)

    def test_concurrent_feedback_allocates_distinct_versions(self):
        initial = self.start()
        profile_id = initial["profile"]["id"]
        focus = initial["plan"]["tasks"][0]["focus_id"]

        def submit(number):
            with closing(Store(self.db)) as store:
                event = StudyEvent(str(number), FIRST, focus, "needs_work", 4)
                return Agent(store).submit_feedback(profile_id, event)["applied_plan_version"]

        with ThreadPoolExecutor(max_workers=2) as threads:
            self.assertEqual(sorted(threads.map(submit, (1, 2))), [2, 3])
        updated = self.agent.show(profile_id, FIRST)
        self.assertEqual(updated["learner_state"]["minutes_by_day"], {"2026-11-28": 8})
        self.assertEqual(updated["learner_state"]["abilities"][focus]["reports"], 2)

    def test_rejected_inputs_leave_state_unchanged(self):
        initial = self.start()
        profile = initial["profile"]["id"]
        focus = initial["plan"]["tasks"][0]["focus_id"]
        cases = (
            StudyEvent("late", EXAM, focus, "ready", 4),
            StudyEvent("unknown", FIRST, "unknown-id", "ready", 4),
            StudyEvent("negative", FIRST, focus, "ready", -1),
        )
        for event in cases:
            with self.subTest(event=event), self.assertRaises(InputError):
                self.agent.submit_feedback(profile, event)
        with self.assertRaises(InputError):
            self.agent.start(StartRequest(self.material["id"], "测试", "pass", FIRST, FIRST, 30))
        with self.assertRaises(InputError):
            self.agent.import_material(MaterialRequest(self.source.with_suffix(".docx")))
        with self.assertRaises(InputError):
            self.agent.import_material(MaterialRequest(self.source, self.source))
        self.assertEqual(self.agent.show(profile, FIRST), initial)

    def test_failed_skill_preserves_previous_version(self):
        initial = self.start()
        profile = initial["profile"]["id"]
        event = StudyEvent("failure", FIRST, initial["plan"]["tasks"][0]["focus_id"], "ready", 4)

        def broken_planner(_request):
            raise RuntimeError("private material contents")

        with self.assertLogs("astrometric.agent", "WARNING") as logs, self.assertRaises(SkillError):
            Agent(self.store, planner=broken_planner).submit_feedback(profile, event)
        self.assertNotIn("private material contents", "".join(logs.output))
        self.assertEqual(self.agent.show(profile, FIRST), initial)

    def test_failed_event_commit_rolls_back_and_allows_retry(self):
        initial = self.start()
        profile = initial["profile"]["id"]
        event = StudyEvent("retry", FIRST, initial["plan"]["tasks"][0]["focus_id"], "ready", 4)
        with patch.object(self.store, "save_event", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.agent.submit_feedback(profile, event)
        self.assertEqual(self.agent.show(profile, FIRST), initial)
        self.assertEqual(self.agent.submit_feedback(profile, event)["applied_plan_version"], 2)

    def test_material_raw_and_automatic_result_are_stored_separately(self):
        self.assertEqual(self.material["stats"]["questions_raw"], 3)
        detail = self.store.material(self.material["id"], evidence=True)
        self.assertIsNone(detail["human_review"])
        units = detail["automatic_analysis"]["units"]
        self.assertEqual(sum(unit["number"] is not None for unit in units), 3)
        self.assertEqual(sum(unit["type"] == "passage" for unit in units), self.material["stats"]["passages"])
        row = self.store.db.execute("SELECT raw, raw_review FROM materials").fetchone()
        self.assertEqual(row["raw"], self.source.read_bytes())
        self.assertIsNone(row["raw_review"])

    def test_model_outage_preserves_feedback_and_plan_history(self):
        initial = self.start()
        profile = initial["profile"]["id"]
        initial_focus = initial["plan"]["tasks"][0]["focus_id"]

        def unavailable(_request):
            raise ModelError("http_503")

        fault = ModelGateway(unavailable, simulated=False)
        show = build_parser().parse_args(["show", profile, "--on", FIRST.isoformat(), "--explain"])
        with (patch.dict(os.environ, {"ASTROMETRIC_MODEL_DRIVER": "mock"}),
              patch.object(ModelGateway, "from_settings", return_value=fault),
              self.assertLogs("astrometric.model", "WARNING")):
            before = dispatch(self.agent, show)
            revised = self.agent.submit_feedback(
                profile, StudyEvent("guided-test", FIRST, initial_focus, "ready", 15),
            )
            after = dispatch(self.agent, show)
        self.assertEqual(before.pop("model")["code"], "http_503")
        self.assertEqual(after.pop("model")["code"], "http_503")
        self.assertEqual(before, initial)
        self.assertEqual(after, self.agent.show(profile, FIRST))
        self.assertEqual(after["plan"], revised["plan"])
        self.assertEqual(len(after["events"]), 1)
        self.assertEqual(self.agent.show(profile, FIRST, 1)["plan"], initial["plan"])

    def test_planner_can_be_replaced_at_the_agent_boundary(self):
        requests = []

        def short_plan(request):
            requests.append(request)
            baseline = make_plan(request)
            tasks = baseline.tasks[:1]
            return replace(baseline, tasks=tasks, remaining_minutes=sum(task.minutes for task in tasks))

        agent = Agent(self.store, planner=short_plan)
        initial = agent.start(StartRequest(self.material["id"], "替换规划验证", "pass", FIRST, EXAM, 30))
        profile = initial["profile"]["id"]
        focus = initial["plan"]["tasks"][0]["focus_id"]
        revised = agent.submit_feedback(profile, StudyEvent("planner-test", FIRST, focus, "ready", 15))
        self.assertTrue(all(isinstance(request, PlanRequest) for request in requests))
        self.assertEqual([(request.version, request.reason) for request in requests],
                         [(1, "initial"), (2, "feedback")])
        self.assertEqual(requests[-1].state.abilities[focus].latest_self_report, "ready")
        self.assertEqual(initial["plan"]["remaining_minutes"], 30)
        self.assertEqual(revised["plan"]["remaining_minutes"], 15)
        with closing(Store(self.db)) as restored:
            self.assertEqual(Agent(restored).show(profile, FIRST)["plan"], revised["plan"])
            self.assertEqual(Agent(restored).show(profile, FIRST, 1)["plan"], initial["plan"])

    def test_rejects_database_owned_by_another_application(self):
        unrelated = self.db.with_name("unrelated.sqlite3")
        with closing(sqlite3.connect(unrelated)) as conn:
            conn.execute("CREATE TABLE existing_data(id INTEGER)")
        with self.assertRaises(InputError):
            Store(unrelated)
        with closing(sqlite3.connect(unrelated)) as conn:
            self.assertEqual(conn.execute("SELECT name FROM sqlite_schema").fetchall(), [("existing_data",)])

    @unittest.skipUnless(SAMPLE.is_file() and REVIEW.is_file(), "本地受限 PDF 和审核资料未提供")
    def test_pdf_human_review_is_explicit_and_bound_to_source(self):
        without = self.agent.import_material(MaterialRequest(SAMPLE))
        with_review = self.agent.import_material(MaterialRequest(SAMPLE, REVIEW))
        self.assertEqual(without["stats"]["questions_raw"], 78)
        self.assertEqual(without["stats"]["questions_unique"], 77)
        self.assertEqual(without["stats"], with_review["stats"])
        parsed = self.store.material(without["id"], evidence=True)
        audited = self.store.material(with_review["id"], evidence=True)
        self.assertEqual(parsed["automatic_analysis"], audited["automatic_analysis"])
        self.assertEqual(len(audited["human_review"]["families"]), 9)
        self.assertEqual(len(audited["focuses"]), 34)
        self.assertTrue(all(focus["evidence"] == "human_review" for focus in audited["focuses"]))
        with self.assertRaisesRegex(InputError, "摘要"):
            self.agent.import_material(MaterialRequest(self.source, REVIEW))


class CliTest(unittest.TestCase):
    def test_isolated_workflows_match_with_mock_and_transport_stub(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        mock_evidence = {"rounds": [], "live_attempts": 0}
        stub_evidence = {"rounds": [], "live_attempts": 0}
        opener = Mock()

        def provider_response(request, *, timeout):
            body = json.loads(request.data)
            facts = json.loads(body["messages"][1]["content"])
            return BytesIO(json.dumps({
                "id": "offline-stub", "model": "wire-stub",
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                    "facts": facts, "explanation": "传输替身说明，安排见结构化计划。",
                })}}],
            }).encode())

        opener.open.side_effect = provider_response
        settings = ModelSettings("chat-completions", "test-provider", "wire-stub",
                                 "https://example.invalid/v1", "test-secret", 2)
        gateway = ModelGateway(ChatCompletionsAdapter(settings, opener=opener), simulated=True)

        def dispatch_stub(db, args, mode):
            parsed = build_parser().parse_args(args)
            if parsed.command == "import-material":
                parsed.source = ROOT / parsed.source
            env = {"ASTROMETRIC_MODEL_DRIVER": "chat-completions" if mode == "missing-key" else "mock",
                   "ASTROMETRIC_MODEL_API_KEY": ""}
            with (closing(Store(db)) as store, patch.dict(os.environ, env),
                  patch.object(ModelGateway, "from_settings", return_value=gateway)):
                return json.loads(encode(dispatch(Agent(store), parsed)))

        mock = run_workflow(folder / "mock.sqlite3", mock_evidence, live=False)
        with self.assertLogs("astrometric", "INFO"):
            stub = run_workflow(folder / "stub.sqlite3", stub_evidence, live=False, run_command=dispatch_stub)
        self.assertNotEqual(mock["material"]["id"], stub["material"]["id"])
        self.assertNotEqual(mock["initial"]["profile"]["id"], stub["initial"]["profile"]["id"])
        self.assertEqual(opener.open.call_count, 3)
        self.assertEqual(mock_evidence["live_attempts"], 0)
        self.assertEqual(stub_evidence["live_attempts"], 0)
        for left, right in zip(mock_evidence["rounds"], stub_evidence["rounds"], strict=True):
            self.assertEqual(left["stage"], right["stage"])
            self.assertEqual(left["mock"]["facts"], right["mock"]["facts"])
            self.assertNotEqual(left["mock"]["explanation"], right["mock"]["explanation"])

        for result in (mock, stub):
            result["material"].pop("id")
            for name in ("initial", "replanned", "duplicate", "history", "restored"):
                result[name]["profile"].pop("id")
                result[name]["profile"].pop("material_id")
        self.assertEqual(mock, stub)

    def test_end_to_end_across_processes(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        source = folder / "sample.txt"
        source.write_text(TEXT, encoding="utf-8")
        command = [sys.executable, "-B", "-m", "astrometric", "--db", str(folder / "cli.sqlite3")]
        def run(*args, code=0, model_driver="mock"):
            result = subprocess.run(
                [*command, *args], cwd=ROOT, env={**os.environ, "ASTROMETRIC_MODEL_DRIVER": model_driver},
                encoding="utf-8",
                capture_output=True, timeout=30, check=False,
            )
            self.assertEqual(result.returncode, code, result.stderr)
            return json.loads(result.stdout if code == 0 else result.stderr.splitlines()[-1])

        material = run("import-material", str(source))
        self.assertEqual(run("import-material", str(folder / "missing.txt"), code=2)["error"], "invalid_input")
        initial = run(
            "start", material["id"], "--title", "通用考试验证", "--goal", "pass",
            "--on", FIRST.isoformat(), "--exam-date", EXAM.isoformat(), "--daily-minutes", "30",
        )
        profile = initial["profile"]["id"]
        initial_focus = initial["plan"]["tasks"][0]["focus_id"]
        feedback = ("feedback", profile, "--event-id", "cli-1", "--focus", initial_focus,
                    "--result", "ready", "--minutes", "15", "--on", FIRST.isoformat())
        revised = run(*feedback)
        resumed = run("show", profile, "--on", FIRST.isoformat(), "--explain")
        self.assertEqual(revised["plan"]["version"], 2)
        self.assertEqual(revised["plan"]["remaining_minutes"], 75)
        self.assertNotEqual(revised["plan"]["tasks"][0]["focus_id"], initial_focus)
        self.assertEqual(resumed["learner_state"], revised["learner_state"])
        self.assertEqual(resumed["plan"], revised["plan"])
        self.assertEqual(resumed["events"], revised["events"])
        self.assertIs(resumed["model"]["simulated"], True)
        degraded = run("show", profile, "--on", FIRST.isoformat(), "--explain", model_driver="invalid")
        self.assertEqual(degraded["model"], {"status": "unavailable", "code": "configuration"})
        self.assertEqual(degraded["plan"], revised["plan"])
        self.assertTrue(run(*feedback)["duplicate"])
