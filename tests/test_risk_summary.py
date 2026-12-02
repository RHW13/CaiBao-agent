"""风险总结归纳：Top3 维度 / Top 信号 / 优化路径 / LLM 回查 / 空态。"""
import pytest

from core import risk_summary as rs
from core.risk_summary import (
    top_dims, top_signals, score_paths, risk_summary, _action_from_check,
)

DIMS = {"偿债能力": 8.0, "盈利能力": 16.0, "营运能力": 13.3,
        "成长能力": 20.0, "现金流质量": 10.0}


def _detail():
    # 构造与 five_dimension_scores 输出一致的明细：
    # 偿债能力 4 项（2 通过 / 2 未通过），现金流质量 2 未通过，其余维度全通过
    rows = []
    for dim, checks in {
        "偿债能力": [("资产负债率 ≤ 50%", "62.0%", False), ("流动比率 ≥ 1.2", "1.5", True),
                     ("速动比率 ≥ 0.8", "0.6", False), ("利息保障倍数 ≥ 3", "5.2", True)],
        "盈利能力": [("ROE ≥ 8%", "12.0%", True), ("净利率 ≥ 3%", "6.0%", True)],
        "营运能力": [("应收账款周转率 ≥ 4", "5.0", True)],
        "成长能力": [("营收同比 > 0", "12.0%", True)],
        "现金流质量": [("经营现金流 > 0", "-0.5 亿元", False),
                       ("净现比 ≥ 0.8", "0.3", False)],
    }.items():
        for name, val, ok in checks:
            rows.append({"维度": dim, "检查项": name, "结果": val, "通过": ok})
    return rows


def test_top_dims_ascending_and_tiebreak():
    detail = _detail()
    # 偿债(8.0) < 现金流(10.0) < 营运(13.3)，应取这三者
    assert top_dims(DIMS, detail) == ["偿债能力", "现金流质量", "营运能力"]


def test_top_signals_weight_desc_and_drop_hint():
    signals = [
        {"类型": "审计意见", "等级": "提示", "原文": "x", "页码": 1},
        {"类型": "商誉", "等级": "高危", "原文": "x", "页码": 2},
        {"类型": "股权质押", "等级": "关注", "原文": "x", "页码": 3},
        {"类型": "关联交易", "等级": "中高", "原文": "x", "页码": 4},
    ]
    got = top_signals(signals)
    assert [s["等级"] for s in got] == ["高危", "中高", "关注"]
    assert all(s["等级"] != "提示" for s in got)


def test_top_signals_shortfall():
    signals = [{"类型": "商誉", "等级": "关注", "原文": "x", "页码": 2}]
    assert len(top_signals(signals)) == 1


def test_score_paths_gain_and_action():
    detail = _detail()
    paths = score_paths(detail, DIMS, ["偿债能力", "现金流质量", "营运能力"])
    by_dim = {}
    for p in paths:
        by_dim.setdefault(p["维度"], []).append(p)

    # 偿债能力：可判定 4 项，每项 +5.0；2 个未通过项
    assert len(by_dim["偿债能力"]) == 2
    assert all(p["提升分值"] == 5.0 for p in by_dim["偿债能力"])
    # 现金流质量：可判定 2 项，每项 +10.0
    assert all(p["提升分值"] == 10.0 for p in by_dim["现金流质量"])
    # 营运能力无未通过项 -> 无路径
    assert "营运能力" not in by_dim


@pytest.mark.parametrize("check,expect", [
    ("资产负债率 ≤ 50%", "资产负债率 降至 50% 以内"),
    ("ROE ≥ 8%", "ROE 提升至 8% 以上"),
    ("营收同比 > 0", "营收同比 转正"),
    ("经营现金流 > 0", "经营现金流 转正"),
])
def test_action_from_check(check, expect):
    assert _action_from_check(check) == expect


def test_rule_summary_no_client(monkeypatch):
    monkeypatch.setattr(rs.config, "get_llm_client", lambda: None)
    detail = _detail()
    signals = [{"类型": "商誉", "等级": "高危", "依据": "商誉占净资产高",
                "页码": 12, "原文": "商誉 3.2 亿元", "来源": "规则"}]
    out = risk_summary(signals, DIMS, detail, use_llm=True)
    assert out["source"] == "rule"
    assert out["risk_points"]
    assert "增持" in out["investment_advice"] and "验证" in out["investment_advice"]
    assert out["top_dims"] == ["偿债能力", "现金流质量", "营运能力"]


def test_llm_page_filtering(monkeypatch):
    """LLM 输出引用了不存在的页码，句子应被丢弃，回退规则。"""
    class FakeResp:
        class Choice:
            class Msg:
                content = ('{"risk_points":[{"text":"存在重大风险 [第99页]","pages":[99]},'
                           '{"text":"商誉偏高 [第12页]","pages":[12]}],'
                           '"advice":"改善落地并验证后可考虑增持。"}')
            message = Msg()
        choices = [Choice()]

    class FakeCompletions:
        def create(self, **kw):
            return FakeResp()

    class FakeChat:
        completions = FakeCompletions()

    class FakeClient:
        chat = FakeChat()

    monkeypatch.setattr(rs.config, "get_llm_client", lambda: FakeClient())
    monkeypatch.setattr(rs.config, "get_llm_model", lambda: "deepseek-chat")

    detail = _detail()
    signals = [{"类型": "商誉", "等级": "高危", "依据": "x",
                "页码": 12, "原文": "商誉 3.2 亿元", "来源": "规则"}]
    out = risk_summary(signals, DIMS, detail, use_llm=True)
    # [第99页] 不在信号页码中，[第12页] 合法；advice 存在 -> 走 LLM 路径
    assert out["source"] == "llm"
    assert all("第99页" not in p["text"] for p in out["risk_points"])
    assert any("第12页" in p["text"] for p in out["risk_points"])


def test_empty_input():
    out = risk_summary([], {}, [], use_llm=False)
    assert out["top_dims"] == []
    assert out["paths"] == []
    assert out["risk_points"] == []
    assert out["investment_advice"]  # 非空、可安全渲染的空态提示
