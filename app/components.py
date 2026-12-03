"""Reusable SaaS UI components decoupled from business logic and raw SQL."""

from __future__ import annotations

from io import BytesIO
from typing import Any

import openpyxl
import plotly.express as px
import polars as pl
import streamlit as st

from app.theme import THEME


def render_kpi_row(metrics: list[tuple[str, str]]) -> None:
    cols = st.columns(len(metrics))
    for col, (label, value) in zip(cols, metrics):
        col.metric(label, value)


def render_histogram(df: pl.DataFrame, x: str, title: str, nbins: int = 35) -> None:
    if df.is_empty():
        st.info(f"No data for {title}.")
        return
    fig = px.histogram(
        df.to_pandas(),
        x=x,
        nbins=nbins,
        title=title,
        color_discrete_sequence=THEME["chart_palette"],
        template=THEME["plotly_template"],
    )
    fig.update_layout(margin=dict(l=16, r=16, t=40, b=16), height=320)
    st.plotly_chart(fig, width="stretch")


def render_bar(df: pl.DataFrame, x: str, y: str, color: str | None, title: str) -> None:
    if df.is_empty():
        st.info(f"No data for {title}.")
        return
    fig = px.bar(
        df.to_pandas(),
        x=x,
        y=y,
        color=color,
        title=title,
        color_discrete_sequence=THEME["chart_palette"],
        template=THEME["plotly_template"],
    )
    fig.update_layout(margin=dict(l=16, r=16, t=40, b=16), height=320)
    st.plotly_chart(fig, width="stretch")


def render_box(df: pl.DataFrame, x: str, y: str, color: str | None, title: str) -> None:
    if df.is_empty():
        st.info(f"No data for {title}.")
        return
    fig = px.box(
        df.to_pandas(),
        x=x,
        y=y,
        color=color,
        title=title,
        color_discrete_sequence=THEME["chart_palette"],
        template=THEME["plotly_template"],
    )
    fig.update_layout(margin=dict(l=16, r=16, t=40, b=16), height=320)
    st.plotly_chart(fig, width="stretch")


def render_line(
    df: pl.DataFrame,
    x: str,
    y: list[str],
    title: str,
    x_label: str = "Ngày",
    y_label: str = "Giá (VND)",
) -> None:
    if df.is_empty():
        st.info(f"No data for {title}.")
        return
    fig = px.line(
        df.to_pandas(),
        x=x,
        y=y,
        markers=True,
        title=title,
        labels={x: x_label, "value": y_label, "variable": "Chỉ số"},
        color_discrete_sequence=THEME["chart_palette"],
        template=THEME["plotly_template"],
    )
    fig.update_layout(margin=dict(l=16, r=16, t=40, b=16), height=320, legend_title_text="")
    st.plotly_chart(fig, width="stretch")


def render_insight_cards(insights: list[dict[str, Any]]) -> None:
    for item in insights:
        sev = item.get("severity", "INFO")
        badge = "🟢" if sev == "INFO" else ("🟡" if sev == "WARNING" else "🔵")
        st.markdown(f"{badge} **{item['title']}** — {item['detail']}")


def df_to_excel_bytes(df: pl.DataFrame, sheet_name: str = "Export") -> bytes:
    """Convert a Polars DataFrame into an in-memory .xlsx file for filtered export."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name[:31]
    ws.append(df.columns)
    for row in df.iter_rows():
        ws.append([str(v) if isinstance(v, (dict, list)) else v for v in row])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
