"""A-01 收尾：90 天清理验收（只删 turn，默认 dry-run）。

只断言**代码能判定**的事实：删了哪些行、留了哪些行、dry-run 有没有写、
cutoff 边界对不对。真 MySQL 的 DELETE 不在这里冒充验证——本文件用 MockStorage
证明逻辑与边界，真库那条链仍需 MySQL 可用时另跑。
"""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from unittest import mock

from elder_agent.adapters.adapters import MockStorage
from elder_agent.schema.models import Turn
from elder_agent.utils import cleanup

NOW = datetime(2026, 12, 2, 12, 0, 0)
CUTOFF = "2026-09-03T12:00:00"          # NOW - 90 天
OLD = "2026-09-03T11:59:59"             # 早于 cutoff 1 秒 → 删
EDGE = "2026-09-03T12:00:00"            # 正好等于 cutoff → 留（严格小于才删）
NEW = "2026-09-03T12:00:01"             # 晚于 cutoff 1 秒 → 留


def _turn(elder="E001", created=OLD, role="elder"):
    return Turn(elder_id=elder, role=role, text="x", created_at=created, session_id="s1")


def _storage(*turns):
    st = MockStorage()
    st.save_turns(list(turns))
    return st


class TestCutoff(unittest.TestCase):
    def test_cutoff_is_now_minus_90_days_in_iso(self):
        self.assertEqual(cleanup.cutoff_of(NOW, 90), CUTOFF)

    def test_custom_days(self):
        self.assertEqual(cleanup.cutoff_of(NOW, 30), "2026-11-02T12:00:00")

    def test_iso_string_order_matches_time_order(self):
        self.assertTrue(OLD < CUTOFF < NEW)


class TestCleanupLogic(unittest.TestCase):
    def test_dry_run_counts_but_does_not_delete(self):
        st = _storage(_turn(created=OLD), _turn(created=OLD, role="agent"), _turn(created=NEW))
        result = cleanup.run(st, CUTOFF, execute=False)
        self.assertEqual(result["mode"], "dry-run")
        self.assertEqual(result["would_delete"], 2)
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(len(st.turns), 3)          # 一行没删
        self.assertEqual(result["remaining"], 2)    # 仍能数出待清理数

    def test_execute_deletes_only_expired_turns(self):
        st = _storage(_turn(created=OLD), _turn(created=OLD, role="agent"), _turn(created=NEW))
        result = cleanup.run(st, CUTOFF, execute=True)
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(result["remaining"], 0)
        self.assertTrue(result["ok"])
        self.assertEqual([t.created_at for t in st.turns], [NEW])

    def test_boundary_equal_to_cutoff_is_kept(self):
        st = _storage(_turn(created=OLD), _turn(created=EDGE), _turn(created=NEW))
        result = cleanup.run(st, CUTOFF, execute=True)
        self.assertEqual(result["deleted"], 1)
        self.assertEqual([t.created_at for t in st.turns], [EDGE, NEW])

    def test_elder_id_limits_scope(self):
        st = _storage(
            _turn(elder="E001", created=OLD),
            _turn(elder="E001", created=OLD, role="agent"),
            _turn(elder="E002", created=OLD),
        )
        result = cleanup.run(st, CUTOFF, elder_id="E001", execute=True)
        self.assertEqual(result["deleted"], 2)
        self.assertEqual([t.elder_id for t in st.turns], ["E002"])

    def test_unknown_created_at_is_not_deleted(self):
        st = _storage(_turn(created=OLD), _turn(created=""))
        result = cleanup.run(st, CUTOFF, execute=True)
        self.assertEqual(result["deleted"], 1)
        self.assertEqual([t.created_at for t in st.turns], [""])

    def test_delete_reports_not_clean_when_rows_remain(self):
        """删除后仍数出旧行 → ok=False，不冒充成功（如期间有新写入）。

        count 第一次报 3（计划），删除后复查报 1（残留）——用 side_effect 模拟
        删除期间又有旧行写入，验证 run() 不拿"delete 没报错"当"删干净了"。
        """
        st = _storage(_turn(created=OLD), _turn(created=OLD, role="agent"), _turn(created=OLD))
        with mock.patch.object(st, "count_turns_before", side_effect=[3, 1]):
            result = cleanup.run(st, CUTOFF, execute=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["remaining"], 1)

    def test_output_never_prints_turn_text(self):
        st = _storage(_turn(created=OLD))
        buf = io.StringIO()
        with mock.patch.object(cleanup, "_open_storage", return_value=(st, mock.Mock(mode="real"))):
            with redirect_stdout(buf):
                cleanup.main(["--now", NOW.strftime(cleanup.CREATED_FMT), "--json"])
        self.assertNotIn("x", buf.getvalue().split('"')[1:])  # 结构化输出里无原文
        self.assertIn("would_delete", buf.getvalue())


class TestCliGuards(unittest.TestCase):
    def test_mock_mode_refuses_and_writes_nothing(self):
        st = _storage(_turn(created=OLD))
        err = io.StringIO()
        with mock.patch.object(cleanup, "_open_storage", return_value=(None, mock.Mock(mode="mock"))):
            with redirect_stderr(err):
                code = cleanup.main(["--execute"])
        self.assertEqual(code, 3)
        self.assertIn("real", err.getvalue())
        self.assertEqual(len(st.turns), 1)

    def test_bad_days_rejected(self):
        err = io.StringIO()
        with redirect_stderr(err):
            code = cleanup.main(["--days", "0"])
        self.assertEqual(code, 4)

    def test_bad_now_rejected(self):
        err = io.StringIO()
        with redirect_stderr(err):
            code = cleanup.main(["--now", "not-a-time"])
        self.assertEqual(code, 4)

    def test_dry_run_cli_does_not_delete(self):
        st = _storage(_turn(created=OLD), _turn(created=NEW))
        out = io.StringIO()
        with mock.patch.object(cleanup, "_open_storage", return_value=(st, mock.Mock(mode="real"))):
            with redirect_stdout(out):
                code = cleanup.main(["--now", NOW.strftime(cleanup.CREATED_FMT)])
        self.assertEqual(code, 0)
        self.assertIn("dry-run", out.getvalue())
        self.assertEqual(len(st.turns), 2)          # dry-run 没删
        self.assertIn("1", out.getvalue())          # 报出会删 1 行

    def test_execute_cli_deletes(self):
        st = _storage(_turn(created=OLD), _turn(created=NEW))
        out = io.StringIO()
        with mock.patch.object(cleanup, "_open_storage", return_value=(st, mock.Mock(mode="real"))):
            with redirect_stdout(out):
                code = cleanup.main(["--execute", "--now", NOW.strftime(cleanup.CREATED_FMT)])
        self.assertEqual(code, 0)
        self.assertEqual(len(st.turns), 1)
        self.assertIn("已删除 1 行", out.getvalue())


if __name__ == "__main__":
    unittest.main()
