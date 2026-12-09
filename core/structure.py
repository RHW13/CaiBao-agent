"""资产负债表共同比与结构变动：确定性计算，服务“结构分析”视角。

只列示可计算的主要科目，不改变三表原表，也不对缺失科目补零。
"""
from .ratios import build_data

# (分类, 科目)
_ITEMS = [
    ("资产", "货币资金"),
    ("资产", "交易性金融资产"),
    ("资产", "应收账款"),
    ("资产", "应收票据"),
    ("资产", "存货"),
    ("资产", "合同资产"),
    ("资产", "固定资产"),
    ("资产", "在建工程"),
    ("资产", "无形资产"),
    ("资产", "商誉"),
    ("负债", "短期借款"),
    ("负债", "应付账款"),
    ("负债", "合同负债"),
    ("负债", "一年内到期的非流动负债"),
    ("负债", "长期借款"),
    ("负债", "应付债券"),
    ("负债", "租赁负债"),
    ("权益", "归母所有者权益合计"),
    ("权益", "少数股东权益"),
]


def balance_common_size(pdf_data: dict, data: dict = None, top: int = 5) -> dict:
    """返回主要科目的本期/上期占比、占比变动与变动 Top N。"""
    data = data or build_data(pdf_data)
    total = data.get("资产总计")
    total_prev = data.get("资产总计_上期")
    if not total or not total_prev:
        return {"ok": False, "rows": [], "changes": [], "reason": "缺少资产总计或上期数"}

    rows = []
    for category, name in _ITEMS:
        cur = data.get(name)
        prev = data.get(name + "_上期")
        if cur is None and prev is None:
            continue
        cur_pct = (cur / total) if cur is not None and total else None
        prev_pct = (prev / total_prev) if prev is not None and total_prev else None
        change = (cur_pct - prev_pct) if cur_pct is not None and prev_pct is not None else None
        rows.append({
            "分类": category,
            "科目": name,
            "本期金额": cur,
            "本期占比": cur_pct,
            "上期占比": prev_pct,
            "占比变动": change,
        })
    changes = sorted(
        [r for r in rows if r["占比变动"] is not None],
        key=lambda r: abs(r["占比变动"]), reverse=True,
    )[:top]
    return {"ok": True, "rows": rows, "changes": changes,
            "assets": total, "assets_prev": total_prev}
