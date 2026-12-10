"""数字显示格式化：为数据表格数值列生成英文逗号千位分隔的显示格式。

通过 Streamlit 官方 NumberColumn 的 printf 格式（如 ``%,.2f``）只改变展示、
不改底层数值：数字列保持右对齐与正确排序，避免字符串化导致的左对齐或
字典序比较。仅当列名语义非年份/编码且确有千位分隔需求时才启用。
"""
import re

import pandas as pd

# 命中这些语义的列不做千位分隔（年份、编码、页码、占比、同比等非金额列）
_SKIP_COL_RE = re.compile(
    r"(年|年度|年份|日期|时间|代码|编号|页码|序号|季度|月份|章节|附注|届|版本"
    r"|占比|变动|同比|增速|周转|倍数|排名)"
)


def number_formats(df) -> dict:
    """返回 {列名: printf 格式}；仅数值列，且仅在确有千位分隔需求时返回。"""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return {}
    out = {}
    for col in df.columns:
        if _SKIP_COL_RE.search(str(col)):
            continue
        series = df[col]
        try:
            if pd.api.types.is_float_dtype(series):
                # 浮点列统一 2 位小数：消除浮点噪声，大数自动呈现千位分隔
                out[col] = "%,.2f"
            elif pd.api.types.is_integer_dtype(series):
                if bool((series.abs() >= 1000).any()):
                    out[col] = "%,d"
        except (TypeError, ValueError):
            continue
    return out


def financial_styler(df, float_precision: int = 2):
    """返回 pandas Styler：数值列英文逗号千位分隔并右对齐，供 st.table 渲染。

    st.dataframe 走 glide-data-grid 画布渲染，CSS 无法控制内部数字的间距与
    对齐，且带列宽调整手柄；改用 Styler + st.table 走 HTML 渲染，可实现财务
    规范的数字右对齐与等宽，并消除画布 UI 元素。
    """
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return df
    formats = {}
    for col in df.columns:
        if _SKIP_COL_RE.search(str(col)):
            continue
        series = df[col]
        try:
            if pd.api.types.is_float_dtype(series):
                formats[col] = f"{{:,.{float_precision}f}}"
            elif pd.api.types.is_integer_dtype(series):
                if bool((series.abs() >= 1000).any()):
                    formats[col] = "{:,}"
        except (TypeError, ValueError):
            continue
    if not formats:
        return df
    return df.style.format(formats, na_rep="—").set_properties(
        subset=list(formats.keys()),
        **{"text-align": "right", "font-variant-numeric": "tabular-nums"},
    )

