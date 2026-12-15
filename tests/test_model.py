from dataclasses import asdict, replace
from io import BytesIO
import json
from urllib.error import HTTPError, URLError
import unittest
from unittest.mock import Mock

from astrometric.contracts import InputError
from astrometric.model import (
    AbilitySummary, ChatCompletionsAdapter, ModelGateway, ModelReply, ModelRequest, ModelSettings,
)


REQUEST = ModelRequest("pass", 2, 3, 70, 4)
FACTS = json.loads(json.dumps(asdict(REQUEST)))
CONFIG = {
    "ASTROMETRIC_MODEL_DRIVER": "chat-completions",
    "ASTROMETRIC_MODEL_PROVIDER": "test-provider",
    "ASTROMETRIC_MODEL_NAME": "test-model",
    "ASTROMETRIC_MODEL_BASE_URL": "https://example.invalid/v1/",
    "ASTROMETRIC_MODEL_API_KEY": "test-secret",
    "ASTROMETRIC_MODEL_TIMEOUT_SECONDS": "2.5",
}


class ModelTest(unittest.TestCase):
    def test_default_mock_is_deterministic_and_labeled(self):
        gateway = ModelGateway.from_settings(ModelSettings.from_env({}))
        first = gateway.explain(REQUEST)
        second = gateway.explain(REQUEST)
        self.assertEqual(first["status"], "ok")
        self.assertTrue(first["simulated"])
        self.assertEqual(first["explanation"], second["explanation"])
        self.assertNotEqual(first["request_id"], second["request_id"])

    def test_compatible_wire_adapter_sends_only_summary_and_propagates_timeout(self):
        settings = ModelSettings.from_env(CONFIG)
        opener = Mock()
        content = json.dumps({"explanation": "摘要说明", "facts": FACTS})
        opener.open.return_value = BytesIO(json.dumps({
            "id": "test-response-01", "model": "test-model-release",
            "choices": [{"finish_reason": "stop", "message": {"content": content}}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50},
        }).encode())
        gateway = ModelGateway(ChatCompletionsAdapter(settings, opener=opener), simulated=False)
        result = gateway.explain(REQUEST)
        self.assertEqual(result["explanation"], "摘要说明")
        self.assertFalse(result["simulated"])
        self.assertEqual(result["response_id"], "test-response-01")
        self.assertEqual(result["response_model"], "test-model-release")
        self.assertEqual(result["usage"]["total_tokens"], 50)
        self.assertGreaterEqual(result["duration_ms"], 0)
        call = opener.open.call_args
        self.assertEqual(call.kwargs, {"timeout": 2.5})
        http_request = call.args[0]
        self.assertEqual(http_request.full_url, "https://example.invalid/v1/chat/completions")
        self.assertEqual(http_request.get_header("Authorization"), "Bearer test-secret")
        body = json.loads(http_request.data)
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(json.loads(body["messages"][1]["content"]), FACTS)
        self.assertNotIn("thinking", body)
        self.assertNotIn("test-secret", repr(settings))

    def test_deepseek_disables_thinking_and_bounds_json_output(self):
        settings = ModelSettings.from_env({**CONFIG, "ASTROMETRIC_MODEL_PROVIDER": "DeepSeek"})
        opener = Mock()
        opener.open.return_value = BytesIO(b"{}")
        ChatCompletionsAdapter(settings, opener=opener)(REQUEST)
        body = json.loads(opener.open.call_args.args[0].data)
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["max_tokens"], 640)

    def test_adapter_network_errors_are_sanitized_and_classified(self):
        settings = ModelSettings.from_env(CONFIG)
        cases = (
            (TimeoutError("test-secret"), "timeout"),
            (URLError(TimeoutError("test-secret")), "timeout"),
            (URLError("test-secret"), "transport"),
            (HTTPError(settings.base_url, 401, "test-secret", {}, BytesIO(b"test-secret")), "http_401"),
            (HTTPError(settings.base_url, 429, "test-secret", {}, BytesIO(b"")), "http_429"),
            (HTTPError(settings.base_url, 503, "test-secret", {}, BytesIO(b"")), "http_503"),
        )
        for error, expected in cases:
            with self.subTest(expected=expected):
                opener = Mock()
                opener.open.side_effect = error
                gateway = ModelGateway(ChatCompletionsAdapter(settings, opener=opener), simulated=False)
                with self.assertLogs("astrometric.model", "INFO") as logs:
                    result = gateway.explain(REQUEST)
                self.assertEqual(result["status"], "unavailable")
                self.assertEqual(result["code"], expected)
                self.assertIn(result["request_id"], logs.output[0])
                self.assertIn(result["request_id"], logs.output[1])
                for secret in ("test-secret", "example.invalid", "test-model", "remaining_minutes"):
                    self.assertNotIn(secret, "".join(logs.output))

    def test_rejects_malformed_or_extra_structured_output(self):
        for raw in (
            "   ", "non-json", json.dumps({"explanation": 5, "facts": FACTS}),
            json.dumps({"explanation": " ", "facts": FACTS}),
            json.dumps({"explanation": "text", "facts": FACTS, "extra": True}),
            json.dumps({"explanation": "\ud800", "facts": FACTS}),
        ):
            with self.subTest(raw=raw), self.assertLogs("astrometric.model", "WARNING"):
                result = ModelGateway(lambda _: ModelReply(raw), simulated=True).explain(REQUEST)
                self.assertEqual(result["code"], "invalid_output")

    def test_rejects_mismatched_facts_without_exposing_explanation(self):
        raw = json.dumps({"explanation": "计划摘要", "facts": {**FACTS, "remaining_minutes": 71}})
        with self.assertLogs("astrometric.model", "WARNING"):
            result = ModelGateway(lambda _: ModelReply(raw), simulated=True).explain(REQUEST)
        self.assertEqual(result["code"], "facts_mismatch")
        self.assertNotIn("explanation", result)

    def test_unknown_ability_rejects_known_wording_even_with_correct_facts(self):
        request = replace(REQUEST, abilities=AbilitySummary(4, 0, 0))
        for text in ("目前没有反馈记录，能力状态均不可用，因此不作掌握情况推断。",
                     "未知等同于未掌握。", "能力为零。"):
            with self.subTest(text=text), self.assertLogs("astrometric.model", "WARNING"):
                def reply(context):
                    return ModelReply(json.dumps({"facts": asdict(context), "explanation": text}))

                result = ModelGateway(reply, simulated=True).explain(request)
                self.assertEqual(result["status"], "unavailable")
                self.assertEqual(result["code"], "ambiguous_ability")
                self.assertEqual(result["facts"]["abilities"]["unknown"], 4)
                self.assertIn("4 项尚无自报证据，状态未知", result["ability_note"])
                self.assertNotIn("explanation", result)

    def test_ability_note_distinguishes_absence_unknown_and_self_report(self):
        def reply(request):
            return ModelReply(json.dumps({
                "facts": asdict(request), "explanation": "状态未知不等于未掌握。",
            }))

        gateway = ModelGateway(reply, simulated=True)
        result = gateway.explain(replace(REQUEST, abilities=AbilitySummary(3, 1, 0)))
        self.assertEqual(result["status"], "ok")
        self.assertIn("3 项尚无自报证据", result["ability_note"])
        self.assertIn("1 项自报已就绪", result["ability_note"])
        self.assertIn("需要独立测评", result["ability_note"])
        historical = gateway.explain(REQUEST)
        self.assertIsNone(historical["facts"]["abilities"])
        self.assertEqual(historical["ability_note"], "本次快照未附带能力资料。")

    def test_summary_excludes_sensitive_fields_and_history_does_not_leak_current_state(self):
        report = {
            "profile": {"goal": "pass", "title": "private title", "id": "private profile id"},
            "plan": {
                "as_of": "2026-11-28", "version": 2, "remaining_days": 3, "remaining_minutes": 70,
                "tasks": [{"on": "2026-11-29", "focus_id": "review:private topic",
                           "label": "private label", "minutes": 20, "basis": "unknown"}],
            },
            "events": [{
                "id": "private event id", "focus_id": "type:choice", "result": "ready", "minutes": 15,
            }],
            "learner_state": {"abilities": {"private topic": None, "type:choice": {"latest_self_report": "ready"}}},
        }
        summary = asdict(ModelRequest.from_report(report))
        self.assertEqual(summary["next_tasks"][0], {"kind": "topic", "day_offset": 1,
                                                     "minutes": 20, "basis": "unknown"})
        self.assertEqual(summary["last_feedback"], {"kind": "choice", "result": "ready", "minutes": 15})
        self.assertEqual(summary["abilities"], {"unknown": 1, "self_report_ready": 1, "self_report_needs_work": 0})
        self.assertNotIn("private", json.dumps(summary))
        historical = ModelRequest.from_report({"profile": report["profile"], "plan": report["plan"]})
        self.assertIsNone(historical.abilities)
        self.assertIsNone(historical.feedback_count)

    def test_rejects_invalid_http_response_and_truncation(self):
        settings = ModelSettings.from_env(CONFIG)
        for payload in (
            b"not json", b"x" * 70000, b'{"choices":[]}',
            b'{"choices":[{"finish_reason":"length","message":{"content":"{}"}}]}',
        ):
            with self.subTest(length=len(payload)), self.assertLogs("astrometric.model", "WARNING"):
                opener = Mock()
                opener.open.return_value = BytesIO(payload)
                result = ModelGateway(
                    ChatCompletionsAdapter(settings, opener=opener), simulated=False,
                ).explain(REQUEST)
                self.assertEqual(result["code"], "invalid_response")

    def test_unexpected_adapter_exception_is_sanitized(self):
        def broken(_request):
            raise RuntimeError("sensitive exception")

        with self.assertLogs("astrometric.model", "INFO") as logs:
            result = ModelGateway(broken, simulated=False).explain(REQUEST)
        self.assertEqual(result["code"], "adapter_error")
        self.assertNotIn("sensitive exception", "".join(logs.output))

    def test_rejects_missing_insecure_or_malformed_configuration(self):
        for key, value in (
            ("ASTROMETRIC_MODEL_API_KEY", ""),
            ("ASTROMETRIC_MODEL_API_KEY", "bad\nkey"),
            ("ASTROMETRIC_MODEL_DRIVER", "unknown"),
            ("ASTROMETRIC_MODEL_BASE_URL", "http://example.invalid/v1"),
            ("ASTROMETRIC_MODEL_BASE_URL", "https://user:secret@example.invalid/v1"),
            ("ASTROMETRIC_MODEL_TIMEOUT_SECONDS", "NaN"),
            ("ASTROMETRIC_MODEL_TIMEOUT_SECONDS", "0"),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(InputError):
                ModelSettings.from_env({**CONFIG, key: value})
