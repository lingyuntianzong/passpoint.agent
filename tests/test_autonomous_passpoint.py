"""Unit & API tests for PassPoint.agent Autonomous System (Round 2 Closed Loop)."""

from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from passpoint.db import Database
from passpoint.planner import build_multi_subject_plan
from passpoint.server import create_app


class AutonomousCoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.sqlite3"
        self.db = Database(self.db_path)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_multi_subject_planner_conserves_budget_and_transitions_exams(self):
        today = date(2026, 12, 15)
        self.db.update_learner_profile(
            default_daily_minutes=120,
            day_budget_overrides={"2026-12-16": 0},
        )
        s1 = self.db.upsert_subject(name="机械原理", exam_date="2027-01-05", target_goal="pass", foundation_level="zero")
        s2 = self.db.upsert_subject(name="材料力学", exam_date="2027-01-08", target_goal="pass", foundation_level="zero")

        self.db.upsert_knowledge_nodes(s1["id"], [
            {"code": "M01", "title": "机构结构分析与自由度", "exam_weight": "core", "pass_critical": True, "estimated_minutes": 120, "prerequisites": []},
            {"code": "M02", "title": "平面连杆机构", "exam_weight": "core", "pass_critical": True, "estimated_minutes": 120, "prerequisites": ["M01"]},
            {"code": "M03", "title": "齿轮机构与轮系", "exam_weight": "core", "pass_critical": True, "estimated_minutes": 150, "prerequisites": ["M01"]},
        ])
        self.db.upsert_knowledge_nodes(s2["id"], [
            {"code": "C01", "title": "轴向拉伸与压缩", "exam_weight": "core", "pass_critical": True, "estimated_minutes": 90, "prerequisites": []},
            {"code": "C02", "title": "弯曲内力与剪力弯矩图", "exam_weight": "core", "pass_critical": True, "estimated_minutes": 150, "prerequisites": ["C01"]},
        ])

        plan = build_multi_subject_plan(self.db, trigger_reason="测试双科建档", as_of=today)
        tasks = plan["tasks"]
        self.assertGreater(len(tasks), 0)

        by_day = {}
        for t in tasks:
            by_day.setdefault(t["scheduled_date"], []).append(t)
        self.assertNotIn("2026-12-16", by_day)

        for d_str, day_tasks in by_day.items():
            self.assertLessEqual(sum(t["minutes"] for t in day_tasks), 120)
            for t in day_tasks:
                if t["subject_id"] == s1["id"]:
                    self.assertLess(d_str, "2027-01-05")
                if t["subject_id"] == s2["id"]:
                    self.assertLess(d_str, "2027-01-08")

        for post_day in ("2027-01-05", "2027-01-06", "2027-01-07"):
            if post_day in by_day:
                self.assertTrue(all(t["subject_id"] == s2["id"] for t in by_day[post_day]))

    def test_projects_multiple_sessions_draft_persistence_and_closed_loop(self):
        app = create_app(self.db_path)
        client = TestClient(app)

        # 1. Create a subject learning project directly
        exam_day = (date.today() + timedelta(days=12)).isoformat()
        created = client.post("/api/subjects", json={"name": "材料力学", "exam_date": exam_day, "target_goal": "pass"})
        self.assertEqual(created.status_code, 200)
        subj_id = created.json()["subject"]["id"]
        sess1_id = created.json()["session"]["id"]

        # 2. Create a second conversation inside the same subject project
        sess2 = client.post("/api/sessions", json={"title": "弯矩图专题突破", "project_subject_id": subj_id})
        self.assertEqual(sess2.status_code, 200)
        sess2_id = sess2.json()["session"]["id"]

        # 3. Evidence honesty: claiming user_material before uploading must downgrade to ai_general_reference
        nodes = app.state.db.upsert_knowledge_nodes(
            subj_id,
            [{"code": "C01", "title": "轴向拉压", "exam_weight": "core", "pass_critical": True, "estimated_minutes": 60, "evidence_source": "user_material"}],
            evidence_basis="user_material",
        )
        self.assertEqual(nodes[0]["evidence_source"], "ai_general_reference")

        # 4. Upload local file in global scope, then assign to subject project -> upgrades evidence_basis to user_material
        up = client.post(
            "/api/upload",
            data={"session_id": "", "subject_id": ""},
            files={"file": ("mechanics_syllabus.txt", "第一章 轴向拉压与虎克定律\n第二章 剪力图与弯矩图".encode("utf-8"), "text/plain")},
        )
        self.assertEqual(up.status_code, 200)
        src_id = up.json()["source"]["id"]
        assigned = client.post(f"/api/sources/{src_id}/assign", json={"subject_id": subj_id})
        self.assertEqual(assigned.status_code, 200)
        self.assertEqual(app.state.db.find_subject(subj_id)["evidence_basis"], "user_material")

        # 5. Create assessment batch, save draft answers, delete one session -> batch & draft MUST survive!
        batch = app.state.db.create_assessment_batch(
            subject_id=subj_id,
            title="轴向拉压独立诊断",
            purpose="diagnostic",
            questions=[
                {
                    "node_id": nodes[0]["id"],
                    "qtype": "choice",
                    "stem": "虎克定律表达式为？",
                    "options": ["A. σ=Eε", "B. σ=E/ε"],
                    "correct_answer": "A",
                    "explanation": "线弹性阶段应力与应变成正比",
                    "points": 2,
                },
                {
                    "node_id": nodes[0]["id"],
                    "qtype": "judge",
                    "stem": "轴力图突变处对应集中外力作用点。",
                    "options": ["正确", "错误"],
                    "correct_answer": "正确",
                    "explanation": "集中载荷引起轴力突变",
                    "points": 1,
                },
            ],
            session_id=sess1_id,
        )
        q1_id, q2_id = batch["questions"][0]["id"], batch["questions"][1]["id"]

        draft_res = client.post(f"/api/assessments/{batch['id']}/draft", json={"answers": {q1_id: "A"}})
        self.assertEqual(draft_res.status_code, 200)

        # Delete sess1 -> subject, knowledge nodes, assessment batch & saved draft must all persist!
        del_res = client.delete(f"/api/sessions/{sess1_id}")
        self.assertEqual(del_res.status_code, 200)
        reloaded = client.get(f"/api/bootstrap?session_id={sess2_id}").json()
        self.assertEqual(len(reloaded["snapshot"]["subjects"]), 1)
        self.assertEqual(reloaded["snapshot"]["assessments"][0]["draft_answers"].get(q1_id), "A")

        # 6. Submit assessment (q1 correct, q2 unanswered -> honest 2/3 score, updates node mastery & triggers plan)
        sub = client.post(f"/api/assessments/{batch['id']}/submit?session_id={sess2_id}", json={"answers": {q1_id: "A", q2_id: ""}})
        self.assertEqual(sub.status_code, 200)
        self.assertEqual(sub.json()["batch"]["score_points"], 2)
        self.assertEqual(sub.json()["batch"]["max_points"], 3)
        self.assertIn("未作答", sub.json()["batch"]["summary_feedback"])
        self.assertGreaterEqual(sub.json()["plan"]["version"], 1)

        # Check node mastery updated with real independent evidence
        updated_node = app.state.db.list_nodes(subj_id)[0]
        self.assertEqual(updated_node["independent_correct"], 1)
        self.assertEqual(updated_node["independent_total"], 2)

        # 7. Stale batch submission returns graceful 404 with stale_batch=True and fresh snapshot
        stale = client.post("/api/assessments/batch_nonexistent/submit", json={"answers": {}})
        self.assertEqual(stale.status_code, 404)
        self.assertTrue(stale.json()["stale_batch"])
        self.assertEqual(len(stale.json()["snapshot"]["assessments"]), 1)

        app.state.db.close()

    def test_consent_gate_cognitive_memory_evolution_and_pdf_upload(self):
        app = create_app(self.db_path)
        client = TestClient(app)

        # 1. First launch consent starts False -> accept persists -> survives workspace reset
        boot0 = client.get("/api/bootstrap").json()
        self.assertFalse(boot0["consent"]["accepted"])
        acc = client.post("/api/consent/accept")
        self.assertEqual(acc.status_code, 200)
        self.assertTrue(acc.json()["consent"]["accepted"])
        boot1 = client.get("/api/bootstrap").json()
        self.assertTrue(boot1["consent"]["accepted"])

        # 2. Cognitive memory files exist locally and evolve with supersede semantics
        mem_dir = self.db_path.parent / "memory"
        for fname in ("SOUL.md", "USER.md", "MEMORY.md"):
            self.assertTrue((mem_dir / fname).is_file())

        exam_day = (date.today() + timedelta(days=10)).isoformat()
        subj = app.state.db.upsert_subject(name="高等数学", exam_date=exam_day, target_goal="pass")
        nodes = app.state.db.upsert_knowledge_nodes(subj["id"], [
            {"code": "M01", "title": "极限与连续", "exam_weight": "core", "pass_critical": True, "estimated_minutes": 60}
        ])
        # Yesterday: user did not understand M01 -> recorded as active weakness in MEMORY.md
        app.state.db.update_node_mastery(nodes[0]["id"], self_report="needs_work", mastery_status="weak", note="昨天连基本极限都不会")
        mem_weak = app.state.db.memory.read_file("MEMORY.md")
        self.assertIn("极限与连续", mem_weak)
        self.assertIn("薄弱", mem_weak)

        # Today: user passes independent assessment (3/3) -> old weakness is SUPERSEDED by mastered milestone!
        app.state.db.update_node_mastery(nodes[0]["id"], correct_delta=3, total_delta=3, note="今日独立测评 3/3")
        mem_grown = app.state.db.memory.read_file("MEMORY.md")
        self.assertIn("已掌握", mem_grown)
        self.assertIn("不再按零基础重复", mem_grown)
        # Active weakness section must no longer hold stale weakness for 极限与连续
        weak_section = mem_grown.split("## 认知演变与成长里程碑")[0]
        self.assertNotIn("极限与连续", weak_section)

        # 3. User can edit USER.md via API and it persists
        put_res = client.put("/api/memory/USER.md", json={"content": "# 学习者动态画像 (USER)\n\n## 学习习惯与讲解偏好\n- 喜欢先讲几何直觉再推导公式\n"})
        self.assertEqual(put_res.status_code, 200)
        self.assertIn("几何直觉", app.state.db.memory.render_prompt_context())

        # 4. Real DOCX upload test via /api/upload
        import io
        import docx as py_docx
        doc = py_docx.Document()
        doc.add_paragraph("本校高等数学期末考试大纲：第一章 极限与连续 占20%")
        buf = io.BytesIO()
        doc.save(buf)
        up_docx = client.post(
            "/api/upload",
            data={"session_id": "", "subject_id": subj["id"]},
            files={"file": ("math_outline.docx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        self.assertEqual(up_docx.status_code, 200)
        self.assertIn("极限与连续", up_docx.json()["source"]["extracted_content"])

        # 5. Workspace reset preserves consent while resetting USER/MEMORY cleanly
        rst = client.post("/api/workspace/reset").json()
        self.assertTrue(rst["snapshot"]["consent"]["accepted"])

        app.state.db.close()

    def test_future_task_lock_and_past_missed_day_supervision(self):
        app = create_app(self.db_path)
        client = TestClient(app)

        today = date.today()
        yesterday = (today - timedelta(days=1)).isoformat()
        today_str = today.isoformat()
        tomorrow = (today + timedelta(days=1)).isoformat()
        exam_day = (today + timedelta(days=10)).isoformat()

        subj = app.state.db.upsert_subject(name="力学测试", exam_date=exam_day, target_goal="pass")
        nodes = app.state.db.upsert_knowledge_nodes(subj["id"], [
            {"code": "M01", "title": "静力学", "exam_weight": "core", "pass_critical": True, "estimated_minutes": 60}
        ])
        plan = app.state.db.save_study_plan(
            as_of=yesterday,
            trigger_reason="测试昨日与未来日期约束",
            explanation="test",
            daily_budget={yesterday: 120, today_str: 120, tomorrow: 120},
            tasks=[
                {"subject_id": subj["id"], "node_id": nodes[0]["id"], "scheduled_date": yesterday, "title": "昨日未完成任务", "task_type": "learn", "minutes": 60, "basis": "unknown"},
                {"subject_id": subj["id"], "node_id": nodes[0]["id"], "scheduled_date": today_str, "title": "今日可打卡任务", "task_type": "learn", "minutes": 60, "basis": "unknown"},
                {"subject_id": subj["id"], "node_id": nodes[0]["id"], "scheduled_date": tomorrow, "title": "明日锁定任务", "task_type": "learn", "minutes": 60, "basis": "unknown"},
            ],
        )
        t_yest, t_today, t_tom = plan["tasks"]

        # Missed-day detection automatically catches yesterday
        snap = client.get("/api/bootstrap").json()["snapshot"]
        self.assertEqual(len(snap["missed_days"]), 1)
        self.assertEqual(snap["missed_days"][0]["date"], yesterday)

        # Future task check-in MUST be rejected with HTTP 400
        bad = client.post(f"/api/tasks/{t_tom['id']}/status", json={"status": "completed"})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("还没到", bad.json()["detail"])

        # Today task check-in MUST succeed with HTTP 200
        good = client.post(f"/api/tasks/{t_today['id']}/status", json={"status": "completed"})
        self.assertEqual(good.status_code, 200)
        self.assertEqual(good.json()["task"]["status"], "completed")

        # Windows DPAPI encryption roundtrip on model.dpapi
        cfg = app.state.cfg_mgr.save(api_key="sk-test-dpapi-roundtrip-123456", base_url="https://api.example.com/v1", model="custom-model", verified=True)
        self.assertEqual(cfg.api_key, "sk-test-dpapi-roundtrip-123456")
        self.assertEqual(cfg.key_source, "windows_dpapi")
        self.assertTrue((self.db_path.parent / "model.dpapi").is_file())
        # Verify ciphertext on disk does NOT contain plaintext key!
        raw_disk = (self.db_path.parent / "model.dpapi").read_bytes()
        self.assertNotIn(b"sk-test-dpapi-roundtrip", raw_disk)

        app.state.db.close()

    def test_open_grading_failure_never_records_zero_or_pollutes_mastery(self):
        from unittest.mock import AsyncMock, patch

        app = create_app(self.db_path)
        client = TestClient(app)

        exam_day = (date.today() + timedelta(days=15)).isoformat()
        subj = app.state.db.upsert_subject(name="机械原理", exam_date=exam_day, target_goal="pass")
        nodes = app.state.db.upsert_knowledge_nodes(subj["id"], [
            {"code": "M01", "title": "平面机构自由度", "exam_weight": "core", "pass_critical": True, "estimated_minutes": 60},
            {"code": "M06", "title": "飞轮转动惯量", "exam_weight": "core", "pass_critical": True, "estimated_minutes": 90},
        ])
        batch = app.state.db.create_assessment_batch(
            subject_id=subj["id"],
            title="自由度与飞轮诊断",
            purpose="diagnostic",
            questions=[
                {
                    "node_id": nodes[0]["id"],
                    "qtype": "choice",
                    "stem": "平面机构自由度公式是？",
                    "options": ["A. F=3n-2PL-PH", "B. F=2n-3PL-PH"],
                    "correct_answer": "A",
                    "explanation": "标准平面自由度公式",
                    "points": 10,
                },
                {
                    "node_id": nodes[1]["id"],
                    "qtype": "short_answer",
                    "stem": "计算飞轮等效转动惯量 JF。",
                    "options": [],
                    "correct_answer": "JF = ΔWmax / (δ * ωm^2) = 25 kg·m²",
                    "explanation": "按速度波动调节公式计算",
                    "points": 20,
                },
            ],
        )
        q1_id, q2_id = batch["questions"][0]["id"], batch["questions"][1]["id"]
        app.state.cfg_mgr.save(api_key="sk-dummy-test-key-0000", base_url="https://api.example.invalid/v1", model="dummy-model", verified=True)

        # Simulate cloud grading failure (HTTP 500 / network error)
        with patch("passpoint.agent_loop.httpx.AsyncClient.post", new_callable=AsyncMock, side_effect=RuntimeError("upstream 502")):
            resp = client.post(
                f"/api/assessments/{batch['id']}/submit",
                json={"answers": {q1_id: "A", q2_id: "JF = 500 / (0.05 * 400) = 25"}},
            )

        self.assertEqual(resp.status_code, 503)
        payload = resp.json()
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["grading_failed"])
        self.assertEqual(payload["failed_question_ids"], [q2_id])

        # Batch must remain open with full user draft preserved (never finalized as fake zero!)
        reloaded_batch = app.state.db.get_assessment_batch(batch["id"])
        self.assertEqual(reloaded_batch["status"], "open")
        self.assertEqual(reloaded_batch["draft_answers"].get(q1_id), "A")
        self.assertEqual(reloaded_batch["draft_answers"].get(q2_id), "JF = 500 / (0.05 * 400) = 25")

        # Knowledge nodes must NOT be polluted with fake 0/1 weakness, nor MEMORY.md, nor study plans!
        for n in app.state.db.list_nodes(subj["id"]):
            self.assertEqual(n["mastery_status"], "unknown")
            self.assertEqual(n["independent_total"], 0)
            self.assertEqual(n["independent_correct"], 0)
        self.assertNotIn("飞轮转动惯量", app.state.db.memory.read_file("MEMORY.md"))
        self.assertIsNone(app.state.db.get_study_plan())

        app.state.db.close()

    def test_tool_failure_honesty_question_normalization_and_exact_subject_upsert(self):
        import asyncio
        from passpoint.tools import ToolExecutor

        # Exact subject upsert must not collide substring names ("力学" vs "材料力学")
        exam_day = (date.today() + timedelta(days=10)).isoformat()
        s_short = self.db.upsert_subject(name="力学", exam_date=exam_day)
        s_long = self.db.upsert_subject(name="材料力学", exam_date=exam_day)
        self.assertNotEqual(s_short["id"], s_long["id"])
        self.assertEqual(len(self.db.list_subjects()), 2)

        sess = self.db.create_session("测试会话")
        executor = ToolExecutor(self.db)

        # Tool normalization: single_choice with unprefixed options & true_false
        res = asyncio.run(executor.execute(sess["id"], "create_practice_assessment", {
            "subject_name_or_id": "材料力学",
            "title": "归一化测试",
            "questions": [
                {
                    "qtype": "single_choice",
                    "stem": "虎克定律？",
                    "options": ["σ=Eε", "σ=E/ε"],
                    "correct_answer": "A",
                    "explanation": "第一项正确",
                },
                {
                    "qtype": "true_false",
                    "stem": "轴力引起正应力。",
                    "correct_answer": "正确",
                    "explanation": "正确",
                },
            ],
        }))
        self.assertTrue(res["ok"])
        batch = self.db.get_assessment_batch(res["result"]["batch_id"])
        self.assertEqual(batch["questions"][0]["qtype"], "choice")
        self.assertEqual(batch["questions"][0]["options"], ["A. σ=Eε", "B. σ=E/ε"])
        self.assertEqual(batch["questions"][1]["qtype"], "judge")
        self.assertEqual(batch["questions"][1]["options"], ["正确", "错误"])

        # Empty-plan tool call must honestly report ok=False rather than declaring success
        self.db.reset_workspace()
        sess2 = self.db.create_session("空计划会话")
        empty_plan_res = asyncio.run(executor.execute(sess2["id"], "generate_study_plan", {"trigger_reason": "无科目测试"}))
        self.assertFalse(empty_plan_res["ok"])


if __name__ == "__main__":
    unittest.main()
