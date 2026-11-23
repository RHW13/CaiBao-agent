"""行业与报告期适配：标注通用模型是否适用于当前报表。"""
from .bank import is_bank


def adaptation(pdf_data: dict) -> dict:
    """返回行业与报告期适配状态，供页面提示与结论护栏使用。"""
    meta = pdf_data.get("meta") or {}
    period = meta.get("period") or "年度报告"
    financial = bool(is_bank(pdf_data))
    reasons = []
    if financial:
        reasons.append("金融企业报表无存货、营业成本等工业科目，通用模型不适用")
    return {
        "is_financial": financial,
        "period_label": f"{meta.get('year') or ''}{period}".strip(),
        "annualized": not any(k in period for k in ("半年度", "季度", "中期")),
        "altman_applicable": not financial,
        "five_dim_applicable": not financial,
        "dcf_applicable": not financial,
        "reasons": reasons,
    }
