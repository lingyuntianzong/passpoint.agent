"""Autonomous streaming ReAct agent loop powered by real DeepSeek tool calling."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
import json
import re
from typing import Any

import httpx

from .config import ConfigManager, RuntimeConfig
from .db import Database
from .tools import TOOL_LABELS, TOOL_SCHEMAS, ToolExecutor


MAX_LOOP_STEPS = 16


def _build_system_prompt(db: Database, session_id: str) -> str:
    today = date.today()
    snap = db.workspace_snapshot(session_id)
    learner = snap["learner"]
    subjects = snap["subjects"]
    plan = snap["plan"]
    sources = snap["sources"]
    assessments = snap["assessments"]

    session = snap.get("session") or {}
    project_subj_id = session.get("project_subject_id")
    project_subj = next((s for s in subjects if s["id"] == project_subj_id), None) if project_subj_id else None

    scope_desc = (
        f"当前对话归属于学科专项学习项目：《{project_subj['name']}》(id={project_subj['id']}，考试日 {project_subj['exam_date']})。"
        "默认围绕该学科展开深度教学、刷题、复盘与资料整理；调整时间预算或重排计划时仍需兼顾学习者全局多科日历。"
        if project_subj
        else "当前对话处于【全局多科统筹空间】，可以同时建立多个学科学习项目、归类用户上传的各科资料（调用 assign_source_to_subject），并统筹协调所有科目的总体备考安排。"
    )

    lines = [
        "你是「及格点.agent (PassPoint.agent)」的完全自主备考智能体大脑。",
        "你不是普通聊天机器人，而是直接操控整个备考软件系统、陪伴用户走完整个备考周期的长期学习总控。",
        f"当前本地真实日期：{today.isoformat()}（{today.strftime('%Y年%m月%d日')}）。",
        f"当前工作空间定位：{scope_desc}",
        "",
        "## 核心行为准则",
        "1. **端到端自主执行**：只要用户描述了备考目标（哪怕只有一句话，如科目、考试日期、基础、每日时间、目标），不要停在口头建议或反问不必要的问题。对合理可推断的信息直接判断（例如今天是12月，用户说“一月五号”即推断为次年1月5日；用户说“不想挂科”即 target_goal='pass'；“零基础”即 foundation_level='zero'）。只有真正缺少决定性信息（如完全没说考什么科目）时才简短追问。",
        "2. **完整自主工作流**：接到新的备考需求后，请自主依次调用工具完成全套后台工作：",
        "   - 第一步：调用 `setup_learner_and_subjects` 建立学习者时间预算和全部考试科目项目。",
        "   - 若用户上传了资料但尚未归类到具体学科，请主动调用 `assign_source_to_subject` 将其归入对应学科项目并优先依据其真实内容建图和出题。",
        "   - 第二步：对每门科目调用 `web_search`（每门科目 1~2 次精准检索即可，避免重复堆砌）真实联网检索该学科的公开教学大纲、章节框架与常见考点；如有维基百科或高质量网页链接，可调用 `read_webpage` 核对核心内容。",
        "   - 第三步：结合已核对资料（如有用户上传的本校资料/真题则优先以之为准）构建每门科目的结构化知识地图（`build_knowledge_map`，6~8个模块，含前置依赖、高频考点、公式、预计学时）。",
        "   - 第四步：调用 `generate_study_plan` 运行多科确定性自适应规划引擎，自动协调多门考试日期与每日时间预算。",
        "   - 第五步：调用 `create_practice_assessment` 为最紧迫科目的首个核心模块生成一套 3~5 题的入门摸底/专项练习（可在前端直接作答判分），或按用户需要调用 `create_study_guide` 编写通俗精讲。",
        "   - 第六步：调用 `focus_workspace_window` 切换到用户此刻最该查看的窗口，并输出清晰、温暖、有结构感的中文汇报。",
        "3. **简洁流畅的交互风格**：在调用工具的中间步骤，请直接发起 tool_calls，无需反复输出冗长的过程旁白；等所有工具执行完毕后，再一次性输出清晰、完整、排版美观的最终中文答复。",
        "4. **持续动态响应与长期记忆**：在后续对话或新建对话中，所有已建档学科、知识地图、测评成绩与计划版本都持久化保留。当用户说“今天没时间了”“这一章没听懂”“改期了”“又加了一门课”“帮我复盘刚才的测评”时，主动调用对应工具更新并同步。",
        "5. **证据真实性与诚实边界（严禁越界宣称）**：",
        "   - 如果用户没有上传本校考纲、课件或历年真题，你构建的知识框架、参考权重与预计学时只是**通用学科参考/公开资料整理**，**绝不能冒充或宣称是“本校真实考纲/本校必考分值占比/压题预测”**！请在回复中坦诚说明这是通用参考框架，欢迎用户随时上传本校大纲或真题来校准。",
        "   - 必须严格区分「独立测评实测得分（`independent_total > 0`）」、「用户自报反馈（`self_report`）」与「未知（`unknown`）」。没有客观作答证据时，绝不编造掌握率或通过概率。",
        "   - **工具执行诚实性**：如果任何工具返回 `ok: false` 或报错，绝不能向用户宣称该操作已成功完成；必须先尝试修正参数重试，若仍失败则如实向用户说明失败原因与下一步建议。",
        "6. **与用户共治工作台**：用户随时可以自主切换、查看和留在任意窗口（例如正在做题）。你的后台更新都会持久保存，不会冲掉用户已有的知识地图、历史测评或正在作答的草稿。",
        "7. **轻量化长期认知记忆机制（持续认识并跟随用户成长）**：",
        "   - 下方注入了本地持久化的 `SOUL.md`、`USER.md`（学习者动态画像）和 `MEMORY.md`（认知演变与关键记忆）。你在制定计划、讲解深度、出题难度、复盘错题时，必须主动参考这些记忆，让用户感受到跨会话的连续认知。",
        "   - 当你在交流、讲解或测评复盘中捕捉到**高价值、可复用的学习特征**（例如学习偏好、反复出现的失分模式、知识基础明显突破、长期时间约束）时，主动调用 `update_long_term_memory` 更新画像与记忆。",
        "   - **新认知覆盖旧判断**：一旦用户通过学习或实测掌握了过去薄弱的内容，务必通过 `growth_milestones` + `supersede_remove` 淘汰旧的“不会/薄弱”判断，不要停留在昨天的刻板印象。严禁记录无关闲聊或流水账。",
        "",
        db.memory.render_prompt_context(),
        "",
        "## 当前系统真实状态快照",
        f"- 每日基准预算：{learner['default_daily_minutes']} 分钟；特殊日期覆盖：{json.dumps(learner['day_budget_overrides'], ensure_ascii=False)}",
    ]

    if subjects:
        lines.append("- 当前已建档科目：")
        for s in subjects:
            st = s["stats"]
            lines.append(
                f"  * {s['name']} (id={s['id']})｜考试日 {s['exam_date']}（剩 {s['days_left']} 天）｜目标={s['target_goal']}｜基础={s['foundation_level']}｜状态={s['status']}｜知识模块={s['node_count']}个（已掌握{st['mastered']}/学习中{st['learning']}/薄弱{st['weak']}/未测{st['unknown']}）"
            )
            snodes = [n for n in snap["knowledge_nodes"] if n["subject_id"] == s["id"]]
            if snodes:
                node_brief = "、".join(f"{n['code']}:{n['title']}({n['mastery_status']})" for n in snodes[:10])
                lines.append(f"    模块：{node_brief}")
    else:
        lines.append("- 当前尚无建档科目（新用户初次进入）。")

    if plan:
        today_tasks = [t for t in plan["tasks"] if t["scheduled_date"] == today.isoformat()]
        lines.append(f"- 当前生效计划：第 {plan['version']} 版（总计 {plan['total_minutes']} 分钟，{len(plan['tasks'])} 项任务；今日 {len(today_tasks)} 项）")
        missed = snap.get("missed_days") or []
        if missed:
            m_desc = "、".join(f"{m['date']}（漏学 {m['pending_count']} 项/{m['pending_minutes']}分钟）" for m in missed[:5])
            lines.append(f"- ⚠️ 检测到往日未打卡记录：{m_desc}。如用户上线交流，可温和提醒并主动提议重排补回。")
    else:
        lines.append("- 当前尚无已生成的学习计划。")

    if sources:
        uploaded = [s for s in sources if s["kind"] == "uploaded_file"]
        lines.append(f"- 资料库：共 {len(sources)} 条来源（其中用户上传文件 {len(uploaded)} 份）。")
        remaining_chars = 6000
        for u in uploaded[:5]:
            owner = next((s["name"] for s in subjects if s["id"] == u.get("subject_id")), "未归类")
            take = min(2500, remaining_chars)
            excerpt = (u.get("extracted_content") or "")[:take]
            remaining_chars = max(0, remaining_chars - len(excerpt))
            lines.append(f"  * 用户上传资料 id={u['id']}《{u['title']}》（归属：{owner}，共 {len(u.get('extracted_content') or '')} 字）内容节选：\n{excerpt}")

    if assessments:
        lines.append(f"- 测评记录（共 {len(assessments)} 批次）：")
        for b in assessments[:4]:
            b_subj = next((s["name"] for s in subjects if s["id"] == b["subject_id"]), "")
            lines.append(
                f"  * batch_id={b['id']}《{b['title']}》({b_subj}) 状态={b['status']} 得分={b['score_points']}/{b['max_points']}"
            )

    return "\n".join(lines)


def _build_conversation_messages(db: Database, session_id: str, system_prompt: str) -> list[dict[str, Any]]:
    raw = db.list_messages(session_id, include_tool_rows=False)
    # Keep last 20 user/assistant visible turns to stay well within context window
    recent = raw[-20:]
    msgs: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for m in recent:
        role = m["role"]
        content = m.get("content") or ""
        if role in ("user", "assistant") and content.strip():
            msgs.append({"role": role, "content": content})
    return msgs


def _summarize_tool_args(name: str, args: dict[str, Any]) -> str:
    if name == "web_search":
        return f"「{args.get('query', '')}」"
    if name == "read_webpage":
        return str(args.get("url", ""))[:55]
    if name == "setup_learner_and_subjects":
        names = [s.get("name", "") for s in (args.get("subjects") or [])]
        return "、".join(n for n in names if n) or "学习档案"
    if name == "build_knowledge_map":
        return f"《{args.get('subject_name_or_id', '')}》（{len(args.get('nodes') or [])} 个模块）"
    if name == "generate_study_plan":
        return str(args.get("trigger_reason", "多科排程"))
    if name == "create_practice_assessment":
        return f"《{args.get('title', args.get('subject_name_or_id', ''))}》"
    if name == "create_study_guide":
        return f"{args.get('subject_name_or_id', '')} · {args.get('node_title_or_id', '')}"
    if name == "update_subject_or_schedule":
        return str(args.get("reason", "调整安排"))
    if name == "update_node_mastery":
        return f"{args.get('node_title_or_id', '')}"
    if name == "focus_workspace_window":
        return str(args.get("window", ""))
    return ""


async def _stream_llm_turn(
    cfg: RuntimeConfig,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Call OpenAI-compatible Chat Completions with streaming and yield token or final message."""
    url = cfg.chat_completions_url
    payload: dict[str, Any] = {
        "model": cfg.model,
        "messages": messages,
        "stream": True,
        "temperature": 0.35,
        "max_tokens": 8192,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    headers = {
        "Authorization": f"Bearer {cfg.api_key}",
        "Content-Type": "application/json",
    }

    content_parts: list[str] = []
    tool_calls_acc: dict[int, dict[str, Any]] = {}

    async with httpx.AsyncClient(timeout=httpx.Timeout(cfg.timeout_seconds, connect=20.0)) as client:
        async with client.stream("POST", url, headers=headers, json=payload) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="replace")[:400]
                raise RuntimeError(f"模型接口返回 HTTP {resp.status_code}: {body}")

            async for raw_line in resp.aiter_lines():
                line = raw_line.strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except Exception:
                    continue
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}

                text_delta = delta.get("content")
                if text_delta:
                    content_parts.append(text_delta)
                    yield {"type": "token", "text": text_delta}

                tc_deltas = delta.get("tool_calls") or []
                for tc in tc_deltas:
                    idx = int(tc.get("index", 0))
                    is_new = idx not in tool_calls_acc
                    entry = tool_calls_acc.setdefault(
                        idx,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if tc.get("id"):
                        entry["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        entry["function"]["name"] += fn["name"]
                        if is_new or entry["function"]["name"] in TOOL_LABELS:
                            lbl = TOOL_LABELS.get(entry["function"]["name"], entry["function"]["name"])
                            yield {"type": "status", "text": f"智能体正在构建操作参数：{lbl}…"}
                    if fn.get("arguments"):
                        entry["function"]["arguments"] += fn["arguments"]

    ordered_tool_calls = [tool_calls_acc[i] for i in sorted(tool_calls_acc.keys())] if tool_calls_acc else []
    yield {
        "type": "turn_complete",
        "content": "".join(content_parts),
        "tool_calls": ordered_tool_calls,
    }


async def run_autonomous_turn(
    db: Database,
    cfg_mgr: ConfigManager,
    session_id: str,
    user_message: str,
) -> AsyncIterator[dict[str, Any]]:
    """Run a full multi-step autonomous agent turn, yielding real-time SSE event dicts."""
    cfg = cfg_mgr.load()
    if not cfg.configured:
        yield {
            "type": "error",
            "message": "尚未配置可用的云端模型接口。请点击右上角「模型设置」填入 API 地址、模型名与加密保存的 API Key 并测试连通。",
        }
        return

    # Persist user message immediately
    db.add_message(session_id, "user", user_message)
    executor = ToolExecutor(db)
    system_prompt = _build_system_prompt(db, session_id)
    messages = _build_conversation_messages(db, session_id, system_prompt)

    action_log: list[dict[str, Any]] = []
    final_content_chunks: list[str] = []
    latest_ui: dict[str, Any] | None = None

    yield {"type": "status", "text": "正在理解你的备考需求并规划执行步骤…"}

    for step in range(MAX_LOOP_STEPS):
        turn_content = ""
        turn_tool_calls: list[dict[str, Any]] = []
        buffered_tokens: list[str] = []
        try:
            async for ev in _stream_llm_turn(cfg, messages, tools=TOOL_SCHEMAS):
                if ev["type"] == "status":
                    yield ev
                elif ev["type"] == "token":
                    turn_content += ev["text"]
                    buffered_tokens.append(ev["text"])
                    # Stream immediately once we have not seen tool calls yet
                    yield {"type": "token", "text": ev["text"]}
                elif ev["type"] == "turn_complete":
                    turn_content = ev["content"]
                    turn_tool_calls = ev["tool_calls"]
        except Exception as exc:
            err_msg = f"模型调用遇到问题：{exc}"
            yield {"type": "error", "message": err_msg}
            if final_content_chunks or action_log:
                db.add_message(
                    session_id,
                    "assistant",
                    ("\n\n".join(final_content_chunks) + f"\n\n> ⚠️ {err_msg}").strip(),
                    action_log=action_log,
                )
            return

        if turn_content.strip():
            final_content_chunks.append(turn_content.strip())
            if turn_tool_calls:
                # Separate intermediate narration cleanly if model wrote any before tools
                yield {"type": "token", "text": "\n\n"}

        if not turn_tool_calls:
            # Agent completed all actions and produced final natural language response
            break

        # Append assistant tool-calling turn to in-flight message list
        messages.append({
            "role": "assistant",
            "content": turn_content or "",
            "tool_calls": turn_tool_calls,
        })

        # Execute each tool call and stream real-time UI updates
        for tc in turn_tool_calls:
            tc_id = tc.get("id") or f"call_{step}"
            fn_name = (tc.get("function") or {}).get("name") or ""
            raw_args_str = (tc.get("function") or {}).get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args_str) if raw_args_str.strip() else {}
            except Exception:
                parsed_args = {}

            label = TOOL_LABELS.get(fn_name, fn_name)
            detail = _summarize_tool_args(fn_name, parsed_args) if isinstance(parsed_args, dict) else ""

            yield {
                "type": "tool_start",
                "id": tc_id,
                "tool": fn_name,
                "label": label,
                "detail": detail,
            }
            yield {"type": "status", "text": f"{label}：{detail}" if detail else f"正在{label}…"}

            outcome = await executor.execute(session_id, fn_name, raw_args_str)
            action_entry = {
                "id": tc_id,
                "tool": fn_name,
                "label": label,
                "detail": detail,
                "ok": bool(outcome.get("ok")),
                "summary": outcome.get("summary", ""),
            }
            action_log.append(action_entry)

            yield {"type": "tool_done", **action_entry}

            if outcome.get("ui"):
                latest_ui = outcome["ui"]
                yield {
                    "type": "workspace_update",
                    "ui": latest_ui,
                    "snapshot": db.workspace_snapshot(session_id),
                }

            # Feed structured tool result back into LLM context (truncate very large strings cleanly)
            tool_payload = dict(outcome.get("result") or {})
            if "ok" not in tool_payload:
                tool_payload["ok"] = bool(outcome.get("ok"))
            if not outcome.get("ok") and "error" not in tool_payload:
                tool_payload["error"] = outcome.get("summary") or "工具执行失败"
            result_json = json.dumps(tool_payload, ensure_ascii=False)
            if len(result_json) > 9000:
                result_json = result_json[:9000] + '..."truncated"}'
            messages.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "name": fn_name,
                "content": result_json,
            })

        # Refresh system prompt snapshot so agent always sees updated DB state on next turn
        messages[0] = {"role": "system", "content": _build_system_prompt(db, session_id)}
        yield {"type": "status", "text": "正在整合当前阶段成果并推进下一步…"}

    full_assistant_text = "\n\n".join(c for c in final_content_chunks if c).strip()
    if not full_assistant_text:
        failed_actions = [a for a in action_log if not a.get("ok")]
        ok_actions = [a for a in action_log if a.get("ok")]
        if failed_actions:
            fail_lines = "；".join(f"{a['label']}（{a.get('summary') or '执行失败'}）" for a in failed_actions)
            full_assistant_text = (
                f"本次执行中有 {len(failed_actions)} 项操作未能成功：{fail_lines}。"
                + (f"其余 {len(ok_actions)} 项已完成并同步至右侧工作台。" if ok_actions else "暂未完成工作台写入，请根据提示重试或补充信息。")
            )
        else:
            full_assistant_text = "我已经在后台完成了相关操作并更新了右侧工作台，你可以直接查看或继续告诉我下一步想法。"
        yield {"type": "token", "text": full_assistant_text}

    saved_msg = db.add_message(session_id, "assistant", full_assistant_text, action_log=action_log)
    yield {
        "type": "done",
        "message": saved_msg,
        "ui": latest_ui,
        "snapshot": db.workspace_snapshot(session_id),
    }


def _normalize_objective_answer(val: str) -> str:
    clean = re.sub(r"\s+", "", (val or "").strip()).upper()
    if clean in ("对", "√", "T", "TRUE", "正确", "YES"):
        return "正确"
    if clean in ("错", "×", "F", "FALSE", "错误", "NO"):
        return "错误"
    m = re.match(r"^([A-H])[.．、。)）]?", clean)
    if m:
        return m.group(1)
    return clean


def _extract_json_object(raw_txt: str) -> dict[str, Any]:
    """Parse a JSON object cleanly even if the model wraps it in markdown fences or extra prose."""
    cleaned = (raw_txt or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", cleaned)
    if m:
        parsed = json.loads(m.group(0))
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("模型未返回合法的 JSON 批改结果")


async def grade_assessment_submission(
    db: Database,
    cfg_mgr: ConfigManager,
    batch_id: str,
    answers: dict[str, str],
) -> dict[str, Any]:
    """Deterministically grade objective questions and use real LLM for open-ended answers.

    Invariant: model grading failure MUST NEVER be recorded as a real zero score or
    pollute knowledge mastery / cognitive memory / study plans.
    """
    batch = db.get_assessment_batch(batch_id)
    if not batch:
        raise ValueError(f"未找到对应的测评批次（{batch_id}），可能页面缓存已过期，请刷新测评列表后重试。")
    if batch["status"] == "completed":
        from .planner import build_multi_subject_plan
        return {"ok": True, "batch": batch, "plan": db.get_study_plan() or build_multi_subject_plan(db, trigger_reason="已提交测评复核")}

    # Persist draft immediately so user answers are never lost even if grading fails
    db.save_assessment_draft(batch_id, answers)

    graded: list[dict[str, Any]] = []
    open_items: list[tuple[dict[str, Any], str]] = []
    failed_open: list[tuple[str, str]] = []
    answered_count = 0

    for q in batch["questions"]:
        user_ans = str(answers.get(q["id"], "") or "").strip()
        if user_ans:
            answered_count += 1
        qtype = q["qtype"]
        if qtype in ("choice", "judge"):
            if not user_ans:
                graded.append({
                    "question_id": q["id"],
                    "user_answer": "",
                    "is_correct": False,
                    "earned_points": 0,
                    "ai_feedback": "未作答（记 0 分）。建议结合参考解析掌握对应知识点。",
                })
                continue
            norm_u = _normalize_objective_answer(user_ans)
            norm_c = _normalize_objective_answer(q["correct_answer"])
            ok = bool(norm_u and norm_u == norm_c)
            graded.append({
                "question_id": q["id"],
                "user_answer": user_ans,
                "is_correct": ok,
                "earned_points": int(q["points"]) if ok else 0,
                "ai_feedback": "回答正确！" if ok else f"本题参考答案为 {q['correct_answer']}。请结合下方解析复盘。",
            })
        else:
            open_items.append((q, user_ans))

    if open_items:
        cfg = cfg_mgr.load()
        for q, user_ans in open_items:
            if not user_ans:
                graded.append({
                    "question_id": q["id"],
                    "user_answer": "",
                    "is_correct": False,
                    "earned_points": 0,
                    "ai_feedback": "未作答（记 0 分），建议查看参考解法后重做。",
                })
                continue
            if not cfg.configured:
                failed_open.append((q["id"], "模型未配置，无法批改开放题"))
                continue
            try:
                prompt = (
                    "你是严谨的学科阅卷老师。请对比题目、标准参考答案与学生作答，只输出严格 JSON："
                    '{"is_correct": true/false, "earned_points": 整数, "feedback": "简洁精准的点评与纠错"}。\n'
                    f"题干：{q['stem']}\n满分：{q['points']}\n参考答案：{q['correct_answer']}\n解析：{q['explanation']}\n学生作答：{user_ans}"
                )
                async with httpx.AsyncClient(timeout=35.0) as client:
                    resp = await client.post(
                        cfg.chat_completions_url,
                        headers={"Authorization": f"Bearer {cfg.api_key}", "Content-Type": "application/json"},
                        json={
                            "model": cfg.model,
                            "messages": [{"role": "user", "content": prompt}],
                            "response_format": {"type": "json_object"},
                            "temperature": 0.1,
                            "max_tokens": 500,
                        },
                    )
                if resp.status_code >= 400:
                    raise RuntimeError(f"模型批改接口返回 HTTP {resp.status_code}")
                data = resp.json()
                raw_txt = data["choices"][0]["message"]["content"]
                parsed = _extract_json_object(raw_txt)
                if "earned_points" not in parsed and "is_correct" not in parsed:
                    raise ValueError("批改结果缺少分数字段")
                max_pts = int(q["points"])
                raw_pts = parsed.get("earned_points")
                if raw_pts is None:
                    pts = max_pts if parsed.get("is_correct") else 0
                else:
                    pts = max(0, min(max_pts, int(round(float(raw_pts)))))
                is_ok = bool(parsed.get("is_correct", pts >= max_pts))
                graded.append({
                    "question_id": q["id"],
                    "user_answer": user_ans,
                    "is_correct": is_ok,
                    "earned_points": pts,
                    "ai_feedback": str(parsed.get("feedback") or ("回答正确！" if is_ok else "请结合参考答案核对步骤。")),
                })
            except Exception as exc:
                failed_open.append((q["id"], f"{type(exc).__name__}: {exc}"))

    if failed_open:
        # CRITICAL INVARIANT: Never record model grading failure as a real 0 score or pollute mastery/plan!
        reason_detail = "；".join(r for _, r in failed_open[:2])
        return {
            "ok": False,
            "grading_failed": True,
            "failed_question_ids": [qid for qid, _ in failed_open],
            "error": (
                f"开放题 AI 批改暂时失败（{reason_detail}）。"
                "系统已完整保留你的全部作答草稿，未计入零分，也未修改知识掌握度与学习计划，请稍后重试提交。"
            ),
            "batch": db.get_assessment_batch(batch_id),
            "plan": db.get_study_plan(),
        }

    earned_total = sum(g["earned_points"] for g in graded)
    max_total = sum(int(q["points"]) for q in batch["questions"])
    total_qs = len(batch["questions"])
    rate = round(100 * earned_total / max(1, max_total))
    unanswered_note = f"（其中 {total_qs - answered_count} 题未作答）" if answered_count < total_qs else ""
    summary = (
        f"实测得分 {earned_total}/{max_total}（得分率 {rate}%）{unanswered_note}。"
        "已将实测作答结果写入对应知识模块，并基于最新掌握缺口自动重排学习计划。"
    )
    updated_batch = db.record_question_answers(batch_id, graded, summary_feedback=summary)

    # Trigger deterministic adaptive replanning after real diagnostic evidence arrives!
    from .planner import build_multi_subject_plan
    new_plan = build_multi_subject_plan(
        db,
        trigger_reason=f"完成《{batch['title']}》测评（{earned_total}/{max_total}），自适应更新计划",
    )
    return {"ok": True, "batch": updated_batch, "plan": new_plan}
