"""数字格式化列配置的单元测试。"""
import pandas as pd

from core.numfmt import number_formats


def test_float_large_gets_thousands_format():
    df = pd.DataFrame({"金额": [1234.567, 56789.0]})
    assert number_formats(df)["金额"] == "%,.2f"


def test_float_small_still_gets_two_decimals():
    # 小浮点也统一 2 位小数，消除浮点噪声（如 1.137... → 1.14）
    df = pd.DataFrame({"数值": [1.1371366, 43.65031]})
    assert number_formats(df)["数值"] == "%,.2f"


def test_integer_large_gets_thousands():
    df = pd.DataFrame({"金额": [1000, 2000000]})
    assert number_formats(df)["金额"] == "%,d"


def test_small_integer_untouched():
    df = pd.DataFrame({"数量": [1, 2, 3]})
    assert number_formats(df) == {}


def test_year_column_skipped():
    df = pd.DataFrame({"年度": [2020, 2021, 2022]})
    assert number_formats(df) == {}


def test_ratio_change_column_skipped():
    df = pd.DataFrame({"占比变动": [0.1, 0.2]})
    assert "占比变动" not in number_formats(df)


def test_empty_and_none_return_empty():
    assert number_formats(pd.DataFrame()) == {}
    assert number_formats(None) == {}


def test_non_numeric_column_ignored():
    df = pd.DataFrame({"科目": ["货币资金", "存货"], "金额": [12000.0, 3400.0]})
    assert list(number_formats(df)) == ["金额"]
