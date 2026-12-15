"""Autonomous AI tool definitions and execution runtime for PassPoint.agent."""

from __future__ import annotations

from datetime import date
import json
from typing import Any

from .db import Database
from .planner import build_multi_subject_plan
from .web_research import fetch_webpage_content, live_web_search


TOOL_LABELS = {
    "get_workspace_state": "读取学习档案与系统状态",
    "setup_learner_and_subjects": "建立学习档案与考试科目",
    "update_subject_or_schedule": "动态调整科目或学习预算",
    "web_search": "联网搜索考试资料与考纲",
    "read_webpage": "阅读与核对网页原文",
    "build_knowledge_map": "构建学科知识地图",
    "update_node_mastery": "更新章节掌握状态与学习记录",
    "generate_study_plan": "生成多科自适应学习计划",
    "create_practice_assessment": "生成交互式练习与诊断测评",
    "create_study_guide": "编写章节精讲与公式速记",
    "assign_source_to_subject": "归类学习资料至对应学科项目",
    "update_long_term_memory": "更新学习者画像与长期认知记忆",
    "focus_workspace_window": "切换并聚焦工作台窗口",
}


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_workspace_state",
            "description": "获取当前学习者档案、所有考试科目、知识地图节点摘要、最新学习计划与测评批次。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "setup_learner_and_subjects",
            "description": "建立或更新学习者每日可用时间、学习基础说明，以及一个或多个考试科目的档案（名称、考试日期 YYYY-MM-DD、目标 pass/high、基础水平等）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "daily_minutes": {
                        "type": "integer",
                        "description": "每日可用学习时间（分钟，例如 2 小时填 120）",
                    },
                    "current_level_note": {
                        "type": "string",
                        "description": "学习者整体基础与诉求备注",
                    },
                    "day_budget_overrides": {
                        "type": "object",
                        "description": "特定日期的可用分钟覆盖，键为 YYYY-MM-DD，值为分钟数（如今天没时间则值为 0）",
                        "additionalProperties": {"type": "integer"},
                    },
                    "subjects": {
                        "type": "array",
                        "description": "要创建或更新的考试科目列表",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string", "description": "科目名称，如 机械原理、材料力学"},
                                "exam_date": {"type": "string", "description": "考试日期，必须为 YYYY-MM-DD"},
                                "target_goal": {"type": "string", "enum": ["pass", "high"], "description": "pass=稳妥及格/不挂科，high=高分冲刺"},
                                "target_score_note": {"type": "string", "description": "目标分数说明，如 不挂科（60分以上）"},
                                "foundation_level": {"type": "string", "enum": ["zero", "weak", "basic", "solid"], "description": "当前基础水平"},
                                "priority_weight": {"type": "number", "description": "科目权重，默认 1.0"},
                                "strategy_note": {"type": "string", "description": "该科目的总体备考策略"},
                            },
                            "required": ["name", "exam_date"],
                        },
                    },
                },
                "required": ["subjects"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_subject_or_schedule",
            "description": "当用户说今天没时间、考试改期、每日时间变化、目标变化或增删科目时，更新对应配置并立即自动重排学习计划。",
            "parameters": {
                "type": "object",
                "properties": {
                    "subject_name_or_id": {"type": "string", "description": "要修改的科目名称或 ID（仅调整预算时可省略）"},
                    "new_exam_date": {"type": "string", "description": "新的考试日期 YYYY-MM-DD"},
                    "new_target_goal": {"type": "string", "enum": ["pass", "high"]},
                    "new_daily_minutes": {"type": "integer", "description": "新的每日基准学习分钟数"},
                    "day_override_date": {"type": "string", "description": "单日预算覆盖日期 YYYY-MM-DD"},
                    "day_override_minutes": {"type": "integer", "description": "该日期的可用分钟数（没时间填 0）"},
                    "status": {"type": "string", "enum": ["active", "completed", "archived"]},
                    "reason": {"type": "string", "description": "变更原因，将记入新版计划说明"},
                },
                "required": ["reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "执行真实的实时联网搜索，检索任意学科的考试大纲、章节框架、高频必考题型、核心公式与及格重点。结果将自动保存到资料库并展示给用户。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索关键词，例如：机械原理 期末考试重点 必考章节 知识框架"},
                    "subject_name_or_id": {"type": "string", "description": "关联的科目名称或 ID"},
                    "max_results": {"type": "integer", "description": "返回条数，默认 6，最多 10"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_webpage",
            "description": "真实访问并提取指定网页或维基百科词条的正文内容，用于核对考试章节、知识点和公式定义。",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "要阅读的完整 http/https 链接"},
                    "subject_name_or_id": {"type": "string", "description": "关联的科目名称或 ID"},
                    "focus_question": {"type": "string", "description": "阅读该网页希望核对的重点"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "build_knowledge_map",
            "description": "为指定科目构建或更新结构化知识地图（章节/模块、核心考点、必背公式、前置依赖关系、考试权重、是否及格必考、预计学时），并在前端知识地图窗口实时渲染。",
            "parameters": {
                "type": "object",
                "properties": {
                    "subject_name_or_id": {"type": "string", "description": "科目名称或 ID"},
                    "syllabus_summary": {"type": "string", "description": "该科目的知识体系总览与考试题型结构"},
                    "strategy_note": {"type": "string", "description": "针对当前目标（如零基础稳过及格线）的取舍与攻克策略"},
                    "nodes": {
                        "type": "array",
                        "description": "按推荐学习顺序排列的知识模块列表（通常 6-10 个核心模块）",
                        "items": {
                            "type": "object",
                            "properties": {
                                "code": {"type": "string", "description": "模块编号，如 M01、M02"},
                                "title": {"type": "string", "description": "模块/章节名称"},
                                "description": {"type": "string", "description": "模块核心内容与考试定位简述"},
                                "key_points": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "3-6 条高频考点或题型",
                                },
                                "formulas": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "必背核心公式、定理或判据（如有）",
                                },
                                "exam_weight": {
                                    "type": "string",
                                    "enum": ["core", "high", "medium", "optional"],
                                    "description": "core=必考压轴/高分核心, high=高频重点, medium=常考基础, optional=拓展/低频",
                                },
                                "pass_critical": {
                                    "type": "boolean",
                                    "description": "是否为保及格必须拿下的核心模块",
                                },
                                "difficulty": {"type": "integer", "description": "难度 1-5"},
                                "estimated_minutes": {"type": "integer", "description": "零基础/当前基础预计攻克所需分钟数（30-240）"},
                                "prerequisites": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "前置依赖模块编号列表，如 ['M01']",
                                },
                            },
                            "required": ["code", "title", "exam_weight", "pass_critical", "estimated_minutes"],
                        },
                    },
                },
                "required": ["subject_name_or_id", "nodes"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_node_mastery",
            "description": "记录用户对某章节的自报反馈（如某章没学懂、已学懂、学了多少分钟），更新知识地图状态，并可自动重排计划。",
            "parameters": {
                "type": "object",
                "properties": {
                    "subject_name_or_id": {"type": "string"},
                    "node_title_or_id": {"type": "string", "description": "知识模块标题、编号或 ID"},
                    "self_report": {"type": "string", "enum": ["needs_work", "ready"]},
                    "mastery_status": {"type": "string", "enum": ["unknown", "weak", "learning", "mastered"]},
                    "study_minutes": {"type": "integer", "description": "本次学习登记分钟数，默认 0"},
                    "note": {"type": "string"},
                    "replan": {"type": "boolean", "description": "更新后是否立即重排学习计划，默认 true"},
                },
                "required": ["subject_name_or_id", "node_title_or_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_study_plan",
            "description": "调用确定性多科自适应规划算法（基于 D'Hondt 精确除数法与日预算守恒）生成新版学习计划，协调全部活跃科目的每日任务。",
            "parameters": {
                "type": "object",
                "properties": {
                    "trigger_reason": {"type": "string", "description": "触发本次排程的原因，如 首次双科建档排程 / 薄弱章节动态重排"},
                    "custom_note": {"type": "string", "description": "附在计划说明中的策略提示"},
                },
                "required": ["trigger_reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_practice_assessment",
            "description": "为指定科目生成一个可直接在前端作答、自动判分并更新掌握度的交互式练习或摸底诊断测评批次。",
            "parameters": {
                "type": "object",
                "properties": {
                    "subject_name_or_id": {"type": "string"},
                    "title": {"type": "string", "description": "测评/练习标题"},
                    "purpose": {"type": "string", "enum": ["diagnostic", "practice", "retest"], "description": "diagnostic=摸底诊断, practice=专项练习, retest=薄弱复测"},
                    "questions": {
                        "type": "array",
                        "description": "3-6 道高质量、紧扣考试高频考点的题目",
                        "items": {
                            "type": "object",
                            "properties": {
                                "node_code_or_title": {"type": "string", "description": "对应的知识模块编号或标题"},
                                "qtype": {"type": "string", "enum": ["choice", "judge", "short_answer"]},
                                "stem": {"type": "string", "description": "清晰完整的题干"},
                                "options": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "选择题请提供 ['A. ...', 'B. ...', 'C. ...', 'D. ...']；判断题提供 ['正确', '错误']；简答/计算题留空数组 []",
                                },
                                "correct_answer": {"type": "string", "description": "标准答案（务必先完成推导核验，确保与 explanation 中的最终结论完全一致！选择题仅填正确选项字母 A/B/C/D，判断题填 正确/错误，简答题填关键步骤与结果）"},
                                "explanation": {"type": "string", "description": "详细解析（含公式、思路与常见易错点）"},
                                "difficulty": {"type": "integer"},
                                "points": {"type": "integer"},
                            },
                            "required": ["qtype", "stem", "correct_answer", "explanation"],
                        },
                    },
                },
                "required": ["subject_name_or_id", "title", "questions"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_study_guide",
            "description": "为某个知识模块编写深度通俗的精讲讲义（含核心直觉、必背公式、典型例题和考场避坑），保存到该模块并在知识地图面板直接展示。",
            "parameters": {
                "type": "object",
                "properties": {
                    "subject_name_or_id": {"type": "string"},
                    "node_title_or_id": {"type": "string"},
                    "content_markdown": {"type": "string", "description": "Markdown 格式的精讲内容"},
                },
                "required": ["subject_name_or_id", "node_title_or_id", "content_markdown"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "assign_source_to_subject",
            "description": "将用户上传的题库、考纲、讲义或检索资料归类绑定到指定的学科学习项目中，使其成为该学科的真实备考依据。",
            "parameters": {
                "type": "object",
                "properties": {
                    "source_ref": {"type": "string", "description": "资料 ID 或文件名/标题关键词"},
                    "subject_name_or_id": {"type": "string", "description": "目标学科项目名称或 ID"},
                },
                "required": ["source_ref", "subject_name_or_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_long_term_memory",
            "description": "将具有长期备考决策价值的高信号认知写入本地持久化记忆文件（USER.md 与 MEMORY.md），并支持淘汰过时判断。只记录学习者基础演变、讲解偏好、典型失分模式、认知突破和持久约束；严禁记录琐碎寒暄或流水账。",
            "parameters": {
                "type": "object",
                "properties": {
                    "user_profile_updates": {
                        "type": "object",
                        "description": "更新 USER.md 的对应分段，可用键：foundation（基础与时间特征）、habits（学习习惯与讲解偏好）、patterns（认知优势与典型失分模式）、goals（备考目标与策略共识），值为简洁短句数组",
                        "properties": {
                            "foundation": {"type": "array", "items": {"type": "string"}},
                            "habits": {"type": "array", "items": {"type": "string"}},
                            "patterns": {"type": "array", "items": {"type": "string"}},
                            "goals": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                    "active_weaknesses": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "新增或更新的当前关键薄弱环节（MEMORY.md）",
                    },
                    "growth_milestones": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "用户的认知进步与掌握突破记录（用于替代旧的薄弱判断）",
                    },
                    "standing_constraints": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "跨会话持续有效的备考策略或时间约束",
                    },
                    "supersede_remove": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "需要从旧画像/旧薄弱项中清除的过时关键词（例如某概念已从不会变为掌握时，移除旧的“不会XX”条目）",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "focus_workspace_window",
            "description": "主动切换前端工作台的聚焦窗口和选中的科目/知识模块/测评，将用户此刻最需要看的界面呈现在眼前。",
            "parameters": {
                "type": "object",
                "properties": {
                    "window": {
                        "type": "string",
                        "enum": ["plan", "knowledge_map", "research", "practice", "archive"],
                        "description": "目标窗口：plan=学习计划, knowledge_map=知识地图, research=资料与来源, practice=练习与测评, archive=学习档案",
                    },
                    "subject_name_or_id": {"type": "string"},
                    "node_title_or_id": {"type": "string"},
                    "batch_id": {"type": "string"},
                },
                "required": ["window"],
            },
        },
    },
]


class ToolExecutor:
    """Executes AI-invoked tools against SQLite, live web, and deterministic planners."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def execute(
        self,
        session_id: str,
        tool_name: str,
        raw_args: dict[str, Any] | str,
    ) -> dict[str, Any]:
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except Exception as exc:
                return {
                    "ok": False,
                    "summary": f"参数 JSON 解析失败：{exc}",
                    "result": {"ok": False, "error": f"Invalid JSON arguments: {exc}"},
                    "ui": None,
                }
        else:
            args = raw_args or {}

        handler = getattr(self, f"_tool_{tool_name}", None)
        if handler is None:
            return {
                "ok": False,
                "summary": f"未知工具 {tool_name}",
                "result": {"ok": False, "error": f"Unknown tool: {tool_name}"},
                "ui": None,
            }

        try:
            return await handler(session_id, args)
        except Exception as exc:
            return {
                "ok": False,
                "summary": f"执行失败：{exc}",
                "result": {"ok": False, "error": str(exc)},
                "ui": None,
            }

    async def _tool_get_workspace_state(self, session_id: str, _args: dict[str, Any]) -> dict[str, Any]:
        snap = self.db.workspace_snapshot(session_id)
        compact = {
            "today": snap["today"],
            "learner": snap["learner"],
            "subjects": [
                {
                    "id": s["id"], "name": s["name"], "exam_date": s["exam_date"],
                    "days_left": s["days_left"], "target_goal": s["target_goal"],
                    "foundation_level": s["foundation_level"], "status": s["status"],
                    "node_count": s["node_count"], "stats": s["stats"],
                }
                for s in snap["subjects"]
            ],
            "latest_plan_version": snap["plan"]["version"] if snap["plan"] else None,
            "sources_count": len(snap["sources"]),
            "assessments_count": len(snap["assessments"]),
        }
        return {"ok": True, "summary": f"已读取 {len(compact['subjects'])} 门科目状态", "result": compact, "ui": None}

    async def _tool_setup_learner_and_subjects(self, session_id: str, args: dict[str, Any]) -> dict[str, Any]:
        daily = args.get("daily_minutes")
        level_note = args.get("current_level_note")
        overrides = args.get("day_budget_overrides")
        profile = self.db.update_learner_profile(
            default_daily_minutes=int(daily) if daily is not None else None,
            current_level_note=level_note,
            day_budget_overrides=overrides if isinstance(overrides, dict) else None,
        )
        created: list[dict[str, Any]] = []
        for s in args.get("subjects") or []:
            name = str(s.get("name") or "").strip()
            ed = str(s.get("exam_date") or "").strip()
            if not name or not ed:
                continue
            # Validate date format gracefully
            date.fromisoformat(ed)
            subj = self.db.upsert_subject(
                name=name,
                exam_date=ed,
                target_goal=str(s.get("target_goal") or "pass"),
                target_score_note=str(s.get("target_score_note") or ""),
                foundation_level=str(s.get("foundation_level") or "zero"),
                priority_weight=float(s.get("priority_weight") or 1.0),
                strategy_note=s.get("strategy_note"),
            )
            created.append(subj)

        if not created:
            return {
                "ok": False,
                "summary": "未提供有效的科目名称或考试日期（YYYY-MM-DD），建档未生效",
                "result": {"ok": False, "error": "subjects must contain valid name and YYYY-MM-DD exam_date"},
                "ui": None,
            }

        first_id = created[0]["id"] if created else None
        sess = self.db.get_session(session_id)
        # Only auto-title generic new chats; never override a project's scope unexpectedly
        new_title = None
        if sess and sess["title"] in ("新的备考对话", "全局多科统筹") and created:
            new_title = "、".join(s["name"] for s in created[:3]) + " 备考统筹"
        self.db.update_session_view(
            session_id, title=new_title, active_window="archive", active_subject_id=first_id
        )
        names = "、".join(f"{s['name']}({s['exam_date']})" for s in created)
        # Seed concise initial learner profile facts into USER.md / MEMORY.md automatically
        if created:
            goals_desc = "；".join(
                f"{s['name']}({s['exam_date']}，{'稳过及格' if s['target_goal'] == 'pass' else '高分冲刺'}，基础:{s['foundation_level']})"
                for s in created
            )
            self.db.memory.apply_ai_update(
                user_profile_updates={
                    "foundation": [
                        f"每日可用时间：基准约 {profile['default_daily_minutes']} 分钟/天",
                        *( [f"初始基础说明：{level_note}"] if level_note else [] ),
                    ],
                    "goals": [f"当前备考目标：{goals_desc}"],
                },
            )
        return {
            "ok": True,
            "summary": f"已建立/更新学科项目：{names}｜每日 {profile['default_daily_minutes']} 分钟",
            "result": {"ok": True, "learner": profile, "subjects": created},
            "ui": {"window": "archive", "subject_id": first_id},
        }

    async def _tool_update_subject_or_schedule(self, session_id: str, args: dict[str, Any]) -> dict[str, Any]:
        reason = str(args.get("reason") or "学习条件变化，动态重排")
        overrides = None
        if args.get("day_override_date") and args.get("day_override_minutes") is not None:
            d = date.fromisoformat(str(args["day_override_date"]))
            overrides = {d.isoformat(): int(args["day_override_minutes"])}
        if args.get("new_daily_minutes") is not None or overrides:
            self.db.update_learner_profile(
                default_daily_minutes=int(args["new_daily_minutes"]) if args.get("new_daily_minutes") is not None else None,
                day_budget_overrides=overrides,
            )

        updated_subj = None
        if args.get("subject_name_or_id"):
            subj = self.db.find_subject(str(args["subject_name_or_id"]))
            if not subj:
                return {
                    "ok": False,
                    "summary": f"未找到科目：{args['subject_name_or_id']}",
                    "result": {"ok": False, "error": f"Subject not found: {args['subject_name_or_id']}"},
                    "ui": None,
                }
            new_ed = str(args.get("new_exam_date") or subj["exam_date"])
            date.fromisoformat(new_ed)
            updated_subj = self.db.upsert_subject(
                name=subj["name"],
                exam_date=new_ed,
                target_goal=str(args.get("new_target_goal") or subj["target_goal"]),
                status=str(args.get("status") or subj["status"]),
                foundation_level=subj["foundation_level"],
                priority_weight=subj["priority_weight"],
            )

        plan = build_multi_subject_plan(self.db, trigger_reason=reason)
        sid = updated_subj["id"] if updated_subj else None
        self.db.update_session_view(session_id, active_window="plan", active_subject_id=sid)
        return {
            "ok": True,
            "summary": f"已更新并重排至第 {plan['version']} 版计划（{reason}）",
            "result": {
                "ok": True,
                "subject": updated_subj,
                "plan_version": plan["version"],
                "total_minutes": plan["total_minutes"],
                "task_count": len(plan["tasks"]),
                "upcoming_tasks": plan["tasks"][:8],
            },
            "ui": {"window": "plan", "subject_id": sid},
        }

    async def _tool_web_search(self, session_id: str, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        max_results = max(3, min(10, int(args.get("max_results") or 6)))
        subj = self.db.find_subject(str(args.get("subject_name_or_id") or "")) if args.get("subject_name_or_id") else None
        sid = subj["id"] if subj else None

        data = await live_web_search(query, max_results=max_results)
        saved_sources = []
        for hit in data.get("results", []):
            src = self.db.add_source(
                subject_id=sid,
                kind="wikipedia" if "Wikipedia" in hit.get("engine", "") else "web_search",
                title=hit["title"],
                url=hit["url"],
                query=query,
                snippet=hit["snippet"],
                verified_notes=f"来源引擎：{hit['engine']}",
            )
            saved_sources.append(src)

        if not saved_sources:
            return {
                "ok": False,
                "summary": f"检索「{query[:26]}」未获得有效公开结果，请调整关键词或稍后重试",
                "result": {
                    "ok": False,
                    "query": query,
                    "engines": data.get("engines_used", []),
                    "results": [],
                    "error": data.get("error") or "未检索到公开结果，请更换关键词重试",
                },
                "ui": None,
            }

        self.db.update_session_view(session_id, active_window="research", active_subject_id=sid)
        engines = " / ".join(data.get("engines_used") or ["联网引擎"])
        return {
            "ok": True,
            "summary": f"检索「{query[:26]}」获得 {len(saved_sources)} 条真实来源（{engines}）",
            "result": {
                "ok": True,
                "query": query,
                "engines": data.get("engines_used", []),
                "results": data.get("results", []),
            },
            "ui": {"window": "research", "subject_id": sid},
        }

    async def _tool_read_webpage(self, session_id: str, args: dict[str, Any]) -> dict[str, Any]:
        url = str(args.get("url") or "").strip()
        focus = str(args.get("focus_question") or "").strip()
        subj = self.db.find_subject(str(args.get("subject_name_or_id") or "")) if args.get("subject_name_or_id") else None
        sid = subj["id"] if subj else None

        fetched = await fetch_webpage_content(url, max_chars=5000)
        if fetched.get("ok"):
            self.db.add_source(
                subject_id=sid,
                kind="wikipedia" if str(fetched.get("source_type", "")).startswith("wikipedia") else "webpage",
                title=fetched.get("title") or url,
                url=fetched.get("url") or url,
                snippet=fetched.get("content", "")[:260],
                extracted_content=fetched.get("content", ""),
                verified_notes=f"已抓取正文核对（{len(fetched.get('content', ''))} 字）" + (f"｜关注：{focus}" if focus else ""),
            )
            self.db.update_session_view(session_id, active_window="research", active_subject_id=sid)
            return {
                "ok": True,
                "summary": f"已核对网页「{(fetched.get('title') or url)[:28]}」（{len(fetched.get('content', ''))} 字）",
                "result": fetched,
                "ui": {"window": "research", "subject_id": sid},
            }
        return {
            "ok": False,
            "summary": f"网页读取受限：{fetched.get('error', '未知错误')}",
            "result": fetched,
            "ui": None,
        }

    async def _tool_build_knowledge_map(self, session_id: str, args: dict[str, Any]) -> dict[str, Any]:
        subj = self.db.find_subject(str(args.get("subject_name_or_id") or ""))
        if not subj:
            return {
                "ok": False,
                "summary": f"未找到科目：{args.get('subject_name_or_id')}",
                "result": {"ok": False, "error": f"Subject not found: {args.get('subject_name_or_id')}"},
                "ui": None,
            }
        raw_nodes = args.get("nodes") or []
        if not raw_nodes:
            return {
                "ok": False,
                "summary": "知识模块列表为空",
                "result": {"ok": False, "error": "nodes must be non-empty"},
                "ui": None,
            }
        nodes = self.db.upsert_knowledge_nodes(
            subj["id"],
            raw_nodes,
            syllabus_summary=args.get("syllabus_summary"),
            strategy_note=args.get("strategy_note"),
        )
        core_count = sum(1 for n in nodes if n["pass_critical"])
        first_node = nodes[0]["id"] if nodes else None
        self.db.update_session_view(
            session_id, active_window="knowledge_map", active_subject_id=subj["id"], active_node_id=first_node
        )
        return {
            "ok": True,
            "summary": f"已构建《{subj['name']}》知识地图：{len(nodes)} 个模块（{core_count} 个及格核心）",
            "result": {
                "ok": True,
                "subject": subj["name"],
                "node_count": len(nodes),
                "pass_critical_count": core_count,
                "nodes": [{"id": n["id"], "code": n["code"], "title": n["title"], "pass_critical": n["pass_critical"]} for n in nodes],
            },
            "ui": {"window": "knowledge_map", "subject_id": subj["id"], "node_id": first_node},
        }

    async def _tool_update_node_mastery(self, session_id: str, args: dict[str, Any]) -> dict[str, Any]:
        subj = self.db.find_subject(str(args.get("subject_name_or_id") or ""))
        if not subj:
            return {"ok": False, "summary": "未找到对应科目", "result": {"ok": False, "error": "Subject not found"}, "ui": None}
        node = self.db.find_node(subj["id"], str(args.get("node_title_or_id") or ""))
        if not node:
            return {"ok": False, "summary": "未找到对应知识模块", "result": {"ok": False, "error": "Node not found"}, "ui": None}

        updated = self.db.update_node_mastery(
            node["id"],
            self_report=args.get("self_report"),
            mastery_status=args.get("mastery_status"),
            add_minutes=int(args.get("study_minutes") or 0),
            note=str(args.get("note") or ""),
        )
        plan_ver = None
        if args.get("replan", True):
            plan = build_multi_subject_plan(
                self.db,
                trigger_reason=f"《{subj['name']}》{node['title']} 掌握反馈更新，自适应重排",
            )
            plan_ver = plan["version"]
        self.db.update_session_view(
            session_id, active_window="knowledge_map", active_subject_id=subj["id"], active_node_id=node["id"]
        )
        return {
            "ok": True,
            "summary": f"已更新「{node['title']}」状态为 {updated['mastery_status'] if updated else 'updated'}" + (f"，计划更新至 v{plan_ver}" if plan_ver else ""),
            "result": {"ok": True, "node": updated, "plan_version": plan_ver},
            "ui": {"window": "knowledge_map", "subject_id": subj["id"], "node_id": node["id"]},
        }

    async def _tool_generate_study_plan(self, session_id: str, args: dict[str, Any]) -> dict[str, Any]:
        reason = str(args.get("trigger_reason") or "自主生成多科备考计划")
        note = str(args.get("custom_note") or "")
        plan = build_multi_subject_plan(self.db, trigger_reason=reason, custom_note=note)
        if not plan.get("tasks"):
            return {
                "ok": False,
                "summary": "未能生成有效学习任务（无未到期的活跃考试科目或可用时间预算为 0）",
                "result": {
                    "ok": False,
                    "error": plan.get("explanation") or "No schedulable tasks generated",
                    "version": plan["version"],
                    "task_count": 0,
                },
                "ui": None,
            }
        self.db.update_session_view(session_id, active_window="plan")
        # Summarize first 6 days concisely for LLM
        by_day: dict[str, list[dict[str, Any]]] = {}
        for t in plan["tasks"]:
            by_day.setdefault(t["scheduled_date"], []).append({"title": t["title"], "minutes": t["minutes"], "type": t["task_type"]})
        preview_days = dict(list(by_day.items())[:7])
        return {
            "ok": True,
            "summary": f"已生成第 {plan['version']} 版多科学习计划：共 {len(plan['tasks'])} 项任务、{plan['total_minutes']} 分钟",
            "result": {
                "ok": True,
                "version": plan["version"],
                "as_of": plan["as_of"],
                "total_minutes": plan["total_minutes"],
                "task_count": len(plan["tasks"]),
                "explanation": plan["explanation"],
                "first_7_days_preview": preview_days,
            },
            "ui": {"window": "plan"},
        }

    async def _tool_create_practice_assessment(self, session_id: str, args: dict[str, Any]) -> dict[str, Any]:
        subj = self.db.find_subject(str(args.get("subject_name_or_id") or ""))
        if not subj:
            return {"ok": False, "summary": "未找到对应科目", "result": {"ok": False, "error": "Subject not found"}, "ui": None}
        raw_qs = args.get("questions") or []
        if not raw_qs:
            return {"ok": False, "summary": "题目列表不能为空", "result": {"ok": False, "error": "questions empty"}, "ui": None}
        enriched_qs = []
        qtype_map = {
            "choice": "choice",
            "single_choice": "choice",
            "multiple_choice": "choice",
            "mcq": "choice",
            "judge": "judge",
            "true_false": "judge",
            "tf": "judge",
            "boolean": "judge",
            "short_answer": "short_answer",
            "calculation": "short_answer",
            "essay": "short_answer",
            "open": "short_answer",
            "subjective": "short_answer",
        }
        letters = "ABCDEFGH"
        for q in raw_qs:
            stem = str(q.get("stem") or "").strip()
            if not stem:
                continue
            raw_qt = str(q.get("qtype") or "choice").strip().lower()
            qtype = qtype_map.get(raw_qt, "short_answer")
            opts = q.get("options") or []
            if isinstance(opts, str):
                opts = [o.strip() for o in opts.splitlines() if o.strip()]
            opts = [str(o).strip() for o in opts if str(o).strip()]
            if qtype == "choice":
                if len(opts) < 2:
                    qtype = "short_answer"
                    opts = []
                else:
                    normalized_opts = []
                    for i, o in enumerate(opts[:8]):
                        if i < len(letters) and not (len(o) >= 2 and o[0].upper() in letters and o[1] in ".．、。)）:： "):
                            normalized_opts.append(f"{letters[i]}. {o}")
                        else:
                            normalized_opts.append(o)
                    opts = normalized_opts
            elif qtype == "judge":
                opts = ["正确", "错误"]
            else:
                opts = []
            node = self.db.find_node(subj["id"], str(q.get("node_code_or_title") or "")) if q.get("node_code_or_title") else None
            enriched_qs.append({
                "node_id": node["id"] if node else None,
                "qtype": qtype,
                "stem": stem,
                "options": opts,
                "correct_answer": str(q.get("correct_answer") or "").strip(),
                "explanation": str(q.get("explanation") or "").strip(),
                "difficulty": q.get("difficulty", 2),
                "points": q.get("points", 1),
            })
        if not enriched_qs:
            return {"ok": False, "summary": "有效题目列表为空，未能创建测评", "result": {"ok": False, "error": "No valid questions"}, "ui": None}
        batch = self.db.create_assessment_batch(
            subject_id=subj["id"],
            title=str(args.get("title") or f"{subj['name']} 专项测评"),
            purpose=str(args.get("purpose") or "diagnostic"),
            questions=enriched_qs,
            session_id=session_id,
        )
        self.db.update_session_view(
            session_id, active_window="practice", active_subject_id=subj["id"], active_batch_id=batch["id"]
        )
        return {
            "ok": True,
            "summary": f"已生成《{batch['title']}》（{len(batch['questions'])} 题），可直接作答",
            "result": {
                "ok": True,
                "batch_id": batch["id"],
                "title": batch["title"],
                "question_count": len(batch["questions"]),
                "max_points": batch["max_points"],
            },
            "ui": {"window": "practice", "subject_id": subj["id"], "batch_id": batch["id"]},
        }

    async def _tool_create_study_guide(self, session_id: str, args: dict[str, Any]) -> dict[str, Any]:
        subj = self.db.find_subject(str(args.get("subject_name_or_id") or ""))
        if not subj:
            return {"ok": False, "summary": "未找到对应科目", "result": {"ok": False, "error": "Subject not found"}, "ui": None}
        node = self.db.find_node(subj["id"], str(args.get("node_title_or_id") or ""))
        if not node:
            return {"ok": False, "summary": "未找到对应知识模块", "result": {"ok": False, "error": "Node not found"}, "ui": None}
        md = str(args.get("content_markdown") or "").strip()
        if not md:
            return {"ok": False, "summary": "精讲内容为空，未保存讲义", "result": {"ok": False, "error": "content_markdown empty"}, "ui": None}
        self.db.update_node_study_guide(node["id"], md)
        self.db.update_session_view(
            session_id, active_window="knowledge_map", active_subject_id=subj["id"], active_node_id=node["id"]
        )
        return {
            "ok": True,
            "summary": f"已为「{node['title']}」生成精讲讲义（{len(md)} 字）",
            "result": {"ok": True, "node_id": node["id"], "title": node["title"], "length": len(md)},
            "ui": {"window": "knowledge_map", "subject_id": subj["id"], "node_id": node["id"]},
        }

    async def _tool_assign_source_to_subject(self, session_id: str, args: dict[str, Any]) -> dict[str, Any]:
        subj = self.db.find_subject(str(args.get("subject_name_or_id") or ""))
        if not subj:
            return {"ok": False, "summary": "未找到目标学科项目", "result": {"ok": False, "error": "Subject not found"}, "ui": None}
        updated = self.db.assign_source_to_subject(str(args.get("source_ref") or ""), subj["id"])
        if not updated:
            return {"ok": False, "summary": "未找到对应资料", "result": {"ok": False, "error": "Source not found"}, "ui": None}
        self.db.update_session_view(session_id, active_window="research", active_subject_id=subj["id"])
        return {
            "ok": True,
            "summary": f"已将《{updated['title']}》归类至《{subj['name']}》学习项目",
            "result": {
                "ok": True,
                "source": {
                    "id": updated["id"],
                    "title": updated["title"],
                    "subject_id": subj["id"],
                    "char_count": len(updated.get("extracted_content") or ""),
                    "extracted_content": (updated.get("extracted_content") or "")[:6000],
                },
            },
            "ui": {"window": "research", "subject_id": subj["id"]},
        }

    async def _tool_update_long_term_memory(self, session_id: str, args: dict[str, Any]) -> dict[str, Any]:
        res = self.db.memory.apply_ai_update(
            user_profile_updates=args.get("user_profile_updates"),
            active_weaknesses=args.get("active_weaknesses"),
            growth_milestones=args.get("growth_milestones"),
            standing_constraints=args.get("standing_constraints"),
            supersede_remove=args.get("supersede_remove"),
        )
        files = "、".join(res.get("updated_files") or ["MEMORY.md"])
        return {
            "ok": True,
            "summary": f"已提炼并更新本地长期认知记忆（{files}）",
            "result": {"ok": True, "updated_files": res.get("updated_files", [])},
            "ui": None,
        }

    async def _tool_focus_workspace_window(self, session_id: str, args: dict[str, Any]) -> dict[str, Any]:
        win = str(args.get("window") or "plan")
        subj = self.db.find_subject(str(args.get("subject_name_or_id") or "")) if args.get("subject_name_or_id") else None
        sid = subj["id"] if subj else None
        node = self.db.find_node(sid, str(args.get("node_title_or_id") or "")) if (sid and args.get("node_title_or_id")) else None
        nid = node["id"] if node else None
        bid = args.get("batch_id")
        self.db.update_session_view(
            session_id,
            active_window=win,
            active_subject_id=sid if sid is not None else ...,  # type: ignore[arg-type]
            active_node_id=nid if nid is not None else ...,     # type: ignore[arg-type]
            active_batch_id=bid if bid is not None else ...,    # type: ignore[arg-type]
        )
        return {
            "ok": True,
            "summary": f"已聚焦至「{win}」窗口",
            "result": {"ok": True, "window": win, "subject_id": sid, "node_id": nid, "batch_id": bid},
            "ui": {"window": win, "subject_id": sid, "node_id": nid, "batch_id": bid},
        }
