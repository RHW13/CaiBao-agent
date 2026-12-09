"""盈余质量四问：确定性计算与规则判定，不调用 LLM。

对应教材思路：利润表项目质量（收入/利润含金量）与盈利能力质量（盈余质量），
把已有比率组织成“利润是否可信”的解释链，不新增猜测性数字。
"""
from .ratios import build_data


def _num(data: dict, *keys):
    for key in keys:
        value = data.get(key)
        if value is not None:
            return float(value)
    return None


def _page(pdf_data: dict, *accounts) -> int | None:
    traces = (pdf_data or {}).get("traces") or {}
    for rows in traces.values():
        for row in rows:
            if row.get("account") in accounts and row.get("page"):
                return int(row["page"])
    return None


def _item(name: str, value, display: str, verdict: str,
          basis: str, page: int | None) -> dict:
    return {"指标": name, "数值": value, "展示": display,
            "判定": verdict, "说明": basis, "页码": page}


def earnings_quality(pdf_data: dict, data: dict = None) -> dict:
    """返回盈余质量四问与一句规则摘要。

    判定只使用报表可计算数据；缺失时标“数据缺失”，净利润为负时标“不适用”，
    不把缺失或负值当作“差”。
    """
    data = data or build_data(pdf_data)
    revenue = _num(data, "营业收入")
    cash_in = _num(data, "销售商品提供劳务收到的现金")
    profit = _num(data, "归母净利润", "净利润")
    cfo = _num(data, "经营活动产生的现金流量净额")
    deducted = _num(data, "扣除非经常性损益的净利润")
    assets = _num(data, "资产总计_平均", "资产总计")

    items = []

    # 1. 收入含金量：销售收现比
    if revenue not in (None, 0) and cash_in is not None:
        value = cash_in / revenue
        if value >= 0.9:
            verdict, basis = "良好", "销售收现覆盖营业收入，收入含金量较高"
        elif value >= 0.8:
            verdict, basis = "关注", "收现略低于营业收入，需关注应收项目占用"
        else:
            verdict, basis = "需警惕", "收现明显低于营业收入，收入含金量偏弱"
        items.append(_item("收入含金量", value, f"{value:.1%}", verdict, basis,
                           _page(pdf_data, "销售商品提供劳务收到的现金", "营业收入")))
    else:
        items.append(_item("收入含金量", None, "数据缺失", "数据缺失",
                           "缺少营业收入或销售收现数据", None))

    # 2. 利润含金量：净现比
    if profit is not None and profit > 0 and cfo is not None:
        value = cfo / profit
        if value >= 0.8:
            verdict, basis = "良好", "经营现金流对净利润覆盖较好"
        elif value >= 0.5:
            verdict, basis = "关注", "经营现金流低于净利润，存在应计或回款压力"
        else:
            verdict, basis = "需警惕", "经营现金流显著低于净利润，利润含金量偏弱"
        items.append(_item("利润含金量", value, f"{value:.2f} 倍", verdict, basis,
                           _page(pdf_data, "经营活动产生的现金流量净额", "净利润")))
    elif profit is not None and profit <= 0:
        items.append(_item("利润含金量", None, "不适用", "不适用（净利润为负）",
                           "净利润为负时净现比不具解释意义", None))
    else:
        items.append(_item("利润含金量", None, "数据缺失", "数据缺失",
                           "缺少净利润或经营现金流数据", None))

    # 3. 非经常性损益影响：扣非净利润 / 归母净利润
    if deducted is not None and profit is not None and profit > 0:
        value = deducted / profit
        if value >= 0.8:
            verdict, basis = "良好", "扣非净利润占归母净利润比例较高，利润可持续性较好"
        elif value >= 0.5:
            verdict, basis = "关注", "非经常性损益对利润有一定影响，需核对构成"
        else:
            verdict, basis = "需警惕", "利润对非经常性损益依赖较高，可持续性需关注"
        items.append(_item("非经常性损益影响", value, f"{value:.1%}", verdict, basis,
                           _page(pdf_data, "扣除非经常性损益的净利润", "归母净利润")))
    elif profit is not None and profit <= 0:
        items.append(_item("非经常性损益影响", None, "不适用", "不适用（净利润为负）",
                           "净利润为负时扣非占比不具解释意义", None))
    else:
        items.append(_item("非经常性损益影响", None, "数据缺失", "数据缺失",
                           "未提取到扣非净利润或归母净利润", None))

    # 4. 应计质量：(净利润 - 经营现金流) / 平均总资产
    if profit is not None and cfo is not None and assets not in (None, 0):
        value = (profit - cfo) / assets
        if abs(value) <= 0.05:
            verdict, basis = "良好", "应计项目占资产比例较低，利润与现金匹配较好"
        elif abs(value) <= 0.10:
            verdict, basis = "关注", "应计项目占比偏高，需关注利润确认节奏"
        else:
            verdict, basis = "需警惕", "应计项目占比较高，利润与现金流背离明显"
        items.append(_item("应计质量", value, f"{value:+.1%}", verdict, basis,
                           _page(pdf_data, "净利润", "经营活动产生的现金流量净额")))
    else:
        items.append(_item("应计质量", None, "数据缺失", "数据缺失",
                           "缺少净利润、经营现金流或总资产数据", None))

    abnormal = sum(1 for i in items if i["判定"] in ("关注", "需警惕"))
    missing = sum(1 for i in items if i["判定"] == "数据缺失")
    if abnormal:
        summary = f"四问中有 {abnormal} 项需要关注；建议结合附注核对收入确认、回款与利润构成。"
    elif missing:
        summary = f"四问中 {missing} 项数据缺失，暂不能完整判断盈余质量。"
    else:
        summary = "四问均未触发明显异常，仍需结合行业与附注综合判断。"
    return {"items": items, "summary": summary,
            "abnormal": abnormal, "missing": missing}
