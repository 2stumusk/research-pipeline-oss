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
    market: tuple[dict[str, str], ...] = ()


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
_YEAR_LIST = rf"(?:{_YEAR}(?:\s*年)?\s*[/、]\s*)+{_YEAR}\s*年"
_YEAR_RANGE_SEPARATOR = r"[-–—至]"
_YEAR_RANGE = rf"{_YEAR}\s*{_YEAR_RANGE_SEPARATOR}\s*{_YEAR}\s*年"
_MULTI_YEAR_PERIOD = re.compile(rf"(?<![0-9A-Za-z])(?:{_YEAR_LIST}|{_YEAR_RANGE})")
_FORECAST = re.compile(r"预测|预计|预估|预期|指引|目标价")
_BASELINE_HINT = re.compile(
    r"原为|原值|旧值|原预测|原预计|原预期|前值|此前(?:为|预测|预计)|调整前|修订前|上次预测|上期预测"
)
_COMPARISON = re.compile(r"(?:[高低]于|符合|不及|超出?)(?:此前|市场|我们)?预期")
_QUANTITY = re.compile(rf"[0-9]\s*(?:{_UNIT})")
_REVISION = re.compile(r"上调|下调|上修|下修|调高|调低|调升|调降|提高至|降低至|调整[至为到]|修订[至为到]")
_UNCONFIRMED_REVISION = re.compile(r"建议|供\s*讨论|传闻")
_QUALIFIER = re.compile(
    r"假设|假如|如果|倘若|若|情景|情形|可能|或将|计划|拟将|拟从|拟由|拟上|拟下|"
    r"尚未|未(?!来)|并非|并不|不要|不应|不再|不会|不打算|不准备|不予|不得|并无|无意|没有|维持|否认|谣传|不排除|是否|请勿|有望|区间|上下限|"
    r"至少|不超过|不少于|大约|约为|约从|约由|超过|低于|不高于|介于|近似|左右|大致|"
    r"同比|环比|各自|依次|共识|一致预期|中位数|不变价|CAGR|扣非|经调整|调整后|Non[ -]?(?:GAAP|IFRS)", re.IGNORECASE,
)
# Do not lose narrower period qualifiers or turn a range into a single year.
_EXTRA_PERIOD = re.compile(
    r"(?:[0-9]{2,4}\s*(?:至|[/~～–—-])\s*[0-9]{2,4})|"
    r"(?:上旬|中旬|下旬|前[一二三四五六七八九十0-9]+个?[月季]|[一二三四五六七八九十0-9]+月份?|"
    r"去年|今年|明年|前年|后年|次年|下季度|本季度)"
)
_NUMBER = r"[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
_VALUE_SEPARATOR = r"\s*[/、]\s*"
_NUMBER_LIST = rf"{_NUMBER}(?:{_VALUE_SEPARATOR}{_NUMBER})*"
_UP = {"上调", "上修", "调高", "调升", "提高"}
_DOWN = {"下调", "下修", "调低", "调降", "降低"}
_VERB = _alternatives(_UP | _DOWN | {"调整", "修订"})


def _pair_patterns(values: str, baseline: str) -> tuple[re.Pattern[str], re.Pattern[str]]:
    old = rf"(?P<old>{values})\s*(?P<ou>{_UNIT})"
    new = rf"(?:至|到|为)\s*(?P<new>{values})\s*(?P<nu>{_UNIT})"
    return (
        re.compile(rf"(?:从|由)\s*{old}\s*(?P<verb>{_VERB})\s*{new}"),
        re.compile(rf"{new}\s*\(\s*{baseline}\s*{old}\s*\)"),
    )


_PAIR, _PARENTHETICAL_PAIR = _pair_patterns(_NUMBER, r"原(?:预测)?为")
_MULTI_PAIR, _MULTI_PARENTHETICAL_PAIR = _pair_patterns(
    _NUMBER_LIST, r"(?:原(?:预测|值)?为|前值(?:为|:)|此前为|调整前为)",
)
# A trailing PE note has its own numbers and may have its own years.
_PE_NOTE = re.compile(
    rf",\s*对应\s*(?:(?:{_YEAR_LIST}|{_YEAR_RANGE}|{_YEAR}\s*年)\s*)?"
    rf"PE\s*(?:分别)?为\s*{_NUMBER_LIST}\s*倍[\s。.!！；;]*$",
    re.IGNORECASE,
)
# Final punctuation is part of the quote. Each block is bounded by its input layout.
_SENTENCE = re.compile(r"[^。！？!?；;]+[。！？!?；;]?")
_CJK = r"[\u3400-\u9fff]"
_CJK_WRAP = re.compile(rf"(?<={_CJK})\n|\n(?={_CJK})")
_PDF_WORD_GAP = re.compile(rf"(?<={_CJK}) (?={_CJK})")
_REASON = re.compile(
    r"^(?:盈利预测与投资评级:\s*)?由于[^:;!?]+?,\s*(?=我们(?:上调|下调))"
)


def _matching_text(quote: str, *, pdf: bool) -> str:
    s = unicodedata.normalize("NFKC", quote)
    # Keep the evidence as extracted. A soft wrap next to Chinese text can fall
    # inside a word, but a wrap between digits must not create a new number.
    s = _CJK_WRAP.sub("", s).replace("\n", " ")
    return _PDF_WORD_GAP.sub("", s) if pdf else s


def _check(page: int, quote: str, s: str, *, pdf: bool) -> tuple[Revision, ...] | ReviewItem:
    def hold(reason: str) -> ReviewItem:
        return ReviewItem(page, quote, reason)

    if not _FORECAST.search(s):
        return hold("未明确说明是预测或指引，不能当作预测修订。")
    if len(s) > 1200:
        return hold("语句过长，建议按原版版面核对。")
    note = _PE_NOTE.search(s)
    statement = s[:note.start()] if note else s
    # A comparison with earlier expectations can explain a revision. Keep the
    # full evidence, and only parse the explicit action after a causal clause.
    reason = _REASON.match(statement) if pdf else None
    if reason and _MULTI_YEAR_PERIOD.search(statement, reason.end()):
        context = reason.group().replace("低于我们预期", "")
        if not (_QUALIFIER.search(context) or _REVISION.search(context)
                or _UNCONFIRMED_REVISION.search(context) or re.search(r"\d", context)):
            s = s[reason.end():]
            statement = statement[reason.end():]
    multi_periods = list(_MULTI_YEAR_PERIOD.finditer(statement))
    if _QUALIFIER.search(s) or s.endswith(("?", "？")) or (not multi_periods and "分别" in s):
        return hold("含条件、比较、限定或不确定措辞。")
    if _UNCONFIRMED_REVISION.search(s):
        return hold("含建议、讨论方案或传闻，需核实是否已作出修订。")
    if multi_periods:
        s = statement
        periods = multi_periods
        pair_pattern, parenthetical_pattern = _MULTI_PAIR, _MULTI_PARENTHETICAL_PAIR
    else:
        periods = list(_PERIOD.finditer(s))
        pair_pattern, parenthetical_pattern = _PAIR, _PARENTHETICAL_PAIR
    if len(periods) != 1:
        return hold("未识别到唯一明确的预测期间。")
    (period,) = periods
    if multi_periods and re.match(rf"\s*{_PART}", s[period.end():], re.IGNORECASE):
        return hold("多年度配对只支持按年比较，原句另有限定期间。")
    metrics = list(_METRIC.finditer(s))
    if len(metrics) != 1:
        return hold("未识别到唯一支持的指标。")
    key = metrics[0].group()
    metric, family = _METRICS[key.upper() if key.upper() == "EPS" else key]

    pairs = list(pair_pattern.finditer(s))
    parenthetical_pairs = list(parenthetical_pattern.finditer(s))
    if len(pairs) + len(parenthetical_pairs) != 1:
        return hold("未找到唯一且完整的“从旧值和单位调整至新值和单位”。")
    m = (pairs or parenthetical_pairs)[0]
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
    else:
        verb = m["verb"]
    # Check the whole prefix for an extra baseline or a partially matched year list.
    bridge_start = 0 if parenthetical_pairs or multi_periods else min(a.start() for a in anchors)
    if any(a.end() > m.start() for a in anchors) or re.search(r"[,，:：]", prefix):
        return hold("指标、期间与数值分属不同分句，不能可靠配对。")
    residual = list(prefix)
    for a in anchors:
        residual[a.start():a.end()] = " " * (a.end() - a.start())
    bridge = "".join(residual[bridge_start:])
    if not re.fullmatch(r"(?:\s|的|将|已|我们|本公司|公司|对|分别)*", bridge):
        return hold("指标与数值之间含其他内容，不能可靠配对。")
    context = prefix[:period.start()] + prefix[period.end():]
    if (_EXTRA_PERIOD.search(context) or re.search(r"(?:19|20)[0-9]{2}", context)
            or re.match(r"\s*(?:[/~～–—-]|至)\s*[0-9]", s[period.end():])):
        return hold("期间含范围、月份或相对日期，不能按单一期间比较。")
    if s[m.end():].strip().strip("。.!！；;"):
        return hold("新值后还有说明或其他单位，需核对比较口径。")
    unit = m["ou"]
    if unit != m["nu"] or unit not in _BY_FAMILY[family]:
        return hold("新旧单位不同，或单位与指标不符；未换算。")

    labels = [period.group()]
    if multi_periods:
        years = [int(year) for year in re.findall(_YEAR, period.group())]
        if len(set(years)) != len(years):
            return hold("预测年度重复，不能逐年配对。")
        if re.search(_YEAR_RANGE_SEPARATOR, period.group()):
            years = list(range(years[0], years[-1] + 1))
        if len(years) < 2:
            return hold("预测年度范围无效，不能逐年配对。")
        labels = [f"{year}年" for year in years]
    old_values = re.split(_VALUE_SEPARATOR, m["old"])
    new_values = re.split(_VALUE_SEPARATOR, m["new"])
    if not len(labels) == len(old_values) == len(new_values):
        return hold("预测年度、新值和旧值的数量不一致，不能逐年配对。")

    revisions = []
    delta_unit = "百分点" if unit == "%" else unit
    with localcontext() as ctx:
        ctx.prec = 100  # input precision is bounded above
        for label, old_text, new_text in zip(labels, old_values, new_values):
            if max(len(old_text), len(new_text)) > 45:
                return hold("数值长度异常，需核对。")
            old, new = Decimal(old_text.replace(",", "")), Decimal(new_text.replace(",", ""))
            if new == old:
                return hold("新旧值相同，不构成数值修订。")
            if (verb in _UP and new <= old) or (verb in _DOWN and new >= old):
                return hold("修订方向与原文数值矛盾。")
            revisions.append(Revision(page, label, metric, old, new, new - old, unit, delta_unit, quote))
    return tuple(revisions)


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


def _analyze_blocks(pages: Iterable[list[str]], *, pdf: bool = False) -> Analysis:
    revisions: list[Revision] = []
    review: list[ReviewItem] = []
    forecasts: list[ReviewItem] = []
    count = 0
    for count, blocks in enumerate(pages, start=1):
        if not any(block.strip() for block in blocks):
            review.append(ReviewItem(count, "", "本页没有可提取的文字；未进行 OCR。"))
            continue
        for block in blocks:
            for match in _SENTENCE.finditer(block):
                quote = match.group().strip()
                s = _matching_text(quote, pdf=pdf)
                forecast = _FORECAST.search(s)
                metric = _METRIC.search(s)
                # Keep incomplete actions and baselines ahead of standalone
                # forecasts. Never join fragments or infer missing values.
                action = re.search(r"调整|修订|(?:提高|降低)[到为]", s)
                if (_REVISION.search(s) or (action and (forecast or metric))
                        or (_BASELINE_HINT.search(s) and (forecast or metric or _QUANTITY.search(s)))):
                    pending = review
                elif (forecast and metric and _QUANTITY.search(s)
                      and _FORECAST.search(_COMPARISON.sub("", s))):
                    pending = forecasts
                else:
                    continue
                result = _check(count, quote, s, pdf=pdf)
                if isinstance(result, ReviewItem):
                    pending.append(result)
                else:
                    revisions.extend(result)
    review.extend(forecasts)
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
    if report.market:
        first = report.market[0]
        out.extend(["", "## 署期前后行情", "",
                    f"第 1 页 · 股票代码 {first.get('股票代码', '未确定')} · 报告日期 {first.get('报告日期', '未确定')} · "
                    f"行业指数 {first.get('行业指数', '未确定')} · {first['行情来源']}", "",
                    "以署期前最后一个行业交易日收盘为基准。署期当天开市则计入后 1 日，未区分盘前盘后。"
                    "超额为个股收益减行业收益。", "",
                    "| 窗口（交易日） | 起日 → 止日 | 个股收盘 | 指数收盘 | 个股收益 | 行业收益 | 超额（百分点） |",
                    "|---|---|---|---|---:|---:|---:|"])
        for row in report.market:
            span = f"{row['起日']} → {row['止日']}" if "起日" in row else "—"
            if "复核原因" in row:
                out.append(f"| {row.get('窗口', '—')} | {span} | 待复核：{row['复核原因']} | — | — | — | — |")
            else:
                out.append(f"| {row['窗口']} | {span} | {row['个股起价']} → {row['个股止价']} | "
                           f"{row['指数起点']} → {row['指数止点']} | {row['个股收益%']}% | "
                           f"{row['行业收益%']}% | {row['超额百分点']} |")
    out.extend(["", "## 读取范围与口径", "",
                f"- 页数：{report.pages_read}；明确修订：{len(report.revisions)}；待复核：{len(report.review)}。",
                "- 仅按单页单句筛查支持的中文预测表达，不换算币种或规模，不跨页补全基准。",
                "- 差额为新值减旧值；百分比的差额以百分点表示。不验证预测是否正确，不构成投资建议。"])
    return "\n".join(out).rstrip() + "\n"
