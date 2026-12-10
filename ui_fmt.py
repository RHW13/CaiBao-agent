"""展示层数字格式化：统一把大额数字渲染为中文逗号千位分隔。

通过 install() 包裹 Streamlit 常用展示 API，避免在数百个调用点重复改造；
只影响展示字符串，不改变底层数值。data_editor 等可编辑控件不做处理，
避免把数值列转成文本后影响编辑与校验。
"""
import functools

import pandas as pd
import streamlit as st

from core.numfmt import format_dataframe_cn, format_number_cn, format_text_cn

_PATCHED = False


def _wrap_text(fn):
    @functools.wraps(fn)
    def inner(body=None, *args, **kwargs):
        if isinstance(body, str):
            body = format_text_cn(body)
        return fn(body, *args, **kwargs)

    return inner


def _wrap_write(fn):
    @functools.wraps(fn)
    def inner(*args, **kwargs):
        args = tuple(format_text_cn(a) if isinstance(a, str) else a for a in args)
        return fn(*args, **kwargs)

    return inner


def _metric_value(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return format_number_cn(value)
    if isinstance(value, str):
        return format_text_cn(value)
    return value


def _wrap_metric(fn):
    @functools.wraps(fn)
    def inner(label, value, delta=None, *args, **kwargs):
        delta = _metric_value(delta) if delta is not None else None
        return fn(label, _metric_value(value), delta, *args, **kwargs)

    return inner


def _wrap_table(fn):
    @functools.wraps(fn)
    def inner(data=None, *args, **kwargs):
        if isinstance(data, pd.DataFrame):
            data = format_dataframe_cn(data)
        return fn(data, *args, **kwargs)

    return inner


def install() -> None:
    """幂等安装：包裹文本、指标与表格类展示 API。"""
    global _PATCHED
    if _PATCHED:
        return
    for name in ("markdown", "caption", "info", "success", "warning", "error", "text"):
        fn = getattr(st, name, None)
        if callable(fn):
            setattr(st, name, _wrap_text(fn))
    if callable(getattr(st, "write", None)):
        st.write = _wrap_write(st.write)
    if callable(getattr(st, "metric", None)):
        st.metric = _wrap_metric(st.metric)
    for name in ("dataframe", "table"):
        fn = getattr(st, name, None)
        if callable(fn):
            setattr(st, name, _wrap_table(fn))
    _PATCHED = True
