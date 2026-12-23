"""A-16 规则路由：判定、开关一致性、成本聚合。

重点验两件事：
1. 判不准就走主模型（安全方向不分叉）；
2. 关掉开关 / 没配小模型时，行为与未做路由前**完全一致**（tier=main、model=None）。
"""

import unittest

from elder_agent.adapters.adapters import MockStorage
from elder_agent.core.config import Config
from elder_agent.processor.chat.loop import ConversationLoop
from elder_agent.processor.chat.router import choose_model, cost_report, summarize
from elder_agent.schema.models import Event
from tests.fakes import CLAIM_OK


class RoutingRuleTest(unittest.TestCase):
    def test_disabled_always_main(self):
        decision = choose_model("你好", "big", "small", enabled=False)
        self.assertEqual((decision.tier, decision.reason, decision.model),
                         ("main", "routing_disabled", ""))

    def test_no_small_model_falls_back(self):
        decision = choose_model("你好", "big", "", enabled=True)
        self.assertEqual(decision.tier, "main")
        self.assertEqual(decision.reason, "small_model_unconfigured")

    def test_confirmation_goes_small(self):
        for text in ("嗯", "好", "知道了", "吃了"):
            decision = choose_model(text, "big", "small")
            self.assertEqual(decision.tier, "small", text)
            self.assertEqual(decision.reason, "confirmation")
            self.assertEqual(decision.model, "small")

    def test_greeting_and_weather_go_small(self):
        self.assertEqual(choose_model("你好呀", "big", "small").reason, "greeting")
        self.assertEqual(choose_model("今天天气怎么样", "big", "small").reason, "weather")

    def test_confirm_is_exact_match_only(self):
        # "我不好" 里也有"好"，按包含判会把它丢给小模型 —— 这里必须是主模型
        decision = choose_model("我不好", "big", "small")
        self.assertEqual(decision.tier, "main")
        self.assertEqual(decision.reason, "default_main")

    def test_emotion_goes_main(self):
        decision = choose_model("心里有点难受", "big", "small")
        self.assertEqual(decision.tier, "main")
        self.assertEqual(decision.reason, "emotion")

    def test_recall_request_goes_main(self):
        decision = choose_model("你记得我上次说的那个事吗", "big", "small")
        self.assertEqual(decision.tier, "main")
        self.assertEqual(decision.reason, "recall_request")

    def test_long_text_goes_main(self):
        decision = choose_model("你好" + "啊" * 60, "big", "small")
        self.assertEqual(decision.tier, "main")
        self.assertEqual(decision.reason, "long_text")

    def test_empty_text_goes_main(self):
        self.assertEqual(choose_model("   ", "big", "small").reason, "empty_text")

    def test_summarize_counts_denominator_as_all(self):
        decisions = [choose_model(t, "big", "small")
                     for t in ("你好", "嗯", "今天食堂的饭有点咸", "心里有点难受")]
        summary = summarize(decisions)
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["small"], 2)
        self.assertEqual(summary["small_rate"], 0.5)


class _CapturingLLM:
    def __init__(self):
        self.models = []
        self.last_usage = None

    def generate(self, prompt, model=None):
        self.models.append(model)
        return "嗯，我听着呢。"


class RoutingLoopTest(unittest.TestCase):
    def _loop(self, **overrides):
        values = {"QWEN_MODEL": "big-model", "QWEN_SMALL_MODEL": "small-model",
                  "MODEL_ROUTING": "1"}
        values.update(overrides)
        llm = _CapturingLLM()
        loop = ConversationLoop(cfg=Config(values), storage=MockStorage(), llm=llm,
                                retriever=None)
        return loop, llm

    def test_greeting_uses_small_model(self):
        loop, llm = self._loop()
        res = loop.run(dict(CLAIM_OK), "你好", "s-route-1")
        self.assertEqual(res.route_tier, "small")
        self.assertEqual(llm.models, ["small-model"])

    def test_normal_chat_uses_default_model(self):
        loop, llm = self._loop()
        res = loop.run(dict(CLAIM_OK), "今天食堂的饭有点咸", "s-route-2")
        self.assertEqual(res.route_tier, "main")
        self.assertEqual(llm.models, [None])       # None = 用默认主模型

    def test_switch_off_matches_previous_behaviour(self):
        loop, llm = self._loop(MODEL_ROUTING="0")
        res = loop.run(dict(CLAIM_OK), "你好", "s-route-3")
        self.assertEqual(res.route_tier, "main")
        self.assertEqual(res.route_reason, "routing_disabled")
        self.assertEqual(llm.models, [None])

    def test_route_event_written_only_when_routing_active(self):
        loop, _ = self._loop()
        res = loop.run(dict(CLAIM_OK), "你好", "s-route-4")
        self.assertIn("llm.route", [ev.kind for ev in res.events])

        loop2, _ = self._loop(MODEL_ROUTING="0")
        res2 = loop2.run(dict(CLAIM_OK), "你好", "s-route-5")
        self.assertNotIn("llm.route", [ev.kind for ev in res2.events])


class CostReportTest(unittest.TestCase):
    def test_groups_tokens_by_model(self):
        events = [
            Event("e1", "c1", "s1", "E001", "usage",
                  detail="llm.usage | model=small-model prompt=10 completion=5",
                  prompt_tokens=10, completion_tokens=5),
            Event("e2", "c2", "s1", "E001", "usage",
                  detail="llm.usage | model=big-model prompt=100 completion=50",
                  prompt_tokens=100, completion_tokens=50),
            Event("e3", "c3", "s1", "E001", "start", detail="loop.gate"),
        ]
        report = cost_report(events)
        self.assertTrue(report["measured"])
        self.assertEqual(report["per_model"]["small-model"]["calls"], 1)
        self.assertEqual(report["per_model"]["big-model"]["prompt_tokens"], 100)
        self.assertEqual(report["total_tokens"], 165)

    def test_no_usage_means_not_measured(self):
        report = cost_report([])
        self.assertFalse(report["measured"])
        self.assertIn("未采集", report["note"])


if __name__ == "__main__":
    unittest.main()
