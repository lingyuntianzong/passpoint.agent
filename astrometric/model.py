from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import date
import json
import logging
import math
import os
import re
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from .contracts import Goal, InputError, Skill


logger = logging.getLogger(__name__)
MAX_RESPONSE_BYTES = 64 * 1024
MAX_OUTPUT_TOKENS = 640
TASK_KINDS = {"type:choice": "choice", "type:judge": "judge", "type:fill": "fill",
              "type:open": "open", "type:unknown": "unknown", "type:passage": "passage"}
USAGE_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens",
                "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
AMBIGUOUS_UNKNOWN = re.compile(
    r"(?:能力(?:状态)?|掌握(?:度|程度|情况))(?:均|都|暂时|当前|目前|一律|暂|为|是)*(?:不可用|无法使用|零|0)"
    r"|(?:未知|无(?:自报|测评)?证据)(?:即为?|就是|等同于|意味着)(?:未掌握|不及格|零能力)"
    r"|(?:确认|判定|认定)(?:为|均|都)?未掌握"
)
EXPLANATION_PROMPT = (
    "根据输入的备考计划，用简体中文写两到四句解释。输出 JSON 对象，示例："
    '{"facts":{},"explanation":"这里是中文说明"}。'
    "把整个输入 JSON 对象原样放入 facts，保留所有字段、类型、空值和列表顺序。"
    "说明目标模式、计划版本、剩余时间和接下来代表性的任务。"
    "pass 表示稳妥复习，high 表示拓展覆盖，二者都不是具体目标分数。"
    "choice=选择题，judge=判断题，fill=填空题，open=开放题，passage=资料阅读，"
    "unknown=题型未明，topic=未披露名称的学习范围。day_offset=0 是计划基准日。"
    "ready 和 needs_work 来自自报，只能描述为自报已就绪或需练习。"
    "unknown 表示尚无自报证据，状态未知，不能写成能力不可用、零能力或未掌握。"
    "abilities 为 null 表示本次快照未附带能力资料。"
    "如有反馈，请说明它是自报的记录，客观掌握程度需要独立测评。"
    "只使用输入事实，不编造任务、学习记录、掌握率、目标分或通过概率。"
)


@dataclass(frozen=True)
class ModelSettings:
    driver: str
    provider: str
    name: str
    base_url: str = field(repr=False)
    api_key: str = field(repr=False)
    timeout_seconds: float

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ModelSettings":
        env = os.environ if env is None else env
        driver = env.get("ASTROMETRIC_MODEL_DRIVER", "mock")
        if driver not in {"mock", "chat-completions"}:
            raise InputError("模型驱动须为 mock 或 chat-completions")
        if driver == "mock":
            return cls("mock", "local", "deterministic-mock", "", "", 15.0)

        provider = env.get("ASTROMETRIC_MODEL_PROVIDER", "").strip()
        name = env.get("ASTROMETRIC_MODEL_NAME", "").strip()
        base_url = env.get("ASTROMETRIC_MODEL_BASE_URL", "").strip().rstrip("/")
        key = env.get("ASTROMETRIC_MODEL_API_KEY", "").strip()
        if not all((provider, name, base_url, key)):
            raise InputError("模型供应商、名称、Base URL 和 API Key 均需配置")
        try:
            url = urlsplit(base_url)
            port = url.port
            timeout = float(env.get("ASTROMETRIC_MODEL_TIMEOUT_SECONDS", "15"))
        except ValueError:
            raise InputError("模型 Base URL 或超时配置无效") from None
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.query or url.fragment or port == 0 or any(c.isspace() for c in base_url)):
            raise InputError("模型 Base URL 须为 HTTPS，且不得包含凭据、查询或片段")
        if not math.isfinite(timeout) or timeout <= 0:
            raise InputError("模型超时须为有限的正数秒")
        if any(ord(c) < 33 or ord(c) > 126 for c in key):
            raise InputError("模型 API Key 含无效字符")
        return cls(driver, provider, name, base_url, key, timeout)


@dataclass(frozen=True)
class TaskSummary:
    day_offset: int
    kind: str
    minutes: int
    basis: str


@dataclass(frozen=True)
class FeedbackSummary:
    kind: str
    result: str
    minutes: int


@dataclass(frozen=True)
class AbilitySummary:
    unknown: int
    self_report_ready: int
    self_report_needs_work: int

    def explanation(self) -> str:
        return (
            f"{self.unknown} 项尚无自报证据，状态未知。"
            f"{self.self_report_ready} 项自报已就绪，{self.self_report_needs_work} 项自报需练习。"
            "客观掌握程度需要独立测评。"
        )


@dataclass(frozen=True)
class ModelRequest:
    goal: Goal
    plan_version: int
    remaining_days: int
    remaining_minutes: int
    task_count: int
    next_tasks: tuple[TaskSummary, ...] = ()
    feedback_count: int | None = None
    last_feedback: FeedbackSummary | None = None
    abilities: AbilitySummary | None = None

    @classmethod
    def from_report(cls, report: dict) -> "ModelRequest":
        plan = report["plan"]
        as_of = date.fromisoformat(plan["as_of"])
        next_tasks = tuple(
            TaskSummary(
                (date.fromisoformat(task["on"]) - as_of).days,
                TASK_KINDS.get(task["focus_id"], "topic"),
                task["minutes"], task["basis"],
            )
            for task in plan["tasks"][:3]
        )
        events = report.get("events")
        last_feedback = None
        if events:
            event = events[-1]
            last_feedback = FeedbackSummary(
                TASK_KINDS.get(event["focus_id"], "topic"), event["result"], event["minutes"],
            )
        state = report.get("learner_state")
        abilities = None
        if state is not None:
            counts = Counter(
                entry["latest_self_report"] if entry is not None else "unknown"
                for entry in state["abilities"].values()
            )
            abilities = AbilitySummary(counts["unknown"], counts["ready"], counts["needs_work"])
        return cls(
            report["profile"]["goal"], plan["version"], plan["remaining_days"],
            plan["remaining_minutes"], len(plan["tasks"]), next_tasks,
            len(events) if events is not None else None, last_feedback, abilities,
        )


@dataclass(frozen=True)
class ModelReply:
    content: str | None
    response_id: str | None = None
    response_model: str | None = None
    usage: dict[str, int] = field(default_factory=dict)


class ModelError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def mock_explanation(request: ModelRequest) -> ModelReply:
    return ModelReply(json.dumps({
        "facts": asdict(request),
        "explanation": (
            f"模拟说明：计划第 {request.plan_version} 版，剩余 {request.remaining_days} 天，"
            f"安排 {request.task_count} 项、共 {request.remaining_minutes} 分钟。"
        ),
    }, ensure_ascii=False))


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ChatCompletionsAdapter:
    """A provider-neutral adapter for a compatible HTTPS wire protocol."""

    def __init__(self, settings: ModelSettings, *, opener=None):
        self.settings = settings
        self.opener = opener if opener is not None else build_opener(RejectRedirects())

    def __call__(self, request: ModelRequest) -> ModelReply:
        return self.complete_json(EXPLANATION_PROMPT, json.dumps(asdict(request)))

    def complete_json(self, prompt: str, payload: str, *, max_tokens: int = MAX_OUTPUT_TOKENS,
                      temperature: float | None = None) -> ModelReply:
        """Use the same bounded transport for a separate synthetic planning comparison."""
        body = {
            "model": self.settings.name,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": payload},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": max_tokens,
        }
        if temperature is not None:
            body["temperature"] = temperature
        if self.settings.provider.lower() == "deepseek":
            body["thinking"] = {"type": "disabled"}
        http_request = Request(
            self.settings.base_url + "/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": "Bearer " + self.settings.api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with self.opener.open(http_request, timeout=self.settings.timeout_seconds) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as error:
            error.close()
            raise ModelError(f"http_{error.code}") from None
        except TimeoutError:
            raise ModelError("timeout") from None
        except URLError as error:
            code = "timeout" if isinstance(error.reason, TimeoutError) else "transport"
            raise ModelError(code) from None
        except OSError:
            raise ModelError("transport") from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ModelError("invalid_response")
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, RecursionError):
            raise ModelError("invalid_response") from None

        usage = data.get("usage")
        tokens = {
            key: usage[key] for key in USAGE_FIELDS
            if isinstance(usage, dict) and type(usage.get(key)) is int and usage[key] >= 0
        }
        content = None
        try:
            choice = data["choices"][0]
            message = choice["message"]
            body_text = message["content"]
            if (choice["finish_reason"] == "stop" and not message.get("refusal")
                    and not data.get("error") and isinstance(body_text, str)
                    and self.settings.api_key not in body_text):
                content = body_text
        except (KeyError, IndexError, TypeError, AttributeError):
            pass
        return ModelReply(content, self.safe_metadata(data.get("id")),
                          self.safe_metadata(data.get("model")), tokens)

    def safe_metadata(self, value: object) -> str | None:
        if (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._:/-]{1,160}", value)
                and self.settings.api_key not in value):
            return value
        return None


class ModelGateway:
    def __init__(self, adapter: Skill[ModelRequest, ModelReply], *, simulated: bool):
        self.adapter = adapter
        self.simulated = simulated

    @classmethod
    def from_settings(cls, settings: ModelSettings) -> "ModelGateway":
        if settings.driver == "mock":
            return cls(mock_explanation, simulated=True)
        return cls(ChatCompletionsAdapter(settings), simulated=False)

    def explain(self, request: ModelRequest) -> dict:
        request_id = uuid4().hex
        started = monotonic()
        logger.info("model_request id=%s simulated=%s", request_id, self.simulated)
        result = {"request_id": request_id, "simulated": self.simulated}
        log_status = "ok"
        try:
            reply = self.adapter(request)
            if reply.response_id is not None:
                result["response_id"] = reply.response_id
            if reply.response_model is not None:
                result["response_model"] = reply.response_model
            if reply.usage:
                result["usage"] = reply.usage
            raw = reply.content
            if raw is None:
                raise ModelError("invalid_response")
            try:
                if not isinstance(raw, str) or len(raw) > MAX_RESPONSE_BYTES:
                    raise ValueError
                data = json.loads(raw)
                if (not isinstance(data, dict) or data.keys() != {"explanation", "facts"}
                        or not isinstance(data["explanation"], str)):
                    raise ValueError
                explanation = data["explanation"].strip()
                if not 1 <= len(explanation) <= 1000:
                    raise ValueError
                explanation.encode("utf-8")
                if json.dumps(data["facts"], sort_keys=True) != json.dumps(asdict(request), sort_keys=True):
                    raise ModelError("facts_mismatch")
            except (ValueError, RecursionError):
                raise ModelError("invalid_output") from None
            result["facts"] = data["facts"]
            abilities = request.abilities
            result["ability_note"] = (
                abilities.explanation() if abilities is not None else "本次快照未附带能力资料。"
            )
            if abilities is not None and abilities.unknown and AMBIGUOUS_UNKNOWN.search(explanation):
                raise ModelError("ambiguous_ability")
            result.update(status="ok", explanation=explanation)
        except ModelError as error:
            log_status = error.code if error.code in {
                "timeout", "transport", "invalid_response", "invalid_output", "facts_mismatch",
                "ambiguous_ability",
            } or (len(error.code) == 8 and error.code.startswith("http_")
                  and error.code[5:].isascii() and error.code[5:].isdigit()) else "adapter_error"
            result.update(status="unavailable", code=log_status)
        except Exception:
            log_status = "adapter_error"
            result.update(status="unavailable", code=log_status)
        result["duration_ms"] = int((monotonic() - started) * 1000)
        logger.log(
            logging.INFO if log_status == "ok" else logging.WARNING,
            "model_result id=%s simulated=%s status=%s duration_ms=%d",
            request_id, self.simulated, log_status, result["duration_ms"],
        )
        return result
