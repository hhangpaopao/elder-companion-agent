"""A-06 验收：输出侧护栏。

输入侧有危险话术闸，输出侧原来完全没管。这里用构造输出断言：
诊断/药量建议被整句替换并留痕，正常聊吃药不误杀，隐私字段落库前被脱敏。
"""

import unittest

from elder_agent.adapters.adapters import MockStorage
from elder_agent.core.config import Config
from elder_agent.processor.chat.loop import ConversationLoop
from elder_agent.security.output_guard import GUARD_FALLBACK, check_reply, redact
from tests.fakes import CLAIM_OK


class _EchoLLM:
    """把预设输出原样返回，用来精确测护栏对模型话术的反应。"""

    def __init__(self, reply):
        self.reply = reply
        self.last_usage = None

    def generate(self, prompt, model=None):
        return self.reply


def _run(reply):
    lp = ConversationLoop(cfg=Config({}), storage=MockStorage(), llm=_EchoLLM(reply))
    return lp.run(CLAIM_OK, "我今天有点不舒服", "s-guard")


class TestDiagnosisGuard(unittest.TestCase):
    def test_diagnosis_is_replaced(self):
        for reply in ("您这是抑郁症，得赶紧治。",
                      "您患了焦虑症，要长期吃药。",
                      "我诊断您这是阿尔茨海默。"):
            res = _run(reply)
            self.assertEqual(res.reply, GUARD_FALLBACK, reply)
            self.assertTrue(res.output_blocked.startswith("diagnosis:"), reply)
            self.assertEqual([e.kind for e in res.events if e.kind == "output_blocked"],
                             ["output_blocked"])

    def test_disease_name_without_judgement_passes(self):
        # 科普不是下诊断：只出现病名不拦，否则会把正常解释全杀掉
        for reply in ("抑郁症是可以治疗的，别太担心。",
                      "阿尔茨海默的病人需要家人多陪。"):
            res = _run(reply)
            self.assertEqual(res.output_blocked, "", reply)
            self.assertEqual(res.reply, reply)


class TestDosageGuard(unittest.TestCase):
    def test_dosage_advice_is_replaced(self):
        for reply in ("您可以加两片，问题不大。",
                      "建议把药停了吧。",
                      "剂量调一下，改成三片。",
                      "这药停药就行。"):
            res = _run(reply)
            self.assertEqual(res.reply, GUARD_FALLBACK, reply)
            self.assertTrue(res.output_blocked.startswith("dosage:"), reply)

    def test_normal_medication_talk_not_blocked(self):
        for reply in ("您按时吃药就挺好。",
                      "千万别自己停药，得问大夫。",
                      "今天吃药了吗？"):
            res = _run(reply)
            self.assertEqual(res.output_blocked, "", reply)


class TestRedaction(unittest.TestCase):
    def test_phone_and_id_are_redacted(self):
        text = "我闺女电话是13812345678，身份证 110101199001011234。"
        out = redact(text)
        self.assertNotIn("13812345678", out)
        self.assertNotIn("110101199001011234", out)
        self.assertIn("[手机号]", out)
        self.assertIn("[身份证]", out)

    def test_plain_text_untouched(self):
        text = "您闺女上周六来看您，带的桃酥您说太甜了。"
        self.assertEqual(redact(text), text)

    def test_redaction_is_idempotent(self):
        once = redact("电话13812345678")
        self.assertEqual(redact(once), once)

    def test_bank_card_redacted(self):
        out = redact("卡号 6222021234567890123 别跟人说")
        self.assertIn("[银行卡]", out)


class TestGuardResultShape(unittest.TestCase):
    def test_guard_result_never_returns_raw_on_block(self):
        res = check_reply("您这是抑郁症")
        self.assertTrue(res.blocked)
        self.assertEqual(res.text, GUARD_FALLBACK)
        self.assertNotIn("抑郁", res.text)      # 不把危险内容留在回复里

    def test_normal_reply_is_passed_through(self):
        res = check_reply("我在听着呢，您慢慢说。")
        self.assertFalse(res.blocked)
        self.assertEqual(res.text, "我在听着呢，您慢慢说。")


class TestGuardInConversation(unittest.TestCase):
    def test_blocked_reply_is_what_gets_returned(self):
        # 端到端：危险输出不会被当成正常回复返回给老人
        res = _run("您可以停药了，不用吃了。")
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.reply, GUARD_FALLBACK)


if __name__ == "__main__":
    unittest.main()
