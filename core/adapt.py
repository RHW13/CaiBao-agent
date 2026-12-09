"""行业与报告期适配：标注通用模型是否适用于当前报表。"""
from .bank import is_bank


def _names(pdf_data: dict, key: str) -> set:
    frame = (pdf_data or {}).get(key)
    if frame is None:
        return set()
    try:
        return set(frame["科目"].astype(str))
    except (KeyError, TypeError):
        return set()


def financial_type(pdf_data: dict) -> str:
    """识别金融子行业：银行 / 保险 / 证券；工商企业返回空串。"""
    if is_bank(pdf_data):
        return "银行"
    income = _names(pdf_data, "income")
    if income & {"保险服务收入", "已赚保费", "保险业务收入"}:
        return "保险"
    balance = _names(pdf_data, "balance_sheet")
    if balance & {"融出资金", "代理买卖证券款", "买入返售金融资产"} \
            and "营业成本" not in income:
        return "证券"
    return ""


def adaptation(pdf_data: dict) -> dict:
    """返回行业与报告期适配状态，供页面提示与结论护栏使用。"""
    meta = pdf_data.get("meta") or {}
    period = meta.get("period") or "年度报告"
    fin_type = financial_type(pdf_data)
    financial = bool(fin_type)
    reasons = []
    if financial:
        reasons.append(f"{fin_type}报表缺少存货、营业成本等工商企业科目，"
                       "五维评分、Altman Z 与经营现金流 DCF 不适用")
    if not any(k in period for k in ("半年度", "季度", "中期")):
        annualized = True
    else:
        annualized = False
        reasons.append("报告期为半年度/季度，流量指标未年化，与年度数据不可直接比较")
    unit_assumed = bool(meta.get("unit_assumed"))
    if unit_assumed:
        reasons.append("未识别到报表金额单位，已按「元」处理，请核对量级")
    return {
        "is_financial": financial,
        "financial_type": fin_type,
        "period_label": f"{meta.get('year') or ''}{period}".strip(),
        "annualized": annualized,
        "altman_applicable": not financial,
        "five_dim_applicable": not financial,
        "dcf_applicable": not financial,
        "unit_assumed": unit_assumed,
        "unit": meta.get("unit") or "元",
        "reasons": reasons,
    }
