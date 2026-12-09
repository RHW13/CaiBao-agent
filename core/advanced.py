"""结构与质量深挖：营运资本、债务期限、会计变更、股东回报、少数股东、增长质量。

所有指标由三表科目确定性计算；缺失即标注“数据缺失”，不补零、不猜测。
金融企业不适用营运资本/存货类指标，由调用方按行业跳过。
"""
import re

DAYS = 360.0


def _num(data: dict, *keys, default=None):
    for key in keys:
        value = data.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
    return default


def _nz(data: dict, *keys) -> float:
    return _num(data, *keys, default=0.0) or 0.0


def _div(a, b):
    if a is None or b in (None, 0):
        return None
    return a / b


def _avg(data: dict, key: str):
    cur, prev = data.get(key), data.get(key + "_上期")
    if cur is None and prev is None:
        return None
    if prev is None:
        return float(cur)
    if cur is None:
        return float(prev)
    return (float(cur) + float(prev)) / 2


def working_capital(data: dict) -> dict:
    """DSO / DIO / DPO / 现金转换周期（CCC）。"""
    revenue = _num(data, "营业收入")
    cost = _num(data, "营业成本")
    ar, inv, ap = _avg(data, "应收账款"), _avg(data, "存货"), _avg(data, "应付账款")
    dso = _div(DAYS * ar, revenue) if ar is not None and revenue else None
    dio = _div(DAYS * inv, cost) if inv is not None and cost else None
    dpo = _div(DAYS * ap, cost) if ap is not None and cost else None
    ccc = dso + dio - dpo if None not in (dso, dio, dpo) else None
    rows = [
        {"指标": "应收账款周转天数（DSO）", "数值": dso, "单位": "天",
         "说明": "应收账款平均余额 ÷ 营业收入 × 360"},
        {"指标": "存货周转天数（DIO）", "数值": dio, "单位": "天",
         "说明": "存货平均余额 ÷ 营业成本 × 360"},
        {"指标": "应付账款周转天数（DPO）", "数值": dpo, "单位": "天",
         "说明": "应付账款平均余额 ÷ 营业成本 × 360"},
        {"指标": "现金转换周期（CCC）", "数值": ccc, "单位": "天",
         "说明": "DSO + DIO − DPO；越长表示营业资金占用越重"},
    ]
    if ccc is None:
        note = "应收/存货/应付或收入成本数据缺失，无法计算完整 CCC。"
    elif ccc > 180:
        note = "CCC 超过 180 天，营业资金占用较重，需结合行业与账龄分析。"
    elif ccc < 0:
        note = "CCC 为负，主要依靠占用上下游资金经营；需关注应付账款的可持续性。"
    else:
        note = "CCC 为正，营业资金存在净占用；建议结合两期变化判断趋势。"
    return {"ok": ccc is not None, "dso": dso, "dio": dio, "dpo": dpo,
            "ccc": ccc, "rows": rows, "note": note}


def debt_structure(data: dict) -> dict:
    """有息负债、现金覆盖与期限结构。"""
    short = (_nz(data, "短期借款") + _nz(data, "一年内到期的非流动负债")
             + _nz(data, "交易性金融负债"))
    long = _nz(data, "长期借款") + _nz(data, "应付债券") + _nz(data, "租赁负债")
    interest_debt = short + long
    cash = _nz(data, "货币资金") + _nz(data, "交易性金融资产")
    equity = _num(data, "所有者权益合计")
    net_debt = interest_debt - cash
    cash_short = _div(cash, short)
    net_debt_ratio = _div(net_debt, equity)
    short_ratio = _div(short, interest_debt)
    rows = [
        {"指标": "短期有息负债（亿元）", "数值": short / 1e8,
         "说明": "短期借款 + 一年内到期非流动负债 + 交易性金融负债"},
        {"指标": "长期有息负债（亿元）", "数值": long / 1e8,
         "说明": "长期借款 + 应付债券 + 租赁负债"},
        {"指标": "现金及等价物（亿元）", "数值": cash / 1e8,
         "说明": "货币资金 + 交易性金融资产"},
        {"指标": "净有息负债（亿元）", "数值": net_debt / 1e8,
         "说明": "有息负债 − 现金及等价物"},
        {"指标": "现金 / 短期有息负债", "数值": cash_short, "单位": "倍",
         "说明": "低于 1 表示现金不足以覆盖短期有息负债"},
        {"指标": "净有息负债 / 所有者权益", "数值": net_debt_ratio, "单位": "倍",
         "说明": "衡量净负债相对权益的杠杆"},
        {"指标": "短期有息负债占比", "数值": short_ratio, "单位": "%",
         "说明": "短期有息负债 ÷ 有息负债合计"},
    ]
    flags = []
    if short_ratio is not None and short_ratio > 0.6:
        flags.append("短期有息负债占比超过 60%，期限结构偏短。")
    if cash_short is not None and cash_short < 1:
        flags.append("现金不足以覆盖短期有息负债，需关注再融资与流动性。")
    if net_debt_ratio is not None and net_debt_ratio > 1:
        flags.append("净有息负债超过所有者权益，杠杆偏高。")
    if interest_debt == 0:
        flags.append("未识别到有息负债科目，可能为无有息负债或科目缺失。")
    return {"ok": interest_debt > 0, "short": short, "long": long,
            "interest_debt": interest_debt, "cash": cash, "net_debt": net_debt,
            "cash_short": cash_short, "net_debt_ratio": net_debt_ratio,
            "short_ratio": short_ratio, "rows": rows, "flags": flags}


_CHANGE_ANCHORS = ("会计政策变更", "会计估计变更", "重要会计政策变更",
                   "重要会计估计变更", "会计差错更正")
_AMOUNT_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s*(万元|亿元|元)")


def accounting_change_summary(pdf_data: dict) -> dict:
    """从附注定位会计政策/估计变更，尽量摘录金额；无法量化则明确说明。"""
    items = []
    for page in pdf_data.get("pages") or []:
        text = page.get("text") or ""
        for anchor in _CHANGE_ANCHORS:
            idx = text.find(anchor)
            if idx < 0:
                continue
            snippet = text[idx:idx + 420]
            amounts = _AMOUNT_RE.findall(snippet)
            amount = None
            if amounts:
                raw, unit = amounts[0]
                scale = {"元": 1.0, "万元": 1e4, "亿元": 1e8}[unit]
                try:
                    amount = float(raw.replace(",", "")) * scale
                except ValueError:
                    amount = None
            items.append({
                "类型": anchor,
                "页码": page.get("page"),
                "摘要": snippet[:260],
                "金额": amount,
            })
            break
    if not items:
        return {"ok": False, "items": [],
                "note": "未检索到会计政策/估计变更原文；未检索到不代表不存在。"}
    quant = [i for i in items if i["金额"] is not None]
    note = ("检索到变更披露；金额为原文摘录，可能与实际影响口径不同，需人工复核。"
            if quant else "检索到变更披露，但未抽取到可量化金额；按“不可量化”处理。")
    return {"ok": True, "items": items, "note": note}


def shareholder_sustainability(pdf_data: dict, data: dict,
                               dividend=None) -> dict:
    """分红/回购的自由现金流覆盖与可持续性。"""
    from .disclosure import shareholder_return_summary

    summary = shareholder_return_summary(pdf_data, data)
    div = summary.get("dividend") or {}
    dps = div.get("dps")
    shares = _num(data, "股数", "股本")
    dividend_total = dps * shares if dps is not None and shares else None
    cfo = _num(data, "经营活动产生的现金流量净额")
    capex = _nz(data, "购建固定资产、无形资产和其他长期资产支付的现金")
    fcf = cfo - capex if cfo is not None else None
    cfo_cover = _div(cfo, dividend_total) if dividend_total else None
    fcf_cover = _div(fcf, dividend_total) if dividend_total else None
    payout = div.get("payout")
    rows = [
        {"指标": "每股股利（元）", "数值": dps,
         "说明": "来自分红方案原文"},
        {"指标": "分红总额（亿元）", "数值": dividend_total / 1e8 if dividend_total else None,
         "说明": "每股股利 × 股数估算"},
        {"指标": "股利支付率", "数值": payout,
         "说明": "分红总额 ÷ 归母净利润"},
        {"指标": "经营现金流 / 分红", "数值": cfo_cover, "单位": "倍",
         "说明": "低于 1 表示经营现金流不足以覆盖分红"},
        {"指标": "自由现金流 / 分红", "数值": fcf_cover, "单位": "倍",
         "说明": "自由现金流按经营现金流 − 资本开支近似"},
    ]
    flags = []
    if dividend_total is None:
        flags.append("未检索到分红方案或股数，无法判断分红可持续性。")
    else:
        if cfo_cover is not None and cfo_cover < 1:
            flags.append("经营现金流不足以覆盖分红，分红可能依赖存量现金或融资。")
        if fcf_cover is not None and fcf_cover < 1:
            flags.append("自由现金流不足以覆盖分红，需关注资本开支与分红政策。")
    return {"ok": bool(div), "rows": rows, "flags": flags,
            "buyback": summary.get("buyback"), "issuance": summary.get("issuance")}


def minority_interest(data: dict) -> dict:
    """少数股东损益/权益占比与异常提示。"""
    profit = _num(data, "净利润")
    minority_profit = _num(data, "少数股东损益")
    equity = _num(data, "所有者权益合计")
    minority_equity = _num(data, "少数股东权益")
    profit_ratio = _div(minority_profit, profit)
    equity_ratio = _div(minority_equity, equity)
    rows = [
        {"指标": "少数股东损益（亿元）",
         "数值": minority_profit / 1e8 if minority_profit is not None else None,
         "说明": "合并利润表中归属于少数股东的利润"},
        {"指标": "少数股东损益 / 净利润", "数值": profit_ratio, "单位": "%",
         "说明": "占比高说明集团利润对子公司少数股东依赖较大"},
        {"指标": "少数股东权益（亿元）",
         "数值": minority_equity / 1e8 if minority_equity is not None else None,
         "说明": "合并资产负债表中的少数股东权益"},
        {"指标": "少数股东权益 / 所有者权益", "数值": equity_ratio, "单位": "%",
         "说明": "反映集团权益结构"},
    ]
    flags = []
    if minority_profit is not None and minority_profit < 0:
        flags.append("少数股东损益为负，可能存在子公司亏损或少数股东承担亏损。")
    if profit_ratio is not None and abs(profit_ratio) > 0.3:
        flags.append("少数股东损益占净利润超过 30%，归母利润受子公司结构影响较大。")
    if minority_equity is not None and minority_equity < 0:
        flags.append("少数股东权益为负，需核对超额亏损与合并范围。")
    return {"ok": minority_profit is not None or minority_equity is not None,
            "rows": rows, "flags": flags, "profit_ratio": profit_ratio,
            "equity_ratio": equity_ratio}


def sustainable_growth(data: dict, dividend=None) -> dict:
    """可持续增长率与实际增速对比。"""
    profit = _num(data, "净利润")
    equity = _num(data, "所有者权益合计")
    revenue = _num(data, "营业收入")
    revenue_prev = _num(data, "营业收入_上期")
    profit_prev = _num(data, "净利润_上期")
    roe = _div(profit, equity)
    eps = _num(data, "基本每股收益")
    payout = _div(dividend, eps) if dividend is not None and eps else None
    retention = 1 - payout if payout is not None else 1.0
    sgr = roe * retention if roe is not None else None
    rev_growth = _div(revenue - revenue_prev, revenue_prev) if None not in (revenue, revenue_prev) else None
    profit_growth = _div(profit - profit_prev, profit_prev) if None not in (profit, profit_prev) else None
    rows = [
        {"指标": "ROE（期末口径）", "数值": roe, "单位": "%"},
        {"指标": "留存率", "数值": retention, "单位": "%"},
        {"指标": "可持续增长率（SGR）", "数值": sgr, "单位": "%"},
        {"指标": "营业收入同比", "数值": rev_growth, "单位": "%"},
        {"指标": "净利润同比", "数值": profit_growth, "单位": "%"},
    ]
    flags = []
    if sgr is not None and rev_growth is not None and rev_growth > sgr + 0.05:
        flags.append("实际收入增速明显高于 SGR，增长可能依赖外部融资或杠杆。")
    if sgr is not None and rev_growth is not None and rev_growth < sgr - 0.05:
        flags.append("实际收入增速低于 SGR，可能存在增长乏力或资金闲置。")
    if payout is None:
        flags.append("未提供每股股利，留存率按 100% 估算。")
    return {"ok": sgr is not None, "roe": roe, "retention": retention,
            "sgr": sgr, "revenue_growth": rev_growth,
            "profit_growth": profit_growth, "rows": rows, "flags": flags}


def financial_metrics(pdf_data: dict, data: dict, financial_type: str = "") -> dict:
    """金融行业可用指标：只展示能从现有科目计算的项，缺失明确标注。"""
    rows = []
    def add(name, value, note, unit="%"):
        rows.append({"指标": name, "数值": value, "单位": unit, "说明": note})

    if financial_type == "银行":
        interest_income = _num(data, "利息收入")
        interest_expense = _num(data, "利息支出")
        revenue = _num(data, "营业收入")
        loans = _num(data, "发放贷款和垫款")
        deposits = _num(data, "吸收存款")
        assets = _num(data, "资产总计")
        liabilities = _num(data, "负债合计")
        add("净利息收入 / 营业收入",
            _div((interest_income or 0) - (interest_expense or 0), revenue),
            "利息净收入占营业收入；需结合净息差判断")
        add("贷款 / 总资产", _div(loans, assets), "贷款投放强度")
        add("存款 / 总负债", _div(deposits, liabilities), "负债来源结构")
        add("不良贷款率", None, "当前未结构化不良贷款科目，需人工从附注补充")
        add("拨备覆盖率", None, "当前未结构化贷款损失准备科目")
    elif financial_type == "保险":
        revenue = _num(data, "营业收入")
        insurance_rev = _num(data, "保险服务收入", "已赚保费")
        claims = _num(data, "赔付支出", "保险赔付支出")
        add("保险服务收入 / 营业收入", _div(insurance_rev, revenue), "保险主业收入占比")
        add("赔付支出 / 保险服务收入", _div(claims, insurance_rev), "赔付压力")
        add("综合成本率", None, "需赔付支出与费用明细，当前未结构化")
    elif financial_type == "证券":
        assets = _num(data, "资产总计")
        liabilities = _num(data, "负债合计")
        margin = _num(data, "融出资金")
        agency = _num(data, "代理买卖证券款")
        add("融出资金 / 总资产", _div(margin, assets), "两融业务占比")
        add("代理买卖证券款 / 总负债", _div(agency, liabilities), "客户资金负债占比")
        add("净资本 / 净资产", None, "需监管净资本科目，当前未结构化")
    else:
        return {"ok": False, "rows": [], "note": "未识别为银行/保险/证券，不套用金融指标包。"}
    return {"ok": True, "rows": rows,
            "note": "金融行业指标仅使用可核验科目；缺失项标注“需人工补充”，不猜测。"}


CASE_LIBRARY = [
    {
        "title": "制造业：利润增长但现金流走弱",
        "type": "制造业 / 通用",
        "focus": "盈余质量、应收与存货、经营现金流",
        "steps": "先看盈余质量四问 → 再看 DSO/DIO/CCC → 对照现金流量表与收入增速 → 最后看风险信号。",
        "warning": "收入增长不等于现金回收；应收和存货上升可能吞掉利润。",
    },
    {
        "title": "银行：通用模型不适用",
        "type": "金融 / 银行",
        "focus": "净利息收入、贷款质量、资本与拨备",
        "steps": "先确认金融行业类型 → 停用五维/Altman/DCF → 看净利息收入占比与贷款/存款结构 → 人工补充不良率与拨备覆盖率。",
        "warning": "不要用工商企业的存货、毛利率、CCC 解释银行报表。",
    },
    {
        "title": "高商誉公司：并购增长的质量",
        "type": "集团 / 高商誉",
        "focus": "商誉减值、少数股东、合并范围",
        "steps": "先看商誉与减值信号 → 再看少数股东损益/权益占比 → 核对合并范围变化 → 判断增长是否来自并购。",
        "warning": "并表增长可能伴随商誉与少数股东权益上升，需区分内生与外延。",
    },
]


def task_checklist(data: dict, meta: dict, scenario: str, price=None) -> dict:
    """按分析场景生成可完成的检查清单；状态只反映数据可用性，不替代结论。"""
    has_bs = data.get("balance_sheet") is not None
    has_is = data.get("income") is not None
    has_cf = data.get("cashflow") is not None
    has_rev = _num(data, "营业收入") is not None
    has_profit = _num(data, "净利润") is not None
    has_cfo = _num(data, "经营活动产生的现金流量净额") is not None
    has_prev = _num(data, "营业收入_上期") is not None
    has_debt = any(_num(data, k) is not None for k in
                   ("短期借款", "长期借款", "应付债券", "一年内到期的非流动负债"))
    has_inv = _num(data, "存货") is not None
    has_ar = _num(data, "应收账款") is not None

    def item(name, ok, missing="数据缺失"):
        return {"检查项": name, "状态": "可分析" if ok else "待补充",
                "说明": "" if ok else missing}

    if scenario == "排雷":
        items = [
            item("三表完整", has_bs and has_is and has_cf, "缺少资产负债表/利润表/现金流量表"),
            item("经营现金流", has_cfo, "未解析到经营活动现金流量净额"),
            item("有息负债", has_debt, "未识别到有息负债科目"),
            item("风险信号", True, ""),
            item("Altman / F 分数", has_bs and has_is, "缺少资产负债表或利润表"),
        ]
    elif scenario == "选股":
        items = [
            item("收入与利润", has_rev and has_profit, "缺少营业收入或净利润"),
            item("ROE 与评分", has_bs and has_is, "缺少权益或利润数据"),
            item("现金流质量", has_cfo, "缺少经营现金流"),
            item("相对估值", bool(price), "未填写每股市价"),
            item("DCF 情景", has_cfo, "缺少经营现金流"),
        ]
    elif scenario == "拐点":
        items = [
            item("两期收入", has_rev and has_prev, "缺少上期营业收入"),
            item("应收与存货", has_ar and has_inv, "缺少应收账款或存货"),
            item("经营现金流", has_cfo, "缺少经营现金流"),
            item("合同负债", _num(data, "合同负债") is not None, "未识别到合同负债"),
            item("背离信号", True, ""),
        ]
    else:
        items = [
            item("三表完整", has_bs and has_is and has_cf, "缺少三表之一"),
            item("单位与报告期", bool(meta.get("unit")) and bool(meta.get("period")),
                 "未识别单位或报告期"),
            item("核心比率", has_rev and has_profit, "缺少收入或利润"),
            item("盈余质量", has_cfo, "缺少经营现金流"),
            item("报告导出", True, ""),
        ]
    done = sum(1 for i in items if i["状态"] == "可分析")
    return {"scenario": scenario, "items": items, "done": done,
            "total": len(items), "summary": f"{done}/{len(items)} 项可分析"}
