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
from .disclosure import dividend_plan, shareholder_return_summary
from .forecast import dcf as dcf_value
from .numfmt import format_number_cn, format_strings_cn
from .ratios import build_data
from .risk_summary import score_paths, top_dims

FONT = "STSong-Light"
# 投研报告视觉规范：深海军蓝主色 + 单一强调蓝 + 语义色，避免多色竞争
NAVY = "#12345E"
BLUE = "#2F6FB2"
INK = "#1F2A37"
MUTED = "#5F7183"
LINE = "#D8E0E8"
TINT = "#F4F7FA"
RATING_COLORS = {"增持": "#1E7A4B", "中性": "#A6761D", "谨慎": "#B03A2E",
                 "未评级": "#55606E"}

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
    r"([\u4e00-\u9fa5A-Za-z0-9、（）()·\-]{2,20}?"
    r"(?:制造业|服务业|批发业|零售业|建筑业|金融业|保险业|证券业|采矿业|"
    r"软件和信息技术服务业|电力、热力生产和供应业))"
)
# 国民经济行业分类代码（如 F51 批发业 / C33 金属制品业）
_GB_INDUSTRY_RE = re.compile(r"属于[“\"]([A-Z]\d{2}[^”\"，。；]{1,10})[”\"]")
_BAD_INDUSTRY = ("情况", "发展", "阶段", "特点", "如下", "不适用", "公司", "行业",
                 "分类", "主要", "变更", "指引", "规定", "准则", "披露",
                 "项目", "同比", "增减", "金额", "占", "营业收入", "营业成本",
                 "利润", "本期", "上期")
# 年报常只写“所属行业：工业自动化”或直接在业务章节描述，缺少“xx业”后缀；
# 用高精度关键词兜底，仅当至少出现 2 次时采用，避免单次提及误判。
_INDUSTRY_HINTS = (
    ("半导体/集成电路", ("半导体", "集成电路", "芯片设计", "晶圆")),
    ("工业自动化/仪器仪表", ("工业自动化", "仪器仪表", "控制系统装置")),
    ("医药生物", ("医药制造", "生物制品", "医疗器械", "药品研发")),
    ("食品饮料", ("食品制造", "饮料制造", "白酒", "乳制品")),
    ("基础化工", ("化学原料", "化学制品", "化工新材料")),
    ("汽车零部件", ("汽车零部件", "汽车部件")),
    ("软件和信息技术服务业", ("软件产品", "信息技术服务", "云计算服务",
                              "网络安全", "安全软件")),
    ("纺织服饰", ("服装", "服饰", "纺织")),
    ("出版传媒", ("出版物", "图书发行", "出版传媒")),
    ("电力设备", ("电机", "微特电机", "输配电", "光伏", "锂电池", "电气设备")),
    ("电子材料", ("电子材料", "磁性材料", "靶材", "液晶材料")),
    ("环保", ("环保设备", "固废处理", "危废处理")),
    ("通信设备", ("光通信", "光模块", "通信设备")),
    ("广告营销", ("广告", "营销服务")),
    ("非金属材料", ("高岭土", "非金属矿")),
)


def _hint_industry(pages: list) -> str:
    text = "".join((pg.get("text") or "") for pg in pages[:60])
    best, best_hits = "", 1
    for name, words in _INDUSTRY_HINTS:
        hits = sum(text.count(w) for w in words)
        if hits > best_hits:
            best, best_hits = name, hits
    return best


def _num(v, digits=2):
    return ("—" if v is None or (isinstance(v, float) and pd.isna(v))
            else f"{v:,.{digits}f}".replace(",", "，"))


def _num_txt(v, digits=2):
    """表格数值：缺失统一标注「数据暂缺」，不出现空单元格。"""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "数据暂缺"
    try:
        return f"{float(v):,.{digits}f}".replace(",", "，")
    except (TypeError, ValueError):
        return str(v)


def _amt(v):
    return "数据暂缺" if v is None else f"{v / 1e8:,.2f} 亿元".replace(",", "，")


def _pct(v):
    return "数据暂缺" if v is None else f"{v:.2%}"


def _ratio_text(v, unit):
    """按比率的原始单位展示（百分比指标的值已是 ×100 后的数字）。"""
    if v is None:
        return "数据暂缺"
    if unit == "%":
        return f"{v:.2f}%"
    if unit == "亿元":
        return f"{v:,.2f} 亿元".replace(",", "，")
    if unit == "元/股":
        return f"{v:.4f} 元/股"
    return f"{v:.2f} {unit}".strip()


def _fmt_value(v, unit: str = "") -> str:
    """按数据类型统一精度：比率 2 位、金额 2 位、倍数 2 位、每股 2 位、天数 1 位。"""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "数据暂缺"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    if unit == "%":
        return f"{x:.2f}%"
    if unit in ("亿元", "元"):
        return f"{x:,.2f}".replace(",", "，")
    if unit in ("倍", "元/股"):
        return f"{x:.2f}"
    if unit == "天":
        return f"{x:.1f}"
    return f"{x:,.2f}".replace(",", "，")


def _fmt_check_value(v) -> str:
    """五维明细结果：百分比 2 位，金额按亿元/万元展示，其余保留 2 位。"""
    if v is None:
        return "数据暂缺"
    text = str(v).strip()
    if text in ("数据缺失", "数据暂缺", ""):
        return "数据暂缺"
    if text.endswith("%"):
        try:
            return f"{float(text[:-1]):.2f}%"
        except ValueError:
            return text
    try:
        x = float(text.replace(",", ""))
    except ValueError:
        return text
    if abs(x) >= 1e8:
        return f"{x / 1e8:,.2f} 亿元".replace(",", "，")
    if abs(x) >= 1e4:
        return f"{x / 1e4:,.2f} 万元".replace(",", "，")
    return f"{x:,.2f}".replace(",", "，")


# ---------------- 字段推断与校验 ----------------


def _clean_gb_industry(name: str) -> str:
    """把「F51批发业」清理为「批发业」，并过滤表头类噪声。"""
    name = re.sub(r"^[A-Z]\d{2}", "", (name or "").strip()).strip()
    if not (2 <= len(name) <= 14) or not name.endswith("业"):
        return ""
    if any(bad in name for bad in _BAD_INDUSTRY):
        return ""
    return name


def infer_industry(pdf_data: dict) -> str:
    """从年报前部匹配行业表述；优先国民经济行业分类代码，找不到返回空串。"""
    pages = (pdf_data or {}).get("pages") or []
    found = []
    for pg in pages[:40]:
        text = pg.get("text") or ""
        for m in _GB_INDUSTRY_RE.finditer(text):
            name = _clean_gb_industry(m.group(1))
            if name and name not in found:
                found.append(name)
        if len(found) >= 2:
            return "、".join(found[:2])
        for m in _INDUSTRY_RE.finditer(text):
            name = m.group(1).strip()
            if not (2 <= len(name) <= 20) or not name.endswith("业"):
                continue
            if name.endswith("营业") or name == "行业":
                continue
            if any(bad in name for bad in _BAD_INDUSTRY):
                continue
            if re.search(r"\d", name):
                continue
            return name
    return "、".join(found[:2]) or _hint_industry(pages)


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
    if health.get("适用") is False:
        return {"level": "未评级", "note": "", "total": None, "high": high,
                "reasons": [
                    "检测到金融企业报表，五维评分、Altman Z 与经营现金流 DCF 不适用，"
                    "未给出投资评级。",
                    f"风险扫描命中 {len(risks)} 条信号，其中高危 {high} 条。",
                ],
                "upgrade": []}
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
    raw = [
        {"page": s.get("page"), "text": s.get("snippet") or s.get("text") or ""}
        for s in (info.get("行业摘录") or []) if s
    ]
    # 行业段落误抓“公司从事的主要业务”时，与公司概况重复；去掉这类摘录。
    # 同时剔除“详见本报告本节……”等交叉引用句，它们不是行业内容。
    _pointer = ("详见本报告", "参见本报告", "敬请查阅", "敬请参阅", "详见本节")
    snippets = [s for s in raw
                if not any(k in s["text"] for k in
                           ("公司从事的主要业务", "主营业务分", "主要产品及用途"))
                and not any(p in s["text"] for p in _pointer)]
    if not snippets:
        snippets = [s for s in raw if "行业" in s["text"] and "地位" not in s["text"]
                    and not any(p in s["text"] for p in _pointer)]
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


REQUIRED_HEADINGS = ("一、公司概况", "二、行业分析", "三、财务分析",
                     "四、估值判断", "五、投资建议", "六、风险提示", "附录")
_FRAGMENT_START = tuple("，。、；：）】」』,.;)")


def _second_pass(pdf_data: dict, keywords: list, limit: int = 2) -> list:
    """章节缺内容时的二次补全：换关键词重新检索年报原文。"""
    from .attribution import mdna_evidence

    return mdna_evidence(pdf_data, keywords, limit=limit)


def _cite(item: dict) -> str:
    page = item.get("page")
    return f"{item.get('snippet') or ''}{f' [第{page}页]' if page else ''}"


def _clean_items(items: list) -> list:
    """清理列表项：去掉句首标点、过短项与重复项。"""
    out, seen = [], set()
    for text in items:
        s = (text or "").strip().lstrip("，。、；：")
        if len(s) < 6:
            continue
        key = re.sub(r"\s", "", s)[:40]
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out


def validate_report(report: dict) -> list:
    """输出完整性校验：章节齐全、块非空、段落不以标点起始。"""
    issues = []
    sections = report.get("sections") or []
    heads = [s.get("heading") or "" for s in sections]
    for need in REQUIRED_HEADINGS:
        if not any(h.startswith(need) for h in heads):
            issues.append(f"缺少章节：{need}")
    for sec in sections:
        blocks = sec.get("blocks") or []
        name = sec.get("heading") or "未命名章节"
        if not blocks:
            issues.append(f"{name} 无内容")
        for block in blocks:
            if block.get("type") == "para":
                text = (block.get("text") or "").strip()
                if len(text) < 6:
                    issues.append(f"{name} 段落过短")
                elif text.startswith(_FRAGMENT_START):
                    issues.append(f"{name} 段落以标点起始")
            elif block.get("type") == "bullets":
                for text in block.get("items") or []:
                    if (text or "").strip().startswith(_FRAGMENT_START):
                        issues.append(f"{name} 列表项缺少句首")
    return issues


def _repair_report(report: dict, pdf_data: dict) -> None:
    """二次补全：清理列表、补齐缺失章节的原文摘录，确保每章都有内容。"""
    sections = report.get("sections") or []
    for sec in sections:
        for block in sec.get("blocks") or []:
            if block.get("type") == "bullets":
                block["items"] = _clean_items(block.get("items") or [])

    if sections and "公司概况" in (sections[0].get("heading") or ""):
        has_main = any(b.get("type") == "bullets" and b.get("items")
                       for b in sections[0]["blocks"])
        if not has_main:
            snips = _second_pass(pdf_data, ["主营业务", "主要业务", "经营模式"], 2)
            if snips:
                sections[0]["blocks"].insert(1, {
                    "type": "bullets",
                    "items": _clean_items([_cite(s) for s in snips])})

    for sec in sections:
        if "行业分析" in (sec.get("heading") or ""):
            has_text = any(b.get("type") == "bullets" and b.get("items")
                           for b in sec["blocks"])
            if not has_text:
                snips = _second_pass(
                    pdf_data, ["行业情况", "行业发展趋势", "市场竞争"], 2)
                if snips:
                    sec["blocks"].insert(1, {
                        "type": "bullets",
                        "items": _clean_items([_cite(s) for s in snips])})

    for sec in sections:
        if not sec.get("blocks"):
            sec["blocks"] = [{"type": "note",
                              "text": "数据暂缺：本期报告未检索到该章节的有效披露。"}]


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
        ("五维综合评分", "不适用（金融企业）" if rt["total"] is None
         else f"{rt['total']:.1f} / 100"),
    ]

    sections = []

    # 一、公司概况
    info_df = pd.DataFrame([
        {"项目": "公司", "内容": company},
        {"项目": "报告期", "内容": period or "数据暂缺"},
        {"项目": "所属行业", "内容": industry["name"]},
        {"项目": "报表单位", "内容": (meta.get("unit") or "元")
         + ("（未识别单位，按元处理）" if meta.get("unit_assumed") else "")},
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
        peer = industry["peer"].head(10).reset_index()
        peer.columns = [str(c) for c in peer.columns]
        if len(peer.columns) > 7:  # 控制版面宽度，避免跨设备缩放后无法阅读
            peer = peer.iloc[:, :7]
            blocks.append({"type": "note",
                           "text": "同行公司较多，仅展示前 5 家对标结果。"})
        for col in peer.columns[1:]:
            peer[col] = peer[col].map(
                lambda x: "—" if x is None or pd.isna(x) else _fmt_value(x))
        blocks.append({"type": "para", "text": "同行对标（与已上传同行公司比较）："})
        blocks.append({"type": "table", "df": peer})
        blocks.append({"type": "note", "text":
                       "同行数据取自各自最近报告期，未统一年化；跨期间、跨行业对比仅供参考。"})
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
        key_rows.append({"指标": name, "数值": _num_txt(v, 1 if unit == "天" else 2),
                         "单位": unit})
    if not key_rows:
        key_rows = [{"指标": "核心比率", "数值": "数据暂缺", "单位": ""}]
    blocks = [{"type": "table", "df": pd.DataFrame(key_rows)}]
    if not ratios.empty:
        roe_row = ratios[ratios["指标"] == "净资产收益率(ROE)"]
        if not roe_row.empty:
            caliber = roe_row.iloc[0].get("口径") or "标准"
            label = "期末净资产" if caliber == "标准" else f"{caliber}净资产"
            blocks.append({"type": "note", "text":
                           f"ROE 按{label}口径计算；年报披露的加权平均 ROE "
                           "可能与此存在差异。"})
    if health.get("适用") is False:
        blocks.append({"type": "note", "text":
                       "检测到金融企业报表，五维评分与 Altman Z 不适用，"
                       "本节仅列示比率与杜邦/毛利率等可计算指标。"})
    elif dims:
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
        delta = round(margin["gm_cur"] * 100, 2) - round(margin["gm_prev"] * 100, 2)
        blocks.append({"type": "para", "text":
                       f"毛利率由上期 {margin['gm_prev']:.2%} 变动至本期 {margin['gm_cur']:.2%}"
                       f"（{delta:+.2f} 个百分点）。"})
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
        # 关键假设敏感性：增速上下调整 5 个百分点
        sens_rows = []
        for adjust in (-0.05, 0.0, 0.05):
            alt = dcf_value(pdf_data, growth_adjust=adjust)
            if alt.get("ok") and alt.get("applicable", True):
                sens_rows.append({"增速调整": f"{adjust:+.0%}",
                                  "每股价值": (f"{alt['per_share']:.2f} 元"
                                           if alt.get("per_share") is not None else "数据暂缺")})
        if len(sens_rows) >= 2:
            blocks.append({"type": "para", "text":
                           "DCF 敏感性（WACC 10%、永续增长 3%，仅调整预测期增速）："})
            blocks.append({"type": "table", "df": pd.DataFrame(sens_rows)})
    elif dcf.get("ok") and not dcf.get("applicable", True):
        blocks.append({"type": "note", "text":
                       f"DCF 不适用：{dcf.get('reason') or '金融企业或负净资产情形'}"})
    elif dcf.get("ok") is False:
        blocks.append({"type": "note", "text": f"DCF 不适用：{dcf.get('reason') or '数据不足'}。"})
    warnings = valuation.get("预测预警") or []
    for warning in warnings:
        blocks.append({"type": "note", "text": warning})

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
    blocks.append({"type": "note", "text":
                   "相对估值与 DCF 是两种不同视角，需结合行业、盈利质量与假设差异交叉判断；"
                   "本报告不输出目标价或买卖建议。"})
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
    ]
    if rt.get("total") is not None:
        blocks.append({"type": "para", "text": "评级上调至「增持」需同时满足以下条件："})
        blocks.append({"type": "table", "df": pd.DataFrame(
            [{"序号": i + 1, "触发条件": t} for i, t in enumerate(rt["upgrade"])])})
        blocks.append({"type": "note", "text":
                       "评级规则：五维总分 < 40、高危风险 ≥ 2 条或审计意见非标 → 谨慎；"
                       "总分 ≥ 70、高危为 0 且（DCF 适用时每股价值/市价 ≥ 1.15）→ 增持；"
                       "其余 → 中性。本评级仅基于公开财报的规则化计算，不构成投资建议。"})
    else:
        blocks.append({"type": "note", "text":
                       "金融企业不适用工商企业五维评分与经营现金流 DCF，"
                       "本报告不输出评级与目标价，仅列示风险与可计算指标。"})
    sections.append({"heading": "五、投资建议", "blocks": blocks})

    # 六、风险提示
    blocks = []
    if risks:
        blocks.append({"type": "table", "df": pd.DataFrame([
            {"类型": r.get("类型"), "等级": r.get("等级"), "依据": r.get("依据"),
             "页码": f"第{r['页码']}页" if r.get("页码") is not None else "—"}
            for r in risks])})
    else:
        blocks.append({"type": "para", "text": "本次扫描未发现规则命中的风险信号。"})
    from .risk_summary import risk_summary as _risk_summary
    applicable = health.get("适用", True)
    summary = _risk_summary(risks, dims if applicable else {},
                            detail if applicable else [], use_llm=False)
    points = [p["text"] for p in summary.get("risk_points") or []]
    if points:
        blocks.append({"type": "para", "text": "核心风险归纳："})
        blocks.append({"type": "bullets", "items": points})
    sections.append({"heading": "六、风险提示", "blocks": blocks})

    # 附录
    blocks = []
    if not ratios.empty:
        view = ratios[["指标", "数值", "单位", "备注"]].copy()
        # 页面已推导或用户补充的估值指标，回填到附录，保持与正文一致
        for name, value in (("每股股利", derived.get("每股股利")),
                            ("股利支付率", derived.get("股利支付率")),
                            ("股息率", derived.get("股息率"))):
            if value is None:
                continue
            if name in ("股利支付率", "股息率"):  # 衍生值为小数，比率表按百分数存储
                value *= 100
            mask = view["指标"] == name
            if mask.any():
                view.loc[mask, "数值"] = value
                view.loc[mask, "备注"] = ""
        view["数值"] = [_num_txt(v, 1 if u == "天" else 2)
                       for v, u in zip(view["数值"], view["单位"])]
        view["备注"] = view["备注"].map(lambda x: "" if x is None or pd.isna(x) else str(x))
        blocks.append({"type": "table", "df": view})
    if detail:
        detail_rows = []
        for d in detail:
            row = dict(d)
            row["结果"] = _fmt_check_value(d.get("结果"))
            row["通过"] = "是" if d.get("通过") else "否"
            detail_rows.append(row)
        blocks.append({"type": "table", "df": pd.DataFrame(detail_rows)})
    if pdf_data:
        _data = build_data(pdf_data)
        sr = shareholder_return_summary(pdf_data, _data)
        sr_lines = []
        if sr["dividend"]:
            d = sr["dividend"]
            payout = (f"，支付率约 {d['payout']:.1%}" if d.get("payout") is not None else "")
            sr_lines.append(f"分红：每 10 股派 {d['per_ten']:.2f} 元（含税）{payout}（第{d['page']}页）")
        else:
            sr_lines.append("分红：本次规则未检索到现金分红方案")
        for key, label in (("buyback", "回购"), ("issuance", "增发"),
                           ("scope", "合并范围变化")):
            item = sr.get(key)
            sr_lines.append(f"{label}：第{item['page']}页有相关披露" if item
                            else f"{label}：本次规则未检索到相关披露")
        if sr["minority"]:
            m = sr["minority"]
            profit_txt = ("少数股东损益为负（亏损）"
                          if m["profit_ratio"] < 0
                          else f"损益占净利润 {m['profit_ratio']:.1%}")
            eq = ""
            if m.get("equity_ratio") is not None:
                eq = ("，少数股东权益为负" if m["equity_ratio"] < 0
                      else f"，少数股东权益占比 {m['equity_ratio']:.1%}")
            sr_lines.append(f"少数股东：{profit_txt}{eq}")
        else:
            sr_lines.append("少数股东：未提取到少数股东损益数据")
        blocks.append({"type": "para", "text": "股东回报与合并范围（辅助信息）"})
        blocks.append({"type": "bullets", "items": sr_lines})
        blocks.append({"type": "note", "text":
                       "说明：会计质量、分红/回购/合并范围均为关键词检索结果，"
                       "“未检索到”不代表事项不存在，需结合附注人工复核。"})
    gaps = [f"{m['label']}（未提供）" for m in audit["missing"]]
    gaps += [f"{REQUIRED_FIELDS.get(k, k)}（已跳过）" for k in skipped]
    blocks.append({"type": "bullets", "items": list(dict.fromkeys(gaps)) or ["无"]})
    sections.append({"heading": "附录：完整数据与缺口清单", "blocks": blocks})

    report = {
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
    _repair_report(report, pdf_data)
    report = format_strings_cn(report)
    report["validation"] = validate_report(report)
    return report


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
    chart.bars[0].fillColor = colors.HexColor(BLUE)
    chart.valueAxis.visibleGrid = True
    chart.valueAxis.gridStrokeColor = colors.HexColor(LINE)
    chart.valueAxis.gridStrokeWidth = 0.4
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
    drawing = Drawing(460, 185)
    chart = VerticalBarChart()
    chart.x, chart.y, chart.width, chart.height = 45, 38, 380, 120
    chart.data = series
    chart.categoryAxis.categoryNames = labels
    chart.categoryAxis.labels.fontName = FONT
    chart.categoryAxis.labels.fontSize = 8
    chart.valueAxis.labels.fontName = FONT
    chart.valueAxis.labels.fontSize = 7
    chart.valueAxis.labelTextFormat = "%0.0f"
    palette = (BLUE, "#7A9E7E")
    for i, color in enumerate(palette):
        if i < len(chart.bars):
            chart.bars[i].fillColor = colors.HexColor(color)
    try:
        from reportlab.graphics.charts.legends import Legend
        legend = Legend()
        legend.x, legend.y = 250, 9
        legend.fontName = FONT
        legend.fontSize = 7
        legend.columnMaximum = 2
        legend.deltax = 90
        legend.colorNamePairs = [
            (colors.HexColor(palette[i]), names[i]) for i in range(len(names))]
        drawing.add(legend)
    except Exception:
        pass
    drawing.add(chart)
    return drawing


def render_pdf(report: dict) -> bytes:
    """按投研报告视觉规范排版 PDF；图表失败自动降级为表格，不影响导出。"""
    try:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import cm
        from reportlab.pdfgen import canvas as pdf_canvas
        from reportlab.platypus import (CondPageBreak, HRFlowable, PageBreak,
                                        Paragraph, SimpleDocTemplate, Spacer,
                                        Table, TableStyle)
        from reportlab.platypus.flowables import KeepTogether
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("未安装 reportlab，无法导出 PDF。") from exc

    _register_font()
    base = getSampleStyleSheet()
    body = ParagraphStyle("rp-body", parent=base["Normal"], fontName=FONT,
                          fontSize=9.5, leading=15.5, alignment=TA_LEFT,
                          textColor=colors.HexColor(INK), spaceAfter=4)
    bullet = ParagraphStyle("rp-bullet", parent=body, leftIndent=13, bulletIndent=2,
                            bulletFontName=FONT, bulletFontSize=9, spaceAfter=3)
    cover_kicker = ParagraphStyle("rp-kicker", parent=body, fontSize=8.5, leading=12,
                                  alignment=TA_CENTER, textColor=colors.HexColor(BLUE))
    cover_title = ParagraphStyle("rp-cover", parent=body, fontSize=23, leading=31,
                                 alignment=TA_CENTER, textColor=colors.HexColor(NAVY),
                                 spaceAfter=8)
    cover_sub = ParagraphStyle("rp-sub", parent=body, fontSize=10, leading=15,
                               alignment=TA_CENTER, textColor=colors.HexColor(MUTED))
    h1 = ParagraphStyle("rp-h1", parent=body, fontSize=13, leading=19,
                        textColor=colors.HexColor(NAVY), spaceBefore=0, spaceAfter=0)
    cell = ParagraphStyle("rp-cell", parent=body, fontSize=7.8, leading=10.6,
                          spaceAfter=0)
    cell_r = ParagraphStyle("rp-cell-r", parent=cell, alignment=TA_RIGHT)
    cell_head = ParagraphStyle("rp-cell-h", parent=cell, fontSize=7.8, leading=10.6,
                               textColor=colors.white)
    note_style = ParagraphStyle("rp-note", parent=body, fontSize=8.4, leading=12.6,
                                textColor=colors.HexColor(MUTED), spaceAfter=0)
    caption = ParagraphStyle("rp-caption", parent=body, fontSize=7.8, leading=11,
                             textColor=colors.HexColor(MUTED), spaceAfter=0)
    card_label = ParagraphStyle("rp-card-l", parent=body, fontSize=7.6, leading=10,
                                alignment=TA_CENTER, textColor=colors.HexColor(MUTED))
    card_value = ParagraphStyle("rp-card-v", parent=body, fontSize=13, leading=18,
                                alignment=TA_CENTER, textColor=colors.HexColor(NAVY))

    page_w, page_h = A4
    margin = 1.55 * cm
    usable = page_w - 2 * margin

    def is_numeric_col(series) -> bool:
        vals = [v for v in series.astype(str).head(40) if v not in ("", "—", "nan")]
        if not vals:
            return False
        hit = sum(1 for v in vals
                  if re.fullmatch(r"-?[\d,]+(\.\d+)?\s*(%|亿元|元|倍|元/股)?", v))
        return hit / len(vals) >= 0.6

    def col_widths(df: pd.DataFrame):
        weights = []
        for col in df.columns:
            if is_numeric_col(df[col]):
                sample = [format_number_cn(v) for v in df[col].head(60)
                          if v is not None and not pd.isna(v)]
                weights.append(min(max(max((len(t) for t in sample), default=6), 6), 18))
                continue
            texts = [str(col)] + [str(v) for v in df[col].head(60)]
            weights.append(min(max(max((len(t) for t in texts), default=4), 4), 26))
        total = float(sum(weights)) or 1.0
        return [usable * w / total for w in weights]

    def table(df: pd.DataFrame):
        heads = [Paragraph(escape(str(c)), cell_head) for c in df.columns]
        rows = []
        for _, row in df.iterrows():
            line = []
            for col, v in zip(df.columns, row):
                if v is None or pd.isna(v):
                    txt = ""
                elif isinstance(v, (int, float)) and not isinstance(v, bool):
                    txt = format_number_cn(v)
                else:
                    txt = str(v)
                style = cell_r if is_numeric_col(df[col]) else cell
                line.append(Paragraph(escape(txt) or " ", style))
            rows.append(line)
        t = Table([heads] + rows, colWidths=col_widths(df),
                  repeatRows=1, hAlign="LEFT")
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(NAVY)),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor(LINE)),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1),
             [colors.white, colors.HexColor(TINT)]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ]))
        return t

    def section_head(heading: str):
        bar = Table([[""]], colWidths=[0.12 * cm], rowHeights=[0.62 * cm])
        bar.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(BLUE)),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        head = Table([[bar, Paragraph(escape(heading), h1)]],
                     colWidths=[0.34 * cm, usable - 0.34 * cm])
        head.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        return [Spacer(1, 15), head,
                HRFlowable(width="100%", thickness=0.6,
                           color=colors.HexColor(LINE), spaceBefore=2, spaceAfter=7)]

    def callout(text: str):
        box = Table([[Paragraph(escape(text), note_style)]],
                    colWidths=[usable])
        box.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(TINT)),
            ("LINEBEFORE", (0, 0), (0, -1), 2.2, colors.HexColor(BLUE)),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        return box

    def metric_cards(items):
        card_w = usable / 3.0
        cards = []
        for label, value in items:
            inner = Table([[Paragraph(escape(str(label)), card_label)],
                           [Paragraph(escape(str(value)), card_value)]],
                          colWidths=[card_w - 16])
            inner.setStyle(TableStyle([
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ]))
            cards.append(inner)
        while len(cards) % 3:
            cards.append("")
        rows = [cards[i:i + 3] for i in range(0, len(cards), 3)]
        t = Table(rows, colWidths=[card_w] * 3)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(TINT)),
            ("GRID", (0, 0), (-1, -1), 5, colors.white),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        return t

    level = report["rating"]["level"]
    level_color = colors.HexColor(RATING_COLORS.get(level, BLUE))
    rating_text = f"投资评级　{level}{report['rating']['note']}"
    badge = Table([[Paragraph(escape(rating_text), ParagraphStyle(
        "rp-badge", parent=body, fontSize=13, leading=18, alignment=TA_CENTER,
        textColor=level_color))]], colWidths=[9.6 * cm])
    badge.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(TINT)),
        ("LINEBEFORE", (0, 0), (0, -1), 4, level_color),
        ("TOPPADDING", (0, 0), (-1, -1), 9),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
    ]))

    story = [
        Table([[""]], colWidths=[usable], rowHeights=[0.12 * cm],
              style=[("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(NAVY))]),
        Spacer(1, 2.0 * cm),
        Paragraph("INVESTMENT RESEARCH　/　智能投研报告", cover_kicker),
        Spacer(1, 8),
        Paragraph(escape(report["title"]), cover_title),
        Paragraph(escape(f"报告期 {report['period']}　|　生成日期 {report['generated']}"),
                  cover_sub),
        Spacer(1, 30),
        badge,
        Spacer(1, 26),
        metric_cards(report["cover_metrics"]),
        Spacer(1, 34),
        Paragraph(escape(report["source_note"]), caption),
        Spacer(1, 3),
        Paragraph("全部数值均来自公司定期报告，可在底稿与附录中逐项追溯。", caption),
        PageBreak(),
    ]

    for sec in report["sections"]:
        # 章节标题不单独落在页脚：剩余空间不足时整体换页
        story.append(CondPageBreak(5.5 * cm))
        story.extend(section_head(sec["heading"]))
        for block in sec["blocks"]:
            kind = block.get("type")
            if kind == "para":
                story.append(Paragraph(escape(block["text"]), body))
            elif kind == "bullets":
                for item in block.get("items") or []:
                    story.append(Paragraph(escape(item), bullet, bulletText="·"))
            elif kind == "note":
                story.append(callout(block["text"]))
            elif kind == "table":
                df = block["df"]
                flow = table(df)
                # 小表整体保持，避免只留一行跨页
                if len(df) <= 9:
                    story.append(KeepTogether([flow]))
                else:
                    story.append(flow)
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
                    story.append(KeepTogether([drawing, Spacer(1, 2)]))
                elif block.get("fallback") is not None:
                    story.append(table(block["fallback"]))
            story.append(Spacer(1, 8))

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT, 7.8)
        canvas.setFillColor(colors.HexColor(MUTED))
        if doc.page > 1:
            canvas.drawString(margin, page_h - 1.05 * cm,
                              f"{report['company']} · 投研报告")
            canvas.drawRightString(page_w - margin, page_h - 1.05 * cm,
                                   f"报告期 {report['period']}")
            canvas.setStrokeColor(colors.HexColor(LINE))
            canvas.setLineWidth(0.6)
            canvas.line(margin, page_h - 1.25 * cm, page_w - margin, page_h - 1.25 * cm)
        canvas.restoreState()

    class NumberedCanvas(pdf_canvas.Canvas):
        """两遍绘制：先收集页数，再统一写页脚，保证「第 X 页 / 共 Y 页」。"""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved = []

        def showPage(self):
            self._saved.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._saved)
            for state in self._saved:
                self.__dict__.update(state)
                self._footer(total)
                super().showPage()
            super().save()

        def _footer(self, total):
            self.saveState()
            self.setFont(FONT, 7.8)
            self.setFillColor(colors.HexColor(MUTED))
            self.setStrokeColor(colors.HexColor(LINE))
            self.setLineWidth(0.5)
            self.line(margin, 1.25 * cm, page_w - margin, 1.25 * cm)
            self.drawString(margin, 0.85 * cm,
                            "数据来源：公司定期报告；本报告不构成投资建议")
            self.drawRightString(page_w - margin, 0.85 * cm,
                                 f"第 {self._pageNumber} 页 / 共 {total} 页")
            self.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4, leftMargin=margin, rightMargin=margin,
        topMargin=1.6 * cm, bottomMargin=1.7 * cm,
        title=report["title"], author="财报分析智能体",
    )
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page,
              canvasmaker=NumberedCanvas)
    return buf.getvalue()
