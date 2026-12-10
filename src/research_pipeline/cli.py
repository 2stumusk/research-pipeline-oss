"""Local file input and UTF-8 Markdown output; no network or model clients."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, TypeVar

from .engine import _analyze_blocks, analyze_pages, render_markdown

if TYPE_CHECKING:
    from pypdf import PageObject


_PageContent = TypeVar("_PageContent")
# Layout mode uses spaces to represent the horizontal gutter between text runs.
_COLUMN_GAP = re.compile(r" {3,}")
_LIST_START = re.compile(
    r"(?:[•●▪■◆]|[-*]\s|[（(][0-9一二三四五六七八九十]+[）)]|[0-9一二三四五六七八九十]+、|[0-9]+\.\s)"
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


def _pdf_blocks(page: PageObject) -> list[str]:
    plain = page.extract_text() or ""
    plain_lines = plain.splitlines()
    if not plain.strip():
        return plain_lines
    try:
        layout = page.extract_text(extraction_mode="layout")
    except Exception:
        # A page readable in plain mode may have unsupported layout operations.
        return plain_lines
    if layout.split() != plain.split():
        # Keep the original extraction if layout mode drops or reorders text.
        return plain_lines

    layout_lines = layout.splitlines()
    if any(_COLUMN_GAP.search(line.strip()) for line in layout_lines):
        # Keep both sides of a wide horizontal gap separate, as well as all rows
        # on this page. A plain extraction can collapse a gutter to one space.
        return [cell for line in layout_lines for cell in _COLUMN_GAP.split(line.strip())]

    blocks: list[list[str]] = []
    previous_indent = None
    for line in layout_lines:
        text = line.strip()
        if not text:
            previous_indent = None
            continue
        indent = len(line) - len(line.lstrip())
        if (indent == previous_indent and not blocks[-1][-1].endswith(_LINE_END)
                and not _LIST_START.match(text)):
            blocks[-1].append(text)
        else:
            blocks.append([text])
        previous_indent = indent
    return ["\n".join(block) for block in blocks]


def read_pages(path: Path) -> list[str]:
    if not path.is_file():
        raise InputError("输入必须是现有的普通文件。")
    extension = path.suffix.casefold()
    if extension in {".txt", ".md"}:
        try:
            return path.read_text(encoding="utf-8-sig").split("\f")
        except UnicodeDecodeError as exc:
            raise InputError("文本文件不是有效的 UTF-8，请先转换编码。") from exc
    if extension == ".pdf":
        return _pdf_pages(path, lambda page: page.extract_text() or "")
    raise InputError("不支持此文件类型；请提供 UTF-8 .txt/.md 或带文字层的 .pdf。")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="离线筛查明确的研报预测修订，并生成 Markdown。")
    parser.add_argument("input", metavar="INPUT", type=Path, help="输入的 .txt、.md 或 .pdf")
    parser.add_argument("-o", "--output", metavar="OUTPUT.md", type=Path,
                        help="创建新的 UTF-8 Markdown 文件（默认标准输出；不覆盖已有路径）")
    args = parser.parse_args(argv)
    try:
        if args.input.suffix.casefold() == ".pdf":
            analysis = _analyze_blocks(_pdf_pages(args.input, _pdf_blocks))
        else:
            analysis = analyze_pages(read_pages(args.input))
        report = render_markdown(analysis)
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
