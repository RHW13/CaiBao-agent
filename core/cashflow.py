"""现金流量结构画像：三活动净额正负组合 + 规则解释。

对应教材“现金流量表项目质量/变动分析”的思路，只解释结构，不把组合类型
直接等同于好坏，也不引入外部行业数据。
"""
from .ratios import build_data

# 经营 / 投资 / 筹资 三活动净额正负组合
_PATTERNS = {
    ("+", "+", "+"): ("现金净流入型", "经营、投资、筹资均净流入，需结合具体原因判断"),
    ("+", "+", "-"): ("经营与投资回流型", "经营造血并收回投资，同时偿还融资或分红"),
    ("+", "-", "+"): ("扩张融资型", "经营造血支持投资扩张，并伴随外部融资"),
    ("+", "-", "-"): ("成熟稳健型", "经营造血覆盖投资与偿债/分红"),
    ("-", "+", "+"): ("经营失血型", "经营现金流为负，依靠投资回收与融资补充"),
    ("-", "+", "-"): ("资产处置偿债型", "经营失血，依靠处置资产偿还债务或分红"),
    ("-", "-", "+"): ("融资扩张型", "经营失血且继续投资，主要依赖融资"),
    ("-", "-", "-"): ("全面净流出型", "经营、投资、筹资均净流出，现金压力较大"),
}


def _sign(value) -> str:
    if value is None:
        return "?"
    if value > 0:
        return "+"
    if value < 0:
        return "-"
    return "0"


def _label(signs: tuple) -> tuple:
    if "?" in signs:
        return "数据不完整", "三项现金流未全部取到，暂不能判断结构类型"
    if "0" in signs:
        return "含零值组合", "存在为零的现金流项目，结构类型需结合具体金额判断"
    return _PATTERNS.get(signs, ("其他组合", "现金流组合不在常见类型中，需结合附注判断"))


def _page(pdf_data: dict, *accounts) -> int | None:
    traces = (pdf_data or {}).get("traces") or {}
    for rows in traces.values():
        for row in rows:
            if row.get("account") in accounts and row.get("page"):
                return int(row["page"])
    return None


def cashflow_structure(pdf_data: dict, data: dict = None) -> dict:
    """返回三活动净额、正负组合、类型解释与资本开支覆盖。"""
    data = data or build_data(pdf_data)
    cfo = data.get("经营活动产生的现金流量净额")
    cfi = data.get("投资活动产生的现金流量净额")
    cff = data.get("筹资活动产生的现金流量净额")
    signs = (_sign(cfo), _sign(cfi), _sign(cff))
    label, basis = _label(signs)
    capex = data.get("购建固定资产、无形资产和其他长期资产支付的现金")
    coverage = (cfo / capex) if cfo is not None and capex not in (None, 0) and capex > 0 else None
    rows = [
        {"项目": "经营活动现金流净额", "金额": cfo, "符号": signs[0]},
        {"项目": "投资活动现金流净额", "金额": cfi, "符号": signs[1]},
        {"项目": "筹资活动现金流净额", "金额": cff, "符号": signs[2]},
    ]
    warnings = []
    if any(v is None for v in (cfo, cfi, cff)):
        warnings.append("三项现金流未全部取到，结构类型可能不完整。")
    if cfo is not None and cfo < 0:
        warnings.append("经营现金流为负，需结合行业与附注核对持续性。")
    if coverage is not None and coverage < 1:
        warnings.append("经营现金流未能完全覆盖资本开支，需关注融资依赖。")
    return {
        "pattern": label,
        "signs": "".join(signs),
        "basis": basis,
        "rows": rows,
        "coverage": coverage,
        "warnings": warnings,
        "page": _page(pdf_data, "经营活动产生的现金流量净额",
                      "投资活动产生的现金流量净额", "筹资活动产生的现金流量净额"),
    }
