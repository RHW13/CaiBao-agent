"""评估报告落地修复的回归用例：单位、科目口径、元信息、问答、适配、护栏、公式、口径。"""
import pandas as pd

import core.adapt as adapt_mod
import core.benchmark as benchmark
import core.formula_llm as formula_llm
from core.adapt import adaptation
from core.formula_llm import nl_to_ast
from core.forecast import dcf
from core.qa import answer, validate_answer
from core.ratios import build_data
from core.statements import _clean_company, _extract_meta, _period_from_text, _to_dataframe
from core.trend import backtest, trend_panel
from core.units import detect_unit


def _income(rows):
    return pd.DataFrame(rows, columns=["科目", "本期金额", "上期金额"])


def test_detect_unit_by_statement_pages():
    pages = [
        {"page": 10, "text": "合并资产负债表\n单位：人民币百万元"},
        {"page": 11, "text": "合并利润表\n单位：人民币百万元"},
    ]
    found = detect_unit(pages, {"balance_sheet": 10, "income": 11})
    assert found["unit"] == "百万元"
    assert found["scale"] == 1e6
    assert found["confidence"] == 1.0

    missing = detect_unit([{"page": 1, "text": "无单位声明"}], {})
    assert missing["scale"] == 1.0 and missing["confidence"] == 0.0


def test_to_dataframe_scales_amounts():
    frame = _to_dataframe(
        [{"name": "营业收入", "本期": 100.0, "上期": 80.0}], "income", 1000.0)
    assert frame.iloc[0]["本期金额"] == 100000.0
    assert frame.iloc[0]["上期金额"] == 80000.0


def test_revenue_prefers_operating_revenue():
    data = build_data({"income": _income([
        {"科目": "营业收入", "本期金额": 100.0, "上期金额": 90.0},
        {"科目": "营业总收入", "本期金额": 120.0, "上期金额": 110.0},
    ])})
    assert data["营业收入"] == 100.0
    assert data["_notes"]["营业总收入"]


def test_revenue_falls_back_to_total_revenue():
    data = build_data({"income": _income([
        {"科目": "营业总收入", "本期金额": 120.0, "上期金额": 110.0},
    ])})
    assert data["营业收入"] == 120.0
    assert data["营业收入_上期"] == 110.0
    assert data["_notes"]["营业收入"] == "取自营业总收入"


def test_meta_period_and_company_cleanup():
    assert _period_from_text("2026半年度报告")[0] == "2026"
    assert _period_from_text("公司成立于2005年") == ("", "")
    assert _clean_company("本行中国工商银行股份有限公司") == "中国工商银行股份有限公司"
    assert _clean_company("二〇二六年中报中国平安保险（集团）股份有限公司") == \
        "中国平安保险（集团）股份有限公司"
    assert _clean_company("科威尔技术股份有限公司二零二六年中报") == "科威尔技术股份有限公司"

    meta = _extract_meta([
        {"page": 1, "text": "公司成立于2005年"},
        {"page": 2, "text": "2026年半年度报告"},
    ])
    assert meta["year"] == "2026"
    assert meta["period"] == "半年度报告"


def test_followup_explicit_indicator_wins(pdf_data, index):
    history = [{"role": "user", "content": "ROE是多少"}]
    result = answer("那毛利率呢", pdf_data, index=index, use_llm=False, history=history)
    assert "销售毛利率" in result["answer"]
    assert "净资产收益率" not in result["answer"]


def test_compare_lower_is_better_direction(pdf_data, pdf_159, index):
    peers = [{"company": "样本159", "pdf_data": pdf_159}]
    result = answer("资产负债率对比", pdf_data, index=index, use_llm=False, peers=peers)
    assert result["route"] == "compare"
    assert "越低越优" in result["answer"]


def test_compare_ratio_has_citations(pdf_data, pdf_159, index):
    peers = [{"company": "样本159", "pdf_data": pdf_159}]
    result = answer("资产负债率对比", pdf_data, index=index, use_llm=False, peers=peers)
    assert result["citations"]
    assert all("page" in c for c in result["citations"])


def test_multi_indicator_and_ambiguous_split(pdf_data, index):
    both = answer("毛利率和净利率分别是多少", pdf_data, index=index, use_llm=False)
    assert "销售毛利率" in both["answer"] and "销售净利率" in both["answer"]
    vague = answer("毛利率净利率哪个高", pdf_data, index=index, use_llm=False)
    assert vague["route"] == "clarify"


def test_number_check_separates_units_and_signs():
    percent = [{"page": 3, "snippet": "毛利率 4.86%"}]
    assert validate_answer("毛利率 4.86% [第3页]", percent)
    assert validate_answer("毛利率 4.86 元 [第3页]", percent) == ""

    money = [{"page": 4, "snippet": "净利润 100.00 元"}]
    assert validate_answer("净利润 -100 元 [第4页]", money) == ""


def test_adaptation_marks_financial(monkeypatch, pdf_data):
    assert adaptation(pdf_data)["altman_applicable"] is True
    monkeypatch.setattr(adapt_mod, "is_bank", lambda _: True)
    flag = adaptation(pdf_data)
    assert flag["is_financial"] is True
    assert not flag["altman_applicable"]
    assert not flag["dcf_applicable"]


def test_dcf_not_applicable_with_negative_cashflow():
    statements = {
        "balance_sheet": pd.DataFrame(
            [{"科目": "资产总计", "本期期末": 1000.0, "上期期末": 900.0}]),
        "income": _income([
            {"科目": "营业收入", "本期金额": 500.0, "上期金额": 400.0},
        ]),
        "cashflow": _income([
            {"科目": "经营活动产生的现金流量净额", "本期金额": -100.0, "上期金额": 50.0},
        ]),
    }
    result = dcf(statements, wacc=0.10, terminal_growth=0.03)
    assert result["ok"] is True
    assert result["applicable"] is False
    assert "现金流" in result["reason"]


def test_trend_signal_explained_and_backtest_honest(pdf_data):
    panel = trend_panel(pdf_data)
    text = str(panel)
    assert "存货增速" in text and "相对变化" in text
    result = backtest(panel["series"])
    if result["insufficient"]:
        assert "未开放" in result["reason"]


def test_formula_rules_first_without_llm(monkeypatch):
    def _boom():
        raise AssertionError("规则可解析时不应调用 LLM")
    monkeypatch.setattr(formula_llm.config, "get_llm_client", _boom)
    parsed = nl_to_ast("净资产收益率 = 净利润 / 平均净资产")
    assert parsed["ast"] is not None

    rejected = nl_to_ast("今天天气怎么样")
    assert rejected["ast"] is None
    assert "无法识别" in rejected["hint"]

    # 显式公式语法残缺时直接提示错误，不交给 LLM 猜测成科目值
    bad = nl_to_ast("测试 = 营业收入 +")
    assert bad["ast"] is None
    assert "语法错误" in bad["hint"]


def test_net_profit_attribution(pdf_data, index, monkeypatch):
    """净利润下降类问题应给出确定性同比变化，不得误判为无关问题。"""
    import core.qa as qa_mod
    monkeypatch.setattr(qa_mod, "_flat_data",
                        lambda _: {"净利润": 50.0, "净利润_上期": 100.0})
    result = answer("净利润下降的原因是什么？", pdf_data, index=index, use_llm=False)
    assert result["route"] == "attribution"
    assert "-50.00%" in result["answer"]


def test_benchmark_passes_caliber(monkeypatch, pdf_data):
    seen = {}
    original = benchmark.compute_ratios

    def fake(data, caliber=None, extra=None):
        seen["caliber"] = caliber
        return original(data, caliber=caliber or "标准", extra=extra)

    monkeypatch.setattr(benchmark, "compute_ratios", fake)
    caliber = {"净资产收益率(ROE)": "期末口径"}
    benchmark.compare({"甲公司": pdf_data}, caliber=caliber)
    assert seen["caliber"] == caliber


def test_deducted_profit_extracted_and_answered(pdf_data, index):
    result = answer("扣非净利润是多少？", pdf_data, index=index, use_llm=False)
    assert result["route"] == "account"
    assert "扣除非经常性损益的净利润" in result["answer"]
    assert "34,585,400" in result["answer"]


def test_compound_ratio_answered(pdf_data, index):
    result = answer("经营现金流和扣非净利润的比值是多少？", pdf_data, index=index, use_llm=False)
    assert "3.03" in result["answer"]
    assert "扣除非经常性损益的净利润" in result["answer"]


def test_growth_comparison_answered(pdf_data, index):
    result = answer("应收账款增速是否高于营业收入增速？", pdf_data, index=index, use_llm=False)
    assert result["answer"].startswith(("是", "否"))
    assert "个百分点" in result["answer"]


def test_missing_deducted_profit_refused(pdf_data, index, monkeypatch):
    import core.qa as qa_mod
    monkeypatch.setattr(qa_mod, "_flat_data", lambda _: {"净利润": 1.0, "营业收入": 2.0})
    result = answer("扣非净利润是多少？", pdf_data, index=index, use_llm=False)
    assert result["route"] == "refuse"
    assert "不能用净利润代替" in result["answer"]


def test_goodwill_question_refused_without_substitution(pdf_data, index):
    result = answer("商誉占净资产的比例是多少？", pdf_data, index=index, use_llm=False)
    assert result["route"] == "refuse"
    assert "商誉" in result["answer"]


def test_audit_opinion_disclosure(pdf_data, index):
    result = answer("审计意见是什么？", pdf_data, index=index, use_llm=False)
    assert result["route"] == "disclosure"
    assert "标准无保留意见" in result["answer"]
    assert result["citations"]


def test_dividend_plan_disclosure(pdf_data, index):
    result = answer("分红率和股息率是多少？", pdf_data, index=index, use_llm=False)
    assert result["route"] == "disclosure"
    assert "每 10 股" in result["answer"]
    assert "股利支付率" in result["answer"]


def test_shareholders_disclosure(pdf_data, index):
    result = answer("前十大股东和机构持仓有什么变化？", pdf_data, index=index, use_llm=False)
    assert result["route"] == "disclosure"
    assert result["citations"]


def test_business_structure_disclosure(pdf_data, index):
    result = answer("分业务和分地区的收入结构是怎样的？", pdf_data, index=index, use_llm=False)
    assert result["route"] == "disclosure"
    assert result["citations"]


def test_risk_notes_disclosure(pdf_data, index):
    result = answer("大额担保、未决诉讼、关联交易情况如何？", pdf_data, index=index, use_llm=False)
    assert result["route"] == "disclosure"
    assert "担保" in result["answer"]


def test_net_profit_mentions_parent(pdf_data, index):
    result = answer("净利润是多少？", pdf_data, index=index, use_llm=False)
    assert "归母净利润" in result["answer"]
