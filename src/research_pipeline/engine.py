"""A deliberately small, auditable screen. It never infers a missing baseline."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext
import re
import unicodedata
from collections.abc import Iterable


@dataclass(frozen=True)
class Revision:
    page: int
    period: str
    metric: str
    old: Decimal
    new: Decimal
    delta: Decimal
    unit: str
    delta_unit: str
    quote: str


@dataclass(frozen=True)
class ReviewItem:
    page: int
    quote: str
    reason: str


@dataclass(frozen=True)
class Analysis:
    pages_read: int
    revisions: tuple[Revision, ...]
    review: tuple[ReviewItem, ...]


# Match only a small vocabulary; aliases map to a label and a unit family.
_METRICS = {
    "营业收入": ("营业收入", "amount"), "营收": ("营业收入", "amount"),
    "归母净利润": ("归母净利润", "amount"), "净利润": ("净利润", "amount"),
    "营业利润": ("营业利润", "amount"), "毛利率": ("毛利率", "rate"),
    "净利率": ("净利率", "rate"), "营业利润率": ("营业利润率", "rate"),
    "每股收益": ("每股收益", "share"), "EPS": ("每股收益", "share"),
    "目标价": ("目标价", "share"),
}
_AMOUNTS = {
    "元", "万元", "亿元", "百万元", "十亿元", "元人民币", "万元人民币",
    "亿元人民币", "美元", "万美元", "亿美元", "百万美元", "十亿美元",
    "港元", "万港元", "亿港元", "百万港元", "十亿港元",
}
_PER_SHARE = {"元", "美元", "港元", "元/股", "美元/股", "港元/股"}
_BY_FAMILY = {"amount": _AMOUNTS, "share": _PER_SHARE, "rate": {"%"}}


def _alternatives(words: Iterable[str]) -> str:
    return "|".join(re.escape(x) for x in sorted(words, key=lambda x: (-len(x), x)))


_METRIC = re.compile(_alternatives(_METRICS), re.IGNORECASE)
_UNIT = _alternatives(_AMOUNTS | _PER_SHARE | {"%"})
_YEAR = r"(?:19|20)[0-9]{2}"
_PART = r"(?:Q[1-4]|H[12]|第?[一二三四1-4]季(?:度)?|上半年度?|下半年度?|全年)"
_PERIOD = re.compile(
    rf"(?<![0-9A-Za-z])(?:FY\s*{_YEAR}(?:财年|年度|年)?(?:\s*{_PART})?|"
    rf"{_YEAR}(?:财年|年度|年)(?:\s*{_PART})?|{_YEAR}\s*{_PART})(?![0-9])",
    re.IGNORECASE,
)
_FORECAST = re.compile(r"预测|预计|预估|预期|指引|目标价")
_REVISION = re.compile(r"上调|下调|上修|下修|调高|调低|调升|调降|提高至|降低至|调整[至为到]|修订[至为到]")
_UNCONFIRMED_REVISION = re.compile(r"建议|供\s*讨论|传闻")
_QUALIFIER = re.compile(
    r"假设|假如|如果|倘若|若|情景|情形|可能|或将|计划|拟将|拟从|拟由|拟上|拟下|"
    r"尚未|未(?!来)|并非|并不|不要|不应|不再|不会|不打算|不准备|不予|不得|并无|无意|没有|维持|否认|谣传|不排除|是否|请勿|有望|区间|上下限|"
    r"至少|不超过|不少于|大约|约为|约从|约由|超过|低于|不高于|介于|近似|左右|大致|"
    r"同比|环比|分别|各自|依次|共识|一致预期|中位数|不变价|CAGR|扣非|经调整|调整后|Non[ -]?(?:GAAP|IFRS)", re.IGNORECASE,
)
# Do not lose narrower period qualifiers or turn a range into a single year.
_EXTRA_PERIOD = re.compile(
    r"(?:[0-9]{2,4}\s*(?:至|[/~～–—-])\s*[0-9]{2,4})|"
    r"(?:上旬|中旬|下旬|前[一二三四五六七八九十0-9]+个?[月季]|[一二三四五六七八九十0-9]+月份?|"
    r"去年|今年|明年|前年|后年|次年|下季度|本季度)"
)
_NUMBER = r"[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
_UP = {"上调", "上修", "调高", "调升", "提高"}
_DOWN = {"下调", "下修", "调低", "调降", "降低"}
_VERB = _alternatives(_UP | _DOWN | {"调整", "修订"})
_PAIR = re.compile(
    rf"(?:从|由)\s*(?P<old>{_NUMBER})\s*(?P<ou>{_UNIT})\s*"
    rf"(?P<verb>{_VERB})\s*(?:至|到|为)\s*(?P<new>{_NUMBER})\s*(?P<nu>{_UNIT})"
)
_PARENTHETICAL_PAIR = re.compile(
    rf"(?:至|到|为)\s*(?P<new>{_NUMBER})\s*(?P<nu>{_UNIT})\s*"
    rf"\(\s*原(?:预测)?为\s*(?P<old>{_NUMBER})\s*(?P<ou>{_UNIT})\s*\)"
)
# Final punctuation is part of the quote. Each block is bounded by its input layout.
_SENTENCE = re.compile(r"[^。！？!?；;]+[。！？!?；;]?")
_CJK = r"[\u3400-\u9fff]"
_CJK_WRAP = re.compile(rf"(?<={_CJK})\n|\n(?={_CJK})")


def _check(page: int, quote: str) -> Revision | ReviewItem | None:
    s = unicodedata.normalize("NFKC", quote)
    # Keep the evidence as extracted. A soft wrap next to Chinese text can fall
    # inside a word, but a wrap between digits must not create a new number.
    s = _CJK_WRAP.sub("", s).replace("\n", " ")
    if not (_FORECAST.search(s) or _REVISION.search(s)):
        return None

    def hold(reason: str) -> ReviewItem:
        return ReviewItem(page, quote, reason)

    if not _FORECAST.search(s):
        return hold("未明确说明是预测或指引，不能当作预测修订。")
    if len(s) > 1200:
        return hold("语句过长，建议按原版版面核对。")
    if _QUALIFIER.search(s) or s.endswith(("?", "？")):
        return hold("含条件、比较、限定或不确定措辞。")
    if _UNCONFIRMED_REVISION.search(s):
        return hold("含建议、讨论方案或传闻，需核实是否已作出修订。")
    periods = list(_PERIOD.finditer(s))
    if len(periods) != 1:
        return hold("未识别到唯一明确的预测期间。")
    metrics = list(_METRIC.finditer(s))
    if len(metrics) != 1:
        return hold("未识别到唯一支持的指标。")
    key = metrics[0].group()
    metric, family = _METRICS[key.upper() if key.upper() == "EPS" else key]

    pairs = list(_PAIR.finditer(s))
    parenthetical_pairs = list(_PARENTHETICAL_PAIR.finditer(s))
    if len(pairs) + len(parenthetical_pairs) != 1:
        return hold("未找到唯一且完整的“从旧值和单位调整至新值和单位”。")
    m = (pairs or parenthetical_pairs)[0]
    period = periods[0]
    prefix = s[:m.start()]
    forecast_context = prefix if parenthetical_pairs else s
    forecasts = list(_FORECAST.finditer(forecast_context))
    if not forecasts:
        return hold("未明确说明是预测或指引，不能当作预测修订。")

    # Remove the anchors to verify that the pair belongs to this metric.
    anchors = [period, metrics[0], *forecasts]
    if parenthetical_pairs:
        verbs = list(re.finditer(_VERB, prefix))
        if len(verbs) != 1:
            return hold("括号注明了旧值，但未找到唯一明确的修订动作。")
        (action,) = verbs
        anchors.append(action)
        verb = action.group()
        # Check the whole prefix for an extra baseline before the action.
        bridge_start = 0
    else:
        verb = m["verb"]
        bridge_start = min(a.start() for a in anchors)
    if any(a.end() > m.start() for a in anchors) or re.search(r"[,，:：]", prefix):
        return hold("指标、期间与数值分属不同分句，不能可靠配对。")
    residual = list(prefix)
    for a in anchors:
        residual[a.start():a.end()] = " " * (a.end() - a.start())
    bridge = "".join(residual[bridge_start:])
    if not re.fullmatch(r"(?:\s|的|将|已|我们|本公司|公司|对)*", bridge):
        return hold("指标与数值之间含其他内容，不能可靠配对。")
    context = prefix[:period.start()] + prefix[period.end():]
    if (_EXTRA_PERIOD.search(context) or re.search(r"(?:19|20)[0-9]{2}", context)
            or re.match(r"\s*(?:[/~～–—-]|至)\s*[0-9]", s[period.end():])):
        return hold("期间含范围、月份或相对日期，不能按单一期间比较。")
    if s[m.end():].strip().strip("。.!！；;"):
        return hold("新值后还有说明或其他单位，需核对比较口径。")
    if m["ou"] != m["nu"] or m["ou"] not in _BY_FAMILY[family]:
        return hold("新旧单位不同，或单位与指标不符；未换算。")
    if max(len(m["old"]), len(m["new"])) > 45:
        return hold("数值长度异常，需核对。")
    old, new = (Decimal(m[name].replace(",", "")) for name in ("old", "new"))
    if new == old:
        return hold("新旧值相同，不构成数值修订。")
    if (verb in _UP and new <= old) or (verb in _DOWN and new >= old):
        return hold("修订方向与原文数值矛盾。")
    with localcontext() as ctx:
        ctx.prec = 100  # input precision is bounded above
        delta = new - old
    unit = m["ou"]
    return Revision(page, period.group(), metric, old, new, delta, unit,
                    "百分点" if unit == "%" else unit, quote)


def analyze_pages(pages: Iterable[str]) -> Analysis:
    """Screen each page independently. Monetary deltas are absolute, not growth rates."""
    if isinstance(pages, str):
        raise TypeError("analyze_pages expects an iterable of page strings, not one string")

    def text_blocks() -> Iterable[list[str]]:
        for text in pages:
            if not isinstance(text, str):
                raise TypeError("every page must be text")
            yield re.split(r"[\r\n]+", text)

    return _analyze_blocks(text_blocks())


def _analyze_blocks(pages: Iterable[list[str]]) -> Analysis:
    revisions: list[Revision] = []
    review: list[ReviewItem] = []
    count = 0
    for count, blocks in enumerate(pages, start=1):
        if not any(block.strip() for block in blocks):
            review.append(ReviewItem(count, "", "本页没有可提取的文字；未进行 OCR。"))
            continue
        for block in blocks:
            for match in _SENTENCE.finditer(block):
                quote = match.group().strip()
                row = _check(count, quote)
                if isinstance(row, Revision):
                    revisions.append(row)
                elif row is not None:
                    review.append(row)
    return Analysis(count, tuple(revisions), tuple(review))


def _display_number(n: Decimal) -> str:
    text = format(n, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _quote_block(text: str) -> str:
    # Source text is untrusted. A longer fence renders it literally, not as HTML or links.
    longest = max((len(run) for run in re.findall(r"~+", text)), default=0)
    fence = "~" * max(3, longest + 1)
    return f"{fence}\n{text}\n{fence}"


def render_markdown(report: Analysis) -> str:
    """Render document-relative, one-based page labels; never expose host paths."""
    out = ["# 研报预测修订筛查", "", "## 已核对的预测修订", ""]
    if not report.revisions:
        out.append("没有命中本工具的明确修订句式；这不等于原文没有修订。")
    for item in report.revisions:
        sign = "+" if item.delta > 0 else ""
        out.extend([f"- **p. {item.page} · {item.period} · {item.metric}**："
                    f"{_display_number(item.old)}{item.unit} → {_display_number(item.new)}{item.unit}"
                    f"（{sign}{_display_number(item.delta)}{item.delta_unit}）",
                    "", _quote_block(item.quote), ""])
    out.extend(["", "## 待人工复核", ""])
    if not report.review:
        out.append("无。")
    for item in report.review:
        out.append(f"- **p. {item.page}**：{item.reason}")
        if item.quote:
            out.extend(["", _quote_block(item.quote)])
        out.append("")
    out.extend(["", "## 读取范围与口径", "",
                f"- 页数：{report.pages_read}；明确修订：{len(report.revisions)}；待复核：{len(report.review)}。",
                "- 仅按单页单句筛查支持的中文预测表达，不换算币种或规模，不跨页补全基准。",
                "- 差额为新值减旧值；百分比的差额以百分点表示。不验证预测是否正确，不构成投资建议。"])
    return "\n".join(out).rstrip() + "\n"
