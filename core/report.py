"""投研报告：把已汇编的底稿转成券商风格 PDF 报告。

原则：
  - 报告只读取 draft（底稿）中的确定性结果，不重新抓取或编造数据；
  - 缺失字段优先推导（EPS/BPS/市值/PE/PB/股利），仍缺才进入 missing 由页面询问；
  - 行业分析以年报原文摘录 + 同行对标为主，LLM 补充单独标注、不与原文引用混排；
  - 预览与导出使用同一份 PDF 字节，从机制上保证完全一致。
"""
import io
import re
from datetime import date
from html import escape

import pandas as pd

from . import config
from .disclosure import dividend_plan
from .ratios import build_data
from .risk_summary import score_paths, top_dims

FONT = "STSong-Light"
REQUIRED_FIELDS = {
    "company": "公司简称",
    "industry": "所属行业",
    "price": "每股市价",
    "dividend": "每股股利",
}

# 报告财务分析章节展示的核心比率（按底稿实际存在的指标筛选）
_KEY_RATIOS = [
    "流动比率", "速动比率", "资产负债率", "利息保障倍数",
    "净资产收益率(ROE)", "总资产净利率(ROA)", "销售毛利率", "销售净利率",
    "应收账款周转率", "存货周转率", "总资产周转率",
    "净现比(盈余现金保障倍数)", "每股收益(EPS)", "每股净资产",
]

_INDUSTRY_RE = re.compile(
    r"(?:所属行业|行业分类|所处行业|证监会行业分类)[：:为]?\s*"
    r"([\u4e00-\u9fa5A-Za-z0-9、（）()·\-]{2,28}?(?:制造业|服务业|行业|业))"
)
_BAD_INDUSTRY = ("情况", "发展", "阶段", "特点", "如下", "不适用", "公司", "行业",
                 "分类", "主要", "变更", "无", "指引", "规定", "准则", "披露")


def _num(v, digits=2):
    return "—" if v is None or (isinstance(v, float) and pd.isna(v)) else f"{v:,.{digits}f}"


def _amt(v):
    return "数据暂缺" if v is None else f"{v / 1e8:,.2f} 亿元"


def _pct(v):
    return "数据暂缺" if v is None else f"{v:.2%}"


def _ratio_text(v, unit):
    """按比率的原始单位展示（百分比指标的值已是 ×100 后的数字）。"""
    if v is None:
        return "数据暂缺"
    if unit == "%":
        return f"{v:.2f}%"
    if unit == "亿元":
        return f"{v:,.2f} 亿元"
    if unit == "元/股":
        return f"{v:.4f} 元/股"
    return f"{v:.2f} {unit}".strip()


# ---------------- 字段推断与校验 ----------------


def infer_industry(pdf_data: dict) -> str:
    """从年报前部文本匹配「所属行业」等表述，返回行业名；找不到返回空串。"""
    pages = (pdf_data or {}).get("pages") or []
    for pg in pages[:40]:
        text = pg.get("text") or ""
        for m in _INDUSTRY_RE.finditer(text):
            name = m.group(1).strip()
            if not (2 <= len(name) <= 28):
                continue
            if any(bad in name for bad in _BAD_INDUSTRY):
                continue
            if "行业" in name or re.search(r"\d", name):
                continue
            return name
    return ""


def derive_metrics(draft: dict, inputs: dict = None) -> dict:
    """在底稿「衍生指标」基础上，用用户输入的价格/股利补齐估值指标。"""
    base = dict(draft.get("衍生指标") or {})
    inputs = inputs or {}
    shares = base.get("总股本")
    eps = base.get("每股收益")
    bps = base.get("每股净资产")
    price = inputs.get("price")
    if price and shares:
        base["市值"] = price * shares
        base["市盈率"] = price / eps if eps and eps > 0 else None
        base["市净率"] = price / bps if bps and bps > 0 else None
    dividend = inputs.get("dividend")
    base["每股市价"] = price
    base["每股股利"] = dividend
    base["股息率"] = dividend / price if dividend is not None and price else None
    base["股利支付率"] = dividend / eps if dividend is not None and eps and eps > 0 else None
    return base


def audit_fields(draft: dict, inputs: dict = None, pdf_data: dict = None) -> dict:
    """检查报告必要字段；返回 {missing, filled}。可推导的字段不会进入 missing。"""
    inputs = dict(inputs or {})
    overview = draft.get("公司概览") or {}
    derived = derive_metrics(draft, inputs)
    if not inputs.get("price"):
        shares = derived.get("总股本")
        cap = derived.get("市值")
        if shares and cap:
            inputs["price"] = cap / shares
            derived = derive_metrics(draft, inputs)

    company = (inputs.get("company") or overview.get("公司") or "").strip()
    industry = (inputs.get("industry")
                or (draft.get("行业与经营") or {}).get("行业")
                or infer_industry(pdf_data)).strip()
    if not inputs.get("dividend") and pdf_data:
        auto = dividend_plan(pdf_data, build_data(pdf_data))
        if auto and auto.get("dps") is not None:
            inputs["dividend"] = auto["dps"]
            derived = derive_metrics(draft, inputs)

    values = {
        "company": company,
        "industry": industry,
        "price": derived.get("每股市价") or None,  # 0 视为未提供
        "dividend": derived.get("每股股利"),
    }
    missing = []
    for key, label in REQUIRED_FIELDS.items():
        v = values.get(key)
        if key == "company" and (not v or v == "未识别公司"):
            missing.append({"key": key, "label": label, "current": v or ""})
        elif key != "company" and v in (None, ""):
            missing.append({"key": key, "label": label, "current": ""})
    return {"missing": missing, "filled": values}


# ---------------- 三档评级 ----------------


def rating(draft: dict, derived: dict, price) -> dict:
    """按五维总分、高危风险、审计意见与估值推导「增持/中性/谨慎」。"""
    health = draft.get("财务体检") or {}
    total = float(health.get("总分") or 0)
    grade_label = health.get("等级") or "—"
    risks = draft.get("风险清单") or []
    high = sum(1 for r in risks if r.get("等级") == "高危")
    nonstd = any(r.get("类型") == "审计意见" and r.get("等级") in ("高危", "关注")
                 for r in risks)
    dcf = (draft.get("估值") or {}).get("DCF") or {}
    per_share = (dcf.get("per_share")
                 if dcf.get("ok") and dcf.get("applicable", True) else None)
    note = "" if price else "（未含估值）"

    if total < 40 or high >= 2 or nonstd:
        level = "谨慎"
    elif total >= 70 and high == 0 and (
            per_share is None or not price or per_share / price >= 1.15):
        level = "增持"
    else:
        level = "中性"

    reasons = [f"五维综合评分 {total:.1f} 分（{grade_label}）。"]
    reasons.append(f"风险扫描命中 {len(risks)} 条信号，其中高危 {high} 条。")
    if nonstd:
        reasons.append("审计意见非标准无保留，按规则降为谨慎。")
    if per_share and price:
        reasons.append(
            f"DCF 每股价值 {per_share:.2f} 元，当前市价 {price:.2f} 元，"
            f"空间 {(per_share / price - 1):+.1%}。")
    elif per_share:
        reasons.append(f"DCF 每股价值 {per_share:.2f} 元（未提供市价，未计算空间）。")
    elif dcf.get("ok") is False:
        reasons.append(f"DCF 未适用：{dcf.get('reason') or '数据不足'}。")

    detail = health.get("五维明细") or []
    dims = health.get("五维") or {}
    paths = score_paths(detail, dims, top_dims(dims, detail)) if dims and detail else []
    upgrade = []
    for p in paths:
        item = f"{p['改善动作']}（{p['维度']} +{p['提升分值']:.1f} 分）"
        if item not in upgrade:
            upgrade.append(item)
    upgrade = upgrade[:6]
    upgrade.append("五维总分提升至 70 分以上，且高危风险清零")
    if price:
        upgrade.append("估值条件：DCF 每股价值 / 市价 ≥ 1.15")
    return {"level": level, "note": note, "reasons": reasons,
            "upgrade": upgrade, "total": total, "high": high}


# ---------------- 行业分析 ----------------


def _llm_industry(name: str, snippets: list):
    """基于年报摘录让 LLM 概括行业背景；输出单独标注，不混入原文引用。"""
    client = config.get_llm_client()
    if client is None or not snippets:
        return None
    block = "\n".join(
        f"[第{s.get('page')}页] {(s.get('snippet') or '')[:300]}" for s in snippets[:3])
    try:
        resp = client.chat.completions.create(
            model=config.get_llm_model(),
            messages=[
                {"role": "system", "content":
                 "你是投研助手。只能依据给定的年报摘录概括行业特征，"
                 "不得引入摘录外的数据或结论，150 字以内，不使用模糊表述。"},
                {"role": "user", "content": f"行业：{name}\n年报摘录：\n{block}"},
            ],
            temperature=0, timeout=15,
        )
        text = (resp.choices[0].message.content or "").strip()
        if text:
            return {"label": "AI 补充（未经年报验证，仅供参考）", "text": text}
    except Exception:
        return None
    return None


def industry_block(draft: dict, pdf_data: dict, inputs: dict, allow_llm: bool) -> dict:
    info = draft.get("行业与经营") or {}
    name = (inputs.get("industry") or info.get("行业")
            or infer_industry(pdf_data)).strip() or "数据暂缺"
    snippets = [
        {"page": s.get("page"), "text": s.get("snippet") or s.get("text") or ""}
        for s in (info.get("行业摘录") or []) if s
    ]
    peer = (draft.get("对标") or {}).get("明细")
    ai_note = None
    if allow_llm and name != "数据暂缺":
        ai_note = _llm_industry(name, info.get("行业摘录") or [])
    return {"name": name, "snippets": snippets, "peer": peer, "ai_note": ai_note}


# ---------------- 报告组装 ----------------


def _ratio_lookup(ratios: pd.DataFrame, name: str):
    if not isinstance(ratios, pd.DataFrame) or ratios.empty:
        return None, ""
    row = ratios[ratios["指标"] == name]
    if row.empty:
        return None, ""
    v = row.iloc[0]["数值"]
    unit = row.iloc[0].get("单位", "")
    if v is None or pd.isna(v):
        return None, unit
    return float(v), unit


def _table(columns) -> pd.DataFrame:
    return pd.DataFrame(columns=columns)


def build_report(draft: dict, pdf_data: dict, inputs: dict = None,
                 allow_llm: bool = False, skipped: list = None) -> dict:
    """把底稿组装为报告数据模型（封面 + 六章 + 附录 + 缺失清单）。"""
    inputs = dict(inputs or {})
    skipped = list(skipped or [])
    meta = (pdf_data or {}).get("meta") or {}
    overview = draft.get("公司概览") or {}
    health = draft.get("财务体检") or {}
    core = draft.get("核心指标") or {}
    ratios = health.get("比率")
    if not isinstance(ratios, pd.DataFrame):
        ratios = _table(["指标", "数值", "单位", "备注"])
    dims = health.get("五维") or {}
    detail = health.get("五维明细") or []
    risks = draft.get("风险清单") or []
    panel = draft.get("拐点信号") or {"level": "—", "score": 0, "signals": [], "track": []}
    valuation = draft.get("估值") or {}
    forecast = valuation.get("预测")
    if not isinstance(forecast, pd.DataFrame):
        forecast = pd.DataFrame()
    dcf = valuation.get("DCF") or {}

    audit = audit_fields(draft, inputs, pdf_data)
    filled = audit["filled"]
    for key in ("price", "dividend", "industry", "company"):
        if not inputs.get(key):
            inputs[key] = filled.get(key)
    derived = derive_metrics(draft, inputs)
    rt = rating(draft, derived, derived.get("每股市价"))
    industry = industry_block(draft, pdf_data, inputs, allow_llm)

    company = inputs.get("company") or overview.get("公司") or "未识别公司"
    period = overview.get("报告期") or f"{meta.get('year') or ''} {meta.get('period') or ''}".strip()

    roe, roe_u = _ratio_lookup(ratios, "净资产收益率(ROE)")
    gm, gm_u = _ratio_lookup(ratios, "销售毛利率")
    lev, lev_u = _ratio_lookup(ratios, "资产负债率")
    cover_metrics = [
        ("营业收入", _amt(core.get("营业收入"))),
        ("净利润", _amt(core.get("净利润"))),
        ("净资产收益率(ROE)", _ratio_text(roe, roe_u)),
        ("销售毛利率", _ratio_text(gm, gm_u)),
        ("资产负债率", _ratio_text(lev, lev_u)),
        ("五维综合评分", f"{rt['total']:.1f} / 100"),
    ]

    sections = []

    # 一、公司概况
    info_df = pd.DataFrame([
        {"项目": "公司", "内容": company},
        {"项目": "报告期", "内容": period or "数据暂缺"},
        {"项目": "所属行业", "内容": industry["name"]},
        {"项目": "报表单位", "内容": meta.get("unit") or "元"},
    ])
    blocks = [{"type": "table", "df": info_df}]
    main_snips = (draft.get("行业与经营") or {}).get("主营摘录") or []
    if main_snips:
        blocks.append({"type": "bullets", "items": [
            f"{s.get('snippet', '')} [第{s.get('page')}页]" for s in main_snips]})
    else:
        blocks.append({"type": "note", "text": "主营业务描述：数据暂缺（年报中未检索到相关章节）。"})
    sections.append({"heading": "一、公司概况", "blocks": blocks})

    # 二、行业分析
    blocks = [{"type": "para", "text": f"所属行业：{industry['name']}"}]
    if industry["snippets"]:
        blocks.append({"type": "bullets", "items": [
            f"{s['text']} [第{s['page']}页]" for s in industry["snippets"]]})
    else:
        blocks.append({"type": "note", "text": "行业章节原文：数据暂缺。"})
    if isinstance(industry["peer"], pd.DataFrame) and not industry["peer"].empty:
        peer = industry["peer"].head(12).reset_index()
        peer.columns = [str(c) for c in peer.columns]
        blocks.append({"type": "para", "text": "同行对标（与已上传同行公司比较）："})
        blocks.append({"type": "table", "df": peer})
    if industry["ai_note"]:
        blocks.append({"type": "note",
                       "text": f"{industry['ai_note']['label']}：{industry['ai_note']['text']}"})
    sections.append({"heading": "二、行业分析", "blocks": blocks})

    # 三、财务分析
    key_rows = []
    present = set(ratios["指标"]) if not ratios.empty else set()
    for name in _KEY_RATIOS:
        if name not in present:
            continue
        v, unit = _ratio_lookup(ratios, name)
        digits = 4 if unit in ("倍", "%", "元/股") else 2
        key_rows.append({"指标": name, "数值": _num(v, digits), "单位": unit})
    if not key_rows:
        key_rows = [{"指标": "核心比率", "数值": "数据暂缺", "单位": ""}]
    blocks = [{"type": "table", "df": pd.DataFrame(key_rows)}]
    if dims:
        blocks.append({"type": "para", "text":
                       f"五维综合评分 {rt['total']:.1f} / 100（{health.get('等级') or '—'}）。"})
        blocks.append({"type": "chart", "kind": "five_dim", "data": dims,
                       "fallback": pd.DataFrame([{"维度": k, "得分": f"{v:.1f}"}
                                                 for k, v in dims.items()])})
        blocks.append({"type": "table", "df": pd.DataFrame(
            [{"维度": k, "得分": f"{v:.1f}"} for k, v in dims.items()])})
    dupont = health.get("杜邦") or {}
    if dupont.get("ok"):
        blocks.append({"type": "table", "df": pd.DataFrame([
            {"因素": r["因素"], "上期": _pct(r["上期"]), "本期": _pct(r["本期"]),
             "贡献": f"{r['贡献']:+.2%}"} for r in dupont["rows"]])})
    margin = health.get("毛利率") or {}
    if margin.get("ok"):
        blocks.append({"type": "para", "text":
                       f"毛利率由上期 {margin['gm_prev']:.2%} 变动至本期 {margin['gm_cur']:.2%}"
                       f"（{margin['change']:+.2%}）。"})
    sig_rows = [{"信号": s["名称"], "触发": "是" if s["触发"] else "否",
                 "说明": s["说明"]} for s in panel.get("signals") or []]
    if sig_rows:
        blocks.append({"type": "para", "text":
                       f"拐点预警等级：{panel.get('level')}（{panel.get('score')} 分）。"})
        blocks.append({"type": "table", "df": pd.DataFrame(sig_rows)})
    sections.append({"heading": "三、财务分析", "blocks": blocks})

    # 四、估值判断
    blocks = []
    if dcf.get("ok") and dcf.get("applicable", True):
        dcf_rows = [
            {"项目": "预测期增速", "数值": _pct(dcf.get("growth"))},
            {"项目": "企业价值", "数值": _amt(dcf.get("enterprise"))},
            {"项目": "股权价值", "数值": _amt(dcf.get("equity"))},
            {"项目": "每股价值", "数值": ("数据暂缺" if dcf.get("per_share") is None
                                    else f"{dcf['per_share']:.2f} 元")},
        ]
        blocks.append({"type": "table", "df": pd.DataFrame(dcf_rows)})
        if dcf.get("warning"):
            blocks.append({"type": "note", "text": dcf["warning"]})
    elif dcf.get("ok") is False:
        blocks.append({"type": "note", "text": f"DCF 不适用：{dcf.get('reason') or '数据不足'}。"})
    else:
        blocks.append({"type": "note", "text": "估值结果：数据暂缺。"})

    price = derived.get("每股市价")
    rel = [
        {"指标": "每股市价", "数值": "数据暂缺" if not price else f"{price:.2f} 元"},
        {"指标": "市盈率(P/E)", "数值": ("数据暂缺" if derived.get("市盈率") is None
                                   else f"{derived['市盈率']:.2f} 倍")},
        {"指标": "市净率(P/B)", "数值": ("数据暂缺" if derived.get("市净率") is None
                                   else f"{derived['市净率']:.2f} 倍")},
        {"指标": "股息率", "数值": ("数据暂缺" if derived.get("股息率") is None
                                else f"{derived['股息率']:.2%}")},
        {"指标": "股利支付率", "数值": ("数据暂缺" if derived.get("股利支付率") is None
                                  else f"{derived['股利支付率']:.2%}")},
    ]
    blocks.append({"type": "table", "df": pd.DataFrame(rel)})
    if not price:
        blocks.append({"type": "note", "text": "未提供每股市价，相对估值与估值空间标注为数据暂缺。"})
    rows = forecast
    if isinstance(rows, pd.DataFrame) and not rows.empty:
        blocks.append({"type": "para", "text": "三年确定性外推（单位：亿元）："})
        blocks.append({"type": "chart", "kind": "forecast", "data": rows,
                       "fallback": None})
        view = rows.copy()
        for col in ("营业收入", "净利润", "经营现金流"):
            if col in view:
                view[col] = view[col].map(lambda x: _amt(x))
        blocks.append({"type": "table", "df": view})
    sections.append({"heading": "四、估值判断", "blocks": blocks})

    # 五、投资建议
    blocks = [
        {"type": "para", "text": f"投资评级：{rt['level']}{rt['note']}"},
        {"type": "bullets", "items": rt["reasons"]},
        {"type": "para", "text": "评级上调至「增持」需同时满足以下条件："},
        {"type": "table", "df": pd.DataFrame(
            [{"序号": i + 1, "触发条件": t} for i, t in enumerate(rt["upgrade"])])},
        {"type": "note", "text":
         "评级规则：五维总分 < 40、高危风险 ≥ 2 条或审计意见非标 → 谨慎；"
         "总分 ≥ 70、高危为 0 且（DCF 适用时每股价值/市价 ≥ 1.15）→ 增持；其余 → 中性。"
         "本评级仅基于公开财报的规则化计算，不构成投资建议。"},
    ]
    sections.append({"heading": "五、投资建议", "blocks": blocks})

    # 六、风险提示
    blocks = []
    if risks:
        blocks.append({"type": "table", "df": pd.DataFrame([
            {"类型": r.get("类型"), "等级": r.get("等级"), "依据": r.get("依据"),
             "页码": r.get("页码") if r.get("页码") is not None else "—"}
            for r in risks])})
    else:
        blocks.append({"type": "para", "text": "本次扫描未发现规则命中的风险信号。"})
    from .risk_summary import risk_summary as _risk_summary
    summary = _risk_summary(risks, dims, detail, use_llm=False)
    points = [p["text"] for p in summary.get("risk_points") or []]
    if points:
        blocks.append({"type": "para", "text": "核心风险归纳："})
        blocks.append({"type": "bullets", "items": points})
    sections.append({"heading": "六、风险提示", "blocks": blocks})

    # 附录
    blocks = []
    if not ratios.empty:
        blocks.append({"type": "table", "df": ratios[["指标", "数值", "单位", "备注"]]})
    if detail:
        blocks.append({"type": "table", "df": pd.DataFrame(detail)})
    gaps = [f"{m['label']}（未提供）" for m in audit["missing"]]
    gaps += [f"{REQUIRED_FIELDS.get(k, k)}（已跳过）" for k in skipped]
    blocks.append({"type": "bullets", "items": list(dict.fromkeys(gaps)) or ["无"]})
    sections.append({"heading": "附录：完整数据与缺口清单", "blocks": blocks})

    return {
        "company": company,
        "period": period or "数据暂缺",
        "title": f"{company} 投研报告",
        "rating": rt,
        "industry": industry,
        "cover_metrics": cover_metrics,
        "sections": sections,
        "missing": audit["missing"],
        "skipped": skipped,
        "generated": date.today().isoformat(),
        "source_note": "数据来源：公司定期报告，由智能体自动汇编；不构成投资建议。",
    }


# ---------------- PDF 渲染 ----------------


def _register_font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    if FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(FONT))


def _five_dim_chart(dims: dict):
    from reportlab.graphics.charts.barcharts import HorizontalBarChart
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib import colors

    drawing = Drawing(460, 150)
    chart = HorizontalBarChart()
    chart.x, chart.y, chart.width, chart.height = 95, 12, 345, 126
    chart.data = [[float(v) for v in dims.values()]]
    chart.categoryAxis.categoryNames = list(dims.keys())
    chart.categoryAxis.labels.fontName = FONT
    chart.categoryAxis.labels.fontSize = 8
    chart.valueAxis.valueMin = 0
    chart.valueAxis.valueMax = 20
    chart.valueAxis.labels.fontName = FONT
    chart.valueAxis.labels.fontSize = 7
    chart.barLabels.fontName = FONT
    chart.barLabels.fontSize = 7
    chart.barLabels.nudge = 8
    chart.bars[0].fillColor = colors.HexColor("#3B6EA5")
    drawing.add(chart)
    return drawing


def _forecast_chart(rows: pd.DataFrame):
    from reportlab.graphics.charts.barcharts import VerticalBarChart
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib import colors

    if rows.empty or "年度" not in rows:
        return None
    labels = [str(x) for x in rows["年度"]]
    series, names = [], []
    for col in ("营业收入", "净利润"):
        if col in rows:
            vals = []
            for v in rows[col]:
                vals.append(0.0 if v is None or pd.isna(v) else float(v) / 1e8)
            series.append(vals)
            names.append(col)
    if not series:
        return None
    drawing = Drawing(460, 170)
    chart = VerticalBarChart()
    chart.x, chart.y, chart.width, chart.height = 45, 30, 380, 120
    chart.data = series
    chart.categoryAxis.categoryNames = labels
    chart.categoryAxis.labels.fontName = FONT
    chart.categoryAxis.labels.fontSize = 8
    chart.valueAxis.labels.fontName = FONT
    chart.valueAxis.labels.fontSize = 7
    chart.valueAxis.labelTextFormat = "%0.0f"
    for i, color in enumerate(("#3B6EA5", "#C0504D")):
        if i < len(chart.bars):
            chart.bars[i].fillColor = colors.HexColor(color)
    try:
        chart.legend.fontName = FONT
        chart.legend.fontSize = 7
        chart.legend.alignment = "right"
    except Exception:
        pass
    drawing.add(chart)
    return drawing


def render_pdf(report: dict) -> bytes:
    """按报告数据模型排版 PDF；图表失败自动降级为表格，不影响导出。"""
    try:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER, TA_LEFT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import cm
        from reportlab.platypus import (PageBreak, Paragraph, SimpleDocTemplate,
                                        Spacer, Table, TableStyle)
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("未安装 reportlab，无法导出 PDF。") from exc

    _register_font()
    base = getSampleStyleSheet()
    body = ParagraphStyle("rp-body", parent=base["Normal"], fontName=FONT,
                          fontSize=9.5, leading=14, alignment=TA_LEFT)
    cover_title = ParagraphStyle("rp-cover", parent=body, fontSize=22, leading=30,
                                 alignment=TA_CENTER, spaceAfter=6)
    cover_sub = ParagraphStyle("rp-sub", parent=body, fontSize=11, leading=16,
                               alignment=TA_CENTER)
    rating_style = ParagraphStyle("rp-rating", parent=body, fontSize=14, leading=20,
                                  alignment=TA_CENTER, textColor=colors.HexColor("#B03A2E"))
    h1 = ParagraphStyle("rp-h1", parent=body, fontSize=13, leading=18,
                        spaceBefore=10, spaceAfter=5,
                        textColor=colors.HexColor("#12345E"))
    cell = ParagraphStyle("rp-cell", parent=body, fontSize=7.5, leading=10)
    note = ParagraphStyle("rp-note", parent=body, fontSize=8.5, leading=12,
                          textColor=colors.HexColor("#5A6B7B"),
                          backColor=colors.HexColor("#F2F4F7"))

    page_w, page_h = A4
    margin = 1.5 * cm
    usable = page_w - 2 * margin

    def col_widths(df: pd.DataFrame):
        weights = []
        for col in df.columns:
            texts = [str(col)] + [str(v) for v in df[col].head(60)]
            weights.append(min(max(max((len(t) for t in texts), default=4), 4), 30))
        total = float(sum(weights)) or 1.0
        return [usable * w / total for w in weights]

    def table(df: pd.DataFrame):
        data = [[Paragraph(escape(str(c)), cell) for c in df.columns]]
        for _, row in df.iterrows():
            data.append([Paragraph(escape("" if v is None or pd.isna(v) else str(v)) or " ",
                                   cell) for v in row])
        t = Table(data, colWidths=col_widths(df), repeatRows=1, hAlign="LEFT")
        style = [
            ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#B9C2CC")),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8EDF2")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]
        t.setStyle(TableStyle(style))
        return t

    story = [Spacer(1, 2.4 * cm),
             Paragraph(escape(report["title"]), cover_title),
             Paragraph(escape(f"报告期：{report['period']}　生成日期：{report['generated']}"),
                      cover_sub),
             Spacer(1, 10),
             Paragraph(escape(f"投资评级：{report['rating']['level']}"
                              f"{report['rating']['note']}"), rating_style),
             Spacer(1, 14)]
    story.append(table(pd.DataFrame(
        [{"关键指标": k, "数值": v} for k, v in report["cover_metrics"]])))
    story.append(Spacer(1, 14))
    story.append(Paragraph(escape(report["source_note"]), body))
    story.append(PageBreak())

    for sec in report["sections"]:
        story.append(Paragraph(escape(sec["heading"]), h1))
        for block in sec["blocks"]:
            kind = block.get("type")
            if kind == "para":
                story.append(Paragraph(escape(block["text"]), body))
            elif kind == "bullets":
                for item in block.get("items") or []:
                    story.append(Paragraph(escape(f"· {item}"), body))
            elif kind == "note":
                story.append(Paragraph(escape(block["text"]), note))
            elif kind == "table":
                story.append(table(block["df"]))
            elif kind == "chart":
                drawing = None
                try:
                    if block.get("kind") == "five_dim":
                        drawing = _five_dim_chart(block["data"])
                    elif block.get("kind") == "forecast":
                        drawing = _forecast_chart(block["data"])
                except Exception:
                    drawing = None
                if drawing is not None:
                    story.append(drawing)
                elif block.get("fallback") is not None:
                    story.append(table(block["fallback"]))
            story.append(Spacer(1, 7))

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT, 8)
        canvas.setFillColor(colors.grey)
        if doc.page > 1:
            canvas.drawString(margin, page_h - 1.0 * cm,
                              f"{report['company']} · 投研报告")
            canvas.setStrokeColor(colors.HexColor("#D5DBE3"))
            canvas.line(margin, page_h - 1.15 * cm, page_w - margin, page_h - 1.15 * cm)
        canvas.drawString(margin, 0.8 * cm, "数据来源：公司定期报告；不构成投资建议")
        canvas.drawRightString(page_w - margin, 0.8 * cm, f"第 {doc.page} 页")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4, leftMargin=margin, rightMargin=margin,
        topMargin=1.5 * cm, bottomMargin=1.6 * cm,
        title=report["title"], author="财报分析智能体",
    )
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return buf.getvalue()
