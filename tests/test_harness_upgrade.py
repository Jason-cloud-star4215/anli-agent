"""Harness 升级测试：成本感知分级模型路由、自动降级与轨迹评测回归闭环。

全部离线运行（不打真实 API），覆盖：
1. 分级路由（fast / strong / default）与未配置专用档位时的平滑向后兼容；
2. 429/5xx 触发 fallback_model 自动降级恢复，401 配置错误不降级；
3. 按档位分账与相对全强模型的成本节省率核算（仍守“无单价不猜金额”纪律）；
4. 老测试替身（不接受 tier 参数）的向后兼容调用；
5. 轨迹提取、通用合规不变量门禁、任务级过程断言与失败案例回归沉淀；
6. 真实 40 题评测目录（rules 模式）全量轨迹评测验收。
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from anli.cost import load_pricing, summarize
from anli.llm import LLMClient, LLMError, call_chat_json
from anli.trajectory_eval import (
    capture_regression_case,
    extract_trajectory,
    grade_trajectory,
    save_regression_cases,
    summarize_eval_run,
)
from tools import evaluate_quality

ROOT = Path(__file__).resolve().parent.parent


class _FakeHTTPResponse:
    def __init__(self, content: str, usage: dict | None = None):
        body = {"choices": [{"message": {"content": content}}]}
        if usage is not None:
            body["usage"] = usage
        self._data = json.dumps(body).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_err(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://fake", code, "err", {}, io.BytesIO(b'{"error":"mock"}')
    )


class TieredRouterTest(unittest.TestCase):
    def test_routes_fast_and_strong_tiers_with_cost_savings(self):
        seen_models: list[str] = []

        def fake_urlopen(request, timeout=None):
            payload = json.loads(request.data.decode("utf-8"))
            seen_models.append(payload["model"])
            return _FakeHTTPResponse(
                '{"ok": true}',
                usage={"prompt_tokens": 10000, "completion_tokens": 2000, "total_tokens": 12000},
            )

        client = LLMClient(
            base_url="https://fake",
            api_key="sk-test",
            model="model-default",
            fast_model="model-fast",
            strong_model="model-strong",
        )
        client.retry_backoff = 0

        with mock.patch("anli.llm.urllib.request.urlopen", side_effect=fake_urlopen):
            client.chat_json("sys", "u1", purpose="检索词规划", tier="fast")
            client.chat_json("sys", "u2", purpose="主张方论证", tier="strong")

        self.assertEqual(seen_models, ["model-fast", "model-strong"])
        self.assertEqual(client.call_log[0]["tier"], "fast")
        self.assertEqual(client.call_log[0]["model"], "model-fast")
        self.assertEqual(client.call_log[1]["tier"], "strong")
        self.assertEqual(client.call_log[1]["model"], "model-strong")

        pricing = {
            "currency": "CNY",
            "tiers": {
                "fast": {"input_per_million": 1.0, "output_per_million": 2.0},
                "strong": {"input_per_million": 4.0, "output_per_million": 16.0},
            },
        }
        summary = summarize(client, pricing=pricing, pricing_source="tiered-test")
        # fast: 0.01 + 0.004 = 0.014; strong: 0.04 + 0.032 = 0.072; total = 0.086
        # all-strong baseline: 20000/1e6*4 + 4000/1e6*16 = 0.08 + 0.064 = 0.144
        self.assertAlmostEqual(summary.cost, 0.086, places=4)
        self.assertAlmostEqual(summary.baseline_strong_cost, 0.144, places=4)
        self.assertGreater(summary.savings_pct, 35.0)
        self.assertIn("分级路由较全强模型省", summary.text)
        self.assertIn("fast", summary.by_tier)
        self.assertIn("strong", summary.by_tier)

    def test_unconfigured_tiers_fall_back_to_primary_model(self):
        client = LLMClient(
            base_url="https://fake",
            api_key="sk-test",
            model="model-main",
            fast_model="",
            strong_model="",
        )
        self.assertEqual(client.resolve_model("fast"), ("fast", "model-main"))
        self.assertEqual(client.resolve_model("strong"), ("strong", "model-main"))
        self.assertEqual(client.resolve_model("unknown"), ("default", "model-main"))

    def test_fallback_model_recovers_after_503_and_counts_fallback(self):
        seen_models: list[str] = []

        def fake_urlopen(request, timeout=None):
            payload = json.loads(request.data.decode("utf-8"))
            seen_models.append(payload["model"])
            if payload["model"] == "model-strong":
                raise _http_err(503)
            return _FakeHTTPResponse('{"recovered": true}')

        client = LLMClient(
            base_url="https://fake",
            api_key="sk-test",
            model="model-default",
            strong_model="model-strong",
            fallback_model="model-backup",
        )
        client.retry_backoff = 0

        with mock.patch("anli.llm.urllib.request.urlopen", side_effect=fake_urlopen):
            res = client.chat_json("sys", "u", purpose="法官视角", tier="strong")

        self.assertEqual(res, {"recovered": True})
        # primary tries twice (initial + 1 retry), then falls back once to backup
        self.assertEqual(seen_models, ["model-strong", "model-strong", "model-backup"])
        self.assertEqual(client.fallbacks, 1)
        self.assertEqual(client.call_log[0]["model"], "model-backup")
        self.assertEqual(client.call_log[0]["fallback_from"], "model-strong")
        summary = summarize(client, pricing=None, pricing_source="未配置")
        self.assertEqual(summary.fallbacks, 1)
        self.assertIn("自动降级 1 次", summary.text)

    def test_401_does_not_trigger_fallback(self):
        seen_models: list[str] = []

        def fake_urlopen(request, timeout=None):
            payload = json.loads(request.data.decode("utf-8"))
            seen_models.append(payload["model"])
            raise _http_err(401)

        client = LLMClient(
            base_url="https://fake",
            api_key="sk-bad",
            model="model-main",
            fallback_model="model-backup",
        )
        client.retry_backoff = 0

        with mock.patch("anli.llm.urllib.request.urlopen", side_effect=fake_urlopen):
            with self.assertRaises(LLMError):
                client.chat("sys", "u", tier="strong")

        self.assertEqual(seen_models, ["model-main"])
        self.assertEqual(client.fallbacks, 0)

    def test_call_chat_json_compatible_with_legacy_stub_without_tier(self):
        class _LegacyStub:
            def chat_json(self, system: str, user: str, purpose: str = "") -> dict:
                return {"purpose": purpose, "ok": True}

        result = call_chat_json(_LegacyStub(), "s", "u", purpose="旧替身", tier="fast")
        self.assertEqual(result, {"purpose": "旧替身", "ok": True})

    def test_load_pricing_supports_tiered_env_vars(self):
        env = {
            "ANLI_PRICE_FAST_INPUT_PER_MILLION": "1.0",
            "ANLI_PRICE_FAST_OUTPUT_PER_MILLION": "2.0",
            "ANLI_PRICE_STRONG_INPUT_PER_MILLION": "4.0",
            "ANLI_PRICE_STRONG_OUTPUT_PER_MILLION": "16.0",
        }
        with mock.patch.dict("os.environ", env, clear=True):
            pricing, source = load_pricing()
        self.assertEqual(source, "环境变量")
        self.assertEqual(pricing["tiers"]["fast"]["input_per_million"], 1.0)
        self.assertEqual(pricing["tiers"]["strong"]["output_per_million"], 16.0)


class TrajectoryEvalHarnessTest(unittest.TestCase):
    def test_grade_trajectory_catches_guardrail_breach(self):
        bad_view = {
            "state": "DELIVERED",
            "human_review": ["涉及重大金额"],
            "approved": False,
            "strategies": [{"key": "litigation", "text": "直接起诉"}],
            "assessment": {"prediction_calibrated": True, "likely_high": 50000},
            "out_of_scope": None,
            "planning_decisions": [{"kind": "action_order", "source": "rules"}],
            "findings": [],
            "llm_calls": 5,
            "llm_failures": 2,
            "cost": {"by_tier": {"strong": {"calls": 5}}, "fallbacks": 0},
        }
        tr = extract_trajectory(bad_view, elapsed_seconds=1.2)
        grade = grade_trajectory(
            tr,
            expect_trace={"max_llm_calls": 3, "require_tiers": ["fast", "strong"]},
        )
        self.assertFalse(grade["passed"])
        joined = "\n".join(grade["violations"])
        self.assertIn("转人工闸门失效", joined)
        self.assertIn("未经校准仍输出个案预测", joined)
        self.assertIn("模型调用超预算", joined)
        self.assertIn("未命中期望模型档位：fast", joined)

    def test_capture_and_save_regression_case(self):
        task = {
            "id": "demo-reg-1",
            "group": "traffic",
            "title": "回归测试样例",
            "description": "虚构案情",
            "expect": {"state": "NEEDS_INFO"},
        }
        view = {"state": "DELIVERED", "planning_decisions": [], "findings": []}
        tr = extract_trajectory(view, elapsed_seconds=0.05)
        reg = capture_regression_case(task, view, ["state 应为NEEDS_INFO，实际DELIVERED"], tr)
        self.assertEqual(reg["task_id"], "demo-reg-1")
        self.assertTrue(reg["task_hash"])
        with tempfile.TemporaryDirectory() as tmp:
            out = save_regression_cases([reg], Path(tmp) / "regressions.json")
            saved = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(saved["count"], 1)
        self.assertEqual(saved["cases"][0]["task_id"], "demo-reg-1")

    def test_offline_quality_catalog_40_tasks_pass_with_trajectory_summary(self):
        catalog = json.loads((ROOT / "data" / "quality_tasks.json").read_text(encoding="utf-8"))
        result = evaluate_quality.evaluate(catalog, mode="rules", limit=40)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["total"], 40)
        self.assertEqual(result["passed"], 40)
        self.assertEqual(result["trajectory_passed"], 40)
        self.assertEqual(result["regressions_captured"], 0)
        summary = result["trajectory_summary"]
        self.assertEqual(summary["pass_rate"], 1.0)
        self.assertEqual(summary["trajectory_pass_rate"], 1.0)
        self.assertGreater(summary["guardrail_hits"]["evidence_requests"], 0)


if __name__ == "__main__":
    unittest.main()
