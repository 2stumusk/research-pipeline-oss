"""Local file input and Markdown or CSV output."""

from __future__ import annotations

import argparse
from dataclasses import replace
from functools import partial
from itertools import groupby
from os.path import commonpath
from pathlib import Path
import re
from shutil import copyfileobj
import sys
from tempfile import TemporaryFile
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, TypeVar

from .csv_output import write_csv
from .engine import Analysis, _analyze_blocks, analyze_pages, render_markdown
from .market import MarketError, performance, read_market

if TYPE_CHECKING:
    from pypdf import PageObject


_PageContent = TypeVar("_PageContent")
_TEXT_SUFFIXES = {".txt", ".md"}
_INPUT_SUFFIXES = _TEXT_SUFFIXES | {".pdf"}
# Layout mode uses spaces to represent the horizontal gutter between text runs.
_COLUMN_GAP = re.compile(r" {3,}")
_LIST_START = re.compile(
    r"(?:[•●▪■◆◼]|[-*]\s|[（(][0-9一二三四五六七八九十]+[）)]|[0-9一二三四五六七八九十]+、|[0-9]+\.\s)"
)
_LINE_END = tuple("。！？!?；;.:：")


class InputError(ValueError):
    """The input cannot be screened reliably."""


def _pdf_pages(path: Path, extract: Callable[[PageObject], _PageContent]) -> list[_PageContent]:
    if not path.is_file():
        raise InputError("输入必须是现有的普通文件。")
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise InputError("读取 PDF 需要可选的 pypdf；请安装 .[pdf]，或提供 UTF-8 文本。") from exc
    with path.open("rb") as stream:
        try:
            reader = PdfReader(stream)
            if reader.is_encrypted:
                raise InputError("PDF 已加密；请提供可合法读取、未加密的副本。")
            pages = []
            for index, page in enumerate(reader.pages, start=1):
                try:
                    pages.append(extract(page))
                except Exception as exc:
                    raise InputError(f"PDF 第 {index} 页提取失败，未输出部分结果。") from exc
            if not pages:
                raise InputError("PDF 没有可读取的页面。")
            return pages
        except InputError:
            raise
        except Exception as exc:
            # The optional parser can raise several types for corrupt files. Do not
            # echo potentially sensitive document contents in error messages.
            raise InputError("PDF 结构损坏或不受支持，无法可靠读取。") from exc


def _pdf_blocks(page: PageObject, header: list[str] | None = None) -> list[str]:
    runs = []

    def collect(text, cm, tm, font, size):
        if text:
            runs.append((text, cm, tm, size))

    plain = page.extract_text(visitor_text=collect) or ""
    if header is not None and not header:
        header.append(plain[:300])
    plain_lines = plain.splitlines()
    if not plain.strip():
        return plain_lines
    try:
        layout = page.extract_text(extraction_mode="layout")
    except Exception:
        # A page readable in plain mode may have unsupported layout operations.
        return plain_lines
    rows = [_pdf_row(line) for line in layout.splitlines()]
    has_columns = any(len(row) > 1 for row in rows)
    layout_words, plain_words = layout.split(), plain.split()
    if layout_words != plain_words:
        if not has_columns:
            return plain_lines
        # Plain extraction can emit entire columns in sequence, sometimes
        # without whitespace at a column boundary. Check both reading orders
        # before trusting the layout's positions.
        plain_text = "".join(plain_words)
        if plain_text != "".join(layout_words) and plain_text != _pdf_column_text(rows):
            if "".join(run[0] for run in runs) == plain:
                return _positioned_blocks(runs)
            return plain_lines
    return _join_pdf_rows(rows, has_columns=has_columns)


def _positioned_blocks(runs: list[tuple[str, list[float], list[float], float]]) -> list[str]:
    """Follow PDF stream order when a staggered sidebar disrupts layout rows."""
    rows = []
    previous = None
    for text, cm, tm, size in runs:
        # Only horizontal, unscaled text has directly comparable coordinates.
        if text.strip() and (cm[:4] != [1, 0, 0, 1] or tm[:4] != [1, 0, 0, 1] or size <= 0):
            rows.append([])
            for line in text.splitlines():
                rows.extend([[(0, line)], []])
            previous = None
            continue
        x, y = tm[4] + cm[4], tm[5] + cm[5]
        for part in text.splitlines(keepends=True):
            value = part.rstrip("\r\n")
            if value.strip() and not _LIST_START.fullmatch(value.strip()):
                if previous:
                    left, baseline, last_size, last_x, last_end = previous
                    if (not rows[-1] and abs(left - x) < 0.5 and size == last_size
                            and 0.8 * size <= baseline - y <= 1.6 * size):
                        rows[-1] = [(left, value)]
                    elif (rows[-1] and abs(y - baseline) < 0.5
                          and last_x <= x <= last_end + size):
                        rows[-1] = [(left, rows[-1][0][1] + value)]
                    else:
                        rows.extend([[], [(x, value)]])
                else:
                    rows.append([(x, value)])
                # Counting narrow digits as full-width can bridge a column gap.
                width = sum(0.55 if c.isascii() else 1 for c in value) * size
                previous = (rows[-1][0][0], y, size, x, x + width)
            elif value.strip():
                rows.extend([[], [(x, value)], []])
                previous = None
            elif value and previous and rows[-1]:
                left, content = rows[-1][0]
                rows[-1] = [(left, content + value)]
            if part.endswith(("\n", "\r")):
                if rows and not rows[-1]:
                    previous = None
                rows.append([])
    return _join_pdf_rows(rows, has_columns=False)


def _pdf_row(line: str) -> list[tuple[int, str]]:
    text = line.strip()
    if not text:
        return []
    indent = len(line) - len(line.lstrip())
    cells = []
    start = 0
    for gap in _COLUMN_GAP.finditer(text):
        cells.append((indent + start, text[start:gap.start()]))
        start = gap.end()
    cells.append((indent + start, text[start:]))
    return cells


def _right_column_start(row: list[tuple[int, str]]) -> int | None:
    return row[1][0] if len(row) == 2 else None


def _pdf_column_text(rows: list[list[tuple[int, str]]]) -> str:
    words: list[str] = []
    for right_start, group in groupby(rows, key=_right_column_start):
        # Transpose each run of two-column rows into left then right content.
        ordered = group if right_start is None else zip(*group)
        words.extend(word for cells in ordered for _, text in cells for word in text.split())
    return "".join(words)


def _join_pdf_rows(rows: list[list[tuple[int, str]]], *, has_columns: bool) -> list[str]:
    blocks: list[list[str]] = []
    previous: list[tuple[int, list[str]]] = []
    previous_right_start = None
    for row in rows:
        # On a columnar page, pair cells only across adjacent rows with the same
        # right-column start. Headings, empty lines and irregular rows break a run.
        right_start = _right_column_start(row)
        if has_columns and (right_start is None or right_start != previous_right_start):
            previous = []
        current = []
        for column, (indent, text) in enumerate(row):
            if column < len(previous):
                previous_indent, block = previous[column]
                if (indent == previous_indent and not block[-1].endswith(_LINE_END)
                        and not _LIST_START.match(text)):
                    block.append(text)
                    current.append((indent, block))
                    continue
            block = [text]
            blocks.append(block)
            current.append((indent, block))
        previous = current
        previous_right_start = right_start
    return ["\n".join(block) for block in blocks]


def read_pages(path: Path) -> list[str]:
    if not path.is_file():
        raise InputError("输入必须是现有的普通文件。")
    extension = path.suffix.casefold()
    if extension in _TEXT_SUFFIXES:
        try:
            return path.read_text(encoding="utf-8-sig").split("\f")
        except UnicodeDecodeError as exc:
            raise InputError("文本文件不是有效的 UTF-8，请先转换编码。") from exc
    if extension == ".pdf":
        return _pdf_pages(path, lambda page: page.extract_text() or "")
    raise InputError("不支持此文件类型；请提供 UTF-8 .txt/.md 或带文字层的 .pdf。")


def _analyze_input(path: Path, prices=None) -> Analysis:
    header = []
    if path.suffix.casefold() == ".pdf":
        pages = _pdf_pages(path, lambda page: _pdf_blocks(page, header))
        report = _analyze_blocks(pages, pdf=True)
    else:
        pages = read_pages(path)
        header.append(pages[0])
        report = analyze_pages(pages)
    if prices is None:
        return report
    return replace(report, market=tuple(prices(header[0])))


def _batch_reports(inputs: Sequence[Path], prices=None) -> Iterator[tuple[str, Analysis | str]]:
    sources: dict[Path, Path] = {}
    for requested in inputs:
        if requested.is_dir():
            files = [child for child in requested.iterdir()
                     if child.suffix.casefold() in _INPUT_SUFFIXES and child.is_file()]
        else:
            files = [requested]
        for file in files:
            path = file.absolute()
            try:
                resolved = path.resolve()
            except (OSError, RuntimeError):
                resolved = path
            # Deduplicate aliases without changing the name used for detection or citation.
            sources.setdefault(resolved, path)
    if not sources:
        raise InputError("批量输入中未找到 .txt、.md 或 .pdf 文件。")

    try:
        root = Path(commonpath([path.parent for path in sources.values()]))
    except ValueError:
        root = None  # Paths on different Windows drives have no common parent.
    for path in sorted(sources.values()):
        source = (path.relative_to(root) if root is not None else path).as_posix()
        outcome: Analysis | str
        try:
            outcome = _analyze_input(path, prices)
        except (InputError, UnicodeError) as exc:
            outcome = str(exc)
        except OSError as exc:
            outcome = exc.strerror or "无法读取输入文件。"
        yield source, outcome


def _write_batch(inputs: Sequence[Path], destination: Path, prices=None) -> int:
    if destination.exists() or destination.is_symlink():
        raise FileExistsError
    # Stage the complete CSV before creating the user-selected output file.
    with TemporaryFile(mode="w+", encoding="utf-8-sig", newline="") as staged:
        failures = write_csv(staged, _batch_reports(inputs, prices), market=prices is not None)
        staged.seek(0)
        output = destination.open("x", encoding="utf-8-sig", newline="")
        try:
            with output:
                copyfileobj(staged, output)
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
    return failures


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="筛查研报预测修订，可选关联历史行情。默认离线。")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--industry", help="联网获取个股前复权日线，全批使用指定的六位中证行业指数代码")
    group.add_argument("--market", type=Path, help="离线读取含个股前复权收盘价和行业指数的 CSV")
    parser.add_argument("inputs", metavar="INPUT", type=Path, nargs="+",
                        help=".txt、.md 或 .pdf 文件；批量模式也接受目录")
    parser.add_argument("--csv", action="store_true", help="批量处理文件，使用 -o 指定新的 CSV 文件")
    parser.add_argument("-o", "--output", metavar="OUTPUT", type=Path,
                        help="创建新的 Markdown 或 CSV 文件，不覆盖已有路径")
    args = parser.parse_intermixed_args(argv)
    if args.industry is not None and not re.fullmatch(r"[0-9]{6}", args.industry):
        parser.error("--industry 需要六位中证行业指数代码。")
    if args.csv:
        if args.output is None or str(args.output) == "-":
            parser.error("批量 CSV 需要使用 -o 指定新的输出文件。")
    elif len(args.inputs) != 1:
        parser.error("处理多个输入请使用 --csv，并用 -o 指定输出文件。")
    try:
        prices = None
        if args.industry:
            prices = partial(performance, industry=args.industry)
        elif args.market:
            market = read_market(args.market)
            prices = partial(performance, market=market)
        if args.csv:
            failures = _write_batch(args.inputs, args.output, prices)
            if failures:
                print(f"CSV 已生成，其中 {failures} 份文件读取失败，原因见表内。", file=sys.stderr)
                return 2
            return 0
        report = render_markdown(_analyze_input(args.inputs[0], prices))
        if args.output is None or str(args.output) == "-":
            sys.stdout.write(report)
        else:
            # 'x' also rejects symlinks and hardlinks to the input, without a
            # check-then-write race or modifying any pre-existing document.
            with args.output.open("x", encoding="utf-8", newline="\n") as output:
                output.write(report)
    except BrokenPipeError:
        return 0
    except FileExistsError:
        print("错误：输出路径已存在；为保护原件，本工具不会覆盖文件。", file=sys.stderr)
        return 2
    except (InputError, MarketError, OSError, UnicodeError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    return 0
