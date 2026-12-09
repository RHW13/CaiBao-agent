"""归因分解：杜邦三因素连环替代、毛利率变动瀑布、管理层讨论佐证检索。"""
import re

import plotly.graph_objects as go

from .evaluator import eval_text
from .notes_scan import build_notes
from .ratios import build_data

MDNA_KEYWORDS = ["营业收入", "毛利率", "净利润", "现金流", "应收账款", "存货", "研发", "风险"]


def dupont_attribution(pdf_data: dict) -> dict:
    """连环替代法：ROE 变动 = 净利率贡献 + 周转率贡献 + 权益乘数贡献。"""
    data = build_data(pdf_data)
    m0 = eval_text(data, "净利润_上期 / 营业收入_上期")
    t0 = eval_text(data, "营业收入_上期 / 资产总计_上期")
    l0 = eval_text(data, "资产总计_上期 / 所有者权益合计_上期")
    m1 = eval_text(data, "净利润 / 营业收入")
    t1 = eval_text(data, "营业收入 / 资产总计_平均")
    l1 = eval_text(data, "资产总计_平均 / 所有者权益合计_平均")

    if any(v is None for v in (m0, t0, l0, m1, t1, l1)):
        return {"ok": False, "rows": [], "roe_prev": None, "roe_cur": None, "change": None}

    base = m0 * t0 * l0
    step1 = m1 * t0 * l0
    step2 = m1 * t1 * l0
    step3 = m1 * t1 * l1
    rows = [
        {"因素": "销售净利率", "上期": m0, "本期": m1, "贡献": step1 - base},
        {"因素": "总资产周转率", "上期": t0, "本期": t1, "贡献": step2 - step1},
        {"因素": "权益乘数", "上期": l0, "本期": l1, "贡献": step3 - step2},
    ]
    return {
        "ok": True, "rows": rows,
        "roe_prev": base, "roe_cur": step3, "change": step3 - base,
        "identity_ok": abs(sum(r["贡献"] for r in rows) - (step3 - base)) < 1e-12,
    }


def palepu_attribution(pdf_data: dict) -> dict:
    """帕利普五因素分解：税负 × 利息负担 × 营业利润率 × 周转率 × 权益乘数。

    与杜邦三因素同源，但把“净利率”进一步拆成税负、利息与经营利润率，
    用于解释 ROE 变化来自税务、融资成本还是经营效率。
    """
    data = build_data(pdf_data)
    interest = abs(data.get("利息费用") or 0.0)
    revenue, revenue0 = data.get("营业收入"), data.get("营业收入_上期")
    profit, profit0 = data.get("净利润"), data.get("净利润_上期")
    pretax, pretax0 = data.get("利润总额"), data.get("利润总额_上期")
    assets = data.get("资产总计_平均") or data.get("资产总计")
    assets0 = data.get("资产总计_上期")
    equity = data.get("所有者权益合计_平均") or data.get("所有者权益合计")
    equity0 = data.get("所有者权益合计_上期")

    def div(a, b):
        return None if a is None or b in (None, 0) else a / b

    ebit, ebit0 = (pretax + interest if pretax is not None else None,
                   pretax0 + interest if pretax0 is not None else None)
    prev_factors = [
        ("税负效应", div(profit0, pretax0)),
        ("利息负担", div(pretax0, ebit0)),
        ("营业利润率", div(ebit0, revenue0)),
        ("总资产周转率", div(revenue0, assets0)),
        ("权益乘数", div(assets0, equity0)),
    ]
    cur_factors = [
        ("税负效应", div(profit, pretax)),
        ("利息负担", div(pretax, ebit)),
        ("营业利润率", div(ebit, revenue)),
        ("总资产周转率", div(revenue, assets)),
        ("权益乘数", div(assets, equity)),
    ]
    values = [v for _, v in prev_factors + cur_factors]
    if any(v is None for v in values):
        return {"ok": False, "rows": [], "roe_prev": None, "roe_cur": None,
                "change": None, "reason": "缺少净利润、利润总额、收入、资产或权益数据"}

    base, current = 1.0, 1.0
    for _, v in prev_factors:
        base *= v
    for _, v in cur_factors:
        current *= v
    rows, running = [], base
    for i, ((name, prev), (_, cur)) in enumerate(zip(prev_factors, cur_factors)):
        mixed = 1.0
        for j in range(5):
            mixed *= cur_factors[j][1] if j <= i else prev_factors[j][1]
        rows.append({"因素": name, "上期": prev, "本期": cur, "贡献": mixed - running})
        running = mixed
    note = "未披露利息费用时按 0 处理，利息负担效应可能偏低。" if not data.get("利息费用") else ""
    return {"ok": True, "rows": rows, "roe_prev": base, "roe_cur": current,
            "change": current - base, "note": note,
            "identity_ok": abs(sum(r["贡献"] for r in rows) - (current - base)) < 1e-12}


def gross_margin_breakdown(pdf_data: dict) -> dict:
    """毛利率变动 = 收入影响（成本不变）+ 成本影响（收入已变）。"""
    data = build_data(pdf_data)
    r0, c0 = data.get("营业收入_上期"), data.get("营业成本_上期")
    r1, c1 = data.get("营业收入"), data.get("营业成本")
    if None in (r0, c0, r1, c1) or r0 == 0 or r1 == 0:
        return {"ok": False, "rows": [], "figure": None}

    gm0 = 1 - c0 / r0
    gm1 = 1 - c1 / r1
    revenue_effect = c0 / r0 - c0 / r1
    cost_effect = (c0 - c1) / r1
    rows = [
        {"项目": "上期毛利率", "影响": gm0},
        {"项目": "收入影响", "影响": revenue_effect},
        {"项目": "成本影响", "影响": cost_effect},
        {"项目": "本期毛利率", "影响": gm1},
    ]

    fig = go.Figure(go.Waterfall(
        orientation="v",
        measure=["absolute", "relative", "relative", "total"],
        x=[r["项目"] for r in rows],
        y=[gm0 * 100, revenue_effect * 100, cost_effect * 100, gm1 * 100],
        text=[f"{gm0:.1%}", f"{revenue_effect:+.1%}", f"{cost_effect:+.1%}", f"{gm1:.1%}"],
        textposition="outside",
        connector={"line": {"color": "#9aa4b2"}},
    ))
    fig.update_layout(
        title="毛利率变动瀑布（百分点）", height=380,
        margin={"l": 40, "r": 30, "t": 60, "b": 40}, showlegend=False,
    )
    return {"ok": True, "rows": rows, "gm_prev": gm0, "gm_cur": gm1,
            "change": gm1 - gm0, "figure": fig}


_HEADER_RE = re.compile(r"^.{0,60}?年度报告(?:全文)?")
_SECTION_PREFIX_RE = re.compile(r"^[一二三四五六七八九十]+、[^。！？；]{2,24}(?:情况|分析|概述)")
_HEADING_PREFIXES = (
    re.compile(r"^第[一二三四五六七八九十]+节[^。！？；]{0,40}?(?=[一二三四五六七八九十]+、|（)"),
    re.compile(r"^[一二三四五六七八九十]+、[^。！？；]{0,40}?(?=（|\d+、|$)"),
    re.compile(r"^（[一二三四五六七八九十]+）[^。！？；]{0,30}?(?=公司|本|报告|主要|经营|\d+、|$)"),
    re.compile(r"^\d+、[^。！？；]{0,20}?(?=公司|本|报告|主要|经营|$)"),
)


def _strip_headings(text: str) -> str:
    """去掉句首连续的章节编号与小标题，只保留正文。"""
    for _ in range(3):
        before = text
        for pattern in _HEADING_PREFIXES:
            text = pattern.sub("", text).strip()
        if text == before:
            break
    return text
_TAIL_PAGE_RE = re.compile(r"\s*[-—]?\s*\d{1,3}\s*[-—]?\s*$")
_TABLE_NOISE = ("√适用", "□适用", "√不适用", "□不适用",
                "项目账面价值", "主要资产受限情况", "单位：元", "单位:元")


def _looks_noisy(snippet: str) -> bool:
    """过滤勾选表、金额明细表等不适合作为叙述性引用的段落。"""
    if any(token in snippet for token in _TABLE_NOISE):
        return True
    han = len(re.findall(r"[\u4e00-\u9fa5]", snippet))
    digits = len(re.findall(r"\d", snippet))
    return han < 18 or digits > han * 0.8


def _clean_page_text(text: str) -> str:
    """压缩空白，保留句子边界，便于按句截取。"""
    text = re.sub(r"[ \t\u3000]+", " ", text or "")
    return re.sub(r"\n{2,}", "\n", text).strip()


def _sentence_snippet(text: str, keyword: str, max_len: int = 460) -> str:
    """以关键词为锚点，向前回到句首、向后收束到句末，避免从句子中间截断。"""
    text = _clean_page_text(text)
    idx = text.find(keyword)
    if idx < 0:
        return ""
    start = 0
    for ch in "。！？；\n":
        start = max(start, text.rfind(ch, 0, idx) + 1)
    header = text.rfind("年度报告全文", max(0, start - 60), idx)
    if header >= 0:
        # 页眉只向前裁掉，不能把起点退回到句首之前，否则会带出半句残句
        start = max(start, header + len("年度报告全文"))
    # 表格页可能连续上百字没有句号，导致锚点前把整张表带进来；
    # 锚点过远时只保留关键词前最近一句/最近 160 字。
    if idx - start > 180:
        window = max(0, idx - 160)
        punct = max(text.rfind(ch, window, idx) for ch in "。！？；\n")
        start = punct + 1 if punct >= 0 else idx - 60
    end = len(text)
    for ch in "。！？；":
        pos = text.find(ch, idx + len(keyword))
        if pos >= 0:
            end = min(end, pos + 1)
    # 语句过短时向后补一句；下一句是章节标题时不拼接，避免正文混入目录
    if end - start < 180:
        nxt = re.match(r"\s*(?:[一二三四五六七八九十]+、|\d+、|（[一二三四五六七八九十]+）)",
                       text[end:])
        if not nxt:
            for ch in "。！？":
                pos = text.find(ch, end)
                if pos >= 0:
                    end = min(len(text), pos + 1)
                    break
    snippet = text[start:end].strip(" \n，、")
    # 页面从半句开始时，丢弃关键词之前的残句，避免出现“务模式……”这类片段
    if start == 0 and "。" in snippet:
        head, tail = snippet.split("。", 1)
        if len(head) < 80 and keyword not in head and len(tail) > 20:
            snippet = tail.lstrip("，、； ")
    snippet = _HEADER_RE.sub("", snippet).strip()
    snippet = _SECTION_PREFIX_RE.sub("", snippet).strip()
    snippet = _strip_headings(snippet)
    snippet = _TAIL_PAGE_RE.sub("", snippet)
    if len(snippet) > max_len:
        cut = snippet.rfind("。", 0, max_len)
        snippet = (snippet[:cut + 1] if cut > 120
                   else snippet[:max_len].rstrip("，、；") + "……")
    return snippet


def mdna_evidence(pdf_data: dict, keywords: list = None, limit: int = 4) -> list:
    """在“管理层讨论与分析”章节检索佐证原文，按完整句子截取并去重。"""
    notes = build_notes(pdf_data.get("pages") or [])
    kws = keywords or MDNA_KEYWORDS
    starts = [p for p in (pdf_data.get("stmt_starts") or {}).values() if p]
    upper = min(starts) if starts else 10 ** 9
    hits = notes.search(kws, sections=["管理层讨论与分析"],
                        limit=limit * 3, pad=180)
    hits = [h for h in hits if 5 < h["page"] < upper]
    if not hits:
        hits = [h for h in notes.search(kws, limit=limit * 3, pad=180)
                if 5 < h["page"] < upper]

    out, seen = [], set()
    for h in hits:
        keyword = next((k for k in kws if k in (h.get("snippet") or "")), None)
        snippet = (_sentence_snippet(notes.page_text(h["page"]), keyword)
                   if keyword else _clean_page_text(h.get("snippet") or ""))
        if len(snippet) < 12 or _looks_noisy(snippet):
            continue
        key = re.sub(r"\s", "", snippet)[:40]
        if key in seen:
            continue
        seen.add(key)
        out.append({"page": h["page"], "snippet": snippet, "score": h["score"]})
        if len(out) >= limit:
            break
    return out
