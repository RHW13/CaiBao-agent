"""新增分析卡片的确定性回归：盈余质量、现金流、结构、帕利普、沃尔、估值。"""
from core.attribution import palepu_attribution
from core.cashflow import cashflow_structure
from core.disclosure import shareholder_return_summary
from core.forecast import valuation_summary
from core.quality import earnings_quality
from core.ratios import build_data
from core.risk import accounting_quality, scan_risks
from core.risk_summary import _norm_citations, risk_summary
from core.scores import wal_score
from core.structure import balance_common_size


def test_earnings_quality_has_four_questions(pdf_data):
    result = earnings_quality(pdf_data)
    assert len(result["items"]) == 4
    assert all(i["判定"] for i in result["items"])
    assert "四问" in result["summary"]


def test_earnings_quality_does_not_guess_missing(pdf_159):
    result = earnings_quality(pdf_159)
    by_name = {i["指标"]: i for i in result["items"]}
    assert by_name["非经常性损益影响"]["判定"] in ("数据缺失", "关注", "良好", "需警惕")


def test_cashflow_structure_pattern(pdf_data):
    result = cashflow_structure(pdf_data)
    assert len(result["rows"]) == 3
    assert result["pattern"]
    assert set(result["signs"]) <= {"+", "-", "0", "?"}


def test_risk_summary_citations_are_list_of_dicts(pdf_data):
    """风险点引用必须是 [{page, quote}]，避免前端把 dict 当列表迭代触发 TypeError。"""
    signals = scan_risks(pdf_data, use_llm=False)["signals"]
    summary = risk_summary(signals, {}, [], use_llm=False)
    assert summary["risk_points"]
    for point in summary["risk_points"]:
        cites = point.get("citations")
        assert cites is None or isinstance(cites, list)
        for c in cites or []:
            assert isinstance(c, dict)
            assert isinstance(c.get("page"), int)


def test_norm_citations_tolerates_bad_shapes():
    assert _norm_citations({"page": 3, "quote": "x"}) == [{"page": 3, "quote": "x"}]
    assert _norm_citations(["bad", {"page": "4"}]) == [{"page": 4, "quote": ""}]
    assert _norm_citations(None) == []


def test_balance_common_size_rows(pdf_data):
    result = balance_common_size(pdf_data)
    assert result["ok"] is True
    assert result["rows"]
    assert all("占比变动" in r for r in result["rows"])


def test_palepu_identity(pdf_data):
    result = palepu_attribution(pdf_data)
    assert result["ok"] is True
    assert len(result["rows"]) == 5
    assert result["identity_ok"] is True


def test_accounting_quality_never_claims_no_risk(pdf_data):
    data = build_data(pdf_data)
    risks = scan_risks(pdf_data)
    rows = accounting_quality(risks["signals"], data)
    assert rows
    assert all(r["状态"] != "无风险" for r in rows)
    assert any("未检索到" in r["状态"] for r in rows)

    scope = risks["scope"]
    assert scope["pages"] > 0
    assert set(scope["hits"]) == set(scope["keywords"])
    assert all(isinstance(v, int) for v in scope["hits"].values())


def test_wal_score_is_optional_and_bounded(pdf_data):
    result = wal_score(build_data(pdf_data))
    assert result["score"] is not None
    assert 0 <= result["score"] <= 100
    assert "不参与评级" in result["note"]


def test_valuation_summary_has_no_target_price(pdf_data):
    result = valuation_summary(pdf_data, price=10.0)
    assert set(result["relative"]) == {"pe", "pb", "ps"}
    assert all("目标价" not in n or "不构成目标价" in n for n in result["notes"])


def test_shareholder_return_summary_keys(pdf_data):
    result = shareholder_return_summary(pdf_data, build_data(pdf_data))
    assert set(("dividend", "buyback", "issuance", "scope", "minority")) <= set(result)
