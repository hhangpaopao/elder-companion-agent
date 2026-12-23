"""prompt 层验收：策略选择器 → 渲染 system prompt → Loop 真的把它交给 LLM。

这里只验代码路径与文案接线，不验模型效果（mock 模式不主张陪伴质量）。
"""

import unittest

import elder_agent.adapters.adapters as adapters
from elder_agent.core.load_prompt import load_prompt
from elder_agent.processor.chat.loop import ConversationLoop
from elder_agent.processor.chat.strategy import choose_strategy
from tests.fakes import CLAIM_OK


class CaptureLLM:
    def __init__(self):
        self.prompts = []
        self.last_usage = None

    def generate(self, prompt, model=None):
        self.prompts.append(prompt)
        return "mock 回复"


class TestStrategyChoice(unittest.TestCase):
    def test_chitchat_is_default(self):
        self.assertEqual(choose_strategy("今天天气不错").name, "chitchat")
        self.assertEqual(choose_strategy(None).name, "chitchat")

    def test_vent_on_sad_or_loneliness(self):
        for text in ("我心里很难受，老伴走了", "睡不着，心里堵得慌", "说过一回了吧，说了又忘"):
            with self.subTest(text=text):
                self.assertEqual(choose_strategy(text).name, "vent")

    def test_advice_when_explicitly_asked(self):
        for text in ("这事我该怎么办？", "能不能帮我想想办法", "有什么办法"):
            with self.subTest(text=text):
                self.assertEqual(choose_strategy(text).name, "advice")

    def test_soft_ack_when_denial_meets_negative(self):
        s = choose_strategy("我没事，就是心里难受，别担心")
        self.assertEqual(s.name, "soft_ack")
        self.assertIn("负向线索", s.reason)

    def test_negation_does_not_route_to_vent(self):
        self.assertEqual(choose_strategy("我不难过，今天挺好").name, "chitchat")

    def test_denial_without_negative_is_not_soft_ack(self):
        self.assertEqual(choose_strategy("我没事，挺好的").name, "chitchat")

    def test_all_strategy_prompt_files_exist(self):
        expected = {
            "strategy_vent": "先停在前两步",
            "strategy_advice": "最小、可逆的做法",
            "strategy_chitchat": "顺着老人刚说的细节接话",
            "strategy_soft_ack": "不戳破",
        }
        for name, fragment in expected.items():
            with self.subTest(name=name):
                self.assertIn(fragment, load_prompt(name))


class TestSystemPrompt(unittest.TestCase):
    def test_persona_three_stages_and_elder_constraints_are_rendered(self):
        s = choose_strategy("今天天气不错")
        prompt = load_prompt(
            "chat", strategy=load_prompt(s.prompt_name).rstrip("\n"),
            context="（本轮无记忆）", user_text="今天天气不错",
        )
        for fragment in (
            "不追问隐私", "不替老人做决定", "15–20 字", "一次只聊一个话题",
            "先探索", "再安慰", "后行动", "不急着给建议", "一次只问一个",
            "（本轮无记忆）", "今天天气不错",
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, prompt)

    def test_selected_strategy_text_enters_rendered_prompt(self):
        for text in ("我心里很难受", "这事我该怎么办", "我没事，就是心里难受",
                     "今天天气不错"):
            with self.subTest(text=text):
                s = choose_strategy(text)
                strategy_text = load_prompt(s.prompt_name).rstrip("\n")
                prompt = load_prompt(
                    "chat", strategy=strategy_text, context="（本轮无记忆）",
                    user_text=text,
                )
                self.assertIn(strategy_text, prompt)


class TestLoopWiring(unittest.TestCase):
    def test_vent_prompt_reaches_llm(self):
        llm = CaptureLLM()
        lp = ConversationLoop(storage=adapters.MockStorage(), llm=llm)
        text = "我心里很难受，老伴走了"
        r = lp.run(CLAIM_OK, text, "s-prompt-vent")

        self.assertEqual(r.status, "ok")
        self.assertEqual(r.strategy, "vent")
        self.assertEqual(len(llm.prompts), 1)
        self.assertIn("先停在前两步", llm.prompts[0])
        self.assertIn(text, llm.prompts[0])
        self.assertIn("不追问隐私", llm.prompts[0])

        self.assertTrue(r.prompt_version.startswith("chat@"))
        self.assertIn("strategy_vent@", r.prompt_version)
        gen_starts = [e for e in r.events
                      if e.kind == "start" and "loop.generate" in e.detail]
        self.assertTrue(gen_starts)
        self.assertIn(r.prompt_version, gen_starts[0].detail)

    def test_resume_restores_strategy_from_checkpoint(self):
        storage = adapters.MockStorage()
        text = "我心里很难受，老伴走了"
        first = ConversationLoop(storage=storage, llm=CaptureLLM()).run(
            CLAIM_OK, text, "s-prompt-resume")
        again = ConversationLoop(storage=storage, llm=CaptureLLM()).run(
            CLAIM_OK, text, "s-prompt-resume")

        self.assertEqual(first.strategy, "vent")
        self.assertEqual(again.strategy, first.strategy)
        self.assertEqual(again.strategy_reason, first.strategy_reason)
        self.assertEqual(again.prompt_version, first.prompt_version)
        self.assertTrue(again.prompt_version.startswith("chat@"))


if __name__ == "__main__":
    unittest.main()
