"""Centralized SaaS theme tokens and CSS styling for Ecommerce Market Intelligence."""

from __future__ import annotations

import streamlit as st

THEME = {
    "app_title": "Ecommerce Market Intelligence",
    "app_subtitle": "Category, Brand & Competitive Price Intelligence",
    "layout": "wide",
    "colors": {
        "navy": "#0F172A",
        "navy_hover": "#1E293B",
        "primary": "#2563EB",
        "canvas": "#F4F6F9",
        "card": "#FFFFFF",
        "border": "#E2E8F0",
        "text": "#0F172A",
        "muted": "#64748B",
        "success": "#16A34A",
        "warning": "#D97706",
        "danger": "#DC2626",
    },
    "chart_palette": ["#2563EB", "#0EA5E9", "#10B981", "#F59E0B", "#6366F1", "#EC4899"],
    "plotly_template": "plotly_white",
}


def inject_saas_css() -> None:
    """Apply light-mode SaaS styling: Navy sidebar, light grey canvas, white cards, compact typography."""
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');
        html, body, [class*="css"] {
            font-family: 'Inter', 'Segoe UI', -apple-system, BlinkMacSystemFont, sans-serif;
        }
        .stApp {
            background-color: #F4F6F9;
        }
        .block-container {
            padding-top: 1.25rem;
            padding-bottom: 1.5rem;
            max-width: 1440px;
        }
        /* Navy Sidebar */
        section[data-testid="stSidebar"] {
            background-color: #0F172A;
            border-right: 1px solid #1E293B;
        }
        section[data-testid="stSidebar"] * {
            color: #E2E8F0 !important;
        }
        section[data-testid="stSidebar"] .stRadio label {
            padding: 6px 10px;
            border-radius: 6px;
            font-weight: 500;
            font-size: 0.92rem;
        }
        section[data-testid="stSidebar"] .stRadio label:hover {
            background-color: #1E293B;
        }
        section[data-testid="stSidebar"] div[data-testid="stSelectbox"] [role="group"],
        section[data-testid="stSidebar"] div[data-testid="stSelectbox"] div[data-baseweb="select"] > div {
            background-color: #FFFFFF !important;
            border-color: #CBD5E1 !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stSelectbox"] [role="group"] *,
        section[data-testid="stSidebar"] div[data-testid="stSelectbox"] input[role="combobox"],
        section[data-testid="stSidebar"] div[data-testid="stSelectbox"] div[data-baseweb="select"] * {
            color: #0F172A !important;
            -webkit-text-fill-color: #0F172A !important;
        }
        section[data-testid="stSidebar"] div[data-testid="stSelectbox"] [role="group"] svg,
        section[data-testid="stSidebar"] div[data-testid="stSelectbox"] div[data-baseweb="select"] svg {
            fill: #334155 !important;
            color: #334155 !important;
        }
        /* White KPI Metric Cards */
        div[data-testid="stMetric"] {
            background-color: #FFFFFF;
            border: 1px solid #E2E8F0;
            border-radius: 10px;
            padding: 14px 16px;
            box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
        }
        div[data-testid="stMetric"] label {
            color: #64748B !important;
            font-size: 0.78rem !important;
            font-weight: 600 !important;
            text-transform: uppercase;
            letter-spacing: 0.03em;
        }
        div[data-testid="stMetric"] [data-testid="stMetricValue"] {
            color: #0F172A !important;
            font-size: 1.45rem !important;
            font-weight: 700 !important;
        }
        /* Compact Headings */
        h1 { font-size: 1.55rem !important; font-weight: 700 !important; margin-bottom: 0.2rem !important; color: #0F172A; }
        h2 { font-size: 1.2rem !important; font-weight: 600 !important; color: #0F172A; }
        h3 { font-size: 1.02rem !important; font-weight: 600 !important; color: #1E293B; }
        /* Clean Tabs */
        button[data-baseweb="tab"] {
            font-weight: 600;
            font-size: 0.9rem;
            padding: 8px 16px;
        }
        /* Hide Streamlit footer & deploy clutter */
        #MainMenu { visibility: hidden; }
        footer { visibility: hidden; }
        </style>
        """,
        unsafe_allow_html=True,
    )
