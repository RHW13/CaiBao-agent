"""数字中文千位分隔的单元测试：数值精度、上下文排除与幂等性。"""
import pandas as pd

from core.numfmt import (format_dataframe_cn, format_number_cn,
                         format_strings_cn, format_text_cn)


def test_format_number_cn_basic():
    assert format_number_cn(999) == "999"
    assert format_number_cn(1000) == "1，000"
    assert format_number_cn(1234) == "1，234"
    assert format_number_cn(2136175523.37) == "2，136，175，523.37"
    assert format_number_cn(-12345.6) == "-12，345.6"
    assert format_number_cn(0.5678) == "0.5678"
    assert format_number_cn(None) == "—"


def test_format_text_cn_amounts():
    assert format_text_cn("营业收入 2136175523.37 元") == "营业收入 2，136，175，523.37 元"
    assert format_text_cn("金额 1234 万元") == "金额 1，234 万元"
    assert format_text_cn("1,234.56") == "1，234.56"
    assert format_text_cn("较上年增长 12345 股") == "较上年增长 12，345 股"


def test_format_text_cn_skips_context():
    assert format_text_cn("2025年度报告") == "2025年度报告"
    assert format_text_cn("生成日期 2026-12-11") == "生成日期 2026-12-11"
    assert format_text_cn("证券代码：603100") == "证券代码：603100"
    assert format_text_cn("第1234页") == "第1234页"
    assert format_text_cn("603100.pdf") == "603100.pdf"
    assert format_text_cn("版本 v1234") == "版本 v1234"
    assert format_text_cn("A1234") == "A1234"
    assert format_text_cn("https://x.com/1234567") == "https://x.com/1234567"
    assert format_text_cn("代码 `x=1234`") == "代码 `x=1234`"


def test_format_text_cn_html_safe():
    html = '<div data-page="1234">金额 1234 元</div>'
    assert format_text_cn(html) == '<div data-page="1234">金额 1，234 元</div>'
    style = "<style>.x{width:1234px}</style>"
    assert format_text_cn(style) == style


def test_format_text_cn_idempotent():
    once = format_text_cn("资产 1234567.89 元")
    assert once == "资产 1，234，567.89 元"
    assert format_text_cn(once) == once


def test_format_strings_cn_recursive():
    data = {"a": "收入 1234 元", "b": ["利润 5678 元"], "c": 1234}
    out = format_strings_cn(data)
    assert out["a"] == "收入 1，234 元"
    assert out["b"] == ["利润 5，678 元"]
    assert out["c"] == 1234


def test_format_dataframe_cn():
    df = pd.DataFrame({
        "科目": ["营业收入", "净利润"],
        "金额": [1234.5, 987.0],
        "年份": [2025, 2024],
        "说明": ["营收 2345 万元", "无"],
    })
    out = format_dataframe_cn(df)
    assert out["金额"].tolist() == ["1，234.5", "987.0"]
    assert out["年份"].tolist() == [2025, 2024]
    assert out["说明"].tolist() == ["营收 2，345 万元", "无"]


def test_format_dataframe_cn_small_numbers_stay_numeric():
    df = pd.DataFrame({"比率": [0.1234, 0.5678]})
    out = format_dataframe_cn(df)
    assert out["比率"].dtype == df["比率"].dtype
