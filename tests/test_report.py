"""投研报告：字段推导与校验、三档评级、组装、PDF 导出与缺失标注。"""
import io

import pdfplumber
import pytest

from core import report as rp
from core.draft import assemble
from core.report import (
    _fmt_value, audit_fields, build_report, derive_metrics, industry_block,
    infer_industry, rating, render_pdf,
)


@pytest.fixture(scope="module")
def draft(pdf_data, index):
    return assemble(pdf_data, index=index, use_llm=False)


def test_complete_inputs(draft, pdf_data):
    rep = build_report(draft, pdf_data, inputs={
        "industry": "电力电子设备", "price": 30.0, "dividend": 0.5})
    assert rep["missing"] == []
    assert rep["industry"]["name"] == "电力电子设备"
    assert rep["rating"]["level"] in ("增持", "中性", "谨慎")
    assert rep["rating"]["note"] == ""


def test_partial_missing_keeps_flow(draft, pdf_data):
    rep = build_report(draft, pdf_data, inputs={})
    keys = [m["key"] for m in rep["missing"]]
    assert "price" in keys
    assert rep["rating"]["note"] == "（未含估值）"
    blob = render_pdf(rep)
    assert blob[:4] == b"%PDF"
    text = "\n".join(p.extract_text() or "" for p in pdfplumber.open(io.BytesIO(blob)).pages)
    assert "数据暂缺" in text


def test_all_missing_does_not_crash():
    rep = build_report({"公司概览": {}, "财务体检": {}}, {"pages": []}, inputs={})
    keys = {m["key"] for m in rep["missing"]}
    assert {"company", "industry", "price", "dividend"} <= keys
    assert rep["rating"]["level"] == "谨慎"
    assert render_pdf(rep)[:4] == b"%PDF"


@pytest.mark.parametrize("total,risks,dcf,price,expect", [
    (75, [], {"ok": True, "applicable": True, "per_share": 30}, 20, "增持"),
    (60, [], {"ok": False}, None, "中性"),
    (30, [], {"ok": False}, None, "谨慎"),
    (80, [{"等级": "高危", "类型": "审计意见"}, {"等级": "高危", "类型": "商誉"}],
     {"ok": True, "applicable": True, "per_share": 30}, 20, "谨慎"),
])
def test_rating_rules(total, risks, dcf, price, expect):
    draft = {"财务体检": {"总分": total, "等级": "—", "五维": {}, "五维明细": []},
             "风险清单": risks, "估值": {"DCF": dcf}}
    out = rating(draft, {}, price)
    assert out["level"] == expect


def test_derive_metrics_with_price():
    draft = {"衍生指标": {"总股本": 1e8, "每股收益": 0.5, "每股净资产": 5.0}}
    out = derive_metrics(draft, {"price": 10.0, "dividend": 0.5})
    assert out["市值"] == pytest.approx(1e9)
    assert out["市盈率"] == pytest.approx(20.0)
    assert out["市净率"] == pytest.approx(2.0)
    assert out["股息率"] == pytest.approx(0.05)
    assert out["股利支付率"] == pytest.approx(1.0)


def test_infer_industry_from_text():
    data = {"pages": [{"text": "所属行业：计算机、通信和其他电子设备制造业 变更"}]}
    name = infer_industry(data)
    assert "制造业" in name
    assert name != "数据暂缺"


def test_infer_industry_rejects_noise():
    data = {"pages": [{"text": "所属行业情况1、行业的发展阶段、基本特点、主要经营模式"}]}
    assert infer_industry(data) == ""


def test_industry_block_drops_cross_references():
    """行业摘录中的“详见本报告本节……”是交叉引用，不是行业内容，应剔除。"""
    draft = {"行业与经营": {"行业摘录": [
        {"page": 5, "snippet": "行业发展情况：市场规模同比增长 10%。"},
        {"page": 6, "snippet": "详见本报告本节“一、报告期内公司从事的业务情况”。"},
    ]}}
    out = industry_block(draft, {}, {"industry": "测试行业"}, False)
    assert any("市场规模" in s["text"] for s in out["snippets"])
    assert all("详见本报告" not in s["text"] for s in out["snippets"])


def test_audit_fields_derives_price_from_market_cap():
    draft = {"公司概览": {"公司": "测试公司"},
             "衍生指标": {"总股本": 1e8, "市值": 1e9},
             "行业与经营": {"行业": "测试行业"}}
    audit = audit_fields(draft, inputs={"dividend": 0.2})
    assert audit["missing"] == []
    assert audit["filled"]["price"] == pytest.approx(10.0)


def test_report_numbers_traceable(draft, pdf_data):
    rep = build_report(draft, pdf_data, inputs={"industry": "电力电子设备"})
    metrics = dict(rep["cover_metrics"])
    revenue = draft["核心指标"]["营业收入"]
    assert f"{revenue / 1e8:,.2f} 亿元" == metrics["营业收入"]


def test_ai_industry_note_is_labeled(draft, pdf_data, monkeypatch):
    class FakeCompletions:
        def create(self, **kwargs):
            class Msg:
                content = "行业需求保持增长，竞争格局稳定。"
            class Choice:
                message = Msg()
            class Resp:
                choices = [Choice()]
            return Resp()

    class FakeChat:
        completions = FakeCompletions()

    class FakeClient:
        chat = FakeChat()

    monkeypatch.setattr(rp.config, "get_llm_client", lambda: FakeClient())
    monkeypatch.setattr(rp.config, "get_llm_model", lambda: "deepseek-chat")
    rep = build_report(draft, pdf_data,
                       inputs={"industry": "电力电子设备"}, allow_llm=True)
    assert rep["industry"]["ai_note"]
    assert "未经年报验证" in rep["industry"]["ai_note"]["label"]


def test_pdf_page_count(draft, pdf_data):
    rep = build_report(draft, pdf_data, inputs={"industry": "电力电子设备", "price": 30.0})
    doc = pdfplumber.open(io.BytesIO(render_pdf(rep)))
    assert len(doc.pages) >= 5


@pytest.mark.parametrize("value,unit,expect", [
    (12.3456, "%", "12.35%"),
    (1.23456, "亿元", "1.23"),
    (3.14159, "倍", "3.14"),
    (2.5678, "元/股", "2.57"),
    (45.67, "天", "45.7"),
    (1234.5678, "元", "1，234.57"),
    (None, "%", "数据暂缺"),
])
def test_fmt_value_precision(value, unit, expect):
    assert _fmt_value(value, unit) == expect


def test_appendix_numbers_are_rounded(draft, pdf_data):
    import re

    rep = build_report(draft, pdf_data,
                       inputs={"industry": "电力电子设备", "price": 30.0})
    tables = [b["df"] for b in rep["sections"][-1]["blocks"] if b["type"] == "table"]
    ratios = tables[0]
    for value in ratios["数值"].astype(str):
        # 比率/金额/倍数统一 2 位；天数类指标保留 1 位
        assert re.fullmatch(r"-?[\d,]+\.\d{1,2}%?|数据暂缺", value), value


def test_infer_industry_ignores_table_header():
    data = {"pages": [{"page": 1,
                       "text": "项目同比增减金额占营业收入比例 100.00%"}]}
    assert infer_industry(data) == ""


def test_infer_industry_reads_gb_code():
    data = {"pages": [{"page": 1, "text":
                       "公司所处行业属于“F51批发业”，制造业属于“C33金属制品业”。"}]}
    assert infer_industry(data) == "批发业、金属制品业"


def test_sentence_snippet_starts_at_sentence_boundary():
    from core.attribution import _sentence_snippet

    text = ("公司采用以销定产模式，降低库存成本。"
            "报告期内，公司积极拓展各板块业务，提升资产利用率。")
    snippet = _sentence_snippet(text, "积极拓展")
    assert snippet.startswith("报告期内")
    assert snippet.endswith("。")


def test_snippet_filters_table_noise():
    from core.attribution import _looks_noisy

    assert _looks_noisy("3、截至报告期末主要资产受限情况√适用□不适用项目账面价值")
    assert not _looks_noisy("报告期内公司积极拓展油品批发业务，提升资产利用率。")


def test_report_validation_clean(draft, pdf_data):
    rep = build_report(draft, pdf_data, inputs={
        "industry": "电力电子设备", "price": 30.0, "dividend": 0.5})
    assert rep["validation"] == []


def test_no_duplicate_percent_unit(draft, pdf_data):
    rep = build_report(draft, pdf_data, inputs={
        "industry": "电力电子设备", "price": 30.0, "dividend": 0.5})
    key = rep["sections"][2]["blocks"][0]["df"]
    for value, unit in zip(key["数值"], key["单位"]):
        if unit == "%":
            assert not str(value).endswith("%")


def test_detail_values_formatted(draft, pdf_data):
    import re

    rep = build_report(draft, pdf_data, inputs={
        "industry": "电力电子设备", "price": 30.0, "dividend": 0.5})
    detail = [b["df"] for b in rep["sections"][-1]["blocks"]
              if b["type"] == "table"][1]
    assert set(detail["通过"]) <= {"是", "否"}
    assert not any(re.search(r"\d{8,}", str(v)) for v in detail["结果"])
    assert not any(str(v).endswith(".0") for v in detail["结果"])


def test_financial_industry_detection():
    import pandas as pd

    from core.adapt import adaptation

    insurance = {
        "balance_sheet": pd.DataFrame({"科目": ["资产总计", "保险合同准备金"]}),
        "income": pd.DataFrame({"科目": ["保险服务收入", "净利润"]}),
        "meta": {"period": "年度报告"},
    }
    ad = adaptation(insurance)
    assert ad["financial_type"] == "保险"
    assert ad["five_dim_applicable"] is False
    assert ad["dcf_applicable"] is False

    bank = {
        "balance_sheet": pd.DataFrame({"科目": ["资产总计", "发放贷款和垫款", "吸收存款"]}),
        "income": pd.DataFrame({"科目": ["利息净收入", "净利润"]}),
        "meta": {"period": "年度报告"},
    }
    assert adaptation(bank)["financial_type"] == "银行"

    industrial = {
        "balance_sheet": pd.DataFrame({"科目": ["资产总计", "存货"]}),
        "income": pd.DataFrame({"科目": ["营业收入", "营业成本"]}),
        "meta": {},
    }
    assert adaptation(industrial)["financial_type"] == ""


def test_financial_rating_not_issued():
    from core.report import rating

    draft = {
        "财务体检": {"适用": False, "总分": 0, "等级": "不适用",
                   "五维": {}, "五维明细": []},
        "风险清单": [{"类型": "审计意见", "等级": "提示"}],
        "估值": {"DCF": {"ok": False, "reason": "金融企业不适用"}},
    }
    result = rating(draft, {}, None)
    assert result["level"] == "未评级"
    assert result["total"] is None
    assert "金融企业" in result["reasons"][0]


def test_company_name_duplicate_prefix_removed():
    from core.statements import _clean_company

    assert _clean_company("贵州茅台贵州茅台酒股份有限公司") == "贵州茅台酒股份有限公司"
    assert _clean_company("中国石油中国石油天然气股份有限公司") == "中国石油天然气股份有限公司"


def test_risk_page_label(draft, pdf_data):
    rep = build_report(draft, pdf_data, inputs={
        "industry": "电力电子设备", "price": 30.0, "dividend": 0.5})
    risk = rep["sections"][5]
    tables = [b["df"] for b in risk["blocks"] if b["type"] == "table"]
    if tables:
        for page in tables[0]["页码"].astype(str):
            assert page == "—" or page.startswith("第")
