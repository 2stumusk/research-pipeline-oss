"""Offline regression tests. All input below is invented, not copied from research."""
import codecs
import csv
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
EXAMPLE = ROOT / "examples" / "fictional-report.txt"
SNAPSHOT = ROOT / "examples" / "expected.md"
sys.path.insert(0, str(SRC))
from research_pipeline import analyze_pages, render_markdown
from research_pipeline.cli import _pdf_blocks, _write_batch


UP = "2027年营业收入预测从100亿元上调至120亿元。"
DOWN = "2027年毛利率预测由30%下调至28%。"
WRONG_UNITS = "2027年营业收入预测从80亿元上调至90%。"
WRONG_DIRECTION = "2027年毛利率预测由33%上调至32%。"
MISSING_BASELINE = "2027年营业收入预测上调至141亿元。"
MULTI_YEAR_UP = "我们上调2027/2028年归母净利润预测至10/13亿元（原为8/11亿元）。"


def public_cli(*args, cwd):
    env = os.environ.copy()
    paths = [str(SRC)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    env.update(PYTHONPATH=os.pathsep.join(paths), PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    return subprocess.run(
        [sys.executable, "-B", "-m", "research_pipeline", *map(str, args)],
        cwd=cwd, env=env, capture_output=True, timeout=15,
    )


def read_summary(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def synthetic_pdf(*pages):
    """Build a fresh PDF, without a downloaded document or embedded font."""
    # Numbering: 1=catalog, 2=page tree, 3=Unicode font; then a page + stream per page.
    kids = " ".join(f"{4 + 2*i} 0 R" for i in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
        (b"<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light /Encoding /UniGB-UCS2-H "
         b"/DescendantFonts [<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light "
         b"/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) /Supplement 4 >> >>] >>"),
    ]
    for i, page in enumerate(pages):
        objects.append((b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                        b"/Resources << /Font << /F1 3 0 R >> >> /Contents "
                        + f"{5 + 2*i} 0 R >>".encode()))
        lines = [(25, 700, page)] if isinstance(page, str) else page
        content = b"\n".join(
            f"BT /F1 10 Tf {x} {y} Td <{line.encode('utf-16-be').hex()}> Tj ET".encode()
            for x, y, line in lines
        )
        objects.append(f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream")
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for num, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{num} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref, size = len(data), len(objects) + 1
    data.extend(f"xref\n0 {size}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(f"trailer << /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


class EvidenceTests(unittest.TestCase):
    def test_invented_example_has_two_comparable_revisions_on_original_pages(self):
        pages = EXAMPLE.read_text(encoding="utf-8").split("\f")
        self.assertEqual(len(pages), 3)
        result = analyze_pages(pages)
        self.assertEqual(result.pages_read, 3)
        # This count also prevents review candidates being silently promoted.
        self.assertEqual(len(result.revisions), 2)
        up, down = result.revisions
        self.assertEqual((up.page, up.metric, up.quote), (1, "营业收入", UP))
        self.assertEqual((down.page, down.metric, down.quote), (3, "毛利率", DOWN))
        self.assertIn("2027", up.period)
        self.assertEqual(up.period, down.period)
        self.assertEqual(
            (up.old, up.new, up.delta, up.unit, up.delta_unit),
            (Decimal("100"), Decimal("120"), Decimal("20"), "亿元", "亿元"),
        )
        self.assertEqual(
            (down.old, down.new, down.delta, down.unit, down.delta_unit),
            (Decimal("30"), Decimal("28"), Decimal("-2"), "%", "百分点"),
        )

    def test_unusable_candidates_retain_original_page_and_explain_why(self):
        for line in (WRONG_UNITS, WRONG_DIRECTION, MISSING_BASELINE):
            with self.subTest(line=line):
                report = analyze_pages(["", line])
                self.assertFalse(report.revisions)
                (item,) = [candidate for candidate in report.review if candidate.page == 2]
                self.assertEqual((item.page, item.quote), (2, line))
                self.assertTrue(item.reason.strip())

    def test_facts_and_isolated_forecasts_do_not_become_revisions(self):
        cases = [
            "2027年营业收入从100亿元上升至120亿元。",  # no forecast claim
            "2027年营业收入预测为104亿元。",  # no old value
            "2026年营业收入为94亿元。2027年营业收入预测为104亿元。",
            "2027年营业收入预测从100亿元上调至2028年的120亿元。",
            "2027年营业收入预测维持不变，研发投入从100亿元上调至120亿元。",
            "2027年营业收入预测为100亿元，订单从100亿元上调至120亿元。",
        ]
        for line in cases:
            with self.subTest(line=line):
                self.assertFalse(analyze_pages([line]).revisions)

    def test_parenthetical_baselines_preserve_values_and_source(self):
        cases = [
            ("我们上调2027年归母净利润预测至10亿元（原为8亿元）。",
             "归母净利润", "8", "10", "2", "亿元", "亿元"),
            ("2027年毛利率预测下调至28%（原为30%）。",
             "毛利率", "30", "28", "-2", "%", "百分点"),
            ("2027年净利率预测调整为10.5%（原预测为10%）。",
             "净利率", "10", "10.5", "0.5", "%", "百分点"),
        ]
        for quote, metric, old, new, delta, unit, delta_unit in cases:
            with self.subTest(quote=quote):
                result = analyze_pages(["此页为虚构总览。", quote])
                self.assertFalse(result.review)
                (revision,) = result.revisions
                self.assertEqual((revision.page, revision.period, revision.metric, revision.quote),
                                 (2, "2027年", metric, quote))
                self.assertEqual((revision.old, revision.new, revision.delta),
                                 (Decimal(old), Decimal(new), Decimal(delta)))
                self.assertEqual((revision.unit, revision.delta_unit), (unit, delta_unit))

    def test_multi_year_forecasts_pair_values_in_year_order(self):
        cases = (
            (MULTI_YEAR_UP, "归母净利润", "亿元", "亿元",
             ((2027, "8", "10", "2"), (2028, "11", "13", "2"))),
            ("2027–2029年归母净利润预测由8/11/14亿元上调至10/13/17亿元。", "归母净利润", "亿元", "亿元",
             ((2027, "8", "10", "2"), (2028, "11", "13", "2"), (2029, "14", "17", "3"))),
            ("我们下调2027年、2029年毛利率预测分别至28/29%（前值为30/32%）。", "毛利率", "%", "百分点",
             ((2027, "30", "28", "-2"), (2029, "32", "29", "-3"))),
            ("我们下调公司2027／2028年归母净利润预期至-2.4/15亿元（原为24/38亿元），"
             "对应2027/2028年PE为21/14倍。",
             "归母净利润", "亿元", "亿元", ((2027, "24", "-2.4", "-26.4"), (2028, "38", "15", "-23"))),
        )
        for quote, metric, unit, delta_unit, expected in cases:
            with self.subTest(quote=quote):
                report = analyze_pages(["虚构概览。", quote])
                self.assertFalse(report.review)
                self.assertEqual(
                    [(r.period, r.old, r.new, r.delta) for r in report.revisions],
                    [(f"{year}年", Decimal(old), Decimal(new), Decimal(delta))
                     for year, old, new, delta in expected],
                )
                for revision in report.revisions:
                    self.assertEqual(
                        (revision.page, revision.quote, revision.metric, revision.unit, revision.delta_unit),
                        (2, quote, metric, unit, delta_unit),
                    )

    def test_reason_and_cjk_spacing_preserve_evidence_and_signed_values(self):
        clause = "我们下调公司2027/2028年归母 净利润预期至-2/6亿元（原 为5/9亿元）。"
        quote = "◼ 盈利预测与投资评级：由于业绩低于我们预期，同时考虑项目延期，" + clause
        report = analyze_pages([quote])
        self.assertEqual([(r.period, r.delta, r.quote) for r in report.revisions], [
            ("2027年", Decimal("-7"), quote), ("2028年", Decimal("-3"), quote),
        ])
        for reason in ("假设订单下降", "订单可能减少", "网 传订单下降", "此前曾下调指引",
                       "2026年交付延迟", "毛利率承压", "市场建议缩减开支"):
            with self.subTest(reason=reason):
                text = "由于" + reason + "，" + clause
                result = analyze_pages([text])
                self.assertFalse(result.revisions)
                self.assertEqual([r.quote for r in result.review], [text])
        self.assertFalse(analyze_pages([quote.replace("-2", "-2 0")]).revisions)
        self.assertFalse(analyze_pages([quote.replace("净利润预期", "净利润")]).revisions)

    def test_ambiguous_multi_year_forecasts_hold_the_whole_sentence(self):
        cases = (
            ("2027-2029年归母净利润预测从8/11亿元上调至10/13亿元。", "数量"),
            ("我们上调2027/2028年归母净利润预测至10/13亿元（原为8亿元）。", "数量"),
            ("我们上调2027/2028年归母净利润预测至10亿元（原为8/11亿元）。", "数量"),
            ("2027/2027年归母净利润预测从8/11亿元上调至10/13亿元。", "年度"),
            ("2028-2027年归母净利润预测从8/11亿元上调至10/13亿元。", "年度"),
            ("26/2027/2028年归母净利润预测从8/11亿元上调至10/13亿元。", "可靠配对"),
            ("2027/2028年归母净利润预测从8/11百万元上调至10/13亿元。", "单位"),
            ("2027/2028年归母净利润预测从8/11亿元上调至10/9亿元。", "方向"),
            ("2027/2028年归母净利润预测从8/11亿元上调至10/11亿元。", "相同"),
            ("建议将2027/2028年归母净利润预测上调至10/13亿元（原为8/11亿元）。", "建议"),
            ("如果需求回升，我们上调2027/2028年归母净利润预测至10/13亿元（原为8/11亿元）。", "条件"),
            ("我们上调2027/2028年上半年归母净利润预测至10/13亿元（原为8/11亿元）。", "期间"),
            ("我们上调2027/2028年归母净利润和营收预测至10/13亿元（原为8/11亿元）。", "指标"),
            ("我们预计2027/2028年归母净利润为10/13亿元（原为8/11亿元）。", "修订动作"),
            ("我们上调2027/2028年归母净利润预测至10/13亿元（原为8/11亿元），只调整2028年。", "比较口径"),
        )
        for quote, reason in cases:
            with self.subTest(quote=quote):
                report = analyze_pages(["虚构概览。", quote])
                self.assertFalse(report.revisions)
                (candidate,) = report.review
                self.assertEqual((candidate.page, candidate.quote), (2, quote))
                self.assertIn(reason, candidate.reason)

    def test_unreliable_parenthetical_baselines_stay_for_review(self):
        for quote in (
            "2027年归母净利润预测为10亿元（原为8亿元）。",
            "我们上调2027年归母净利润至10亿元（原预测为8亿元）。",
            "2027年归母净利润预测上调至10亿元（原为8）。",
            "2027年归母净利润预测上调至10亿元（原为8百万元）。",
            "2027年归母净利润预测下调至10亿元（原为8亿元）。",
            "2027年归母净利润预测上调至10亿元（原为2028年的8亿元）。",
            "2027年归母净利润预测上调研发预算至10亿元（原为8亿元）。",
            "由8亿元上调2027年归母净利润预测至10亿元（原为6亿元）。",
            "建议将2027年归母净利润预测上调至10亿元（原为8亿元）。",
        ):
            with self.subTest(quote=quote):
                result = analyze_pages([quote])
                self.assertFalse(result.revisions)
                (candidate,) = result.review
                self.assertEqual((candidate.page, candidate.quote), (1, quote))
                self.assertTrue(candidate.reason)

    def test_unconfirmed_revision_contexts_preserve_original_evidence(self):
        sample = ROOT / "examples" / "revision-context.txt"
        confirmed, *unconfirmed = sample.read_text(encoding="utf-8").splitlines()
        first_page = "此页为虚构总览。"

        (revision,) = analyze_pages([first_page, confirmed]).revisions
        self.assertEqual((revision.page, revision.quote), (2, confirmed))
        self.assertEqual((revision.old, revision.new), (Decimal("8"), Decimal("10")))

        for quote in unconfirmed:
            with self.subTest(quote=quote):
                result = analyze_pages([first_page, quote])
                self.assertFalse(result.revisions)
                (candidate,) = result.review
                self.assertEqual((candidate.page, candidate.quote), (2, quote))
                self.assertIn("需核实是否已作出修订", candidate.reason)

    def test_direct_pair_requires_a_confirmed_action_and_the_complete_period(self):
        pair = "2027年归母净利润预测从8亿元上调至10亿元。"
        for prefix in ("我们正在考虑将", "公司曾否决将", "网传我们将", "有分析师提议将",
                       "我们不赞成将", "我们将26/", "我们将26至", "我们将26、"):
            with self.subTest(prefix=prefix):
                quote = prefix + pair
                report = analyze_pages(["虚构概览。", quote])
                self.assertFalse(report.revisions)
                (item,) = report.review
                self.assertEqual((item.page, item.quote), (2, quote))
        for prefix in ("我们将", "公司已将", "◼ 我们将", ""):
            with self.subTest(prefix=prefix):
                (revision,) = analyze_pages([prefix + pair]).revisions
                self.assertEqual((revision.quote, revision.delta), (prefix + pair, Decimal("2")))

    def test_review_requires_revision_evidence_or_a_quantified_forecast(self):
        boilerplate = (
            "盈利预测与估值 2026A 2027E 2028E",
            "资料来源：虚构研究院预测。",
            "本报告中的预测仅代表发布时的判断。",
            "公司原为一家服装厂。",
            "减持：预期未来",
            "买入：预计未来六个月相对行业指数上涨10%以上。",
            "风险提示：需求低于预期。",
            "目标价：",
        )
        changes = (
            "我们调整盈利预测。",
            "上调至120亿元。",
            "我们预计产量为12万吨（此前预测值为9万吨）。",
            "归母净利润为8亿元（原为7亿元）。",
            "建议将" + UP,
        )
        forecasts = (
            "2027年营业收入预测为104亿元。",
            "目标价预计为30元。",
        )
        result = analyze_pages(["\n".join((*boilerplate, *forecasts)), "\n".join((*changes, UP))])
        self.assertEqual([(r.page, r.quote) for r in result.review],
                         [(2, s) for s in changes] + [(1, s) for s in forecasts])
        self.assertEqual([(r.page, r.quote) for r in result.revisions], [(2, UP)])

    def test_blank_pages_preserve_original_citation_number(self):
        report = analyze_pages(["", "", UP, ""])
        self.assertEqual(report.pages_read, 4)
        self.assertEqual([item.page for item in report.revisions], [3])
        self.assertIn("p. 3", render_markdown(report))

    def test_new_percent_minus_old_percent_is_a_decimal_point_difference(self):
        line = "2027年毛利率预测由30.1%下调至29.9%。"
        (item,) = analyze_pages([line]).revisions
        self.assertEqual(item.delta, Decimal("-0.2"))
        self.assertEqual(item.delta_unit, "百分点")

    def test_page_boundary_does_not_join_halves_of_a_revision(self):
        self.assertFalse(analyze_pages(["2027年营业收入预测从100亿元", "上调至120亿元。"]).revisions)


class CommandLineTests(unittest.TestCase):
    def test_documented_command_stdout_and_file_match_reviewed_example_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "result.md"
            to_stdout = public_cli(EXAMPLE, cwd=tmp)
            to_file = public_cli(EXAMPLE, "-o", path, cwd=tmp)
            self.assertEqual(to_stdout.returncode, 0, to_stdout.stderr)
            self.assertEqual(to_file.returncode, 0, to_file.stderr)
            self.assertEqual(to_stdout.stdout, SNAPSHOT.read_bytes())
            self.assertEqual(path.read_bytes(), to_stdout.stdout)
            self.assertIn("p. 1", to_stdout.stdout.decode("utf-8"))
            self.assertIn("p. 3", to_stdout.stdout.decode("utf-8"))

    def test_markdown_input_and_crlf_do_not_shift_page_numbers(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "test.md"
            source.write_bytes(("# 虚构样例\r\n\f" + DOWN + "\r\n").encode("utf-8"))
            proc = public_cli(source, cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("p. 2", proc.stdout.decode("utf-8"))
            self.assertIn(DOWN, proc.stdout.decode("utf-8"))

    def test_existing_output_and_original_input_are_never_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "fiction.md"
            source.write_text(UP, encoding="utf-8")
            destination = Path(tmp) / "saved.md"
            destination.write_bytes(b"keep this file")
            for target in (source, destination):
                with self.subTest(target=target.name):
                    before = target.read_bytes()
                    proc = public_cli(source, "-o", target, cwd=tmp)
                    self.assertEqual(proc.returncode, 2, proc.stderr)
                    self.assertTrue(proc.stderr.strip())
                    self.assertEqual(target.read_bytes(), before)

    def test_optional_pdf_path_or_actionable_missing_dependency_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "newly-invented.pdf"
            source.write_bytes(synthetic_pdf("此页为虚构总览。", UP))
            proc = public_cli(source, cwd=tmp)
            if importlib.util.find_spec("pypdf") is None:
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn("pdf", proc.stderr.decode("utf-8").lower())
            else:
                self.assertEqual(proc.returncode, 0, proc.stderr)
                output = proc.stdout.decode("utf-8")
                self.assertIn("p. 2", output)
                self.assertIn(UP, output)

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "requires the PDF extra")
    def test_pdf_recovers_same_column_wraps_and_quotes_original_lines(self):
        up_lines = ("2027年营业收入预测从100亿元", "上调至120亿元。")
        down_lines = ("我们下调2027年归母净", "利润预测至8亿元（原为", "10亿元）。")
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "wrapped.pdf"
            source.write_bytes(synthetic_pdf(
                "此页为虚构总览。",
                [(25, 700 - 14 * i, line) for i, line in enumerate(up_lines)],
                [(25, 700 - 14 * i, line) for i, line in enumerate(down_lines)],
            ))
            proc = public_cli(source, cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = proc.stdout.decode("utf-8")
            self.assertIn("p. 2 · 2027年 · 营业收入**：100亿元 → 120亿元（+20亿元）", report)
            self.assertIn("p. 3 · 2027年 · 归母净利润**：10亿元 → 8亿元（-2亿元）", report)
            self.assertIn("\n".join(up_lines), report)
            self.assertIn("\n".join(down_lines), report)
            self.assertIn("页数：3；明确修订：2；待复核：0。", report)

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "requires the PDF extra")
    def test_pdf_recovers_wraps_in_both_columns_with_original_quotes(self):
        left = ("2027年营业收入预测从100亿元", "上调至120亿元。")
        right = ("2027年毛利率预测由30%", "下调至28%。")
        column_rows = [
            [(25, 700 - 14 * i, line) for i, line in enumerate(left)],
            [(315, 700 - 14 * i, line) for i, line in enumerate(right)],
        ]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "double-column.pdf"
            output = folder / "summary.csv"
            # A PDF can store all left-column text before all right-column text.
            source.write_bytes(synthetic_pdf("此页为虚构总览。", column_rows[0] + column_rows[1]))
            proc = public_cli("--csv", source, "-o", output, cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rows = read_summary(output)
            self.assertEqual(
                [(row["状态"], row["页码"], row["指标"], row["差额"], row["原句"]) for row in rows],
                [
                    ("明确修订", "2", "营业收入", "20", "\n".join(left)),
                    ("明确修订", "2", "毛利率", "-2", "\n".join(right)),
                ],
            )
            proc = public_cli(source, cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = proc.stdout.decode("utf-8")
            self.assertIn("页数：2；明确修订：2；待复核：0。", report)
            self.assertIn("\n".join(left), report)
            self.assertIn("\n".join(right), report)

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "requires the PDF extra")
    def test_pdf_does_not_join_across_columns_in_a_two_column_run(self):
        start, end = "2027年营业收入预测从100亿元", "上调至120亿元。"
        note = "此处为虚构背景。"
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "column-boundaries.pdf"
            source.write_bytes(synthetic_pdf(
                [(25, 700, start), (315, 700, end), (25, 686, note), (315, 686, note)],
                [(25, 700, start), (315, 700, note), (25, 686, note), (315, 686, end)],
            ))
            proc = public_cli(source, cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = proc.stdout.decode("utf-8")
            self.assertIn("页数：2；明确修订：0；", report)
            self.assertIn(start, report)
            self.assertIn(end, report)
            self.assertNotIn(f"{start}\n{end}", report)

    def test_missing_layout_and_reset_matrix_do_not_hide_the_gutter(self):
        # Reproduce pypdf 4/5 callbacks even when the test runner has a newer parser.
        start, end = "2027年营业收入预测从100亿元", "上调至120亿元。"
        runs = [(35, 720, start), (390, 720, " " + end), (20, 680, "\n◼"),
                (35, 680, " " + start), (35, 666, "\n" + end)]

        class Page:
            def extract_text(self, *, extraction_mode="plain", visitor_text=None, visitor_operand_before=None):
                if extraction_mode == "layout":
                    raise ValueError("unsupported layout")
                identity = (1, 0, 0, 1, 0, 0)
                for x, y, text in runs:
                    position = (1, 0, 0, 1, x, y)
                    visitor_operand_before(b"Tj", [], identity, position)
                    visitor_text(text, identity, identity if text.startswith(" ") else position, None, 10)
                return "".join(text for _, _, text in runs)

        self.assertEqual(_pdf_blocks(Page()), [start, end, "◼ " + start + "\n" + end])

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "requires the PDF extra")
    def test_sidebar_out_of_reading_order_preserves_body_and_source(self):
        # The sidebar is stored first and its baselines do not follow the body.
        side = [(414, 705, "虚构侧栏。"), (414, 678, "2029年。")]
        up = ["我们上调公司2027/2028年归母净利润预期", "至8/10亿元（原为5/9亿元）。"]
        down = ["◼ 盈利预测与投资评级：由于业绩低", "于我们预期，我们下调公司2027/2028",
                "年归母 净利润预期至-2/6亿元（原 为5/9亿元），", "对应PE为12/8倍。"]
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "sidebar.pdf"
            output = Path(tmp) / "summary.csv"
            source.write_bytes(synthetic_pdf(*(
                side + [(35, 700 - i * 14, line) for i, line in enumerate(lines)]
                for lines in (up, down)
            )))
            batch = public_cli("--csv", source, "-o", output, cwd=tmp)
            self.assertEqual(batch.returncode, 0, batch.stderr)
            keys = ("页码", "预测期间", "差额", "原句")
            self.assertEqual([tuple(r[k] for k in keys) for r in read_summary(output)], [
                ("1", "2027年", "3", "\n".join(up)), ("1", "2028年", "1", "\n".join(up)),
                ("2", "2027年", "-7", "\n".join(down)), ("2", "2028年", "-3", "\n".join(down)),
            ])
            single = public_cli(source, cwd=tmp)
            self.assertEqual(single.returncode, 0, single.stderr)
            markdown = single.stdout.decode("utf-8")
            self.assertIn("明确修订：4；待复核：0", markdown)
            self.assertEqual(markdown.count("\n".join(down)), 2)
            self.assertNotIn("虚构侧栏", markdown)

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "requires the PDF extra")
    def test_sidebar_does_not_hide_context_or_create_pairs_across_boundaries(self):
        side = [(414, 705, "虚构侧栏。"), (414, 678, "其他资料。")]
        start, end = "2027年营业收入预测从100亿元", "上调至120亿元。"
        cases = (
            [(35, 700, "建"), (35, 686, "议将" + UP)],
            [(35, 700, "2027年营业收入预测从100亿元上调至1"), (35, 686, "20亿元。")],
            [(35, 700, start), (414, 700, end)],
            [(35, 700, start), (414, 686, end)],
            [(35, 700, start), (35, 660, end)],
            [(35, 700, start), (55, 686, end)],
            [(35, 700, start), (35, 686, "◼ " + end)],
        )
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "boundaries.pdf"
            source.write_bytes(synthetic_pdf(*(side + rows for rows in cases)))
            proc = public_cli(source, cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = proc.stdout.decode("utf-8")
            self.assertIn("明确修订：0", report)
            self.assertIn("建\n议将" + UP, report)
            self.assertNotIn(start + "\n" + end, report)

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "requires the PDF extra")
    def test_pdf_wrapped_quotes_keep_uncertain_context_and_do_not_merge_digits(self):
        cases = (
            ("建", "议将2027年营业收入预测从100亿元上调至120亿元。"),
            ("2027年营业收入预测从100亿元上调至120亿元", "（假设情景）。"),
            ("2027年营业收入预测从10亿元上调至1", "20亿元。"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "wrapped-review.pdf"
            source.write_bytes(synthetic_pdf(*(
                [(25, 700, left), (25, 686, right)] for left, right in cases
            )))
            proc = public_cli(source, cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = proc.stdout.decode("utf-8")
            self.assertIn("页数：3；明确修订：0；待复核：3。", report)
            for left, right in cases:
                self.assertIn(f"{left}\n{right}", report)
            self.assertIn("含建议、讨论方案或传闻", report)
            self.assertIn("含条件、比较、限定或不确定措辞", report)

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "requires the PDF extra")
    def test_pdf_does_not_join_across_pages_or_layout_boundaries(self):
        left, right = "2027年营业收入预测从100亿元", "上调至120亿元。"
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "boundaries.pdf"
            source.write_bytes(synthetic_pdf(
                left, right,
                [(25, 700, left), (25, 660, right)],
                [(25, 700, left), (45, 686, right)],
                [(25, 700, left), (300, 700, right)],
                [(25, 700, left + "。"), (25, 686, right)],
                [(25, 700, left), (25, 686, "（一）" + right)],
                [(25, 700, left), (25, 686, right), (300, 686, "另一栏。")],
            ))
            proc = public_cli(source, cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("页数：8；明确修订：0；", proc.stdout.decode("utf-8"))

    def test_text_inputs_keep_explicit_line_boundaries(self):
        wrapped = "2027年营业收入预测从100亿元\n上调至120亿元。\n"
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("wrapped.txt", "wrapped.md"):
                with self.subTest(name=name):
                    source = Path(tmp) / name
                    source.write_text(wrapped, encoding="utf-8")
                    proc = public_cli(source, cwd=tmp)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertIn("页数：1；明确修订：0；", proc.stdout.decode("utf-8"))

    def test_invalid_inputs_return_failure_without_creating_an_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, data in (("missing.txt", None), ("wrong.csv", b"a,b"), ("bad.txt", b"\xff")):
                with self.subTest(name=name):
                    source, output = folder / name, folder / (name + ".md")
                    if data is not None:
                        source.write_bytes(data)
                    proc = public_cli(source, "-o", output, cwd=tmp)
                    self.assertEqual(proc.returncode, 2, proc.stderr)
                    self.assertTrue(proc.stderr.strip())
                    self.assertFalse(output.exists())


class BatchTests(unittest.TestCase):
    def test_batch_accepts_files_and_directories_and_keeps_source_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            first, second = folder / "甲", folder / "乙"
            first.mkdir()
            second.mkdir()
            (first / "nested").mkdir()
            name = "同名,研报.TXT"
            (first / name).write_text(UP, encoding="utf-8")
            other = second / name
            other.write_text(f"{DOWN}\f建议将{UP}", encoding="utf-8")
            (first / "概览.md").write_text("此页为虚构总览。", encoding="utf-8")
            (first / "跳过.csv").write_text(UP, encoding="utf-8")
            (first / "nested/report.txt").write_text(UP, encoding="utf-8")
            output = folder / "summary.csv"

            proc = public_cli("--csv", first, first / name, other, "-o", output, cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(output.read_bytes().startswith(codecs.BOM_UTF8))
            rows = read_summary(output)
            self.assertEqual(len(rows), 4)
            self.assertEqual({row["来源文件"] for row in rows},
                             {f"甲/{name}", f"乙/{name}", "甲/概览.md"})
            up = next(row for row in rows if row["原句"] == UP)
            self.assertEqual((up["来源文件"], up["页码"], up["状态"]), (f"甲/{name}", "1", "明确修订"))
            self.assertEqual((up["预测期间"], up["指标"], up["旧值"], up["新值"], up["差额"], up["单位"]),
                             ("2027年", "营业收入", "100", "120", "20", "亿元"))
            down = next(row for row in rows if row["原句"] == DOWN)
            self.assertEqual((down["差额"], down["单位"], down["差额单位"]), ("-2", "%", "百分点"))
            review = next(row for row in rows if row["状态"] == "待复核")
            self.assertEqual((review["来源文件"], review["页码"], review["旧值"], review["原句"]),
                             (f"乙/{name}", "2", "", "建议将" + UP))
            self.assertIn("建议", review["复核原因"])
            self.assertEqual(next(row for row in rows if row["来源文件"] == "甲/概览.md")["状态"], "无命中")

    def test_multi_year_forecasts_in_single_and_batch_output(self):
        ambiguous = "2027/2028年毛利率预测由30/32%下调至28/33%。"
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "report.txt"
            source.write_text(f"虚构概览。\f{MULTI_YEAR_UP}\n{ambiguous}", encoding="utf-8")
            other = folder / "report-other.txt"
            other.write_text(UP, encoding="utf-8")

            single = public_cli(source, cwd=folder)
            self.assertEqual(single.returncode, 0, single.stderr)
            markdown = single.stdout.decode("utf-8")
            self.assertIn("p. 2 · 2027年 · 归母净利润**：8亿元 → 10亿元（+2亿元）", markdown)
            self.assertIn("p. 2 · 2028年 · 归母净利润**：11亿元 → 13亿元（+2亿元）", markdown)
            self.assertIn("p. 2**：修订方向与原文数值矛盾。", markdown)
            self.assertEqual(markdown.count(MULTI_YEAR_UP), 2)
            self.assertEqual(markdown.count(ambiguous), 1)

            output = folder / "summary.csv"
            batch = public_cli("--csv", source, other, "-o", output, cwd=folder)
            self.assertEqual(batch.returncode, 0, batch.stderr)
            rows = [row for row in read_summary(output) if row["来源文件"] == source.name]
            columns = ("状态", "页码", "预测期间", "旧值", "新值", "原句")
            self.assertEqual([tuple(row[column] for column in columns) for row in rows], [
                ("明确修订", "2", "2027年", "8", "10", MULTI_YEAR_UP),
                ("明确修订", "2", "2028年", "11", "13", MULTI_YEAR_UP),
                ("待复核", "2", "", "", "", ambiguous),
            ])

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "requires the PDF extra")
    def test_multi_year_forecasts_reuse_pdf_wrapping_and_keep_original_evidence(self):
        lines = ("我们上调2027/2028年归母净利润预测", "至10/13亿元（原为8/11亿元）。")
        quote = "\n".join(lines)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "report.pdf"
            source.write_bytes(synthetic_pdf("虚构概览。", [(25, 700, lines[0]), (25, 686, lines[1])]))

            single = public_cli(source, cwd=folder)
            self.assertEqual(single.returncode, 0, single.stderr)
            markdown = single.stdout.decode("utf-8")
            self.assertIn("p. 2 · 2027年 · 归母净利润", markdown)
            self.assertIn("p. 2 · 2028年 · 归母净利润", markdown)
            self.assertEqual(markdown.count(quote), 2)

            output = folder / "summary.csv"
            batch = public_cli("--csv", source, "-o", output, cwd=folder)
            self.assertEqual(batch.returncode, 0, batch.stderr)
            self.assertEqual(
                [(row["预测期间"], row["页码"], row["原句"]) for row in read_summary(output)],
                [("2027年", "2", quote), ("2028年", "2", quote)],
            )

    def test_batch_keeps_successful_rows_when_a_file_cannot_be_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            good, bad, pdf, output = (folder / name for name in ("good.txt", "bad.txt", "bad.PDF", "summary.csv"))
            good.write_text(UP, encoding="utf-8")
            bad.write_bytes(b"\xff")
            pdf.write_bytes(b"not a PDF")

            proc = public_cli("--csv", folder, "-o", output, cwd=tmp)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("2 份文件读取失败", proc.stderr.decode("utf-8"))
            rows = {row["来源文件"]: row for row in read_summary(output)}
            self.assertEqual(rows["good.txt"]["状态"], "明确修订")
            self.assertEqual(rows["bad.txt"]["状态"], "读取失败")
            self.assertIn("UTF-8", rows["bad.txt"]["复核原因"])
            self.assertEqual(rows["bad.PDF"]["状态"], "读取失败")
            self.assertIn("PDF", rows["bad.PDF"]["复核原因"])

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "requires the PDF extra")
    def test_batch_reuses_pdf_wrap_recovery_and_preserves_multiline_csv_cells(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            text_source, pdf_source, output = (folder / name for name in ("note.txt", "report.PDF", "summary.csv"))
            text_source.write_text(DOWN, encoding="utf-8")
            lines = ("2027年营业收入预测从100亿元", "上调至120亿元。")
            pdf_source.write_bytes(synthetic_pdf("此页为虚构总览。", [(25, 700, lines[0]), (25, 686, lines[1])]))

            proc = public_cli("--csv", text_source, pdf_source, "-o", output, cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rows = {row["来源文件"]: row for row in read_summary(output)}
            pdf_row = rows["report.PDF"]
            self.assertEqual((pdf_row["状态"], pdf_row["页码"], pdf_row["原句"], pdf_row["差额"]),
                             ("明确修订", "2", "\n".join(lines), "20"))
            self.assertEqual(rows["note.txt"]["页码"], "1")

    def test_batch_exports_source_text_as_literal_in_a_spreadsheet(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source, output = folder / "=样例.txt", folder / "summary.csv"
            source.write_text("＝" + DOWN, encoding="utf-8")
            proc = public_cli("--csv", source, "-o", output, cwd=tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            (row,) = read_summary(output)
            self.assertEqual((row["来源文件"], row["原句"], row["差额"]), ("'=样例.txt", "'＝" + DOWN, "-2"))

    def test_batch_rejects_empty_discovery_and_does_not_overwrite_existing_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            output = folder / "summary.csv"
            empty = public_cli("--csv", folder, "-o", output, cwd=tmp)
            self.assertEqual(empty.returncode, 2, empty.stderr)
            self.assertIn("未找到", empty.stderr.decode("utf-8"))
            self.assertFalse(output.exists())
            source = folder / "report.txt"
            source.write_text(UP, encoding="utf-8")
            output.write_bytes(b"original contents")
            existing = public_cli("--csv", source, "-o", output, cwd=tmp)
            self.assertEqual(existing.returncode, 2, existing.stderr)
            self.assertEqual(output.read_bytes(), b"original contents")
            self.assertEqual(source.read_text(encoding="utf-8"), UP)

    def test_batch_removes_an_incomplete_output_on_write_failure(self):
        def failing_copy(source, target):
            target.write(source.read(5))
            raise OSError("模拟写入失败")

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source, output = folder / "report.txt", folder / "summary.csv"
            source.write_text(UP, encoding="utf-8")
            with patch("research_pipeline.cli.copyfileobj", side_effect=failing_copy):
                with self.assertRaisesRegex(OSError, "模拟写入失败"):
                    _write_batch([source], output)
            self.assertFalse(output.exists())
            self.assertEqual(source.read_text(encoding="utf-8"), UP)


if __name__ == "__main__":
    unittest.main()
