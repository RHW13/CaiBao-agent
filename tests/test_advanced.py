from core.advanced import (
    CASE_LIBRARY, accounting_change_summary, debt_structure, financial_metrics,
    minority_interest, shareholder_sustainability, sustainable_growth,
    task_checklist, working_capital,
)


def test_working_capital_calculates_days(data_map):
    out = working_capital(data_map)
    assert out["rows"]
    assert out["ccc"] is None or isinstance(out["ccc"], float)
    assert "现金转换周期" in out["rows"][-1]["指标"]


def test_debt_structure_flags_are_explicit(data_map):
    out = debt_structure(data_map)
    assert out["rows"]
    assert isinstance(out["flags"], list)
    assert all(isinstance(f, str) for f in out["flags"])


def test_accounting_change_summary_never_fabricates(pdf_data):
    out = accounting_change_summary(pdf_data)
    assert "items" in out and "note" in out
    for item in out["items"]:
        assert item["页码"]
        assert item["摘要"]


def test_shareholder_sustainability_has_coverage_rows(pdf_data, data_map):
    out = shareholder_sustainability(pdf_data, data_map)
    assert any("经营现金流 / 分红" in r["指标"] for r in out["rows"])
    assert isinstance(out["flags"], list)


def test_minority_interest_rows(data_map):
    out = minority_interest(data_map)
    assert out["rows"]
    assert "少数股东损益" in out["rows"][0]["指标"]


def test_sustainable_growth_comparison(data_map):
    out = sustainable_growth(data_map, dividend=0.1)
    assert out["rows"]
    assert out["sgr"] is None or isinstance(out["sgr"], float)


def test_financial_metrics_industrial_is_not_applicable(data_map):
    out = financial_metrics({}, data_map, "")
    assert out["ok"] is False
    assert "不套用" in out["note"]


def test_task_checklist_and_cases(data_map):
    out = task_checklist(data_map, {"unit": "元", "period": "2024年度"}, "研究", price=10)
    assert out["total"] == len(out["items"])
    assert 0 <= out["done"] <= out["total"]
    assert len(CASE_LIBRARY) >= 3
    assert all("title" in c and "warning" in c for c in CASE_LIBRARY)
