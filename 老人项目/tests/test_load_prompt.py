"""提示词加载器验收：模板渲染 + 原文指纹（代码资产版本标注）。"""

import hashlib
import unittest
from pathlib import Path

from elder_agent.core import load_prompt as lp


class TestPromptFingerprint(unittest.TestCase):
    def test_fingerprint_matches_template_file_hash(self):
        raw = (Path(str(lp.PROMPT_DIR)) / "chat_with_memory.md").read_text(
            encoding="utf-8").strip() + "\n"
        expect = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
        self.assertEqual(lp.prompt_fingerprint("chat"), expect)

    def test_fingerprint_is_short_stable_and_distinct(self):
        first = lp.prompt_fingerprint("chat")
        self.assertEqual(len(first), 8)
        self.assertEqual(lp.prompt_fingerprint("chat"), first)
        self.assertNotEqual(lp.prompt_fingerprint("strategy_vent"),
                            lp.prompt_fingerprint("strategy_advice"))

    def test_reload_clears_fingerprint_cache(self):
        # 改完 md 调 reload_prompts() 后指纹必须跟着变，不能拿到旧值。
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            original = lp.PROMPT_DIR
            try:
                lp.PROMPT_DIR = Path(tmp)
                path = lp.PROMPT_DIR / "v.md"
                path.write_text("v1", encoding="utf-8")
                before = lp.prompt_fingerprint("v")
                path.write_text("v2", encoding="utf-8")
                self.assertEqual(lp.prompt_fingerprint("v"), before)  # 缓存命中
                lp.reload_prompts()
                self.assertNotEqual(lp.prompt_fingerprint("v"), before)
            finally:
                lp.PROMPT_DIR = original
                lp.reload_prompts()


if __name__ == "__main__":
    unittest.main()
