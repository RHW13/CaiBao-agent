"""金额单位识别：报表常以元 / 千元 / 万元 / 百万元列示，统一换算为元后再计算。"""
import re
from collections import Counter

UNIT_SCALES = {"元": 1.0, "千元": 1e3, "万元": 1e4, "百万元": 1e6, "亿元": 1e8}

# 长单位优先，避免「百万元」被「万元」、「万元」被「元」抢先匹配；
# 兼容「单位：人民币元」「金额单位为人民币千元」「货币单位均以人民币百万元列示」等写法
_UNIT_RE = re.compile(
    r"(?:(?:货币|金额|记账)?单位\s*(?:均\s*)?(?:为|是)?\s*[:：]?\s*(?:以)?\s*"
    r"(?:人民币)?\s*(亿元|百万元|万元|千元|元)"
    r"|以\s*(?:人民币)?\s*(亿元|百万元|万元|千元|元)\s*列示)")


def fmt_yi(value) -> str:
    """把以「元」为单位的金额格式化为亿元字符串；缺失统一返回「—」。"""
    return "—" if value is None else f"{value / 1e8:.2f} 亿元"


def detect_unit(pages: list, stmt_starts: dict = None) -> dict:
    """从三表附近页面识别金额单位并给出换算倍率。

    限定在报表页前后 1 页内投票，避免附件、附注里的「单位：元」干扰；
    识别不到时按元处理（confidence=0），由调用方决定是否提示。
    """
    starts = [p for p in (stmt_starts or {}).values() if p]
    if starts:
        lo, hi = min(starts) - 1, max(starts) + 1
        scope = [p for p in pages if lo <= p.get("page", 0) <= hi]
    else:
        scope = pages[:20]

    hits = Counter()
    first_page = {}
    for pg in scope:
        for m in _UNIT_RE.finditer(pg.get("text") or ""):
            unit = m.group(1) or m.group(2)
            hits[unit] += 1
            first_page.setdefault(unit, pg.get("page"))

    if not hits:
        return {"unit": "元", "scale": 1.0, "confidence": 0.0, "page": None}
    unit = hits.most_common(1)[0][0]
    return {
        "unit": unit,
        "scale": UNIT_SCALES[unit],
        "confidence": 1.0 if hits[unit] >= 2 else 0.8,
        "page": first_page.get(unit),
    }
