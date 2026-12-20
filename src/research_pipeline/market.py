"""Match a dated A-share report to daily closes without using its filename."""
from __future__ import annotations

from bisect import bisect_left
import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from functools import lru_cache
from http.client import HTTPException
import json
from pathlib import Path
import re
import unicodedata
from urllib.request import urlopen

COLUMNS = ("股票代码", "报告日期", "行业指数", "行情来源", "窗口", "起日", "止日",
           "个股起价", "个股止价", "指数起点", "指数止点", "个股收益%", "行业收益%", "超额百分点")
_INPUT = ["股票代码", "日期", "前复权收盘", "行业指数", "指数收盘"]
_CODE = re.compile(
    r"(?:(?P<bracket>\()|(?:股票|证券|公司)代码[ \t]*:?[ \t]*|^)[ \t]*"
    r"(?P<code>[0-9]{6})(?:\.(?P<market>SH|SZ|BJ))?[ \t]*(?(bracket)\)|(?=$|[,，;；]|报告日期|发布日期))",
    re.M | re.I,
)
_DATE = re.compile(
    r"(?:^[ \t#]*(?:(?:日期|发布)[ \t]*:?[ \t]*)?|(?:报告日期|发布日期|发布时间)[ \t]*:?[ \t]*)"
    r"(20[0-9]{2})[ \t]*[年./-][ \t]*([0-9]{1,2})[ \t]*[月./-][ \t]*([0-9]{1,2})[ \t]*日?[ \t]*$", re.M
)


class MarketError(ValueError):
    """Missing or ambiguous evidence; never substitute another stock or date."""


def identity(page: str) -> tuple[str, date]:
    header = unicodedata.normalize("NFKC", page[:300]).replace("\r", "")
    codes = [(m["code"], m["market"]) for m in _CODE.finditer(header)]
    dates = set(_DATE.findall(header))
    if len({code for code, _ in codes}) != 1 or len(dates) != 1:
        raise MarketError("首页股票代码或报告日期缺失或不唯一。")
    code = codes[0][0]
    exchange = "SH" if code.startswith("6") else "SZ"
    if not code.startswith(("00", "30", "60", "68")) or any(
            suffix and suffix.upper() != exchange for _, suffix in codes):
        raise MarketError("股票代码不支持或交易所不符。")
    try:
        return code, date(*map(int, dates.pop()))
    except ValueError as exc:
        raise MarketError("报告日期无效。") from exc


def _close(value) -> Decimal:
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,10})?", str(value)):
        raise MarketError("收盘值格式无效。")
    price = Decimal(value)
    if price <= 0:
        raise MarketError("收盘值必须为正数。")
    return price


def _get(url):
    with urlopen(url, timeout=10) as response:
        return json.load(response, parse_float=Decimal)


@lru_cache(maxsize=64)
def _benchmark(index, start, end):
    bench = _get("https://www.csindex.com.cn/csindex-home/perf/index-perf"
                 f"?indexCode={index}&startDate={start:%Y%m%d}&endDate={end:%Y%m%d}")
    if str(bench["code"]) != "200":
        raise MarketError("行情源未成功返回。")
    levels = {}
    for row in bench["data"]:
        raw = row["tradeDate"]
        day = date.fromisoformat(f"{raw[:4]}-{raw[4:6]}-{raw[6:]}")
        if row["indexCode"] != index or day in levels or not start <= day <= end:
            raise MarketError("指数代码不符或日期重复、越界。")
        # CSI can echo a weekend query boundary with the next session's level.
        if day.weekday() < 5:
            levels[day] = _close(row["close"])
    return levels


@lru_cache(maxsize=64)
def _online(code, index, published):
    today = datetime.now(timezone(timedelta(hours=8))).date()
    start = published - timedelta(days=50)
    end = min(published + timedelta(days=50), today - timedelta(days=1))
    if published > today:
        raise MarketError("报告日期晚于当前日期。")
    ticker = ("sh" if code.startswith("6") else "sz") + code
    try:
        stock = _get("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
                     f"?param={ticker},day,{start},{end},120,qfq")
        if stock["code"] != 0:
            raise MarketError("行情源未成功返回。")
        prices = {}
        for row in stock["data"][ticker]["qfqday"]:
            day = date.fromisoformat(row[0])
            if day in prices or not start <= day <= end:
                raise MarketError("个股行情日期重复或越界。")
            # Zero volume is not a traded close.
            prices[day] = _close(row[2]) if Decimal(str(row[5])) > 0 else None
        levels = _benchmark(index, start, end)
        if not prices or not levels or prices.keys() - levels.keys():
            raise MarketError("缺少前复权行情或行业指数交易日。")
        return index, prices, levels
    except MarketError:
        raise
    except (OSError, HTTPException, KeyError, IndexError, TypeError, ValueError, InvalidOperation) as exc:
        raise MarketError("行情请求失败或未返回有效的前复权日线和行业指数。") from exc


def read_market(path: Path):
    stocks, indices = {}, {}
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, strict=True)
            if reader.fieldnames != _INPUT:
                raise MarketError("行情表头必须为 " + ",".join(_INPUT))
            for row in reader:
                code, raw, close, index, level = (row[k] for k in _INPUT)
                if (None in row or not re.fullmatch(r"[036][0-9]{5}", code or "")
                        or not re.fullmatch(r"[0-9]{6}", index or "")):
                    raise MarketError("行情列数或代码无效。")
                day = date.fromisoformat(raw)
                levels = indices.setdefault(index, {})
                previous, prices, _ = stocks.setdefault(code, (index, {}, levels))
                value = _close(level)
                if (previous != index or day in prices or levels.get(day, value) != value
                        or day.isoformat() != raw or day.weekday() >= 5):
                    raise MarketError("行情日期重复、无效或行业基准冲突。")
                levels[day] = value
                prices[day] = _close(close) if close else None
    except MarketError:
        raise
    except (ValueError, TypeError, csv.Error) as exc:
        raise MarketError("行情文件格式无效。") from exc
    if not stocks:
        raise MarketError("行情文件为空。")
    return stocks


def _percent(value):
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return str(rounded) if rounded else "0.00"


def performance(page, *, industry=None, market=None):
    source = "腾讯证券前复权 / 中证指数" if industry else "本地前复权 / 行业指数"
    base = {"行情来源": source}
    try:
        code, published = identity(page)
        base.update(股票代码=code, 报告日期=str(published))
        if industry:
            base["行业指数"] = industry
            index, prices, levels = _online(code, industry, published)
        else:
            if code not in market:
                raise MarketError("行情表中未找到该股票。")
            index, prices, levels = market[code]
        base["行业指数"] = index
    except MarketError as exc:
        return [{**base, "复核原因": str(exc)}]

    days = sorted(levels)
    # Anchor both sides at the last benchmark close strictly before publication.
    anchor = bisect_left(days, published) - 1
    results = []
    for side in (-1, 1):
        for n in (1, 5, 20):
            lo, hi = sorted((anchor, anchor + side * n))
            row = dict(base, 窗口=("前" if side < 0 else "后") + str(n))
            results.append(row)
            if lo < 0 or hi >= len(days) or published > days[-1]:
                row["复核原因"] = "行业交易日覆盖不足。"
                continue
            first, last = days[lo], days[hi]
            row.update(起日=str(first), 止日=str(last))
            if any(prices.get(day) is None for day in days[lo:hi + 1]):
                row["复核原因"] = "窗口内个股停牌或缺少行情。"
                continue
            with localcontext() as ctx:
                ctx.prec = 50
                stock = (prices[last] / prices[first] - 1) * 100
                sector = (levels[last] / levels[first] - 1) * 100
                row.update(个股起价=str(prices[first]), 个股止价=str(prices[last]),
                           指数起点=str(levels[first]), 指数止点=str(levels[last]),
                           超额百分点=_percent(stock - sector))
                row["个股收益%"], row["行业收益%"] = _percent(stock), _percent(sector)
    return results
