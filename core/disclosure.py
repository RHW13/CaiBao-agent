"""非三表披露抽取：审计意见、分红方案、股东与业务结构、风险事项定位。

三表之外的信息（审计意见、分红、股东、分业务、担保诉讼）通常以正文或独立表格
出现，不做结构化猜测，只做「定位 + 原文摘录 + 页码」，避免答非所问。
"""
import re

_AUDIT_KINDS = ("标准无保留意见", "带强调事项段的无保留意见", "保留意见",
                "无法表示意见", "否定意见")

_DIV_RE = re.compile(r"每\s*10\s*股(?:派发)?(?:现金)?(?:红利)?\s*(?:人民币)?\s*([\d.]+)\s*元")


def _pages(pdf_data: dict) -> list:
    return pdf_data.get("pages") or []


def _locate(pdf_data: dict, anchors) -> tuple:
    pages = _pages(pdf_data)
    # 跳过封面/目录/重要提示，优先在正文定位；按锚点优先级而非页码顺序
    ordered = [p for p in pages if (p.get("page") or 0) > 5]
    ordered += [p for p in pages if (p.get("page") or 0) <= 5]
    for anchor in anchors:
        for pg in ordered:
            text = pg.get("text") or ""
            if anchor in text:
                return pg, text, anchor
    return None, "", ""


def _snippet(text: str, anchor: str, before: int = 60, after: int = 520) -> str:
    i = text.find(anchor)
    return text[max(0, i - before):i + after] if i >= 0 else text[:after]


def audit_opinion(pdf_data: dict):
    pg, text, anchor = _locate(pdf_data, _AUDIT_KINDS)
    if pg is None:
        return None
    kind = next((k for k in _AUDIT_KINDS if k in text), anchor)
    return {"kind": kind, "page": pg["page"], "snippet": _snippet(text, kind)}


def dividend_plan(pdf_data: dict, data: dict):
    pg, text, anchor = _locate(pdf_data, ("每10股", "每 10 股", "派发现金红利"))
    if pg is None:
        return None
    m = _DIV_RE.search(text)
    if not m:
        return None
    per_ten = float(m.group(1))
    dps = per_ten / 10
    info = {"per_ten": per_ten, "dps": dps, "page": pg["page"],
            "snippet": _snippet(text, anchor), "payout": None}
    profit = data.get("归母净利润") or data.get("净利润")
    shares = data.get("股数") or data.get("股本")
    if profit and shares and profit > 0:
        info["payout"] = dps * shares / profit
    return info


def shareholder_return_summary(pdf_data: dict, data: dict) -> dict:
    """分红/回购/增发与少数股东占比的轻量摘要；无披露时明确“未检索到”。"""
    out = {"dividend": dividend_plan(pdf_data, data),
           "buyback": None, "issuance": None, "scope": None, "minority": None}

    for key, anchors in (("buyback", ("股份回购", "回购股份", "回购公司股份")),
                         ("issuance", ("非公开发行", "向特定对象发行", "增发")),
                         ("scope", ("合并范围变更", "合并范围发生变化",
                                    "新设子公司", "处置子公司"))):
        pg, text, anchor = _locate(pdf_data, anchors)
        if pg is not None:
            out[key] = {"page": pg["page"], "snippet": _snippet(text, anchor)}

    profit = data.get("净利润")
    minority_profit = data.get("少数股东损益")
    equity = data.get("所有者权益合计")
    minority_equity = data.get("少数股东权益")
    if profit not in (None, 0) and minority_profit is not None:
        out["minority"] = {
            "profit_ratio": minority_profit / profit,
            "equity_ratio": (minority_equity / equity
                             if minority_equity is not None and equity not in (None, 0)
                             else None),
        }
    return out


def shareholders(pdf_data: dict):
    pg, text, anchor = _locate(pdf_data, ("前十名股东", "前十大股东",
                                          "前十名无限售条件股东"))
    if pg is None:
        return None
    return {"page": pg["page"], "snippet": _snippet(text, anchor, before=0, after=800)}


def business_structure(pdf_data: dict):
    pg, text, anchor = _locate(pdf_data, ("主营业务分行业", "分产品", "分地区",
                                          "营业收入构成"))
    if pg is None:
        return None
    return {"page": pg["page"], "snippet": _snippet(text, anchor, before=0, after=650)}


RISK_ANCHORS = {
    "担保": ("担保情况", "重大担保", "担保总额", "对外担保", "担保"),
    "诉讼": ("重大诉讼", "诉讼、仲裁", "未决诉讼", "诉讼"),
    "关联交易": ("重大关联交易", "关联交易情况", "关联交易"),
}


def risk_note(pdf_data: dict, keyword: str):
    pg, text, anchor = _locate(pdf_data, RISK_ANCHORS.get(keyword, (keyword,)))
    if pg is None:
        return None
    i = text.find(anchor)
    window = text[max(0, i - 60):i + 300]
    return {"not_applicable": "不适用" in window, "page": pg["page"],
            "snippet": _snippet(text, anchor, before=0, after=320)}
