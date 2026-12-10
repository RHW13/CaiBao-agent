"""展示层数字格式化：为数据表格数值列注入英文逗号千位分隔。

通过 install() 包裹 st.dataframe，用官方 NumberColumn(format=...) 仅改显示、
不改数值，数字列保持右对齐与正确排序。用户显式传入的 column_config 优先。
"""
import functools

import pandas as pd
import streamlit as st

from core.numfmt import financial_styler, number_formats

_PATCHED = False


def show_financial_table(df, float_precision: int = 2) -> None:
    """以 HTML 表格渲染财务报表：右对齐 + 英文逗号 + 等宽数字，无画布 UI 元素。

    与 st.dataframe 不同，st.table 走 HTML 渲染，CSS 可控，且不含 glide-data-grid
    的列宽调整手柄（即数值列右侧的黑色尖角）。
    """
    if df is None or getattr(df, "empty", False):
        st.write("未解析到该报表。")
        return
    st.table(financial_styler(df, float_precision=float_precision))


def _wrap_dataframe(fn):
    @functools.wraps(fn)
    def inner(data=None, *args, **kwargs):
        if isinstance(data, pd.DataFrame) and not data.empty:
            formats = number_formats(data)
            if formats:
                cfg = dict(kwargs.get("column_config") or {})
                for col, fmt in formats.items():
                    cfg.setdefault(col, st.column_config.NumberColumn(format=fmt))
                kwargs["column_config"] = cfg
        return fn(data, *args, **kwargs)

    return inner


def install() -> None:
    """幂等安装：包裹 st.dataframe，为数值列追加千位分隔列配置。"""
    global _PATCHED
    if _PATCHED:
        return
    fn = getattr(st, "dataframe", None)
    if callable(fn):
        st.dataframe = _wrap_dataframe(fn)
    _PATCHED = True
