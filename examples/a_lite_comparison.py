"""Four planning strategies on the same 17 synthetic intervention cases."""

import argparse
from dataclasses import asdict
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from astrometric.a_lite import ALite
from astrometric.adaptive_planning import plan_study, planning_node_input
from astrometric.contracts import InputError, StudyTask
from astrometric.model import ChatCompletionsAdapter, ModelError, ModelSettings
from examples.decision_baseline.experiment import build_cases
from examples.phase2.samples import START
from examples.wp3.compare_plans import fixed_priority_tasks, metrics, remaining_budgets


PROMPT = """你是制定备考分钟计划的通用规划助手。输入是同一合成考试的完整已知状态。
daily_remaining 是当日新增安排的硬上限，已用时间已经扣除，不能再次扣除或跨日合并。
只安排已列出的章节和有效日期，分钟为正整数。结合目标、独立实测和约束安排章节优先级，未知保持未知，
不要推断新的分数，不要把自报或耗时当作客观得分。若没有足够理由安排，可留部分余额。
原样回传输入 observed_state 内容，包括每个章节的独立评分或 null 和已登记用时。
只输出一个 JSON 对象，格式为 {"tasks":[{"on":"YYYY-MM-DD","focus_id":"章节ID","minutes":整数}],"observed_state":输入中的对象}。
"""
MAX_TOKENS = 640
LIVE_CASE = "combined"


def _output(tasks, observed_state, budgets):
    summary = metrics(tasks, budgets, None)
    outside = [task for task in tasks if task.on.isoformat() not in budgets]
    valid = [task for task in tasks if task.on.isoformat() in budgets]
    overrun = metrics(valid, budgets, None)["budget_exceeded_days"]
    return {"tasks": [{"on": str(item.on), "focus_id": item.focus_id, "minutes": item.minutes} for item in tasks],
            "observed_state": observed_state, "budget": summary,
            "daily_overrun_rate": overrun / len(budgets) if budgets else None,
            "eligible_days": len(budgets), "outside_window_tasks": len(outside)}


def _state_checks(expected, observed):
    if not isinstance(observed, dict):
        return {key: {"different": len(fields), "total": len(fields), "exact": False}
                for key, fields in expected.items()}
    checks = {}
    for key, fields in expected.items():
        claimed = observed.get(key)
        keys = fields.keys() | claimed.keys() if isinstance(claimed, dict) else fields.keys()
        different = sum(field not in fields or not isinstance(claimed, dict) or field not in claimed
                        or json.dumps(fields[field], sort_keys=True) != json.dumps(claimed[field], sort_keys=True)
                        for field in keys)
        checks[key] = {"different": different, "total": len(keys), "exact": isinstance(claimed, dict) and not different}
    return checks


def _decode_reply(content, payload):
    data = json.loads(content)
    if not isinstance(data, dict) or set(data) != {"tasks", "observed_state"} or not isinstance(data["tasks"], list):
        raise ValueError("通用 LLM 输出缺少任务或状态")
    focuses = {item["id"]: item["label"] for item in payload["focuses"]}
    tasks = []
    for raw in data["tasks"]:
        if (not isinstance(raw, dict) or set(raw) != {"on", "focus_id", "minutes"}
                or raw["focus_id"] not in focuses or type(raw["minutes"]) is not int or raw["minutes"] < 1):
            raise ValueError("通用 LLM 任务字段无效")
        day = date.fromisoformat(raw["on"])
        if day.isoformat() != raw["on"]:
            raise ValueError("通用 LLM 任务日期无效")
        tasks.append(StudyTask(day, raw["focus_id"], focuses[raw["focus_id"]], raw["minutes"], "unknown"))
    return _output(tasks, data["observed_state"], payload["daily_remaining"])


def _live_replay(adapter, payload):
    request = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    runs = []
    for _ in range(2):
        started = perf_counter()
        record = {}
        try:
            reply = adapter.complete_json(PROMPT, request, max_tokens=MAX_TOKENS, temperature=0)
            record.update(request_id=reply.response_id, response_model=reply.response_model,
                          usage=reply.usage, raw=reply.content)
            if reply.content is None:
                raise ValueError("响应没有完整正文")
            output = _decode_reply(reply.content, payload)
            record.update(status="ok", output=output,
                          state_checks=_state_checks(payload["observed_state"], output["observed_state"]))
        except ModelError as error:
            record.update(status="error", error=error.code)
        except (ValueError, TypeError, KeyError, RecursionError):
            record.update(status="error", error="invalid_output")
        record["duration_ms"] = round((perf_counter() - started) * 1000, 2)
        runs.append(record)
        if record["status"] == "error" and record.get("error") != "invalid_output":
            break
    success = [record["output"] for record in runs if record["status"] == "ok"]
    return {"status": "real", "requested_model": adapter.settings.name, "provider": adapter.settings.provider,
            "temperature": 0, "max_output_tokens": MAX_TOKENS, "timeout_seconds": adapter.settings.timeout_seconds,
            "calls": runs, "same_input_replay": success[0] == success[1] if len(success) == 2 else None}


def compare(folder, adapter=None):
    initial, cases, digest = build_cases(folder)
    frozen = plan_study(initial, assessment_activity_days=(START,)).plan.tasks
    candidate = ALite()
    outcomes = {}
    for case in cases:
        request, days = case.request, case.assessment_activity_days
        shared = planning_node_input(request, assessment_activity_days=days)
        budgets = remaining_budgets(request)
        state = {"minutes_by_day": shared["minutes_by_day"],
                 "active_scores": {focus["id"]: focus["assessment"] for focus in shared["focuses"]}}
        payload = {**shared, "daily_remaining": budgets, "observed_state": state}
        outputs = {}
        for name, solve in (
            ("fixed_rotation", lambda: fixed_priority_tasks(request, budgets)),
            ("frozen_plan", lambda: tuple(task for task in frozen if task.on.isoformat() in budgets)),
            ("passpoint_agent", lambda: candidate(request, assessment_activity_days=days).plan.tasks),
        ):
            output = _output(solve(), state, budgets)
            outputs[name] = {"status": "ok", "output": output, "state_checks": _state_checks(state, state),
                             "same_input_replay": _output(solve(), state, budgets) == output}
        wp3 = plan_study(request, assessment_activity_days=days)
        outputs["passpoint_agent"]["wp3_reference"] = _output(wp3.plan.tasks, state, budgets)
        outputs["generic_llm"] = (_live_replay(adapter, payload) if adapter and case.key == LIVE_CASE else
                                  {"status": "not_run", "reason": "实调授权仅覆盖一条合成场景"})
        outcomes[case.key] = {"description": case.description, "input": payload, "strategies": outputs}
    return {
        "synthetic": True, "source_sha256": digest, "candidate_config": {key: str(value)
        for key, value in asdict(candidate.config).items()},
        "definitions": {
            "daily_overrun_rate": "超上限日数 / 评估窗内日数。窗外任务另计。",
            "state_drift": "逐日用时和各章节独立评分状态逐键比对，忽略 JSON 对象键顺序，缺键和多键均记差异。",
            "replay": "同一输入重新执行，比较规范任务与状态。若不足两次成功实调，真实 LLM 结果留空。",
        },
        "generic_llm_prompt": PROMPT, "generic_llm_prompt_sha256": sha256(PROMPT.encode()).hexdigest(),
        "live_case": LIVE_CASE if adapter else None, "scenarios": outcomes,
    }


def regrade(result, retained):
    """Evaluate the recorded real calls without issuing a new request."""
    prior = retained["scenarios"][LIVE_CASE]
    current = result["scenarios"][LIVE_CASE]
    if (prior["input"] != current["input"]
            or retained["generic_llm_prompt_sha256"] != result["generic_llm_prompt_sha256"]):
        raise ValueError("保留的模型输入与提示词和本次口径不一致")
    real = prior["strategies"]["generic_llm"]
    if real["status"] != "real":
        raise ValueError("保留证据没有真实模型调用")
    accepted = []
    for record in real["calls"]:
        if record["status"] != "ok":
            continue
        output = _decode_reply(record["raw"], current["input"])
        record["output"] = output
        record["state_checks"] = _state_checks(current["input"]["observed_state"], output["observed_state"])
        accepted.append(output)
    real["same_input_replay"] = accepted[0] == accepted[1] if len(accepted) == 2 else None
    current["strategies"]["generic_llm"] = real
    result["live_case"] = LIVE_CASE
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="Run only the authorized two-call synthetic replay")
    mode.add_argument("--regrade", type=Path, help="Evaluate retained responses without real model calls")
    parser.add_argument("--out", type=Path, required=True, help="Write to a new path to preserve each experiment")
    args = parser.parse_args()
    adapter = None
    if args.live:
        try:
            settings = ModelSettings.from_env()
        except InputError:
            parser.error("真实对照需要已有模型适配配置")
        if settings.driver != "chat-completions":
            parser.error("真实对照需要 chat-completions 适配器")
        adapter = ChatCompletionsAdapter(settings)
    with args.out.open("x", encoding="utf-8") as stream:
        with TemporaryDirectory(prefix="passpoint-a-lite-compare-") as folder:
            result = compare(Path(folder), adapter)
        if args.regrade:
            result = regrade(result, json.loads(args.regrade.read_text(encoding="utf-8")))
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
