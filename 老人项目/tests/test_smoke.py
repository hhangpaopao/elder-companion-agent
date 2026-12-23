"""D1 冒烟验收（从 Agent2 目录跑：python -m unittest discover -s 老人项目 -v）。

验证四组：
1. 配置与模式：空 env → mock；填值 → real；get/require 行为；
2. 身份与在住闸（A1/A2）：退住拒绝、过期拒绝、水平越权拒绝；
3. 锚点可回溯（A3）：每条信号的锚点都能在原文逐字找到；同时验证"锚点存在≠判对"不混；
4. 埋点配对（A8）：正常路径 start=end、异常路径 start=cancel，配对核查通过；
5. 真云适配器纪律（D2，离线）：缺配置明确报错不降级、占位常量被拒、mock 模式零依赖。

全部零依赖、内存运行、不落盘、不联网（真云测试只验配置边界，不发网络请求）。
"""

import unittest

import elder_agent.adapters.adapters as adapters
from elder_agent.core.config import Config, parse_dotenv
from elder_agent.security.events import EventSink, emit_pair, new_call_id, pairing_ok
from elder_agent.security.identity import Claim, can_access, check_in_gate
from elder_agent.schema.models import Signal
from data.seed import (
    ELDERS, build_memories, build_signals, build_utterance_map,
)


class TestConfig(unittest.TestCase):
    def test_empty_config_is_mock(self):
        self.assertEqual(Config({}).mode, "mock")

    def test_any_key_switches_to_real(self):
        self.assertEqual(Config({"MYSQL_HOST": "127.0.0.1"}).mode, "real")

    def test_get_uses_default_for_empty(self):
        cfg = Config({"QWEN_MODEL": ""})
        self.assertEqual(cfg.get("QWEN_MODEL", "qwen3.8-flash"), "qwen3.8-flash")

    def test_require_raises_when_missing(self):
        with self.assertRaises(RuntimeError):
            Config({}).require("MYSQL_HOST")

    def test_parse_dotenv(self):
        text = '# comment\nMYSQL_HOST=localhost\nQWEN_MODEL="qwen3.8-flash"  # 行内注释\nBADLINE\n'
        parsed = parse_dotenv(text)
        self.assertEqual(parsed["MYSQL_HOST"], "localhost")
        self.assertEqual(parsed["QWEN_MODEL"], "qwen3.8-flash")
        self.assertNotIn("BADLINE", parsed)


class TestAdapters(unittest.TestCase):
    def test_mock_mode_returns_adapters(self):
        cfg = Config({})
        for name in ("storage", "search", "vector", "cache", "embedding", "llm"):
            self.assertIsNotNone(adapters.get_adapter(name, cfg))

    def test_real_mode_requires_full_config_no_silent_fallback(self):
        # D2 语义升级：real 模式返回真适配器，绝不降级成 mock（反方第③条）
        cfg = Config({"MYSQL_HOST": "127.0.0.1"})   # 只填 host，缺 user/db
        obj = adapters.get_adapter("storage", cfg)
        from elder_agent.adapters.real_adapters import MySQLStorage
        self.assertIsInstance(obj, MySQLStorage)
        self.assertNotIsInstance(obj, adapters.MockStorage)
        # 缺配置在真正连接时明确报错（require 在 connect 前求值，不触发网络）
        with self.assertRaises(RuntimeError):
            obj._connect()

    def test_unknown_adapter_raises(self):
        with self.assertRaises(adapters.AdapterError):
            adapters.get_adapter("not_exist")

    def test_mock_storage_roundtrip(self):
        store = adapters.get_adapter("storage")
        store.save_memory(build_memories()[0])
        self.assertEqual(len(store.memories), 1)


class TestIdentity(unittest.TestCase):
    def test_claim_from_mapping_missing_field(self):
        with self.assertRaises(ValueError):
            Claim.from_mapping({"elder_id": "E001"})

    def test_checkin_gate_active(self):
        claim = Claim(elder_id="E001", role="elder", checkin_status="在住")
        self.assertTrue(check_in_gate(claim, now=100))

    def test_checkin_gate_checked_out(self):
        claim = Claim(elder_id="E004", role="elder", checkin_status="退住")
        self.assertFalse(check_in_gate(claim, now=100))     # A1：退住即停

    def test_checkin_gate_expired(self):
        claim = Claim(elder_id="E001", role="elder", checkin_status="在住", exp=50)
        self.assertFalse(check_in_gate(claim, now=100))     # 过期拒绝

    def test_horizontal_access_denied(self):
        claim = Claim(elder_id="E001", role="elder", checkin_status="在住")
        self.assertTrue(can_access(claim, "E001"))          # 只能碰自己的
        self.assertFalse(can_access(claim, "E002"))         # A2：水平越权拒绝


class TestAnchors(unittest.TestCase):
    """A3：锚点可回溯——只证原文存在，不证信号判对（反方④口径写进注释）。"""

    def test_every_signal_anchor_in_utterance(self):
        utterances = build_utterance_map()
        signals = build_signals()
        self.assertTrue(signals)
        for sig in signals:
            self.assertIn(sig.elder_id, utterances, "信号须属于有原文语料的老人")
            joined = "\n".join(utterances[sig.elder_id])
            self.assertIn(sig.source_anchor, joined, "锚点必须逐字出现在原文里：%s" % sig.signal_id)

    def test_anchor_check_is_not_semantic_truth(self):
        # 反方④：即使锚点能回溯，也不代表信号判断正确——此测只验"A3 不主张语义"这一口径存在
        sig = Signal("X", "E001", "心情倾向", "任意判断", "心里挺高兴的", "t")
        anchor_ok = sig.source_anchor in "\n".join(build_utterance_map()["E001"])
        self.assertTrue(anchor_ok)      # 工程完整性成立
        # 语义正确性无金标，此处不做任何"判对"断言——C 档不主张


class TestEvents(unittest.TestCase):
    def test_normal_path_pairs(self):
        sink = EventSink()
        with emit_pair(sink, "call-1", "s1", "E001", "mock_tool"):
            pass
        ok, call_id, counts = pairing_ok(sink.events)
        self.assertTrue(ok, "正常路径 start 应等于 end：%s" % counts)

    def test_exception_path_pairs_with_cancel(self):
        sink = EventSink()
        with self.assertRaises(ValueError):
            with emit_pair(sink, "call-2", "s1", "E001", "mock_tool"):
                raise ValueError("boom")
        ok, call_id, counts = pairing_ok(sink.events)
        self.assertTrue(ok, "异常路径 start 应等于 cancel：%s" % counts)
        kinds = {ev.kind for ev in sink.events}
        self.assertIn("cancel", kinds)

    def test_unclosed_start_detected(self):
        # 破坏性实验（D-61 经验）：注入未闭合 start，配对核查必须抓到
        sink = EventSink()
        sink.emit(event_id="orphan", tool_call_id="call-3", session_id="s1",
                  elder_id="E001", kind="start", detail="orphan span")
        ok, call_id, counts = pairing_ok(sink.events)
        self.assertFalse(ok)
        self.assertEqual(call_id, "call-3")

    def test_shared_call_id_across_spans(self):
        sink = EventSink()
        cid = new_call_id()
        with emit_pair(sink, cid, "s1", "E001", "tool_a"):
            pass
        with emit_pair(sink, cid, "s1", "E001", "tool_b"):
            pass
        ids = {ev.tool_call_id for ev in sink.events}
        self.assertEqual(ids, {cid})     # 两条工具调用共享同一 call_id（§6C 第2条）


class TestSeed(unittest.TestCase):
    def test_four_elders_one_checked_out(self):
        self.assertEqual(len(ELDERS), 4)
        checked_out = [e for e in ELDERS if e.checkin_status == "退住"]
        self.assertEqual(len(checked_out), 1)


class TestRealAdaptersOffline(unittest.TestCase):
    """D2 真云适配器的离线纪律测试：只验配置边界，不发任何网络请求。"""

    def test_index_name_from_config(self):
        """索引名来自配置默认值（不再是占位符），构造只读配置不联网。"""
        from elder_agent.adapters.real_adapters import ESSearch, DEFAULT_ES_INDEX
        cfg = Config({"ES_HOST": "127.0.0.1"})
        obj = ESSearch(cfg)                          # 构造只建 client，不联网
        self.assertEqual(obj.index, DEFAULT_ES_INDEX)
        self.assertFalse(obj.index.startswith("PLACEHOLDER_"))
        cfg2 = Config({"ES_HOST": "127.0.0.1", "ES_INDEX": "custom_index"})
        self.assertEqual(ESSearch(cfg2).index, "custom_index")

    def test_collection_name_and_dim_from_config(self):
        """collection 名与维度来自配置默认值（不再是占位符），构造只读配置不联网。"""
        from elder_agent.adapters.real_adapters import (
            QdrantVector, DEFAULT_QDRANT_COLLECTION, DEFAULT_EMBEDDING_DIM,
        )
        cfg = Config({"QDRANT_HOST": "127.0.0.1"})
        obj = QdrantVector(cfg)
        self.assertEqual(obj.collection, DEFAULT_QDRANT_COLLECTION)
        self.assertEqual(obj.dim, DEFAULT_EMBEDDING_DIM)
        self.assertFalse(obj.collection.startswith("PLACEHOLDER_"))

    def test_qwen_base_url_required_no_guess(self):
        from elder_agent.adapters.real_adapters import QwenLLM
        cfg = Config({"QWEN_API_KEY": "sk-test"})    # 缺 BASE_URL
        with self.assertRaises(RuntimeError):
            QwenLLM(cfg)                             # 必须要求真实 URL，不猜默认地址

    def test_health_check_mock_reports_skip(self):
        from elder_agent.utils.health_check import check_all
        mode, results = check_all(Config({}))
        self.assertEqual(mode, "mock")
        self.assertTrue(all(status == "SKIP" for _, status, _ in results))

    def test_health_check_return_value_not_ignored(self):
        """回归 Redis 误报 bug：health_check 返回 False 不得记成 PASS。

        三种情况全覆盖：True→PASS / False+DEGRADE_OK→DEGRADED / False 无声明→FAIL。
        用假适配器，不联网。
        """
        from elder_agent.utils.health_check import probe

        class HealthyAdapter:
            def health_check(self):
                return True

        class DegradedAdapter:
            DEGRADE_OK = True
            def health_check(self):
                return False

        class DeadAdapter:
            def health_check(self):
                return False

        results = []
        probe(Config({}), "健康项", lambda cfg: HealthyAdapter(), results)
        probe(Config({}), "降级项", lambda cfg: DegradedAdapter(), results)
        probe(Config({}), "失败项", lambda cfg: DeadAdapter(), results)
        got = {name: status for name, status, _ in results}
        self.assertEqual(got["健康项"], "PASS")
        self.assertEqual(got["降级项"], "DEGRADED")
        self.assertEqual(got["失败项"], "FAIL")
        # 核心断言：绝不再把返回 False 的适配器记成 PASS
        self.assertNotIn("PASS", [status for name, status, _ in results
                                  if name in ("降级项", "失败项")])

    def test_vector_dim_guard(self):
        """维度不符明确拒绝（配置维度=4，传入=8），不联网。"""
        import elder_agent.adapters.real_adapters as ra
        obj = ra.QdrantVector(Config({
            "QDRANT_HOST": "127.0.0.1", "EMBEDDING_DIM": "4",
        }))
        self.assertEqual(obj.dim, 4)
        # 用假 client 让 ensure_collection 不联网
        class FakeClient:
            def collection_exists(self, collection_name):
                return True
        obj.client = FakeClient()
        with self.assertRaises(adapters.AdapterError):
            obj.vector_search([0.0] * 8)              # 期望 4，实际 8


if __name__ == "__main__":
    unittest.main()
