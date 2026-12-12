"""Local file input and Markdown or CSV output."""

from __future__ import annotations

import argparse
from itertools import groupby
from os.path import commonpath
from pathlib import Path
import re
from shutil import copyfileobj
import sys
from tempfile import TemporaryFile
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, NamedTuple, TypeVar

from .csv_output import write_csv
from .engine import Analysis, _analyze_blocks, analyze_pages, render_markdown

if TYPE_CHECKING:
    from pypdf import PageObject


_PageContent = TypeVar("_PageContent")
_TEXT_SUFFIXES = {".txt", ".md"}
_INPUT_SUFFIXES = _TEXT_SUFFIXES | {".pdf"}
# Layout mode uses spaces to represent the horizontal gutter between text runs.
_COLUMN_GAP = re.compile(r" {3,}")
_LIST_START = re.compile(
    r"(?:[•●▪■◆◼➢]|[-*]\s|[（(][0-9一二三四五六七八九十]+[）)]|[0-9一二三四五六七八九十]+、|[0-9]+\.\s)"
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


class _Run(NamedTuple):
    text: str
    x: float
    y: float
    size: float


def _plain_with_positions(page: PageObject) -> tuple[str, list[list[_Run]]]:
    # Capture geometry on the existing plain-text pass for pages on which
    # layout extraction cannot reproduce the reading order.
    lines: list[list[_Run]] = [[]]
    shown_at = None

    def remember_position(op, _args, cm, tm):
        nonlocal shown_at
        if op in (b"Tj", b"TJ"):
            # pypdf 4 and 5 sometimes reset the text matrix before delivering
            # a word with a leading space. Save its position at the draw step.
            shown_at = (tuple(cm), tuple(tm))

    def collect(text, cm, tm, _font, size):
        nonlocal shown_at
        if not text:
            return
        if text.strip():
            if tm[4] == tm[5] == 0 and shown_at is not None:
                cm, tm = shown_at
            shown_at = None
        x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        # A rotated run or a single callback spanning several baselines cannot
        # establish the left edge and spacing of a horizontal body line.
        if cm[1] or cm[2] or tm[1] or tm[2] or "\n" in text.strip():
            size = 0
        for i, part in enumerate(text.split("\n")):
            if i:
                lines.append([])
            if part:
                lines[-1].append(_Run(part, x, y, size * tm[3] * cm[3]))

    plain = page.extract_text(visitor_text=collect, visitor_operand_before=remember_position) or ""
    return plain, lines


def _pdf_blocks(page: PageObject) -> list[str]:
    plain, lines = _plain_with_positions(page)
    plain_lines = plain.splitlines()
    if not plain.strip():
        return plain_lines
    try:
        layout = page.extract_text(extraction_mode="layout")
    except Exception:
        # A page readable in plain mode may have unsupported layout operations.
        return _positioned_blocks(plain, lines)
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
            return _positioned_blocks(plain, lines)
    return _join_pdf_rows(rows, has_columns=has_columns)


def _split_distant_runs(line: list[_Run]) -> Iterator[list[_Run]]:
    """Plain extraction can collapse a gutter or omit an upward line break."""
    start = width = 0
    last = None
    for i, run in enumerate(line):
        # Some PDF readers report no position for individual words. Keep the
        # text and count it towards the maximum width between known positions.
        if run.text.strip() and (run.x or run.y):
            if last and last.size > 0:
                dx = run.x - last.x
                if (dx < -last.size or dx > (width + 2) * last.size
                        or abs(run.y - last.y) > 0.8 * last.size):
                    yield line[start:i]
                    start = i
            last = run
            width = 0
        width += len(run.text)
    yield line[start:]


def _positioned_blocks(plain: str, lines: list[list[_Run]]) -> list[str]:
    """Keep PDF order and original text. Never jump over an intervening line."""
    if "\n".join("".join(r.text for r in line) for line in lines) != plain:
        return plain.splitlines()
    rows: list[list[tuple[int, str]]] = []
    previous = None
    cells = (cell for row in lines for cell in _split_distant_runs(row))
    for line in cells:
        visible = [r for r in line if r.text.strip()]
        if not visible:
            previous = None
            rows.append([])
            continue
        first = visible[0]
        if len(visible) > 1 and _LIST_START.fullmatch(first.text.strip()):
            first = visible[1]  # hanging bullet, followed by the body margin
        # A blank row breaks a run. Allow normal leading, but not a paragraph
        # gap, an upward jump, a change of type size or an uncertain baseline.
        if (previous is None or first.size <= 0 or abs(first.size - previous.size) > 0.5
                or not 0.8 * first.size <= previous.y - first.y <= 1.6 * first.size):
            rows.append([])
        rows.append([(round(first.x), "".join(r.text for r in line).strip())])
        previous = first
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


def _analyze_input(path: Path) -> Analysis:
    if path.suffix.casefold() == ".pdf":
        return _analyze_blocks(_pdf_pages(path, _pdf_blocks))
    return analyze_pages(read_pages(path))


def _batch_reports(inputs: Sequence[Path]) -> Iterator[tuple[str, Analysis | str]]:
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
            outcome = _analyze_input(path)
        except (InputError, UnicodeError) as exc:
            outcome = str(exc)
        except OSError as exc:
            outcome = exc.strerror or "无法读取输入文件。"
        yield source, outcome


def _write_batch(inputs: Sequence[Path], destination: Path) -> int:
    if destination.exists() or destination.is_symlink():
        raise FileExistsError
    # Stage the complete CSV before creating the user-selected output file.
    with TemporaryFile(mode="w+", encoding="utf-8-sig", newline="") as staged:
        failures = write_csv(staged, _batch_reports(inputs))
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
    parser = argparse.ArgumentParser(description="离线筛查研报预测修订，生成单份 Markdown 或批量 CSV。")
    parser.add_argument("inputs", metavar="INPUT", type=Path, nargs="+",
                        help=".txt、.md 或 .pdf 文件；批量模式也接受目录")
    parser.add_argument("--csv", action="store_true", help="批量处理文件，使用 -o 指定新的 CSV 文件")
    parser.add_argument("-o", "--output", metavar="OUTPUT", type=Path,
                        help="创建新的 Markdown 或 CSV 文件，不覆盖已有路径")
    args = parser.parse_intermixed_args(argv)
    if args.csv:
        if args.output is None or str(args.output) == "-":
            parser.error("批量 CSV 需要使用 -o 指定新的输出文件。")
    elif len(args.inputs) != 1:
        parser.error("处理多个输入请使用 --csv，并用 -o 指定输出文件。")
    try:
        if args.csv:
            failures = _write_batch(args.inputs, args.output)
            if failures:
                print(f"CSV 已生成，其中 {failures} 份文件读取失败，原因见表内。", file=sys.stderr)
                return 2
            return 0
        report = render_markdown(_analyze_input(args.inputs[0]))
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
    except (InputError, OSError, UnicodeError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    return 0
