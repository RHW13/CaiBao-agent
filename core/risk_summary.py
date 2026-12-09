"""风险总结归纳：确定性评分优化路径 + 可选 LLM 叙述（含原文引用与数字回查）。

原则：
  - 「评分优化路径」与「每项提升分值」完全由五维评分明细确定性计算，LLM 不参与，
    保证与评分计算规则一一对应、可落地、可验证。
  - LLM 仅用于撰写「核心风险点」与「投资参考建议」两段叙述；生成的句子必须能回查
    到既有风险信号的页码引用与事实数字，否则丢弃并回退规则模板。
  - 无 API Key 或调用失败时，全部走规则模板，不影响风险扫描与评分展示。
"""
import json
import re
from html import escape

from . import config

LEVEL_WEIGHT = {"高危": 3, "中高": 2, "关注": 1, "提示": 0}

# 运算符解析：检查项名形如「资产负债率 ≤ 50%」「营收同比 > 0」
_OP_RE = re.compile(r"^(.*?)\s*(≤|≥|>)\s*(.*)$")
_NUM = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _norm(s: str) -> str:
    return re.sub(r"[\s\u3000]", "", s or "")


# ---------------- 确定性：Top3 维度 / Top 信号 / 优化路径 ----------------


def top_dims(dim_scores: dict, dim_detail: list) -> list:
    """五维得分升序取前 3（风险最高者优先）；并列按未通过项数降序。"""
    failed = {}
    for row in dim_detail:
        if row.get("通过") is False:
            failed[row["维度"]] = failed.get(row["维度"], 0) + 1
    order = sorted(
        dim_scores,
        key=lambda d: (dim_scores.get(d, 20.0), -failed.get(d, 0)),
    )
    return order[:3]


def top_signals(signals: list, k: int = 3) -> list:
    """按等级权重降序取前 k，剔除「提示」（正常披露，不算核心风险）。"""
    weighted = [s for s in signals if s.get("等级") != "提示"]
    weighted.sort(key=lambda s: -LEVEL_WEIGHT.get(s.get("等级"), 0))
    return weighted[:k]


def _action_from_check(check_name: str) -> str:
    """把检查项名解析为可操作的改善动作。"""
    m = _OP_RE.match(check_name or "")
    if not m:
        return f"使「{check_name}」满足评分阈值"
    metric, op, target = m.group(1).strip(), m.group(2), m.group(3).strip()
    if op == "≤":
        return f"{metric} 降至 {target} 以内"
    if op == "≥":
        return f"{metric} 提升至 {target} 以上"
    # op == ">"
    if "同比" in metric or "增长" in metric:
        return f"{metric} 转正"
    return f"{metric} 转正"


def score_paths(dim_detail: list, dim_scores: dict, top3: list) -> list:
    """对 Top3 维度产出「未通过检查项 → 改善动作」，并计算每项提升分值。

    每项提升分值 = 20 / 该维可判定项数（结果 != 数据缺失 的项数）。
    """
    groups = {d: [] for d in top3}
    for row in dim_detail:
        dim = row.get("维度")
        if dim not in groups:
            continue
        groups[dim].append(row)

    paths = []
    for dim in top3:
        rows = groups[dim]
        total = sum(1 for r in rows if r.get("结果") != "数据缺失")
        gain = round(20.0 / total, 1) if total else 0.0
        for r in rows:
            if r.get("通过") is not False:
                continue
            check = r.get("检查项", "")
            current = r.get("结果", "—")
            paths.append({
                "维度": dim,
                "检查项": check,
                "当前": current,
                "改善动作": _action_from_check(check),
                "提升分值": gain,
            })
    return paths


# ---------------- 规则兜底：核心风险点 / 投资建议 ----------------


def _rule_risk_points(top_signals: list, top3: list, dim_scores: dict) -> list:
    """规则兜底核心风险点：权重最高信号 + 最低维度短板，逐条带页码引用。"""
    points = []
    for s in top_signals:
        page = s.get("页码")
        quote = s.get("原文") or ""
        cite = f"[第{page}页]" if page is not None else ""
        points.append({
            "text": f"「{s['类型']}」评级为 {s['等级']}：{s.get('依据', '')}" + cite,
            "citations": ([{"page": page, "quote": quote}]
                          if page is not None and quote else None),
        })
    for dim in top3:
        score = dim_scores.get(dim)
        if score is None:
            continue
        points.append({
            "text": f"五维评分中「{dim}」得分偏低（{score:.1f} / 20 分），"
                    "是当前最主要的财务短板。",
            "citations": None,
        })
    return points


def _rule_advice(paths: list) -> str:
    if not paths:
        return "当前未识别到可量化的评分改善项，建议持续跟踪后续财报变化后再做判断。"
    dims = "、".join(dict.fromkeys(p["维度"] for p in paths))
    return (
        f"当上述「{dims}」维度的改善动作逐一落地，并经后续财报数据验证达标后，"
        "可考虑增持该企业股票；在此之前建议保持关注、审慎评估。"
    )


# ---------------- LLM 叙述 ----------------


_SYS_PROMPT = (
    "你是财报风险总结助手。只能依据下面提供的事实生成内容，不得引入外部知识，"
    "不得自行计算新数字，不得使用「可能」「大概」等模糊表述。\n"
    "每个核心风险点引用来源时标注 [第X页]，X 必须是事实中已给出的页码。\n"
    "只输出 JSON，结构："
    '{"risk_points":[{"text":"...","pages":[3]},...],"advice":"..."}。'
    "risk_points 为 3-5 条一句话结论；advice 为一句投资参考建议，"
    "必须体现「改善落地并验证后可考虑增持」。"
)


def _facts(signals, dim_scores, top_signals, top3) -> str:
    lines = ["五维评分：" + "；".join(f"{k} {v:.1f}" for k, v in dim_scores.items()) + "。"]
    lines.append("得分最低的维度：" + "、".join(top3) + "。")
    for s in signals:
        page = s.get("页码")
        quote = (s.get("原文") or "").replace("\n", " ")
        lines.append(f"信号[{s['类型']}/{s['等级']}] 第{page}页：{quote}；依据：{s.get('依据','')}。")
    return "\n".join(lines)


def _valid_pages(signals) -> set:
    return {s.get("页码") for s in signals if s.get("页码") is not None}


def _numbers(text: str) -> set:
    return {m.group(0).replace(",", "").rstrip(".") for m in _NUM.finditer(text)}


def _llm_summary(signals, dim_scores, top_signals, top3):
    """调用 LLM 生成风险点与建议；页码引用与数字回查通过才返回，否则抛异常回退。"""
    client = config.get_llm_client()
    if client is None:
        raise RuntimeError("no client")
    facts = _facts(signals, dim_scores, top_signals, top3)
    resp = client.chat.completions.create(
        model=config.get_llm_model(),
        messages=[
            {"role": "system", "content": _SYS_PROMPT},
            {"role": "user", "content": f"事实：\n{facts}"},
        ],
        temperature=0,
        timeout=15,
    )
    content = resp.choices[0].message.content or ""
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no json")
    data = json.loads(content[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("bad shape")

    valid_pages = _valid_pages(signals)
    allowed_nums = _numbers(facts)

    points = []
    for item in data.get("risk_points", []):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text", "")).strip()
        pages = [int(p) for p in item.get("pages", []) if str(p).lstrip("-").isdigit()]
        # 页码引用回查：句子标注的页码必须存在于信号中
        if pages and any(p not in valid_pages for p in pages):
            continue
        # 数字回查：句子中数字必须来自事实集合
        if _numbers(text) - allowed_nums:
            continue
        if text:
            points.append({"text": text, "citations": None})

    advice = str(data.get("advice", "")).strip()
    if not points or not advice:
        raise ValueError("empty")
    return points, advice


# ---------------- 对外入口 ----------------


def _norm_citations(raw) -> list:
    """把引用统一为 [{page, quote}]，兼容 dict/字符串等历史或异常结构。"""
    if isinstance(raw, dict):
        raw = [raw]
    elif not isinstance(raw, (list, tuple)):
        raw = []
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            page = int(item.get("page"))
        except (TypeError, ValueError):
            continue
        if page in seen:
            continue
        seen.add(page)
        out.append({"page": page, "quote": str(item.get("quote") or "")})
    return out


def risk_summary(signals, dim_scores, dim_detail, use_llm: bool = True) -> dict:
    """生成风险总结，返回结构化 dict 供前端渲染。"""
    top3 = top_dims(dim_scores, dim_detail)
    top_sig = top_signals(signals)
    paths = score_paths(dim_detail, dim_scores, top3)

    points, advice, source = _rule_risk_points(top_sig, top3, dim_scores), \
        _rule_advice(paths), "rule"
    note = ""
    if use_llm:
        try:
            llm_points, llm_advice = _llm_summary(signals, dim_scores, top_sig, top3)
            points, advice, source = llm_points, llm_advice, "llm"
        except Exception as exc:
            note = f"LLM 生成未通过校验，已回退规则模板。（{type(exc).__name__}）"

    # 为规则/LLM 风险点补充页码引用，供前端悬浮预览；同时统一结构，
    # 避免 dict 被当作可迭代对象导致前端按字符串取 page 报错。
    page_map = {s.get("页码"): (s.get("原文") or "") for s in signals}
    for p in points:
        p["citations"] = _norm_citations(p.get("citations")) or None
        if p.get("citations"):
            continue
        cited = []
        for m in re.finditer(r"\[第(\d+)页\]", p["text"]):
            page = int(m.group(1))
            if page in page_map:
                cited.append({"page": page, "quote": page_map[page]})
        p["citations"] = _norm_citations(cited) or None

    return {
        "top_dims": top3,
        "top_signals": top_sig,
        "paths": paths,
        "risk_points": points,
        "investment_advice": advice,
        "source": source,
        "note": note,
    }


def cite_html(page, quote: str) -> str:
    """渲染引用标记 + 原文悬浮预览（供前端 st.markdown 使用，已做 HTML 转义）。"""
    return (f'<span class="cb-cite">[第{escape(str(page))}页]'
            f'<span class="cb-tip">{escape(quote)}</span></span>')
