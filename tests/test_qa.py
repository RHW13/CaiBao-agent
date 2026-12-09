"""Day 7/9：语义问答验收（20 类高频问题 + 无依据拒答）。"""
from core.qa import _table_manager_name, answer

QUESTIONS = [
    "营业收入是多少？", "净利润是多少？", "归母净利润是多少？", "总资产是多少？",
    "负债合计是多少？", "所有者权益合计是多少？", "货币资金余额是多少？",
    "应收账款是多少？", "存货是多少？", "经营活动产生的现金流量净额是多少？",
    "流动比率是多少？", "速动比率是多少？", "资产负债率是多少？",
    "销售毛利率是多少？", "销售净利率是多少？", "ROE是多少？", "ROA是多少？",
    "存货周转率是多少？", "应收账款周转率是多少？", "每股收益是多少？",
]

EMPTY = {
    "pages": [{"page": 1, "words": [], "text": "本文件仅用于测试，不含任何财务信息。"}],
    "stmt_starts": {}, "traces": {},
    "balance_sheet": None, "income": None, "cashflow": None,
    "meta": {}, "warnings": [], "unknown_accounts": [],
}


def test_numeric_questions_routed_to_calculator(pdf_data, index):
    results = [answer(q, pdf_data, index=index, use_llm=False) for q in QUESTIONS]
    assert all(r["route"] in ("account", "ratio") for r in results)
    answered = sum(1 for r in results if r.get("value") is not None)
    assert answered >= 18, f"仅 {answered}/20 题给出数值"
    assert all("未找到该科目" not in r["answer"] for r in results)


def test_every_text_answer_has_citations(pdf_data, index):
    """无引用不出数：凡走文本通道，必须带页码引用。"""
    for q in ("公司的主营业务是什么？", "核心竞争力有哪些？"):
        r = answer(q, pdf_data, index=index, use_llm=False)
        if r["route"] == "text":
            assert r["citations"], q
            total = len(pdf_data["pages"])
            assert all(1 <= c["page"] <= total for c in r["citations"])


def test_refuse_without_evidence():
    for q in ("公司董事长的姓名是什么？", "主要竞争对手的市场份额是多少？",
              "2027年的经营计划是什么？"):
        r = answer(q, EMPTY, use_llm=False)
        assert r["route"] == "refuse", q
        assert r["citations"] == []
        assert "建议查阅" in r["answer"]


def test_empty_question_refused(pdf_data):
    assert answer("  ", pdf_data, use_llm=False)["route"] == "refuse"


def test_management_name_from_table(pdf_159):
    """董事长姓名位于“姓名 性别 年龄 职务”表格：按词条分行取姓名，不并入相邻单元格。"""
    r = answer("公司董事长的姓名是什么？", pdf_159, use_llm=False)
    assert r["route"] == "text"
    assert "冯建方" in r["answer"]


def test_risk_question_hits_risk_section(pdf_159):
    r = answer("公司面临的主要风险是什么？", pdf_159, use_llm=False)
    assert r["route"] == "text"
    assert r["citations"]
    assert any(c["page"] == 30 for c in r["citations"])


def test_snippet_not_start_with_page_continuation(pdf_159):
    """页眉裁剪不能把起点退回到句首之前，摘录不得以“业务范围和规模……”半句开头。"""
    r = answer("公司的核心竞争力有哪些？", pdf_159, use_llm=False)
    assert r["route"] == "text"
    assert r["citations"]
    assert not r["citations"][0]["snippet"].startswith("业务范围和规模")


def test_offtopic_question_refused(pdf_data):
    """与财报无关的问题应直接拒答，不得强行检索给出误导性引用。"""
    r = answer("请解释量子力学", pdf_data, use_llm=False)
    assert r["route"] == "refuse"
    assert r["citations"] == []


def test_management_name_role_on_previous_row():
    """职务单元格与姓名不在同一视觉行时（如“董事长兼总经理、”独占上一行）仍能取到姓名。"""
    page = {"words": [
        {"text": "董事长兼总经理、", "x0": 120, "x1": 203, "top": 214.9, "bottom": 225.3},
        {"text": "牛斌", "x0": 72, "x1": 92, "top": 221.6, "bottom": 232.0},
        {"text": "男", "x0": 219, "x1": 229, "top": 221.6, "bottom": 232.0},
    ]}
    assert _table_manager_name(page, "董事长") == "牛斌"
