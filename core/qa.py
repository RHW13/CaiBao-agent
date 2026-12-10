"""财报语义问答：数字题确定性计算，文本题检索 + 可选 LLM，强制引用。

优化要点：
- BM25 排序 + 短语加分，关键词去冗余（子串归并）；
- 比率/科目结果按文档指纹缓存，避免逐题重算；
- 多轮指代继承、跨期（本期/上期）与跨公司同行对比；
- 统一返回 confidence / basis；非财报问题、空文档、歧义指标显式拦截；
- LLM 仅生成且带超时，校验失败回退原文摘录。
"""
import re
import unicodedata
from collections import OrderedDict

from . import config
from .attribution import (_looks_noisy, _sentence_snippet, dupont_attribution,
                          gross_margin_breakdown, mdna_evidence)
from .evidence import indicator_evidence
from .numfmt import format_text_cn
from . import disclosure
from .notes_scan import build_notes, pages_fingerprint
from .pdf_index import build_index
from .ratios import build_data, compute_ratios
from .statements import cluster_rows

_RATIO_ALIASES = {
    "流动比率": "流动比率", "速动比率": "速动比率", "现金比率": "现金比率",
    "资产负债率": "资产负债率", "产权比率": "产权比率", "权益乘数": "权益乘数",
    "毛利率": "销售毛利率", "销售毛利率": "销售毛利率",
    "净利率": "销售净利率", "净利润率": "销售净利率", "销售净利率": "销售净利率",
    "roe": "净资产收益率(ROE)", "净资产收益率": "净资产收益率(ROE)",
    "roa": "总资产净利率(ROA)", "总资产净利率": "总资产净利率(ROA)",
    "存货周转率": "存货周转率", "应收账款周转率": "应收账款周转率",
    "总资产周转率": "总资产周转率", "营业周期": "营业周期",
    "净现比": "净现比(盈余现金保障倍数)",
    "盈余现金保障倍数": "净现比(盈余现金保障倍数)",
    "每股收益": "每股收益(EPS)", "eps": "每股收益(EPS)",
    "市盈率": "市盈率(P/E)", "市净率": "市净率(P/B)", "市销率": "市销率(P/S)",
    "每股净资产": "每股净资产", "股息率": "股息率", "股利支付率": "股利支付率",
    "利息保障倍数": "利息保障倍数", "现金流量比率": "现金流量比率",
    "现金流量债务比": "现金流量债务比", "长期资本负债率": "长期资本负债率",
}

_ACCOUNT_ALIASES = {
    "营收": "营业收入", "收入": "营业收入", "净利": "净利润", "利润": "净利润",
    "扣非净利润": "扣除非经常性损益的净利润",
    "扣非": "扣除非经常性损益的净利润",
    "经营现金流": "经营活动产生的现金流量净额",
    "经营现金流净额": "经营活动产生的现金流量净额",
    "经营活动现金流量净额": "经营活动产生的现金流量净额",
    "现金流净额": "经营活动产生的现金流量净额",
    "总资产": "资产总计", "净资产": "所有者权益合计", "负债": "负债合计",
    "货币资金": "货币资金", "应收账款": "应收账款", "存货": "存货",
    "合同负债": "合同负债", "研发费用": "研发费用", "研发投入": "研发费用",
    "销售费用": "销售费用",
    "管理费用": "管理费用", "财务费用": "财务费用", "股本": "股本",
}

_NUM_HINTS = ("多少", "是多少", "金额", "余额", "数值", "计算", "同比",
              "增长", "增速", "增长率", "占比", "比例", "几")
_REASON_HINTS = ("为什么", "原因", "为何", "说明", "解释", "分析",
                 "风险", "情况", "如何", "是否")
_STOPWORDS = ("公司", "年报", "报告", "请问", "请", "是多少", "什么", "为什么",
              "如何", "哪些", "情况", "原因", "说明", "一下", "相关", "关于",
              "是否", "以及", "的", "吗", "呢", "和", "与", "在", "中", "对",
              "变化", "下降", "上升", "增长", "减少", "增加", "波动")

_PHRASE_HINTS = {
    "经营": ["经营情况", "经营业绩", "营业收入", "净利润"],
    "风险": ["风险因素", "风险"],
    "毛利": ["毛利率", "营业成本"],
    "成本": ["营业成本", "毛利率"],
    "现金": ["经营活动", "现金流", "回款"],
    "研发": ["研发投入", "研发费用"],
    "分红": ["利润分配", "现金分红"],
    "关联": ["关联交易", "关联方"],
}

# 判断问题是否与财报相关（用于拦截无关提问，避免给出“建议查阅附注”式误导）
_FIN_LEXICON = (
    "公司", "年报", "报告", "财务", "财报", "报表", "附注", "审计", "主营", "业务",
    "经营", "竞争", "市场", "份额", "计划", "战略", "风险", "收入", "营收", "利润",
    "净利", "资产", "负债", "权益", "现金", "毛利", "成本", "费用", "存货", "应收",
    "应付", "股东", "分红", "股利", "股息", "现金流", "周转", "比率", "收益率",
    "增速", "增长", "同比", "环比", "商誉", "研发", "投资", "融资", "偿债", "盈利",
    "营运", "估值", "每股", "市值", "市盈率", "市净率", "杜邦",
) + tuple(_RATIO_ALIASES) + tuple(_ACCOUNT_ALIASES) + tuple(set(_RATIO_ALIASES.values()))

_COMPARE_HINTS = ("对比", "相比", "比较", "同行", "排名", "最高", "最低", "哪家")
_FOLLOWUP_HINTS = ("那", "呢", "它", "其", "这个", "该", "上述", "那么", "相比")
# 越低越优的指标：排名时升序，避免「资产负债率低的公司排后面」
_LOWER_IS_BETTER = {"资产负债率", "产权比率", "权益乘数", "长期资本负债率", "营业周期"}

_SYS_PROMPT = (
    "你是财报问答助手。只能依据下面提供的原文片段回答，不得使用片段外的知识。\n"
    "每个结论后必须标注来源页码，格式为 [第X页]。\n"
    "片段不足以回答时，直接回答“资料中未找到依据”，并说明可能查阅的章节。\n"
    "涉及数字时只引用片段中已有的数字，不要自行加减乘除。"
)

# ---------------- 结果缓存（按文档内容指纹，避免逐题重算） ----------------

_CACHE_MAX = 4
_ratio_cache: "OrderedDict[tuple, object]" = OrderedDict()
_data_cache: "OrderedDict[tuple, dict]" = OrderedDict()


def _cache_get(cache, key):
    if key in cache:
        cache.move_to_end(key)
        return cache[key]
    return None


def _cache_put(cache, key, value) -> None:
    cache[key] = value
    while len(cache) > _CACHE_MAX:
        cache.popitem(last=False)


def _fingerprint(pdf_data: dict) -> tuple:
    return pages_fingerprint(pdf_data.get("pages") or [])


def _ratio_table(pdf_data: dict, caliber):
    key = (_fingerprint(pdf_data), repr(caliber))
    cached = _cache_get(_ratio_cache, key)
    if cached is None:
        cached = compute_ratios(pdf_data, caliber=caliber)
        _cache_put(_ratio_cache, key, cached)
    return cached


def _flat_data(pdf_data: dict) -> dict:
    key = _fingerprint(pdf_data)
    cached = _cache_get(_data_cache, key)
    if cached is None:
        cached = build_data(pdf_data)
        _cache_put(_data_cache, key, cached)
    return cached


# ---------------- 基础工具 ----------------


def _norm(text: str) -> str:
    """全角转半角、去首尾空白、英文小写，统一后续匹配口径。"""
    return unicodedata.normalize("NFKC", text or "").strip().lower()


def _fmt_value(value, unit: str) -> str:
    if value is None:
        return "—"
    if unit == "%":
        return f"{value:.2f}%"
    if unit == "亿元":
        return f"{value:.2f} 亿元"
    if unit == "元/股":
        return f"{value:.4f} 元/股"
    return f"{value:.2f} {unit}"


def _is_numeric(q: str) -> bool:
    if any(h in q for h in _REASON_HINTS) and not any(h in q for h in ("是多少", "金额", "余额")):
        return False
    return any(h in q for h in _NUM_HINTS)


def _match_ratio_all(q: str) -> list:
    """返回问题命中的全部指标（长别名优先，短别名被长别名包含时忽略）。"""
    lower = _norm(q)
    matched = []
    for alias in sorted(_RATIO_ALIASES, key=len, reverse=True):
        if alias.lower() in lower and not any(alias in m for m in matched):
            matched.append(alias)
    return list(dict.fromkeys(_RATIO_ALIASES[a] for a in matched))


def _match_ratio(q: str):
    found = _match_ratio_all(q)
    return found[0] if found else None


def _account_terms(data: dict):
    terms = list(_ACCOUNT_ALIASES.items())
    terms += [(k, k) for k in data
              if not k.startswith("_") and not k.endswith(("_上期", "_平均"))]
    return sorted(terms, key=lambda item: -len(item[0]))


def _match_account(q: str, data: dict):
    for term, canonical in _account_terms(data):
        if term in q:
            return canonical
    return None


def _period_intent(q: str):
    """识别跨期询问：上期 / 同比 / 多年趋势。"""
    if any(w in q for w in ("近三年", "三年", "历年", "趋势", "近几年")):
        return "trend"
    if "同比" in q:
        return "both"
    if any(w in q for w in ("上期", "去年", "上年", "同期")):
        return "prev"
    return None


def _is_finance_related(q: str) -> bool:
    return any(w in q for w in _FIN_LEXICON)


# ---------------- 数字题 ----------------


def _answer_ratio(name: str, pdf_data: dict, index, question: str,
                  caliber="标准", period=None) -> dict:
    ratios = _ratio_table(pdf_data, caliber)
    row = ratios[ratios["指标"] == name]
    if row.empty:
        return {"route": "ratio", "answer": f"未找到指标「{name}」。", "citations": [],
                "confidence": 0.5, "basis": "指标不在当前口径列表中"}
    record = row.iloc[0]
    value = record["数值"]
    if value is None or value != value:
        reason = record["备注"] or "数据缺失"
        return {"route": "ratio", "answer": f"{name} 当前无法计算：{reason}。", "citations": [],
                "confidence": 0.6, "basis": "数据缺失，未给出数值"}

    citations = []
    seen = set()
    for item in indicator_evidence(index, name, use_llm=False):
        if not item["found"]:
            continue
        for page in item["pages"]:
            if page in seen:
                continue
            seen.add(page)
            citations.append({"page": page, "snippet": f"{item['科目']}：{item['text']}"})

    answer = f"{name} = {_fmt_value(value, record['单位'])}"
    avg_sensitive = {"净资产收益率(ROE)", "总资产净利率(ROA)",
                     "存货周转率", "应收账款周转率", "总资产周转率"}
    if name in avg_sensitive:
        label = "期末口径" if record["口径"] == "标准" else "平均口径"
        answer += f"（{label}，与年报披露值可能存在差异）"
    elif record["口径"] != "标准":
        answer += f"（{record['口径']}口径）"
    answer += "。"

    if period:
        margin = gross_margin_breakdown(pdf_data) if name == "销售毛利率" else None
        if margin and margin.get("ok"):
            prev = margin["gm_prev"]
            if period == "trend":
                answer += (f"当前仅解析两期：上期 {prev:.2%} → 本期 {margin['gm_cur']:.2%}，"
                           "无法给出连续三年趋势。")
            else:
                answer += f"上期毛利率 {prev:.2%}。"
        elif period == "trend":
            answer += "当前仅解析两期，无法给出连续多年趋势。"
        else:
            answer += "该比率仅提供本期值（历史比率未单独存储）。"

    if citations:
        answer += "关键科目见 " + "、".join(f"[第{c['page']}页]" for c in citations[:3]) + "。"
    return {"route": "ratio", "answer": answer, "citations": citations,
            "value": value, "unit": record["单位"],
            "confidence": 1.0, "basis": "确定性计算"}


def _answer_multi(ratios: list, pdf_data, index, question, caliber) -> dict:
    """一次返回多个明确指标（如「毛利率和净利率分别是多少」）。"""
    answers, citations, seen = [], [], set()
    for name in ratios:
        result = _answer_ratio(name, pdf_data, index, question, caliber)
        answers.append(result["answer"])
        for citation in result["citations"]:
            if citation["page"] in seen:
                continue
            seen.add(citation["page"])
            citations.append(citation)
    return {"route": "ratio", "answer": "\n\n".join(answers), "citations": citations[:6],
            "confidence": 1.0, "basis": "确定性计算（多指标）"}


def _answer_account(name: str, question: str, data: dict, index,
                    period=None, company: str = "") -> dict:
    current = data.get(name)
    if current is None:
        return {"route": "account", "answer": f"{name}：资料中未找到该科目。", "citations": [],
                "confidence": 0.5, "basis": "科目缺失"}
    previous = data.get(name + "_上期")
    growth = (current - previous) / abs(previous) if previous else None
    prefix = f"{company} " if company else ""

    parts = []
    if period == "prev":
        if previous is None:
            parts.append(f"{name}：资料中未提供上期数据")
        else:
            parts.append(f"{name}（上期）：{previous:,.2f} 元（约 {previous / 1e8:.2f} 亿元）")
            parts.append(f"本期 {current:,.2f} 元")
    else:
        parts.append(f"{prefix}{name}：{current:,.2f} 元（约 {current / 1e8:.2f} 亿元）")
        if previous is not None:
            parts.append(f"上期 {previous:,.2f} 元")
        if growth is not None:
            parts.append(f"同比 {growth:+.2%}")
        if name == "净利润":
            parent = data.get("归母净利润")
            if parent is not None and abs(parent - current) > 1:
                parts.append(f"其中归母净利润 {parent:,.2f} 元，"
                             f"与净利润差额 {current - parent:,.2f} 元")
        if period == "trend":
            parts.append("当前仅解析两期，无法给出连续多年趋势")
        if previous is None and "同比" in question:
            parts.append("上期数据缺失，无法计算同比")

    citations = []
    seen = set()
    for entry in (index.find(name) if index is not None else []):
        if entry["page"] in seen:
            continue
        seen.add(entry["page"])
        citations.append({"page": entry["page"], "snippet": entry["text"]})
        if len(citations) >= 3:
            break
    if not citations:
        page = (data.get("_derived_pages") or {}).get(name)
        if page:
            text = next((p.get("text", "") for p in getattr(index, "pages", [])
                         if p.get("page") == page), "")
            citations.append({"page": page, "snippet": text[:200]})
    answer = "；".join(parts) + "。"
    if citations:
        answer += "来源 " + "、".join(f"[第{c['page']}页]" for c in citations) + "。"
    conf = 1.0 if previous is not None or period != "prev" else 0.9
    return {"route": "account", "answer": answer, "citations": citations, "value": current,
            "confidence": conf, "basis": "确定性计算"}


# ---------------- 检索 ----------------


def _keywords(question: str) -> list:
    text = _norm(question)
    for word in _STOPWORDS:
        text = text.replace(word, " ")

    tokens = []
    for chunk in re.split(r"[^\u4e00-\u9fa5A-Za-z0-9]+", text):
        if not chunk:
            continue
        if len(chunk) <= 2:
            tokens.append(chunk)
        else:  # 中文无空格：用纯中文 2 字滑窗提升召回
            tokens.extend(chunk[i:i + 2] for i in range(len(chunk) - 1)
                          if re.fullmatch(r"[\u4e00-\u9fa5]{2}", chunk[i:i + 2]))

    for hint, phrases in _PHRASE_HINTS.items():
        if hint in text:
            tokens.extend(phrases)
    for alias, canonical in _RATIO_ALIASES.items():
        if alias.lower() in text:
            tokens.extend([alias, canonical])
    for alias, canonical in _ACCOUNT_ALIASES.items():
        if alias in text:
            tokens.extend([alias, canonical])

    cleaned = [t for t in tokens if len(t) >= 2 and t not in _STOPWORDS]
    uniq = sorted(dict.fromkeys(cleaned), key=len, reverse=True)
    # 子串去冗余：短词若被更长词包含则丢弃（“营业”/“收入”并入“营业收入”）
    kept = [t for t in uniq if not any(t != other and t in other for other in uniq)]
    return kept[:8]


def _retrieve_scored(question: str, pdf_data: dict, limit: int = 4):
    """返回 (citations, top_score)；分档检索命中即停。"""
    notes = build_notes(pdf_data.get("pages") or [])
    q = _norm(question)
    keywords = _keywords(question)
    if not keywords:
        return [], 0.0
    phrases = [a for a in _RATIO_ALIASES if a.lower() in q]
    phrases += [a for a in _ACCOUNT_ALIASES if a in q]

    starts = [p for p in (pdf_data.get("stmt_starts") or {}).values() if p]
    upper = min(starts) if starts else 10 ** 9

    if any(w in q for w in ("风险", "诉讼", "担保", "质押", "不确定")):
        sections = ["风险因素", "管理层讨论与分析"]
    elif any(w in q for w in ("董事长", "总经理", "法定代表人", "董事会秘书",
                              "董秘", "总裁", "董事")):
        sections = ["董事、监事、高级管理人员", "公司治理"]
    elif any(w in q for w in ("经营", "业务", "原因", "为什么", "发展", "战略")):
        sections = ["管理层讨论与分析"]
    else:
        sections = None

    def in_range(hits):
        return [h for h in hits if 5 < h["page"] < upper]

    hits = in_range(notes.search_ranked(keywords, sections, limit * 3, phrases=phrases))
    if not hits and sections:
        hits = in_range(notes.search_ranked(keywords, None, limit * 3, phrases=phrases))
    if not hits:
        hits = notes.search_ranked(keywords, None, limit, phrases=phrases)

    # 风险题改走风险章节锚点，避免用业务描述或附注金融工具风险充数
    if any(w in q for w in ("风险", "诉讼", "担保", "质押", "不确定")):
        anchors = ["可能面临的风险", "可能面对的风险", "风险及应对措施",
                   "风险因素", "重大风险提示", "市场风险", "投资风险"]
        # 风险章节可能位于财务报表之后，不能套用“报表起始页之前”的过滤。
        risk_hits = notes.search_ranked(anchors, None, limit * 4)
        if risk_hits:
            hits = risk_hits

    # 清理命中：按句截取、过滤勾选表/表格碎片，并去重
    is_risk = any(w in q for w in ("风险", "诉讼", "担保", "质押", "不确定"))

    def trim_risk(text: str) -> str:
        sec = re.search(r"[一二三四五六七八九十]+、[^。\n]{0,24}"
                        r"(?:风险|风险因素|风险提示)", text)
        if sec and sec.start() > 0:
            text = text[sec.start():]
        # 风险章节常带“√适用 □不适用”勾选项，去掉后再做噪声判定。
        return re.sub(r"[√□]\s*(?:不)?适用", "", text)

    def risk_noise(text: str) -> bool:
        """过滤封面免责声明与以金额数字开头的表格残片。"""
        if "前瞻性陈述" in text and "不构成" in text:
            return True
        head = text.lstrip()
        return bool(head) and not re.match(r"[\u4e00-\u9fa5（(【\[]", head[0]) \
            and bool(re.search(r"\d", text))

    cleaned, seen = [], set()
    for h in hits:
        keyword = next((k for k in keywords + phrases
                        if k in (h.get("snippet") or "")), None)
        snippet = (_sentence_snippet(notes.page_text(h["page"]), keyword)
                   if keyword else (h.get("snippet") or ""))
        if not snippet:
            continue
        if is_risk:
            snippet = trim_risk(snippet)
            if risk_noise(snippet):
                continue
            if not any(k in snippet for k in
                       ("风险", "诉讼", "担保", "质押", "不确定")):
                continue
        if _looks_noisy(snippet):
            continue
        # 封面/目录里的“重大风险提示，详见后文”只是指针，不能当作风险内容。
        if (len(snippet) < 300 and any(k in snippet for k in
                                       ("敬请查阅", "敬请参阅", "详见本报告",
                                        "参见本报告"))):
            continue
        key = re.sub(r"\s", "", snippet)[:40]
        if key in seen:
            continue
        seen.add(key)
        cleaned.append({"page": h["page"], "snippet": snippet, "score": h["score"]})
    if not cleaned and is_risk:
        # 检索排序被封面/目录占满时，直接按风险章节锚点逐页兜底。
        for page in (pdf_data.get("pages") or [])[4:]:
            text = notes.page_text(page.get("page")) or ""
            for anchor in anchors:
                if anchor not in text:
                    continue
                snippet = trim_risk(_sentence_snippet(text, anchor) or "")
                if (not snippet or _looks_noisy(snippet) or risk_noise(snippet)
                        or (len(snippet) < 300 and any(k in snippet for k in
                                                       ("敬请查阅", "敬请参阅", "详见本报告",
                                                        "参见本报告")))):
                    continue
                cleaned.append({"page": page.get("page"), "snippet": snippet,
                                "score": 5.0})
                break
            if len(cleaned) >= limit:
                break
    top = cleaned[0]["score"] if cleaned else 0.0
    return [{"page": h["page"], "snippet": h["snippet"]}
            for h in cleaned[:limit]], top


def retrieve(question: str, pdf_data: dict, limit: int = 4) -> list:
    """公开检索入口（供流式问答复用）。"""
    return _retrieve_scored(question, pdf_data, limit)[0]


# ---------------- 答案校验 ----------------


_AMOUNT_RE = re.compile(
    r"(-?\d[\d,]*(?:\.\d+)?)\s*(亿元|亿|万元|万|元/股|%|元)?")


def _num_tokens(text: str) -> set:
    """抽取 (单位类型, 归一数值)：金额统一到元，百分比与每股数单独成类。"""
    tokens = set()
    for raw, unit in _AMOUNT_RE.findall(text or ""):
        try:
            val = float(raw.replace(",", ""))
        except ValueError:
            continue
        if unit in ("亿", "亿元"):
            kind, val = "amount", val * 1e8
        elif unit in ("万", "万元"):
            kind, val = "amount", val * 1e4
        elif unit == "%":
            kind = "pct"
        elif unit == "元/股":
            kind = "share"
        elif unit == "元":
            kind = "amount"
        else:
            kind = "num"
        tokens.add((kind, round(val, 6)))
    return tokens


def _supported(token, allowed: set) -> bool:
    kind, val = token
    for other_kind, other in allowed:
        if abs(val - other) > max(1e-6, abs(other) * 0.01):
            continue
        if kind == "num" or other_kind == "num" or kind == other_kind:
            return True
    return False


def _numbers_supported(answer: str, snippets: list) -> bool:
    """数字回查：答案数值须能被引用原文支持；百分比、元、每股分别比较，负号参与校验。"""
    body = re.sub(r"第\s*\d+\s*页", " ", answer or "")
    asked = _num_tokens(body)
    if not asked:
        return True
    allowed = _num_tokens(" ".join(snippets))
    return all(_supported(token, allowed) for token in asked)


def validate_answer(answer: str, citations: list) -> str:
    """校验 LLM 答案：必须引用命中页码，且数字可回查；不通过返回空串。"""
    answer = (answer or "").strip()
    if not answer:
        return ""
    valid = {c["page"] for c in citations}
    cited = {int(p) for p in re.findall(r"第(\d+)页", answer)}
    if not (cited & valid):
        return ""
    if not _numbers_supported(answer, [c["snippet"] for c in citations]):
        return ""
    return answer


# ---------------- 生成 ----------------


def _llm_messages(question: str, block: str) -> list:
    return [
        {"role": "system", "content": _SYS_PROMPT},
        {"role": "user", "content": f"原文片段：\n{block}\n\n问题：{question}"},
    ]


def _llm_answer(question: str, citations: list) -> str:
    client = config.get_llm_client()
    if client is None:
        return ""
    block = "\n".join(f"[第{c['page']}页] {c['snippet']}" for c in citations)
    try:
        resp = client.chat.completions.create(
            model=config.get_llm_model(),
            messages=_llm_messages(question, block),
            temperature=0, timeout=12, max_tokens=600,
        )
        answer = (resp.choices[0].message.content or "").strip()
    except Exception:
        return ""
    return validate_answer(answer, citations)


def llm_stream(question: str, citations: list):
    """流式生成（不校验）；调用方应在结束后用 validate_answer 复核。"""
    client = config.get_llm_client()
    if client is None:
        return
    block = "\n".join(f"[第{c['page']}页] {c['snippet']}" for c in citations)
    try:
        stream = client.chat.completions.create(
            model=config.get_llm_model(),
            messages=_llm_messages(question, block),
            temperature=0, timeout=12, max_tokens=600, stream=True,
        )
        for chunk in stream:
            try:
                delta = chunk.choices[0].delta.content or ""
            except (IndexError, AttributeError):
                delta = ""
            if delta:
                yield delta
    except Exception:
        return


def _extractive(citations: list) -> str:
    """原文摘录：按句截断，避免把表格碎片整段倾倒给用户。"""
    lines = []
    for c in citations[:3]:
        snippet = (c.get("snippet") or "").strip()
        if len(snippet) > 150:
            cut = snippet.rfind("。", 0, 150)
            snippet = (snippet[:cut + 1] if cut > 60
                       else snippet[:140].rstrip("，、；") + "……")
        lines.append(f"- {snippet} [第{c['page']}页]")
    return ("资料中与问题相关的原文如下（供核对，未必直接回答）：\n"
            + "\n".join(lines))


def _citations_for(index, names: list, limit: int = 4) -> list:
    citations, seen = [], set()
    for name in names:
        for entry in index.find(name):
            if entry["page"] in seen:
                continue
            seen.add(entry["page"])
            citations.append({"page": entry["page"], "snippet": entry["text"]})
            break
    return citations[:limit]


# ---------------- 原因题 ----------------


def _answer_attribution(question: str, pdf_data: dict, index):
    """原因类问题：先核对前提，再给系统计算推断与公司解释原文。"""
    q = _norm(question)
    # 前提校验：问“为什么下降”但实际并未下降时，先纠正，避免顺着错误前提解释
    if any(w in q for w in ("下降", "下滑", "减少", "转亏")):
        data = _flat_data(pdf_data)
        for name in ("净利润", "营业收入"):
            if name not in q:
                continue
            cur, prev = data.get(name), data.get(name + "_上期")
            if cur is None or prev is None or cur < prev:
                continue
            growth = (cur - prev) / abs(prev) if prev else None
            trend = "增长" if prev > 0 else "减亏"
            text = (f"前提核对：年报显示{name}本期 {cur:,.2f} 元，上期 {prev:,.2f} 元"
                    + (f"，同比{trend} {growth:+.2%}" if growth is not None else "")
                    + "，并未下降。请确认问题前提，或改问变动原因。")
            citations = _citations_for(index, [name])
            if citations:
                text += "来源 " + "、".join(f"[第{c['page']}页]" for c in citations) + "。"
            return {"route": "account", "answer": text, "citations": citations,
                    "confidence": 1.0, "basis": "前提校验"}
    if "净利润" in q:
        data = _flat_data(pdf_data)
        cur, prev = data.get("净利润"), data.get("净利润_上期")
        if cur is None or prev is None:
            return None
        growth = (cur - prev) / abs(prev) if prev else None
        parts = [f"计算推断：净利润 {prev:,.2f} 元 → {cur:,.2f} 元"
                 + (f"（{growth:+.2%}）" if growth is not None else "") + "。"]
        if prev > 0 and cur < 0:
            parts.append("由盈转亏，需重点关注收入下滑、毛利率变化与减值/费用计提。")
        elif cur < prev:
            parts.append("利润同比下降，需结合收入、毛利率与期间费用变化判断主因。")
        citations = _citations_for(index, ["净利润", "营业收入", "营业成本"])
        evidence = mdna_evidence(
            pdf_data, keywords=["净利润", "亏损", "毛利", "费用", "成本"], limit=2)
        # 只保留真正谈利润/成本费用的段落，避免把行业概况当成利润变动解释
        evidence = [e for e in evidence if any(
            k in (e.get("snippet") or "") for k in
            ("净利润", "亏损", "毛利", "营业成本", "期间费用",
             "销售费用", "管理费用", "研发费用", "财务费用"))]
        if evidence:
            parts.append("公司解释（原文摘录）：" + " ".join(
                f"{e['snippet'].lstrip('。；，、 ')} [第{e['page']}页]" for e in evidence))
            citations += [{"page": e["page"], "snippet": e["snippet"]} for e in evidence]
        answer = " ".join(parts)
        if citations:
            answer += " 来源 " + "、".join(f"[第{c['page']}页]" for c in citations[:4]) + "。"
        return {"route": "attribution", "answer": answer, "citations": citations,
                "confidence": 0.9, "basis": "计算推断 + 原文摘录"}

    if "毛利率" in q:
        margin = gross_margin_breakdown(pdf_data)
        if not margin["ok"]:
            return None
        effects = {r["项目"]: r["影响"] for r in margin["rows"]}
        parts = [
            f"计算推断：毛利率 {margin['gm_prev']:.2%} → {margin['gm_cur']:.2%}"
            f"（{margin['change']:+.2%}）。",
            f"按连环替代拆分：收入影响 {effects['收入影响']:+.2%}，"
            f"成本影响 {effects['成本影响']:+.2%}。",
        ]
        citations = _citations_for(index, ["营业收入", "营业成本"])
        evidence = mdna_evidence(
            pdf_data, keywords=["毛利率", "营业成本", "成本", "价格", "原材料"], limit=2)
        if evidence:
            parts.append("公司解释（原文摘录）：" + " ".join(
                f"{e['snippet'].lstrip('。；，、 ')} [第{e['page']}页]" for e in evidence))
            citations += [{"page": e["page"], "snippet": e["snippet"]} for e in evidence]
        answer = " ".join(parts)
        if citations:
            answer += " 来源 " + "、".join(f"[第{c['page']}页]" for c in citations[:4]) + "。"
        return {"route": "attribution", "answer": answer, "citations": citations,
                "confidence": 0.9, "basis": "计算推断 + 原文摘录"}

    if "roe" in q or "净资产收益率" in q:
        attr = dupont_attribution(pdf_data)
        if not attr["ok"]:
            return None
        parts = [
            f"计算推断：ROE {attr['roe_prev']:.2%} → {attr['roe_cur']:.2%}"
            f"（{attr['change']:+.2%}）。"
        ]
        for row in attr["rows"]:
            parts.append(f"{row['因素']}贡献 {row['贡献']:+.2%}")
        citations = _citations_for(index, ["净利润", "营业收入", "资产总计", "所有者权益合计"])
        evidence = mdna_evidence(
            pdf_data, keywords=["净资产收益率", "净利润", "经营", "盈利"], limit=2)
        if evidence:
            parts.append("公司解释（原文摘录）：" + " ".join(
                f"{e['snippet']} [第{e['page']}页]" for e in evidence))
            citations += [{"page": e["page"], "snippet": e["snippet"]} for e in evidence]
        answer = " ".join(parts) + "。"
        if citations:
            answer += " 来源 " + "、".join(f"[第{c['page']}页]" for c in citations[:4]) + "。"
        return {"route": "attribution", "answer": answer, "citations": citations,
                "confidence": 0.9, "basis": "计算推断 + 原文摘录"}
    return None


# ---------------- 跨公司对比 ----------------


def _answer_compare(question: str, pdf_data: dict, peers: list, index, caliber) -> dict:
    if not peers:
        return _clarify("当前没有可对比的同行数据。请先到「横向对标」页添加至少 1 家对标公司后再问。")

    ratio = _match_ratio(question)
    account = None
    if not ratio:
        account = _match_account(_norm(question), _flat_data(pdf_data))
    if not ratio and not account:
        return _clarify("请指明要对比的指标，例如「和同行比营业收入」或「对比毛利率」。")

    label = ratio or account
    unit = ""

    def pick(pdf: dict):
        nonlocal unit
        if ratio:
            table = _ratio_table(pdf, caliber)
            row = table[table["指标"] == ratio]
            if row.empty:
                return None
            record = row.iloc[0]
            unit = record["单位"]
            val = record["数值"]
            return None if val is None or val != val else float(val)
        val = _flat_data(pdf).get(account)
        return None if val is None else float(val)

    company = (pdf_data.get("meta") or {}).get("company") or "本司"
    rows = [(p.get("company") or "同行", pick(p.get("pdf_data") or {})) for p in peers[:4]]
    rows.append((company, pick(pdf_data)))
    lower_better = label in _LOWER_IS_BETTER
    valid = sorted([(n, v) for n, v in rows if v is not None],
                   key=lambda t: t[1] if lower_better else -t[1])
    if not valid:
        return _clarify(f"未能从各家报表中取到「{label}」的可用数值。")

    def fmt(val):
        return _fmt_value(val, unit) if ratio else f"{val / 1e8:.2f} 亿元"

    arrow = "越低越优" if lower_better else "越高越优"
    answer = f"{label}对比（本期，{arrow}）：" + "｜".join(f"{n} {fmt(v)}" for n, v in valid)
    rank = next((i for i, (n, _) in enumerate(valid, 1) if n == company), None)
    if rank:
        answer += f"；本司排名 {rank}/{len(valid)}"
    missing = [n for n, v in rows if v is None]
    if missing:
        answer += f"；{'、'.join(missing)} 数据缺失"
    answer += "。"

    citations = []
    if index is not None:
        if account:
            citations = _citations_for(index, [account])
        else:
            for item in indicator_evidence(index, label, use_llm=False):
                if item.get("found"):
                    for page in item.get("pages", [])[:1]:
                        citations.append({"page": page,
                                          "snippet": f"{item['科目']}：{item['text']}"})
    for name, val in rows:
        if val is None or name == company:
            continue
        peer = next((p for p in peers if (p.get("company") or "同行") == name), None)
        if not peer:
            continue
        try:
            peer_index = build_index(peer["pdf_data"])
            entries = peer_index.find(account) if account else []
            if not entries and ratio:
                for item in indicator_evidence(peer_index, ratio, use_llm=False):
                    if not item.get("found"):
                        continue
                    for page in item.get("pages", [])[:1]:
                        entries = [{"page": page, "text": f"{item['科目']}：{item['text']}"}]
                    if entries:
                        break
            if entries:
                citations.append({"page": entries[0]["page"],
                                  "snippet": f"{name}：{entries[0]['text']}",
                                  "company": name})
        except Exception:            # 同行文档异常不影响本司结论
            continue
    return {"route": "compare", "answer": answer, "citations": citations[:6],
            "confidence": 0.9, "basis": "多份报表确定性计算"}


# ---------------- 兜底与拦截 ----------------


def _clarify(message: str) -> dict:
    return {"route": "clarify", "answer": message, "citations": [],
            "confidence": 0.5, "basis": "需要用户补充信息"}


def _refuse(question: str, reason: str = "") -> dict:
    hints = []
    if any(w in question for w in ("风险", "诉讼", "担保", "质押", "不确定")):
        hints.append("风险因素 / 或有事项 / 股权质押")
    if any(w in question for w in ("分红", "股利", "股息")):
        hints.append("利润分配 / 股利政策")
    if any(w in question for w in ("关联", "交易")):
        hints.append("关联方及关联交易")
    if any(w in question for w in ("收入", "毛利", "利润", "成本")):
        hints.append("管理层讨论与分析 / 合并利润表")
    if any(w in question for w in ("现金", "回款")):
        hints.append("合并现金流量表 / 经营活动分析")
    locations = "、".join(dict.fromkeys(hints)) or "管理层讨论与分析 / 财务报表附注"
    prefix = f"{reason}。" if reason else ""
    return {"route": "refuse",
            "answer": f"{prefix}资料中未找到可引用依据。建议查阅：{locations}。",
            "citations": [], "confidence": 0.0, "basis": "无可用依据"}


def _refuse_offtopic() -> dict:
    return {"route": "refuse",
            "answer": ("该问题与财报分析无关。本助手仅回答年报/财报相关问题，"
                       "例如：营业收入、ROE、毛利率变化原因。"),
            "citations": [], "confidence": 0.0, "basis": "问题与财报无关"}


def _growth_of(data: dict, name: str):
    current, previous = data.get(name), data.get(name + "_上期")
    if current is None or previous in (None, 0):
        return None
    return (current - previous) / abs(previous)


_GROWTH_ENTITIES = ("应收账款", "存货", "营业收入", "营业成本", "净利润", "资产总计", "商誉")


def _excerpt_answer(title: str, page: int, snippet: str, basis: str = "原文摘录") -> dict:
    text = snippet.replace("\n", " ").strip()
    return {"route": "disclosure",
            "answer": f"{title}（第 {page} 页原文）：{text}",
            "citations": [{"page": page, "snippet": snippet}],
            "confidence": 0.8, "basis": basis}


def _disclosure_answer(q: str, pdf_data: dict, data: dict, index):
    """非三表披露：审计意见、分红、股东、业务结构、担保诉讼。未命中返回 None。"""
    if "审计意见" in q:
        info = disclosure.audit_opinion(pdf_data)
        if info:
            return {"route": "disclosure",
                    "answer": f"本期审计意见为「{info['kind']}」。",
                    "citations": [{"page": info["page"], "snippet": info["snippet"]}],
                    "confidence": 1.0, "basis": "原文抽取"}

    if any(k in q for k in ("分红", "股利", "派息", "股息", "利润分配")):
        info = disclosure.dividend_plan(pdf_data, data)
        if info:
            answer = (f"分红方案：每 10 股派发现金红利 {info['per_ten']:.2f} 元（含税），"
                      f"折合每股 {info['dps']:.4f} 元。")
            if info["payout"] is not None:
                answer += f"按归母净利润与总股本测算，股利支付率约 {info['payout']:.2%}。"
            if "股息率" in q:
                answer += "股息率＝每股股利 ÷ 当前股价，需先补充股价后计算。"
            return {"route": "disclosure", "answer": answer,
                    "citations": [{"page": info["page"], "snippet": info["snippet"]}],
                    "confidence": 1.0, "basis": "原文抽取"}

    if any(k in q for k in ("前十大股东", "前十名股东", "股东结构",
                            "机构持仓", "股权质押", "质押")):
        info = disclosure.shareholders(pdf_data)
        if info:
            return _excerpt_answer("股东与质押情况", info["page"], info["snippet"])
        if "质押" in q:
            return _refuse(q, "年报未检索到股权质押披露，可能为未发生或未列示")

    if any(k in q for k in ("分业务", "分产品", "分地区", "收入结构", "业务结构")):
        info = disclosure.business_structure(pdf_data)
        if info:
            return _excerpt_answer("分业务/分地区收入结构", info["page"], info["snippet"])

    kinds = [k for k in ("担保", "诉讼", "关联交易") if k in q]
    if kinds:
        lines, citations = [], []
        for kind in kinds:
            note = disclosure.risk_note(pdf_data, kind)
            if not note:
                lines.append(f"{kind}：年报未检索到相关披露")
                continue
            if note["not_applicable"]:
                lines.append(f"{kind}：年报该章节披露为「不适用」，未披露相关重大事项")
            else:
                lines.append(f"{kind}：{note['snippet'].replace(chr(10), ' ')[:220]}")
            citations.append({"page": note["page"], "snippet": note["snippet"]})
        if citations:
            return {"route": "disclosure", "answer": "；".join(lines) + "。",
                    "citations": citations, "confidence": 0.8, "basis": "原文摘录"}
    return None


def _compound_answer(q: str, pdf_data: dict, data: dict, index):
    """复合意图拆解：比值/占比、增速比较、有息负债与货币资金。未命中返回 None。"""
    # 1) 有息负债 vs 货币资金
    if "有息负债" in q and "货币资金" in q:
        keys = ("短期借款", "长期借款", "应付债券", "一年内到期的非流动负债", "租赁负债")
        parts = {k: data.get(k) for k in keys if data.get(k) is not None}
        cash = data.get("货币资金")
        if not parts and cash is None:
            return _refuse(q, "未提取到有息负债与货币资金科目")
        debt = sum(v for v in parts.values() if v)
        detail = "、".join(f"{k} {v:,.2f} 元" for k, v in parts.items()) or "无明细科目"
        lines = [f"有息负债合计 {debt:,.2f} 元（{detail}）"]
        if cash is not None:
            lines.append(f"货币资金 {cash:,.2f} 元")
            if debt == 0:
                lines.append("报表未列示有息负债，短期偿债压力主要看经营性负债")
            elif cash >= debt:
                lines.append("货币资金可覆盖全部有息负债，短期偿债压力可控")
            else:
                lines.append(f"货币资金不足以覆盖有息负债，缺口 {debt - cash:,.2f} 元")
        citations = _citations_for(index, ["货币资金", *parts])
        answer = "；".join(lines) + "。"
        if citations:
            answer += "来源 " + "、".join(f"[第{c['page']}页]" for c in citations) + "。"
        return {"route": "account", "answer": answer, "citations": citations,
                "confidence": 1.0, "basis": "确定性计算"}

    # 2) A ÷ B / A 占 B 的比例
    m = re.search(r"(.{2,20}?)(?:和|与|跟|÷|/)(.{2,20}?)(?:的)?(?:比值|比例|之比|倍数)", q)
    mode = "ratio"
    if not m:
        m = re.search(r"(.{2,20}?)占(.{2,20}?)(?:的)?(?:比例|比重|占比)", q)
        mode = "share"
    if m:
        num = _match_account(m.group(1), data)
        den = _match_account(m.group(2), data)
        if num and den and num != den:
            nv, dv = data.get(num), data.get(den)
            if nv is None or dv is None:
                lack = num if nv is None else den
                return _refuse(q, f"{lack}未提取到，无法计算与 {num if lack == den else den} 的比值")
            if dv == 0:
                return _clarify(f"{den}为 0，无法计算比值。")
            val = nv / dv
            shown = f"{val * 100:.2f}%" if mode == "share" else f"{val:.2f} 倍"
            answer = (f"{num} ÷ {den} = {shown}。"
                      f"{num} {nv:,.2f} 元；{den} {dv:,.2f} 元。")
            citations = _citations_for(index, [num, den])
            if citations:
                answer += "来源 " + "、".join(f"[第{c['page']}页]" for c in citations) + "。"
            return {"route": "account", "answer": answer, "citations": citations,
                    "confidence": 1.0, "basis": "确定性计算"}

    # 3) A 增速是否高于 B 增速
    if ("增速" in q or "增长率" in q) and any(w in q for w in ("高于", "超过", "快于", "大于")):
        found = [e for e in _GROWTH_ENTITIES if e in q or (e == "营业收入" and "营收" in q)]
        found = sorted(dict.fromkeys(found), key=q.find)
        if len(found) >= 2:
            first, second = found[0], found[1]
            g1, g2 = _growth_of(data, first), _growth_of(data, second)
            if g1 is None or g2 is None:
                lack = first if g1 is None else second
                return _clarify(f"{lack} 缺少上期数据，无法比较增速。")
            text = (f"{'是' if g1 > g2 else '否'}。{first}增速 {g1:+.2%}，"
                    f"{second}增速 {g2:+.2%}，相差 {(g1 - g2) * 100:+.2f} 个百分点。")
            if first in ("应收账款", "存货") and g1 > g2:
                text += "提示：该项增速快于营收，需关注周转效率与减值风险。"
            citations = _citations_for(index, [first, second])
            if citations:
                text += "来源 " + "、".join(f"[第{c['page']}页]" for c in citations) + "。"
            return {"route": "account", "answer": text, "citations": citations,
                    "confidence": 1.0, "basis": "确定性计算"}
    return None


_MGMT_ROLES = ("副董事长", "董事长", "总经理", "总裁", "法定代表人", "董事会秘书", "董秘")
_MGMT_BAD = {"姓名", "性别", "职务", "任期", "情况", "简历", "年龄", "议案",
             "等职", "等职务", "先生", "女士", "董事长", "总经理",
             "特别助理", "助理", "秘书", "代表", "负责人"}
_MGMT_PREFIX = ("实际控制人", "控股股东", "公司", "现任", "拟任", "人", "由", "为",
                "是", "系", "的", "等", "以", "首")


def _clean_mgmt_name(name: str) -> str:
    """去掉姓名前误粘的“人/由/为/的”等函数字，过滤职务词。"""
    name = (name or "").strip()
    changed = True
    while changed:
        changed = False
        for prefix in _MGMT_PREFIX:
            if name.startswith(prefix) and len(name) > len(prefix):
                name = name[len(prefix):]
                changed = True
    if (len(name) < 2 or len(name) > 4 or name in _MGMT_BAD
            or any(k in name for k in ("董事", "经理", "总裁", "秘书",
                                       "先生", "女士", "议案", "职",
                                       "助理", "代表", "负责人"))):
        return ""
    return name if re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", name) else ""


def _table_manager_name(page: dict, role: str):
    """从薪酬/任职表格中按行取「姓名 性别 年龄 职务」结构里的姓名。

    整页纯文本会把相邻单元格直接拼接（如“获报酬冯建方男53董事长”），
    按字符正则容易把前一个单元格的尾字并入姓名；这里改用词条坐标分行，
    取性别词前一个完整单元格作为姓名。
    """
    bad = {"姓名", "性别", "年龄", "职务", "任职", "状态", "报酬", "总额",
           "董事长", "副董事长", "总经理", "总裁", "董事", "监事", "秘书"}
    rows = [sorted(row, key=lambda w: w["x0"])
            for row in cluster_rows(page.get("words") or [])]
    rows.sort(key=lambda row: min(w["top"] for w in row))
    prev_texts = []
    for words in rows:
        texts = [w["text"].strip() for w in words]
        # 职务单元格与姓名单元格可能不在同一视觉行（如“董事长兼总经理、”
        # 单独占上一行，姓名与性别在下一行），需允许上一行提供职务。
        if not (any(role in t for t in texts) or any(role in t for t in prev_texts)):
            prev_texts = texts
            continue
        for i, token in enumerate(texts):
            if token not in ("男", "女") or i == 0:
                continue
            # 姓名通常在性别列之前、职务列之前；不能只取紧邻性别的词，
            # 否则“马瑞敏 董事长、总经理 女”会被误取成“总经理”。
            for name in reversed(texts[:i]):
                if not re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", name):
                    continue
                if name in bad or any(k in name for k in ("董事", "经理", "总裁", "秘书")):
                    continue
                return name
        prev_texts = texts
    return None


def _answer_management(question: str, pdf_data: dict):
    """管理层姓名题：从公司治理章节按“职务+姓名”模式抽取，避免模板段落干扰。"""
    q = _norm(question)
    if _is_numeric(q):
        return None
    if not any(w in q for w in ("姓名", "是谁", "叫什么", "何人", "哪位")):
        return None
    role = next((r for r in _MGMT_ROLES if r in q), None)
    if not role:
        return None
    if role == "董事长" and "副董事长" in q:
        role = "副董事长"

    notes = build_notes(pdf_data.get("pages") or [])
    hits = notes.search([role], sections=["董事、监事、高级管理人员", "公司治理"], limit=5)
    if not hits:
        hits = notes.search([role], limit=5)
    pattern = re.compile(role + r"[：:为\s]*([\u4e00-\u9fa5]{2,4})(?![一-龥])")
    pre_pattern = re.compile(
        r"([\u4e00-\u9fa5]{2,4})(?:先生|女士)?(?:现)?(?:同时)?担任(?:公司)?"
        + role)
    for hit in hits:
        text = notes.page_text(hit["page"])
        match = pre_pattern.search(text) or pattern.search(text)
        if not match:
            continue
        name = _clean_mgmt_name(match.group(1))
        if not name:
            continue
        snippet = _sentence_snippet(text, role) or text[:120]
        return {"route": "text", "answer": f"{role}：{name} [第{hit['page']}页]",
                "citations": [{"page": hit["page"], "snippet": snippet}],
                "confidence": 0.9, "basis": "公司治理章节原文抽取"}

    # 兜底：直接逐页匹配“职务 + 姓名”，跳过目录与致辞
    direct = re.compile(r"(?<!副)" + role
                        + r"[：:为\s]*([\u4e00-\u9fa5]{2,4}?)(?:先生|女士|同志)?"
                          r"(?=[\s，。；、,.;]|$)")
    for page in (pdf_data.get("pages") or [])[5:150]:
        text = page.get("text") or ""
        match = pre_pattern.search(text) or direct.search(text)
        # 正则可能把“董事长兼总经理、牛斌”里的“兼总经理”误当姓名，
        # 清洗失败时改用表格词条定位姓名单元格。
        name = (_clean_mgmt_name(match.group(1)) if match else "") \
            or _clean_mgmt_name(_table_manager_name(page, role))
        if not name:
            continue
        page_no = page.get("page")
        snippet = _sentence_snippet(page.get("text") or "", role) or ""
        return {"route": "text", "answer": f"{role}：{name} [第{page_no}页]",
                "citations": [{"page": page_no, "snippet": snippet}],
                "confidence": 0.85, "basis": "原文逐页匹配"}
    return {"route": "refuse",
            "answer": f"资料中未找到关于{role}姓名的明确披露，"
                      "建议查阅「董事、监事、高级管理人员」章节。",
            "citations": [], "confidence": 0.3, "basis": "管理层信息未披露"}


# ---------------- 多轮指代 ----------------


def _followup_entity(question: str, history, data: dict):
    """省略句继承：如“那去年呢”沿用上一轮指标。仅含指代词时触发。

    当前问题已明确指标时优先显式指标，不再继承历史（“ROE→那毛利率呢”应答毛利率）。
    """
    if _match_ratio_all(question) or _match_account(question, data):
        return None
    if not history or not any(w in question for w in _FOLLOWUP_HINTS):
        return None
    for msg in reversed(history):
        if (msg.get("role") or "") != "user":
            continue
        prev = _norm(msg.get("content") or "")
        if not prev:
            continue
        ratios = _match_ratio_all(prev)
        if len(ratios) == 1:
            return "ratio", ratios[0]
        account = _match_account(prev, data)
        if account:
            return "account", account
    return None


# ---------------- 主入口 ----------------


def _answer_impl(question: str, pdf_data: dict, index=None, use_llm: bool = True,
                 caliber="标准", history=None, peers=None) -> dict:
    """问答主入口：数字题确定性计算，文本题检索 + 可选 LLM，无引用则拒答。"""
    question = (question or "").strip()
    if not question:
        return {"route": "refuse", "answer": "请输入问题。", "citations": [],
                "confidence": 0.0, "basis": "空问题"}
    if len(question) > 300:
        question = question[:300]
    q = _norm(question)
    index = index or build_index(pdf_data)

    if not (pdf_data.get("pages") or []):
        return _refuse(question, "未解析到可检索内容，请换用文字版年报后重试")

    flat = _flat_data(pdf_data)
    # 科目缺失守卫：问到的主体未提取时明确拒答，不用相近科目替代
    if "商誉" in q and flat.get("商誉") is None:
        return _refuse(question, "本期报表未提取到「商誉」科目，无法计算商誉占比；"
                                 "不会用净资产等相近科目代替")
    if ("扣非" in q or "扣除非经常性损益" in q) \
            and flat.get("扣除非经常性损益的净利润") is None:
        return _refuse(question, "本期未提取到「扣除非经常性损益的净利润」，不能用净利润代替")

    compound = _compound_answer(q, pdf_data, flat, index)
    if compound:
        return compound

    disclosured = _disclosure_answer(q, pdf_data, flat, index)
    if disclosured:
        return disclosured

    if any(h in q for h in _COMPARE_HINTS):
        if peers:
            return _answer_compare(question, pdf_data, peers, index, caliber)
        return _clarify("当前没有可对比的同行数据。请先到「横向对标」页添加至少 1 家对标公司后再问。")

    period = _period_intent(q)

    explicit = _match_ratio_all(q)
    if len(explicit) > 1:
        if any(w in q for w in ("分别", "和", "与", "、", "以及")):
            return _answer_multi(explicit, pdf_data, index, question, caliber)
        return _clarify("这次问题包含多个指标：" + "、".join(explicit) + "。请指明其中一个。")

    # 省略句中的显式指标优先（“那毛利率呢”“那营业收入呢”）
    if not _is_numeric(q) and any(w in q for w in ("那", "呢")):
        if len(explicit) == 1:
            return _answer_ratio(explicit[0], pdf_data, index, question, caliber, period)
        short_account = _match_account(q, _flat_data(pdf_data))
        if short_account:
            return _answer_account(short_account, question, _flat_data(pdf_data), index, period)

    if _is_numeric(q):
        if len(explicit) == 1:
            return _answer_ratio(explicit[0], pdf_data, index, question, caliber, period)
        account = _match_account(q, _flat_data(pdf_data))
        if account:
            return _answer_account(account, question, _flat_data(pdf_data), index, period)

    follow = _followup_entity(q, history, _flat_data(pdf_data))
    if follow:
        kind, name = follow
        if kind == "ratio":
            return _answer_ratio(name, pdf_data, index, question, caliber, period)
        return _answer_account(name, question, _flat_data(pdf_data), index, period)

    if any(h in q for h in ("为什么", "原因", "为何", "说明", "解释", "分析")):
        special = _answer_attribution(question, pdf_data, index)
        if special:
            return special

    management = _answer_management(question, pdf_data)
    if management:
        return management

    citations, top = _retrieve_scored(question, pdf_data)
    related = _is_finance_related(q)
    if not related:
        # 与财报无关的问题即使检索到零散词句也不回答，避免“量子力学”等被强行引用。
        return _refuse_offtopic()
    if not citations:
        return _refuse(question)
    if top < 3:
        # 财报相关但检索置信度不足：按“未找到依据”处理，不能误报为无关问题。
        return _refuse(question)

    weight = 0.55 + 0.35 * min(top / 12.0, 1.0)
    if use_llm:
        generated = _llm_answer(question, citations)
        if generated:
            return {"route": "text", "answer": generated, "citations": citations,
                    "confidence": round(min(0.85, weight), 2),
                    "basis": "LLM 生成，已通过引用与数字回查"}
    return {"route": "text", "answer": _extractive(citations), "citations": citations,
            "confidence": round(min(0.70, weight), 2), "basis": "原文摘录"}


# ---------------- 公开入口（统一数字显示格式） ----------------


def answer(question: str, pdf_data: dict, index=None, use_llm: bool = True,
           caliber: str = "标准", history=None, peers=None) -> dict:
    """问答主入口：先执行确定性/检索逻辑，再统一格式化展示数字。"""
    result = _answer_impl(question, pdf_data, index, use_llm=use_llm,
                          caliber=caliber, history=history, peers=peers)
    if isinstance(result, dict):
        result["answer"] = format_text_cn(result.get("answer") or "")
        for cite in result.get("citations") or []:
            if isinstance(cite, dict) and isinstance(cite.get("snippet"), str):
                cite["snippet"] = format_text_cn(cite["snippet"])
    return result
