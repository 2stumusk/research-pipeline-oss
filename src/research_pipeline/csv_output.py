"""Write citations and review outcomes in one CSV with numeric value columns."""

from __future__ import annotations

import csv
import unicodedata
from collections.abc import Iterable
from typing import TextIO

from .engine import Analysis, _display_number
from .market import COLUMNS


_COLUMNS = (
    "来源文件", "页码", "状态", "预测期间", "指标", "旧值", "新值", "差额", "单位", "差额单位",
    "原句", "复核原因",
)


def _spreadsheet_text(value: str) -> str:
    # CSV quoting alone does not stop a spreadsheet from evaluating a formula.
    prefix = unicodedata.normalize("NFKC", value.lstrip()[:1])
    if prefix in {"=", "+", "-", "@"} or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def write_csv(output: TextIO, reports: Iterable[tuple[str, Analysis | str]], *, market=False) -> int:
    """A string outcome is a read failure. Return the number of failed files."""
    writer = csv.DictWriter(output, _COLUMNS + COLUMNS if market else _COLUMNS)
    writer.writeheader()
    failures = 0
    for source, report in reports:
        source = _spreadsheet_text(source)
        if isinstance(report, str):
            failures += 1
            writer.writerow({"来源文件": source, "状态": "读取失败", "复核原因": _spreadsheet_text(report)})
            continue
        if not (report.revisions or report.review):
            writer.writerow({"来源文件": source, "状态": "无命中"})
        for item in report.revisions:
            writer.writerow({
                "来源文件": source, "页码": item.page, "状态": "明确修订",
                "预测期间": item.period, "指标": item.metric,
                "旧值": _display_number(item.old), "新值": _display_number(item.new),
                "差额": _display_number(item.delta), "单位": item.unit, "差额单位": item.delta_unit,
                "原句": _spreadsheet_text(item.quote),
            })
        for item in report.review:
            writer.writerow({
                "来源文件": source, "页码": item.page, "状态": "待复核",
                "原句": _spreadsheet_text(item.quote), "复核原因": item.reason,
            })
        for row in report.market:
            status = "行情待复核" if "复核原因" in row else "行情"
            writer.writerow({"来源文件": source, "页码": 1, "状态": status, **row})
    return failures
