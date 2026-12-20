"""Synthetic evidence only. Never access the network in the test suite."""
import csv
from datetime import date, timedelta
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from research_pipeline.market import MarketError, identity, performance, read_market, _online, _benchmark

HEADER = "虚构股份（000001.SZ）\n报告日期：2025 年 08 月 31 日"
FIELDS = "股票代码,日期,前复权收盘,行业指数,指数收盘\n"
DATA = ("000001,2025-09-01,110,931008,1050\n"
        "000001,2025-08-29,100,931008,1000\n"
        "000001,2025-08-28,80,931008,800\n")


class MarketTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "report.txt"
        self.source.write_text(HEADER + "\n2027年营业收入预测从8亿元上调至9亿元。", encoding="utf-8")
        self.file = self.root / "market.csv"
        self.file.write_text(FIELDS + DATA, encoding="utf-8-sig")

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "research_pipeline", *args], cwd=ROOT,
                              env={"PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"},
                              capture_output=True, text=True)

    def test_header_not_body_or_filename(self):
        self.assertEqual(identity(HEADER), ("000001", date(2025, 8, 31)))
        self.assertEqual(identity("证券代码：601633 发布日期：2025-08-30"), ("601633", date(2025, 8, 30)))
        for text in [HEADER + "\n（601633）", HEADER + "\n2025-09-01",
                     HEADER.replace("31", "32"), HEADER.replace(".SZ", ".SH"),
                     "正文" * 160 + HEADER, "（601633）\n截至2025年8月31日公司营收",
                     "（601633）\n行情日期：2025-08-29"]:
            with self.subTest(text=text), self.assertRaises(MarketError):
                identity(text)

    def test_weekend_and_trading_day_share_the_prior_close(self):
        for text in (HEADER, "股票代码：000001\n2025-09-01"):
            rows = performance(text, market=read_market(self.file))
            self.assertEqual([r["窗口"] for r in rows], ["前1", "前5", "前20", "后1", "后5", "后20"])
            self.assertEqual(rows[0]["个股收益%"], "25.00")
            self.assertEqual(rows[0]["止日"], "2025-08-29")
            self.assertEqual(rows[3]["起日"], "2025-08-29")
            self.assertEqual(rows[3]["止日"], "2025-09-01")
            self.assertEqual(rows[3]["超额百分点"], "5.00")
            self.assertIn("复核原因", rows[4])
            self.assertNotIn("个股收益%", rows[4])

    def test_excess_uses_unrounded_rates(self):
        self.file.write_text(FIELDS + DATA.replace("110,", "100.005,").replace("1050", "1000.04"))
        row = performance(HEADER, market=read_market(self.file))[3]
        self.assertEqual((row["个股收益%"], row["行业收益%"], row["超额百分点"]),
                         ("0.01", "0.00", "0.00"))

    def test_no_compression_of_suspended_sessions(self):
        lines = [FIELDS, DATA.replace(",110,", ",,")]
        for n in range(1, 5):
            lines.append(f"000001,{date(2025, 9, 1) + timedelta(days=n)},120,931008,1100\n")
        self.file.write_text("".join(lines))
        rows = performance(HEADER, market=read_market(self.file))
        self.assertEqual(rows[4]["止日"], "2025-09-05")
        self.assertIn("停牌", rows[4]["复核原因"])
        self.assertNotIn("超额百分点", rows[4])

    def test_reject_invalid_prices_duplicates_and_conflicting_benchmarks(self):
        for data in (DATA + DATA, DATA.replace("110,", "0,"), DATA.replace("110,", "NaN,"),
                     DATA.replace("931008", "931009", 1), DATA.replace("09-01", "08-31"),
                     DATA + "601633,2025-08-29,20,931008,999\n"):
            self.file.write_text(FIELDS + data)
            with self.assertRaises(MarketError):
                read_market(self.file)

    def test_cli_preserves_evidence_and_does_not_multiply_revisions(self):
        args = ("--market", self.file, self.source)
        single = self.cli(*args)
        self.assertEqual(single.returncode, 0, single.stderr)
        self.assertIn("10.00% | 5.00% | 5.00", single.stdout)
        self.assertIn("8亿元 → 9亿元", single.stdout)
        out = self.root / "check.csv"
        other = self.root / "unknown.txt"
        other.write_text("无日期。\f" + HEADER, encoding="utf-8")
        batch = self.cli("--csv", *args, other, "-o", out)
        self.assertEqual(batch.returncode, 0, batch.stderr)
        with out.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(sum(r["状态"] == "明确修订" for r in rows), 1)
        self.assertEqual(sum(r["状态"] == "行情" for r in rows), 2)
        self.assertEqual(rows[-1]["状态"], "行情待复核")
        self.assertEqual(rows[-1]["来源文件"], other.name)
        self.assertEqual(rows[-1]["股票代码"], "")
        self.assertEqual(next(r for r in rows if r["窗口"] == "后1")["股票代码"], "000001")

    @patch("research_pipeline.market._get")
    def test_online_only_accepts_adjusted_matching_data(self, get):
        self.addCleanup(_online.cache_clear)
        self.addCleanup(_benchmark.cache_clear)
        stock = {"code": 0, "data": {"sz000001": {"qfqday": [
            ["2025-08-29", "1", "20", "2", "3", "1"],
            ["2025-09-01", "1", "21", "2", "3", "1"]]}}}
        bench = {"code": "200", "data": [
            {"tradeDate": "20250712", "indexCode": "931008", "close": 95},
            {"tradeDate": "20250829", "indexCode": "931008", "close": 100},
            {"tradeDate": "20250831", "indexCode": "931008", "close": 101},
            {"tradeDate": "20250901", "indexCode": "931008", "close": 101}]}
        get.side_effect = [stock, bench]
        rows = performance(HEADER, industry="931008")
        self.assertEqual(rows[3]["超额百分点"], "4.00")
        self.assertEqual(rows[3]["止日"], "2025-09-01")
        self.assertIn("复核原因", rows[0])
        self.assertIn("sz000001,day,", get.call_args_list[0].args[0])
        self.assertIn("qfq", get.call_args_list[0].args[0])
        self.assertIn("indexCode=931008", get.call_args_list[1].args[0])
        for responses in ([stock, bench], [TimeoutError()], [{"code": 0, "data": {}}, bench]):
            _online.cache_clear()
            get.side_effect = responses
            self.assertIn("复核原因", performance(HEADER, industry="931009")[0])

    @patch("research_pipeline.market._get")
    def test_unmatched_never_requests_or_falls_back_to_another_stock(self, get):
        self.assertIn("复核原因", performance("无代码", industry="931008")[0])
        rows = performance(HEADER.replace("000001", "000002"), market=read_market(self.file))
        self.assertIn("复核原因", rows[0])
        get.assert_not_called()
