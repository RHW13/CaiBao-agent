"""数字显示格式化：大额数字使用中文逗号「，」做千位分隔。

只改变展示字符串，不改变数值本身；自动跳过年份、日期、页码、证券代码、
文件名、版本号、标识符、URL、代码片段与 HTML 标签/样式，避免误分隔。
"""
import math
import re

import pandas as pd

CJK_COMMA = "，"

# 受保护片段：注释、style/script/svg 整块、HTML 标签、行内代码、数学公式
_PROTECTED_RE = re.compile(
    r"(<!--.*?-->"
    r"|<(style|script|svg)\b[^>]*>.*?</\2\s*>"
    r"|<[^>]+>"
    r"|`[^`]*`"
    r"|\$[^$]*\$)",
    re.IGNORECASE | re.DOTALL,
)
# 数字 token：允许已有的千位分组与小数；两侧不能紧邻字母/数字/下划线/点
_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?![A-Za-z0-9_.])"
)
_YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")
_DATE_SUFFIX_RE = re.compile(r"^\s*(?:年|年度|月|日|季度|季)")
_DATE_LINK_RE = re.compile(r"^\s*[-/.]\d")
_UNIT_SUFFIX_RE = re.compile(
    r"^\s*(?:亿元|万元|千元|百万元|元|股|人|名|倍|天|%|％|个|项|次|家|台|套)"
)
_SKIP_PREFIX_RE = re.compile(
    r"(?:第|页码|页|条|号|章|节|表|图|附注|代码|编号|版本|序号|届|季度|准则|文号)$"
)
_SKIP_SUFFIX_RE = re.compile(r"^\s*(?:页|条|号|章|节|附注|条款|届|季度|版)")
# 表格列名命中这些语义时不做数值格式化（年份/编码类列）
_TABLE_SKIP_COL_RE = re.compile(
    r"(?:年|年度|年份|日期|时间|代码|编号|页码|序号|季度|月份|章节|附注|届|版本)"
)


def _group(digits: str) -> str:
    """把纯数字串按每三位插入中文逗号。"""
    return f"{int(digits):,}".replace(",", CJK_COMMA)


def format_number_cn(value, decimals: int = None) -> str:
    """数值格式化为中文千位分隔字符串；None/NaN 返回「—」。"""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        try:
            if math.isnan(value):
                return "—"
        except (TypeError, ValueError):
            return str(value)
    if decimals is not None:
        try:
            return f"{value:,.{decimals}f}".replace(",", CJK_COMMA)
        except (TypeError, ValueError):
            return str(value)
    if isinstance(value, int):
        return f"{value:,}".replace(",", CJK_COMMA)
    text = str(value)
    if "e" in text.lower():
        return text
    negative = text.startswith("-")
    body = text[1:] if negative else text
    if "." in body:
        int_part, frac = body.split(".", 1)
    else:
        int_part, frac = body, ""
    if not int_part.isdigit():
        return text
    grouped = _group(int_part) if len(int_part) > 3 else int_part
    sign = "-" if negative else ""
    return f"{sign}{grouped}{'.' + frac if frac else ''}"


def _should_skip(raw: str, digits: str, frac: str, prev: str, nxt: str) -> bool:
    """判断数字是否属于年份/编码/页码等不应加分隔符的场景。"""
    if len(digits) > 1 and digits.startswith("0"):
        return True
    if _SKIP_PREFIX_RE.search(prev) or _SKIP_SUFFIX_RE.match(nxt):
        return True
    if not frac and _YEAR_RE.match(digits):
        if _DATE_SUFFIX_RE.match(nxt) or _DATE_LINK_RE.match(nxt):
            return True
        # 裸四位年份：只有明确跟金额/数量单位时才按数值处理
        if not _UNIT_SUFFIX_RE.match(nxt):
            return True
    # 六位裸数字多为证券代码，无单位时不加分隔
    if len(digits) == 6 and not frac and not _UNIT_SUFFIX_RE.match(nxt):
        return True
    return False


def _format_segment(segment: str) -> str:
    if not segment:
        return segment

    def repl(match: re.Match) -> str:
        raw = match.group(1)
        start, end = match.span(1)
        chunk = segment[max(0, start - 40):start]
        # URL 内的数字保持原样
        if "://" in chunk and not re.search(r"\s", chunk):
            return raw
        negative = raw.startswith("-")
        body = raw[1:] if negative else raw
        int_part, _, frac = body.partition(".")
        digits = int_part.replace(",", "")
        if not digits.isdigit():
            return raw
        prev = segment[max(0, start - 6):start]
        nxt = segment[end:end + 8]
        if _should_skip(raw, digits, frac, prev, nxt):
            return raw
        if len(digits) <= 3 and "," not in int_part:
            return raw
        sign = "-" if negative else ""
        return f"{sign}{_group(digits)}{'.' + frac if frac else ''}"

    return _NUM_RE.sub(repl, segment)


def format_text_cn(text):
    """对文本中的大额数字加中文千位分隔，HTML/代码/公式片段原样保留。"""
    if not isinstance(text, str) or not text:
        return text
    parts, last = [], 0
    for m in _PROTECTED_RE.finditer(text):
        parts.append(_format_segment(text[last:m.start()]))
        parts.append(m.group(0))
        last = m.end()
    parts.append(_format_segment(text[last:]))
    return "".join(parts)


def format_strings_cn(obj):
    """递归格式化 dict/list/tuple 中的字符串，数值与其他类型保持不变。"""
    if isinstance(obj, str):
        return format_text_cn(obj)
    if isinstance(obj, dict):
        return {k: format_strings_cn(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [format_strings_cn(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(format_strings_cn(v) for v in obj)
    return obj


def _needs_format(series: pd.Series) -> bool:
    try:
        return bool((series.abs() >= 1000).any())
    except (TypeError, ValueError):
        return False


def format_dataframe_cn(df):
    """表格展示格式化：数值列与文本列统一中文千位分隔。

    仅当列内存在绝对值 ≥1000 的数值时才转换，避免小数值列无谓退化为文本。
    年份/编码/页码类列按列名跳过，保持原样。
    """
    if not isinstance(df, pd.DataFrame) or df.empty:
        return df
    out = df.copy()
    for col in out.columns:
        if _TABLE_SKIP_COL_RE.search(str(col)):
            continue
        series = out[col]
        if pd.api.types.is_bool_dtype(series) or pd.api.types.is_datetime64_any_dtype(series):
            continue
        if pd.api.types.is_integer_dtype(series) or pd.api.types.is_float_dtype(series):
            if not _needs_format(series):
                continue
            out[col] = series.map(
                lambda v: format_number_cn(v) if pd.notna(v) else v
            )
        elif pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series):
            out[col] = series.map(
                lambda v: format_text_cn(v) if isinstance(v, str) else v
            )
    return out
