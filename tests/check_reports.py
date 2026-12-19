"""Run the public CLI against local copies of the reports in reports.md."""
import csv
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from pypdf import PdfReader

# First-page review anchors in expected order, with whitespace removed.
REVISION_PAIRS = {
    "202508311737268069": [("123", "140", "17"), ("139", "190", "51"), ("144", "226", "82")],
    "202508311737387262": [("35", "-3.6", "-38.6"), ("47", "13", "-34"), ("56", "46", "-10")],
}
REVIEW = {
    "202508181730003109": ["前值43.80/55.14/68.71"],
    "202508221732301773": ["下调至39.32/44.21/49.50"],
    "202508311737268063": ["63.6亿元", "9,908.1"],
    "202508311737276969": ["-27.5/0.0/19.9"],
    "202508311737394681": ["调整盈利预测"],
    "202509011737545224": ["9251.2亿元"],
    "202509021737972611": ["此前预测值为523/629/756", "收入437亿元"],
    "202511011772815878": ["上调此前预测", "15.73亿元（前值", "2.09/2.75/3.75亿元（前值"],
}


def run(*args):
    return subprocess.check_output([sys.executable, "-m", "research_pipeline", *args], text=True)


def compact(text):
    return "".join(text.split())


def check(path, key, rows):
    pairs = REVISION_PAIRS.get(key, [])
    anchors = REVIEW.get(key, [])
    md = run(path)
    page = compact(PdfReader(path).pages[0].extract_text())
    assert len(rows) == len(pairs) + len(anchors), path.name
    assert re.findall(r"^~~~\n(.*?)\n~~~$", md, re.M | re.S) == [r["原句"] for r in rows], path.name
    assert f"明确修订：{len(pairs)}；待复核：{len(anchors)}。" in md, path.name
    for i, row in enumerate(rows):
        quote = compact(row["原句"])
        assert row["页码"] == "1" and quote and quote in page, path.name
        if pairs:
            old, new, delta = pairs[i]
            year = f"{2025 + i}年"
            fields = ("状态", "预测期间", "指标", "旧值", "新值", "差额", "单位", "差额单位")
            assert tuple(row[k] for k in fields) == (
                "明确修订", year, "归母净利润", old, new, delta, "亿元", "亿元"
            ), (path.name, year)
            sign = "" if delta.startswith("-") else "+"
            assert (f"p. 1 · {year} · 归母净利润**：{old}亿元 → {new}亿元"
                    f"（{sign}{delta}亿元）") in md, path.name
        else:
            assert row["状态"] == "待复核" and anchors[i] in quote, (path.name, i)
            assert row["复核原因"] and f"p. 1**：{row['复核原因']}" in md, path.name


def main(folder):
    files = {folder / f"H3_AP{key}_1.pdf": key for key in sorted(REVISION_PAIRS | REVIEW)}
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "reports.csv"
        run("--csv", *files, "-o", out)
        with out.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        assert {r["来源文件"] for r in rows} == {p.name for p in files}
        for path, key in files.items():
            check(path, key, [r for r in rows if r["来源文件"] == path.name])
    print(f"{len(files)} 份研报的单份和批量输出核对通过。")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("请使用未开启优化的 Python 运行 tests/check_reports.py <研报目录>")
    main(Path(sys.argv[1]))
