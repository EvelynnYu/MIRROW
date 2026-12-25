"""Deterministic query routing for Memory V2 recall.

The bounded date and ordering grammar is adapted from AionsHome's active
memory-search routing (MIT).  MIRROW deliberately requires a caller-supplied
reference date instead of inventing a clock or logical-day boundary here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Literal

from .recall import RecallQuery, RecallSortMode

TimePrecision = Literal["none", "fuzzy", "relative_calendar", "explicit"]


_EXPLICIT_DATE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:(?P<year>\d{4})[年./-])?"
    r"(?P<month>\d{1,2})[月./-](?P<day>\d{1,2})日?(?!\d)"
)
_VERSION_PREFIX_RE = re.compile(r"(?:v(?:er(?:sion)?)?|版本)\s*$", re.I)
_MEASURE_UNIT_RE = re.compile(
    r"\s*(?:元|块|角|斤|两|克|千克|米|厘米|毫米|公里|升|毫升|小时|分钟|秒|倍|折|度|页|[%％]"
    r"|分(?=钱|的|左右|[，。！；、\s]|$)|(?:kg|mg|g|km|cm|mm|m|ml|l)(?![a-z]))", re.I)
_QUANTITY_PREFIX = re.compile(r"(?:[¥￥$€£]|(?:单价|原价|售价|价格|评分)\s*(?:是|为)?)[\s:：]*$")
_RELATIVE_DAY_RE = re.compile(r"大前天|前天|前晚|前夜|昨天|昨日|昨晚|昨夜|昨早|今天|今日|今早")
_DATE_RANGE_SEPARATOR_RE = re.compile(r"(?:到|至|~|～|—|–|-)")
_LATEST_RE = re.compile(r"最近(?:的)?一次|上一次|上次|最后一次|最新(?:的)?一次")
_EARLIEST_RE = re.compile(r"第一次|最早(?:的)?一次|最开始(?:那次)?")
_HISTORY_RE = re.compile(
    r"之前|以前|过去|当时|那次|哪次|上次|曾经|还记得|想起来|"
    r"昨天|昨日|昨晚|昨夜|昨早|前天|前晚|前夜|大前天|"
    r"前两天|前几天|前阵子|前一阵子|前一阵|前段时间|"
    r"上周|本周|这周|上个月|本月|这个月|上个季度|上季度|本季度|这季度|去年|上半年|下半年|"
    r"第一次|最早|最近一次|最后一次"
)
_APPROX_TIME_RE = re.compile(r"大概|大约|好像|兴许|可能是|应该是|前后|左右")
_STRICT_TIME_COUNT_OR_VERBATIM_RE = re.compile(
    r"(?:一共|总共|累计|共有).{0,6}几[次遍回天场]|发生了几[次遍回]|聊了几[次遍回]|"
    r"第几[次遍回天]|几点钟?|几点几分|原话|原文"
)
_EXPLICIT_QUARTER_RE = re.compile(
    r"(?:(?P<year>20\d{2})年|(?P<rel>去年|今年))?"
    r"(?:第?(?P<q>[1-4一二三四])季度|(?<![A-Za-z0-9])Q(?P<ql>[1-4])(?![A-Za-z0-9]))",
    re.IGNORECASE,
)
_EXPLICIT_NUM_MONTH_RE = re.compile(
    r"(?<![\dA-Za-z.．个几每半整上本这下])(?:(?P<year>20\d{2})年|(?P<rel>去年|今年))?"
    r"(?P<month>1[0-2]|0?[1-9])月(?:份)?(?!\s*\d{1,2}\s*[日号])"
)
_EXPLICIT_CN_MONTH_RE = re.compile(
    r"(?<![个几每半整上本这下])(?:(?P<year>20\d{2})年|(?P<rel>去年|今年))?"
    r"(?P<cn>十二|十一|[一二三四五六七八九十])月(?:份)?(?!\s*[一二三四五六七八九十\d]+[日号]|[饼天花生])"
)
_EXPLICIT_YEAR_RE = re.compile(
    r"(?<!\d)(?P<year>20\d{2})年(?![0-9一二三四五六七八九十第Qq])"
)
_CN_MONTH_MAP = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12,
}
_CN_QUARTER_MAP = {"一": 1, "二": 2, "三": 3, "四": 4}
_DETAIL_RE = re.compile(
    r"原话|原文|怎么说|说了什么|具体(?:是|发生|过程|原因)?|"
    r"前因后果|来龙去脉|经过|细节|为什么|因为什么|哪件事|是哪件事"
)


@dataclass(frozen=True)
class RecallRoutingHints:
    """Content-free routing facts derived only from the current query."""

    needs_history: bool
    needs_source_detail: bool
    sort_mode: RecallSortMode = "relevance"
    date_from: str = ""
    date_to: str = ""
    time_expressions: tuple[str, ...] = ()
    time_precision: TimePrecision = "none"

    def safe_observation(self) -> dict[str, object]:
        return {
            "needs_history": self.needs_history,
            "needs_source_detail": self.needs_source_detail,
            "sort_mode": self.sort_mode,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "time_expression_count": len(self.time_expressions),
            "time_precision": self.time_precision,
        }


def _week_window(reference_date: date, *, previous: bool) -> tuple[date, date]:
    start = reference_date - timedelta(days=reference_date.weekday())
    if previous:
        start -= timedelta(days=7)
    return start, start + timedelta(days=6)


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    if month == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, month + 1, 1)
    return start, next_month - timedelta(days=1)


def _month_window(reference_date: date, *, previous: bool) -> tuple[date, date]:
    if previous:
        end = reference_date.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    return _month_bounds(reference_date.year, reference_date.month)


def _quarter_window(year: int, quarter: int) -> tuple[date, date]:
    start_month = (quarter - 1) * 3 + 1
    start = date(year, start_month, 1)
    _, end = _month_bounds(year, start_month + 2)
    return start, end


def _relative_quarter_window(reference_date: date, *, previous: bool) -> tuple[date, date]:
    quarter = (reference_date.month - 1) // 3 + 1
    year = reference_date.year
    if previous:
        if quarter == 1:
            year -= 1
            quarter = 4
        else:
            quarter -= 1
    return _quarter_window(year, quarter)


def _resolve_period_year(
    reference_date: date,
    explicit_year: str | None,
    rel: str | None,
    *,
    is_past_in_current_year: bool,
) -> int:
    if explicit_year:
        return int(explicit_year)
    if rel == "去年":
        return reference_date.year - 1
    if rel == "今年":
        return reference_date.year
    return reference_date.year if is_past_in_current_year else reference_date.year - 1


def _extract_window_with_precision(
    text: str,
    reference_date: date,
) -> tuple[str, str, tuple[str, ...], TimePrecision]:
    dated: list[tuple[int, int, date, str, bool]] = []
    relative_offsets = {
        "今天": 0,
        "今日": 0,
        "今早": 0,
        "昨天": -1,
        "昨日": -1,
        "昨晚": -1,
        "昨夜": -1,
        "昨早": -1,
        "前天": -2,
        "前晚": -2,
        "前夜": -2,
        "大前天": -3,
    }
    approx = bool(_APPROX_TIME_RE.search(text))
    for match in _RELATIVE_DAY_RE.finditer(text):
        expression = match.group(0)
        dated.append(
            (
                match.start(),
                match.end(),
                reference_date + timedelta(days=relative_offsets[expression]),
                expression,
                True,
            )
        )
    for match in _EXPLICIT_DATE_RE.finditer(text):
        matched_text = match.group(0)
        # Dotted version numbers are not dates.  Preserve ordinary Chinese,
        # slash, ISO and bare dotted dates such as 9.5, while rejecting v3.2,
        # 版本 3.2 and dotted triples such as 3.2.1.
        if "." in matched_text:
            prefix = text[max(0, match.start() - 12) : match.start()]
            following = text[match.end() : match.end() + 1]
            preceding = text[match.start() - 1 : match.start()]
            if (
                _VERSION_PREFIX_RE.search(prefix)
                or preceding == "."
                or following == "."
                or _QUANTITY_PREFIX.search(prefix)
                or _MEASURE_UNIT_RE.match(text[match.end():])
            ):
                continue
        year = int(match.group("year") or reference_date.year)
        try:
            parsed = date(year, int(match.group("month")), int(match.group("day")))
        except ValueError:
            continue
        dated.append((match.start(), match.end(), parsed, match.group(0), False))

    for match in re.finditer(r"(上|本|这)(?:个)?(?:周|星期|礼拜)([一二三四五六日天])", text):
        start, _ = _week_window(reference_date, previous=match[1] == "上")
        offset = "一二三四五六日".index(match[2].replace("天", "日"))
        dated.append((match.start(), match.end(), start + timedelta(days=offset), match[0], True))
    dated.sort(key=lambda item: (item[0], item[1]))
    if dated:
        if len(dated) >= 2:
            between = text[dated[0][1] : dated[1][0]]
            if _DATE_RANGE_SEPARATOR_RE.search(between):
                start, end = sorted((dated[0][2], dated[1][2]))
                is_rel = dated[0][4] or dated[1][4]
                precision: TimePrecision = "fuzzy" if approx else ("relative_calendar" if is_rel else "explicit")
                return (
                    start.isoformat(),
                    end.isoformat(),
                    (dated[0][3], dated[1][3]),
                    precision,
                )
        selected = dated[0]
        value = selected[2].isoformat()
        precision = "fuzzy" if approx else ("relative_calendar" if selected[4] else "explicit")
        return value, value, (selected[3],), precision

    calendar_windows = (
        ("上周", lambda: _week_window(reference_date, previous=True)),
        ("本周", lambda: _week_window(reference_date, previous=False)),
        ("这周", lambda: _week_window(reference_date, previous=False)),
        ("上个月", lambda: _month_window(reference_date, previous=True)),
        ("本月", lambda: _month_window(reference_date, previous=False)),
        ("这个月", lambda: _month_window(reference_date, previous=False)),
        ("上个季度", lambda: _relative_quarter_window(reference_date, previous=True)),
        ("上季度", lambda: _relative_quarter_window(reference_date, previous=True)),
        ("这个季度", lambda: _relative_quarter_window(reference_date, previous=False)),
        ("本季度", lambda: _relative_quarter_window(reference_date, previous=False)),
        ("这季度", lambda: _relative_quarter_window(reference_date, previous=False)),
        ("去年上半年", lambda: (date(reference_date.year - 1, 1, 1), date(reference_date.year - 1, 6, 30))),
        ("去年下半年", lambda: (date(reference_date.year - 1, 7, 1), date(reference_date.year - 1, 12, 31))),
        ("今年上半年", lambda: (date(reference_date.year, 1, 1), date(reference_date.year, 6, 30))),
        ("今年下半年", lambda: (date(reference_date.year, 7, 1), date(reference_date.year, 12, 31))),
        ("上半年", lambda: (date(reference_date.year, 1, 1), date(reference_date.year, 6, 30))),
        (
            "下半年",
            lambda: (
                date(
                    reference_date.year if reference_date.month >= 7 else reference_date.year - 1,
                    7,
                    1,
                ),
                date(
                    reference_date.year if reference_date.month >= 7 else reference_date.year - 1,
                    12,
                    31,
                ),
            ),
        ),
    )
    for expression, resolver in calendar_windows:
        if expression in text:
            start, end = resolver()
            return start.isoformat(), end.isoformat(), (expression,), ("fuzzy" if approx else "relative_calendar")

    quarter_match = _EXPLICIT_QUARTER_RE.search(text)
    if quarter_match:
        raw_q = quarter_match.group("q") or quarter_match.group("ql")
        quarter = int(raw_q) if raw_q.isdigit() else _CN_QUARTER_MAP[raw_q]
        cur_quarter = (reference_date.month - 1) // 3 + 1
        year = _resolve_period_year(
            reference_date,
            quarter_match.group("year"),
            quarter_match.group("rel"),
            is_past_in_current_year=quarter <= cur_quarter,
        )
        start, end = _quarter_window(year, quarter)
        return start.isoformat(), end.isoformat(), (quarter_match.group(0),), ("fuzzy" if approx else "explicit")

    month_match = _EXPLICIT_NUM_MONTH_RE.search(text) or _EXPLICIT_CN_MONTH_RE.search(text)
    if month_match:
        group_dict = month_match.groupdict()
        month = (
            int(group_dict["month"])
            if group_dict.get("month")
            else _CN_MONTH_MAP[group_dict["cn"]]
        )
        year = _resolve_period_year(
            reference_date,
            group_dict.get("year"),
            group_dict.get("rel"),
            is_past_in_current_year=month <= reference_date.month,
        )
        start, end = _month_bounds(year, month)
        return start.isoformat(), end.isoformat(), (month_match.group(0),), ("fuzzy" if approx else "explicit")

    year_match = _EXPLICIT_YEAR_RE.search(text)
    if year_match:
        year = int(year_match.group("year"))
        return date(year, 1, 1).isoformat(), date(year, 12, 31).isoformat(), (year_match.group(0),), ("fuzzy" if approx else "explicit")

    for expression, year in (("去年", reference_date.year - 1), ("今年", reference_date.year)):
        if expression in text:
            return date(year, 1, 1).isoformat(), date(year, 12, 31).isoformat(), (expression,), ("fuzzy" if approx else "relative_calendar")

    fuzzy_windows = (
        ("前两天", lambda: (reference_date - timedelta(days=3), reference_date - timedelta(days=1))),
        ("这两天", lambda: (reference_date - timedelta(days=2), reference_date)),
        ("前几天", lambda: (reference_date - timedelta(days=7), reference_date - timedelta(days=1))),
        ("最近几天", lambda: (reference_date - timedelta(days=7), reference_date)),
        ("这几天", lambda: (reference_date - timedelta(days=7), reference_date)),
        ("前一阵子", lambda: (reference_date - timedelta(days=30), reference_date - timedelta(days=1))),
        ("前阵子", lambda: (reference_date - timedelta(days=30), reference_date - timedelta(days=1))),
        ("前一阵", lambda: (reference_date - timedelta(days=30), reference_date - timedelta(days=1))),
        ("前段时间", lambda: (reference_date - timedelta(days=30), reference_date - timedelta(days=1))),
    )
    for expression, resolver in fuzzy_windows:
        if expression in text:
            start, end = resolver()
            return start.isoformat(), end.isoformat(), (expression,), "fuzzy"
    return "", "", (), "none"


def _extract_window(
    text: str,
    reference_date: date,
) -> tuple[str, str, tuple[str, ...]]:
    date_from, date_to, expressions, _ = _extract_window_with_precision(text, reference_date)
    return date_from, date_to, expressions


def is_strict_time_query(query_text: str, routing: RecallRoutingHints | None) -> bool:
    """Return True when the query demands an exact calendar date, clock, count, or verbatim quote."""
    if routing is not None and routing.time_precision == "explicit":
        return True
    return bool(_STRICT_TIME_COUNT_OR_VERBATIM_RE.search(str(query_text or "")))


def route_recall_query(text: str, *, reference_date: date) -> RecallRoutingHints:
    """Extract only deterministic time, ordering, and evidence-depth signals."""

    clean = str(text or "").strip()
    if not clean:
        raise ValueError("recall routing text must not be empty")
    date_from, date_to, expressions, precision = _extract_window_with_precision(clean, reference_date)
    latest = bool(_LATEST_RE.search(clean))
    earliest = bool(_EARLIEST_RE.search(clean))
    sort_mode: RecallSortMode = "relevance"
    if latest and not earliest:
        sort_mode = "latest"
    elif earliest and not latest:
        sort_mode = "earliest"
    return RecallRoutingHints(
        needs_history=bool(
            expressions or latest or earliest or _HISTORY_RE.search(clean)
        ),
        needs_source_detail=bool(_DETAIL_RE.search(clean)),
        sort_mode=sort_mode,
        date_from=date_from,
        date_to=date_to,
        time_expressions=expressions,
        time_precision=precision,
    )


def apply_recall_routing_hints(
    query: RecallQuery,
    hints: RecallRoutingHints,
) -> RecallQuery:
    """Fill unset deterministic fields without weakening explicit caller filters."""

    if query.automatic:
        # A date in ordinary speech is not an explicit archive filter. Keep
        # caller-supplied constraints; inferred windows remain diagnostic hints.
        return query
    caller_has_date_filter = bool(query.date_from or query.date_to)
    return replace(
        query,
        date_from=(query.date_from if caller_has_date_filter else hints.date_from),
        date_to=(query.date_to if caller_has_date_filter else hints.date_to),
        sort_mode=(
            query.sort_mode
            if query.sort_mode != "relevance"
            else hints.sort_mode
        ),
    )


__all__ = [
    "RecallRoutingHints",
    "TimePrecision",
    "apply_recall_routing_hints",
    "is_strict_time_query",
    "route_recall_query",
]
