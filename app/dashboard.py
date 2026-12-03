"""Commercial 4-Workspace Dashboard for Shopee Vietnam Market Research & Competitor Pricing."""

from __future__ import annotations

import importlib
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import plotly.express as px
import polars as pl
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app.components as _app_components

if not hasattr(_app_components, "df_to_excel_bytes"):
    _app_components = importlib.reload(_app_components)

from app.components import (
    df_to_excel_bytes,
    render_bar,
    render_kpi_row,
    render_line,
)
from app.theme import THEME, inject_saas_css
from src.analytics.queries import (
    get_available_categories,
    get_brand_landscape,
    get_campaign_calendar,
    get_exceptions,
    get_freshness_summary,
    get_integrity_reconciliation,
    get_master_products,
    get_official_categories_by_parent,
    get_product_price_history,
    get_run_history,
    get_schedule_job_states,
    get_tracked_history_products,
)
from src.autonomous.campaign import CAMPAIGN_TYPES, get_active_campaign_context
from src.autonomous.runner import run_autonomous_mode
from src.collectors.shopee_category_guide import fetch_official_shopee_categories
from src.config import ADDLIVETAG_API_KEY, DB_PATH, EXCEL_PATH, PUBLIC_READONLY_MODE, ResearchConfig
from src.db.repository import MarketRepository
from src.excel_io.workbook import export_workbook_from_db, import_workbook_to_db
from src.intelligence.adaptive_discovery import generate_initial_keywords
from src.intelligence.canonical import enrich_urls_via_addlivetag
from src.intelligence.product_intel import enrich_product_intelligence
from src.intelligence.shop_benchmark import (
    compute_shop_benchmarks,
    discover_competitors_for_unmatched,
    get_competitor_pairs_for_product,
    parse_shop_input,
    resolve_shop_identity,
)
from src.pipeline import run_pipeline

st.set_page_config(page_title=THEME["app_title"], layout=THEME["layout"])
inject_saas_css()

VN_TZ = timezone(timedelta(hours=7))

NAV_ITEMS = {
    "🔍 Market Research": "Market Research",
    "⚔️ Competitor Benchmark": "Competitor Benchmark",
    "📈 Price Tracking": "Price Tracking",
    "⚙️ Settings": "Settings",
}
NAV_KEYS = list(NAV_ITEMS.keys())

DEPTH_PRESETS = {
    "20 sản phẩm": 20,
    "40 sản phẩm": 40,
    "100 sản phẩm": 100,
}


def _fmt_vn_time(raw: object) -> str:
    if raw is None:
        return "—"
    s = str(raw).strip()
    if not s or s.lower() in ("none", "nat", "nan"):
        return "—"
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s[:26], fmt)
            if fmt == "%Y-%m-%d":
                return dt.strftime("%d/%m/%Y 00:00")
            return dt.strftime("%d/%m/%Y %H:%M")
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(VN_TZ)
        return dt.strftime("%d/%m/%Y %H:%M")
    except Exception:
        return s[:16]


def _fmt_pack(val: object, unit: object) -> str:
    if val is None or str(val).strip() in ("", "None", "nan"):
        return "—"
    try:
        num = float(val)
        v = str(int(num)) if num.is_integer() else str(num)
    except Exception:
        v = str(val)
    return f"{v} {unit or ''}".strip()


def _fmt_vnd(val: object) -> str:
    if val is None:
        return "—"
    try:
        return f"{float(val):,.0f} ₫"
    except Exception:
        return "—"


def _derive_keywords_from_shop(shop_input: str, resolved_name: str = "") -> list[str]:
    raw = resolved_name or parse_shop_input(shop_input).get("value", "")
    tokens = [
        t
        for t in re.split(r"[\s_\-\.\&/]+", raw)
        if len(t) >= 3 and t.lower() not in {"vn", "viet", "nam", "việt", "official", "store", "shop", "https", "shopee"}
    ]
    return [" ".join(tokens[:3])] if tokens else []


def _switch_workspace(target_nav_key: str, shop_input: str | None = None, product_key: str | None = None, competitor_key: str | None = None) -> None:
    st.session_state["pending_nav"] = target_nav_key
    if shop_input is not None:
        st.session_state["ctx_shop_input"] = shop_input
    if product_key is not None:
        st.session_state["ctx_product_key"] = product_key
    if competitor_key is not None:
        st.session_state["ctx_competitor_key"] = competitor_key
    st.rerun()


def main() -> None:
    if not str(DB_PATH).startswith("md:") and not Path(DB_PATH).exists():
        run_pipeline(mode="seed", sync_excel=True)

    if "pending_nav" in st.session_state:
        st.session_state["nav_choice"] = st.session_state.pop("pending_nav")
    if "nav_choice" not in st.session_state or st.session_state["nav_choice"] not in NAV_KEYS:
        st.session_state["nav_choice"] = NAV_KEYS[0]
    if "ctx_shop_input" not in st.session_state:
        st.session_state["ctx_shop_input"] = "959222388"

    with MarketRepository(DB_PATH) as repo:
        categories = get_available_categories(repo)

        with st.sidebar:
            st.markdown("### Market Intelligence")
            st.caption("Shopee Vietnam • Commercial")
            nav_choice = st.radio("Workspace", NAV_KEYS, key="nav_choice", label_visibility="collapsed")
            workspace = NAV_ITEMS[nav_choice]

            st.markdown("---")
            st.markdown("**Phạm vi dữ liệu / Scope**")
            default_cat_idx = categories.index("All") if "All" in categories else 0
            selected_cat = st.selectbox("Danh mục / Category", categories, index=default_cat_idx)
            df_all = get_master_products(repo, category_filter="All")
            df_scope = df_all if selected_cat == "All" else df_all.filter(pl.col("category_name") == selected_cat)

        st.title(workspace)

        # ==============================================================
        # 1. MARKET RESEARCH (3 SEARCH MODES + CONNECTED ACTIONS)
        # ==============================================================
        if workspace == "Market Research":
            search_mode = st.radio(
                "Chế độ tìm kiếm / Search Mode",
                ["By Shop", "By Category", "By Keyword"],
                horizontal=True,
            )

            shop_in = ""
            kw_in = ""
            cat_id_sel, cat_name_sel, subcat_sel = "100631", "Pet Health", ""
            auto_kw_list: list[str] = []

            if search_mode == "By Category":
                l1_df = get_official_categories_by_parent(repo, level=1)
                if not l1_df.is_empty():
                    c_l1, c_l2, c_lim = st.columns([2, 2, 1])
                    l1_opts = {str(r["category_name"]): r for r in l1_df.iter_rows(named=True)}
                    l1_keys = list(l1_opts.keys())
                    def_l1 = l1_keys.index("Chăm sóc thú cưng") if "Chăm sóc thú cưng" in l1_keys else 0
                    sel_l1 = c_l1.selectbox("Ngành hàng / Category", l1_keys, index=def_l1)
                    r1 = l1_opts[sel_l1]
                    cat_id_sel, cat_name_sel = str(r1["category_id"]), str(r1["category_name"])

                    l2_df = get_official_categories_by_parent(repo, level=2, parent_id=r1["category_id"])
                    if not l2_df.is_empty():
                        l2_opts = {str(r["category_name"]): r for r in l2_df.iter_rows(named=True)}
                        sel_l2 = c_l2.selectbox("Nhóm hàng / Subcategory", ["(Tất cả / All)"] + list(l2_opts.keys()))
                        if sel_l2 != "(Tất cả / All)":
                            r2 = l2_opts[sel_l2]
                            subcat_sel = str(r2["category_name"])
                            auto_kw_list = generate_initial_keywords(cat_name_sel, r2.get("path_names", ""), subcat_sel)
                    if not auto_kw_list:
                        auto_kw_list = generate_initial_keywords(cat_name_sel, r1.get("path_names", ""), cat_name_sel)
                    depth_label = c_lim.selectbox("Giới hạn / Limit", list(DEPTH_PRESETS.keys()), index=0)
                else:
                    c_cat, c_lim = st.columns([3, 1])
                    cat_name_sel = c_cat.text_input("Ngành hàng / Category", value="Pet Health")
                    depth_label = c_lim.selectbox("Giới hạn / Limit", list(DEPTH_PRESETS.keys()), index=0)
                    auto_kw_list = [cat_name_sel]
            elif search_mode == "By Shop":
                c_s, c_lim = st.columns([3, 1])
                shop_in = c_s.text_input(
                    "Shop URL / Username / Shop ID",
                    placeholder="VD: https://shopee.vn/nexgard_frontline_vn hoặc 959222388",
                )
                depth_label = c_lim.selectbox("Giới hạn / Limit", list(DEPTH_PRESETS.keys()), index=0)
            else:
                c_k, c_lim = st.columns([3, 1])
                kw_in = c_k.text_input(
                    "Từ khóa sản phẩm / Product Keywords",
                    placeholder="VD: NexGard, Frontline, Heartgard",
                )
                depth_label = c_lim.selectbox("Giới hạn / Limit", list(DEPTH_PRESETS.keys()), index=0)

            if st.button("Tìm kiếm & Thu thập / Search", type="primary"):
                kw_list: list[str] = []
                shop_str = shop_in.strip()
                resolved_shop: dict = {}
                warnings_list: list[str] = []

                if search_mode == "By Shop" and not shop_str:
                    st.error("Vui lòng nhập Shop URL, Username hoặc Shop ID.")
                elif search_mode == "By Keyword" and not kw_in.strip():
                    st.error("Vui lòng nhập từ khóa sản phẩm.")
                else:
                    with st.spinner("Đang tìm kiếm và thu thập dữ liệu qua Addlivetag API..."):
                        if search_mode == "By Shop":
                            resolved_shop = resolve_shop_identity(repo, shop_str, allow_live_probe=True)
                            if resolved_shop.get("resolved"):
                                warnings_list.append(
                                    f"Đã nhận diện Shop: **{resolved_shop['shop_name']}**. Lưu ý: Addlivetag API chỉ trả về sản phẩm theo từ khóa, không hỗ trợ tải toàn bộ danh mục gian hàng."
                                )
                            else:
                                warnings_list.append(
                                    f"Chưa tìm thấy Shop '{shop_str}' qua API tìm kiếm công khai. Đang tìm các sản phẩm liên quan theo từ khóa."
                                )
                            kw_list = _derive_keywords_from_shop(shop_str, resolved_shop.get("shop_name", ""))
                        elif search_mode == "By Category":
                            kw_list = auto_kw_list or [subcat_sel or cat_name_sel]
                        else:
                            kw_list = [k.strip() for k in kw_in.split(",") if k.strip()]

                        try:
                            # Enforce server-side cooldown & cap in public deployment mode
                            if PUBLIC_READONLY_MODE:
                                import time as _time
                                last_ts = st.session_state.get("_last_public_api_ts", 0.0)
                                if _time.time() - last_ts < 60.0:
                                    raise RuntimeError("Public rate limit: please wait 60s between live API searches (showing cached DB results).")
                                st.session_state["_last_public_api_ts"] = _time.time()
                            req_limit = min(DEPTH_PRESETS[depth_label], 20) if PUBLIC_READONLY_MODE else DEPTH_PRESETS[depth_label]
                            before_keys = set(
                                repo.query_df("SELECT product_key FROM product_master")["product_key"].to_list()
                            )
                            cfg = ResearchConfig(
                                config_id="interactive_search",
                                platform="shopee_vn",
                                category_id=cat_id_sel,
                                category_name=subcat_sel or cat_name_sel,
                                subcategory_name=subcat_sel,
                                seed_keywords=kw_list,
                                max_items=req_limit,
                            )
                            run_res = run_pipeline(config=cfg, mode="auto", sync_excel=False, repo=repo)
                            after_keys = set(
                                repo.query_df("SELECT product_key FROM product_master")["product_key"].to_list()
                            )
                            newly_discovered = len(after_keys - before_keys)
                            st.session_state["last_search_meta"] = {
                                "search_mode": search_mode,
                                "shop_str": shop_str,
                                "resolved_shop": resolved_shop,
                                "kw_list": kw_list,
                                "cat_name": subcat_sel or cat_name_sel,
                                "run_res": run_res,
                                "newly_discovered": newly_discovered,
                                "warnings": warnings_list,
                                "error": "",
                            }
                        except Exception as exc:
                            st.session_state["last_search_meta"] = {
                                "search_mode": search_mode,
                                "shop_str": shop_str,
                                "resolved_shop": resolved_shop,
                                "kw_list": kw_list,
                                "cat_name": subcat_sel or cat_name_sel,
                                "run_res": {},
                                "newly_discovered": 0,
                                "warnings": warnings_list,
                                "error": str(exc),
                            }

            meta = st.session_state.get("last_search_meta")
            if meta:
                if meta.get("error"):
                    st.error(f"Lỗi thu thập dữ liệu: {meta['error']}")
                else:
                    for w in meta.get("warnings", []):
                        st.info(w)

                    run_res = meta.get("run_res") or {}
                    api_returned = int(run_res.get("items_discovered", 0))
                    newly_disc = int(meta.get("newly_discovered", 0))
                    updated_cnt = max(int(run_res.get("products_upserted", 0)) - newly_disc, 0)

                    fresh_all = get_master_products(repo, category_filter="All")
                    res_df = fresh_all
                    resolved_shop = meta.get("resolved_shop") or {}
                    kw_list = meta.get("kw_list") or []

                    if meta.get("search_mode") == "By Shop" and resolved_shop.get("resolved"):
                        sid = str(resolved_shop["shop_id"])
                        shop_df = fresh_all.filter(pl.col("shop_id") == sid)
                        if not shop_df.is_empty():
                            res_df = shop_df
                        elif kw_list:
                            pat = "|".join(re.escape(k.lower()) for k in kw_list)
                            res_df = fresh_all.filter(pl.col("product_name").str.to_lowercase().str.contains(pat))
                    elif meta.get("search_mode") == "By Category":
                        cat_target = meta.get("cat_name", "")
                        cat_df = fresh_all.filter(
                            (pl.col("category_name") == cat_target)
                            | (pl.col("subcategory") == cat_target)
                        )
                        if not cat_df.is_empty():
                            res_df = cat_df
                        elif kw_list:
                            pat = "|".join(re.escape(k.lower()) for k in kw_list)
                            res_df = fresh_all.filter(pl.col("product_name").str.to_lowercase().str.contains(pat))
                    elif kw_list:
                        pat = "|".join(re.escape(k.lower()) for k in kw_list)
                        res_df = fresh_all.filter(pl.col("product_name").str.to_lowercase().str.contains(pat))

                    render_kpi_row([
                        ("API Records Returned", f"{api_returned:,}"),
                        ("Newly Discovered", f"{newly_disc:,}"),
                        ("Updated Listings", f"{updated_cnt:,}"),
                        ("Displayed Results", f"{res_df.height:,}"),
                    ])

                    if res_df.is_empty():
                        st.warning("Không tìm thấy sản phẩm phù hợp.")
                    else:
                        disp = res_df.with_columns([
                            pl.struct(["pack_size_value", "pack_size_unit"])
                            .map_elements(lambda r: _fmt_pack(r["pack_size_value"], r["pack_size_unit"]), return_dtype=pl.Utf8)
                            .alias("pack_size"),
                            pl.col("freshness_at")
                            .map_elements(_fmt_vn_time, return_dtype=pl.Utf8)
                            .alias("updated_vn"),
                            pl.col("brand").fill_null("—").alias("brand_disp"),
                            pl.col("shop_name").fill_null("—").alias("shop_disp"),
                        ]).select([
                            "image_url",
                            "product_name",
                            "brand_disp",
                            "shop_disp",
                            "listing_price",
                            "pack_size",
                            "updated_vn",
                            "product_link",
                        ]).head(200)

                        st.dataframe(
                            disp.to_pandas(),
                            width="stretch",
                            hide_index=True,
                            column_config={
                                "image_url": st.column_config.ImageColumn("Image", width="small"),
                                "product_name": st.column_config.TextColumn("Product", width="large"),
                                "brand_disp": st.column_config.TextColumn("Brand"),
                                "shop_disp": st.column_config.TextColumn("Shop"),
                                "listing_price": st.column_config.NumberColumn("Selling Price", format="%,.0f ₫"),
                                "pack_size": st.column_config.TextColumn("Pack Size"),
                                "updated_vn": st.column_config.TextColumn("Last Updated"),
                                "product_link": st.column_config.LinkColumn("URL", display_text="Open"),
                            },
                        )

                        # Connected Workflow Actions
                        st.markdown("---")
                        prod_choices = {
                            f"{r['product_name'][:65]} — {r.get('shop_name') or 'Shop'} ({_fmt_vnd(r.get('listing_price'))})": r
                            for r in res_df.head(100).iter_rows(named=True)
                        }
                        c_sel, c_b1, c_b2, c_exp = st.columns([3, 1.2, 1.2, 1.2])
                        chosen_lbl = c_sel.selectbox("Chọn sản phẩm thao tác / Select Product", list(prod_choices.keys()), label_visibility="collapsed")
                        chosen_row = prod_choices[chosen_lbl]
                        if c_b1.button("Benchmark Product →", width="stretch"):
                            _switch_workspace(
                                "⚔️ Competitor Benchmark",
                                shop_input=str(chosen_row.get("shop_id") or "959222388"),
                                product_key=str(chosen_row["product_key"]),
                            )
                        if c_b2.button("Track Price →", width="stretch"):
                            _switch_workspace(
                                "📈 Price Tracking",
                                product_key=str(chosen_row["product_key"]),
                            )
                        c_exp.download_button(
                            "Export Excel (.xlsx)",
                            data=df_to_excel_bytes(disp.drop("image_url"), "SearchResults"),
                            file_name="market_research_results.xlsx",
                            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            width="stretch",
                        )

        # ==============================================================
        # 2. COMPETITOR BENCHMARK (DEDUPED CHART + DISCOVERY + MAPPING)
        # ==============================================================
        elif workspace == "Competitor Benchmark":
            c1, c2 = st.columns([2, 1])
            shop_in = c1.text_input(
                "Target Shop (ID / URL / Username)",
                value=st.session_state.get("ctx_shop_input", "959222388"),
            )
            st.session_state["ctx_shop_input"] = shop_in
            match_mode = c2.selectbox(
                "Chế độ so sánh / Matching Mode",
                ["Exact Product Match", "Alternative Product Benchmark"],
            )

            resolved = resolve_shop_identity(repo, shop_in, allow_live_probe=True)
            if not resolved.get("resolved"):
                st.warning(resolved.get("reason", "Không tìm thấy Target Shop."))
            else:
                sid = resolved["shop_id"]
                st.markdown(f"**Target Shop:** {resolved['shop_name']} (`{sid}`)")

                bench_df, b_sum, cand_df = compute_shop_benchmarks(
                    df_all,
                    target_shop_id=sid,
                    matching_mode=match_mode,
                )

                render_kpi_row([
                    ("Target SKUs", f"{b_sum['total_target_products']:,}"),
                    ("Exact Matches", f"{b_sum['matched_products']:,} ({b_sum['matching_coverage_pct']}%)"),
                    ("Alternative Candidates", f"{b_sum.get('fuzzy_candidates_count', 0):,}"),
                    ("Mode", "Exact" if match_mode == "Exact Product Match" else "Alternative"),
                ])

                if bench_df.is_empty():
                    st.info("Chưa có sản phẩm cho Shop này.")
                else:
                    meta_cols = (
                        df_all.filter(pl.col("shop_id") == sid)
                        .select(["product_key", "image_url", "pack_size_value", "pack_size_unit", "product_link"])
                        .unique(subset=["product_key"])
                    )
                    view_b = bench_df.join(meta_cols, on="product_key", how="left").with_columns([
                        pl.struct(["pack_size_value", "pack_size_unit"])
                        .map_elements(lambda r: _fmt_pack(r["pack_size_value"], r["pack_size_unit"]), return_dtype=pl.Utf8)
                        .alias("pack_size"),
                        pl.col("freshness_at")
                        .map_elements(_fmt_vn_time, return_dtype=pl.Utf8)
                        .alias("updated_vn"),
                    ])

                    only_matched = st.checkbox("Chỉ hiển thị sản phẩm đã khớp đối thủ / Show Matched Only", value=False)
                    table_src = view_b.filter(pl.col("comp_seller_count") > 0) if only_matched else view_b

                    main_cols = table_src.select([
                        "image_url",
                        "product_name",
                        "target_price",
                        "comp_shop_name",
                        "comp_selling_price",
                        "price_gap_pct",
                    ])
                    st.dataframe(
                        main_cols.to_pandas(),
                        width="stretch",
                        hide_index=True,
                        column_config={
                            "image_url": st.column_config.ImageColumn("Image", width="small"),
                            "product_name": st.column_config.TextColumn("Product", width="large"),
                            "target_price": st.column_config.NumberColumn("Our Selling Price", format="%,.0f ₫"),
                            "comp_shop_name": st.column_config.TextColumn("Competitor Shop"),
                            "comp_selling_price": st.column_config.NumberColumn("Competitor Selling Price", format="%,.0f ₫"),
                            "price_gap_pct": st.column_config.NumberColumn("Price Gap %", format="%+.1f%%"),
                        },
                    )

                    export_df = table_src.select([
                        "product_name",
                        "pack_size",
                        "target_price",
                        "comp_shop_name",
                        "comp_product_name",
                        "comp_selling_price",
                        "price_gap_vnd",
                        "price_gap_pct",
                        "price_index",
                        "updated_vn",
                        "product_link",
                        "comp_product_link",
                    ])
                    st.download_button(
                        "Export Benchmark (.xlsx)",
                        data=df_to_excel_bytes(export_df, "Benchmark"),
                        file_name=f"benchmark_{sid}.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )

                    # Product Details + Non-Stacking Chart + Actions
                    st.markdown("---")
                    st.subheader("Chi tiết sản phẩm & So sánh đối thủ / Product Details")

                    sorted_b = view_b.sort("comp_seller_count", descending=True)
                    prod_labels = {
                        f"{'✅ ' if r['comp_seller_count'] > 0 else '⚪ '}{r['product_name'][:75]}": r["product_key"]
                        for r in sorted_b.iter_rows(named=True)
                    }
                    label_keys = list(prod_labels.keys())
                    ctx_pk = st.session_state.get("ctx_product_key")
                    def_idx = next((i for i, lbl in enumerate(label_keys) if prod_labels[lbl] == ctx_pk), 0)
                    sel_label = st.selectbox("Chọn sản phẩm / Select Product", label_keys, index=def_idx)
                    sel_pk = prod_labels[sel_label]
                    st.session_state["ctx_product_key"] = sel_pk

                    sel_row = view_b.filter(pl.col("product_key") == sel_pk).row(0, named=True)
                    pairs_df = get_competitor_pairs_for_product(df_all, sel_pk, sid, matching_mode=match_mode)

                    d1, d2, d3, d4, d5 = st.columns(5)
                    d1.metric("Pack Size", sel_row["pack_size"])
                    d2.metric("Our Price", _fmt_vnd(sel_row["target_price"]))
                    d3.metric(
                        "Price Gap VND",
                        f"{sel_row['price_gap_vnd']:+,.0f} ₫" if sel_row["price_gap_vnd"] is not None else "No Verified Match",
                    )
                    d4.metric("Price Index", f"{sel_row['price_index']:.1f}" if sel_row["price_index"] is not None else "—")
                    d5.metric("Last Updated", sel_row["updated_vn"])

                    u_col1, u_col2, u_col3 = st.columns([2, 2, 1])
                    u_col1.markdown(
                        f"**Our Product URL:** [{sel_row['product_name'][:42]}...]({sel_row['product_link']})"
                        if sel_row.get("product_link") else "**Our Product URL:** —"
                    )
                    if not pairs_df.is_empty():
                        top_c = pairs_df.row(0, named=True)
                        u_col2.markdown(
                            f"**Competitor URL:** [{top_c['shop_name']}]({top_c['product_link']})"
                            if top_c.get("product_link") else "**Competitor URL:** —"
                        )
                        if u_col3.button("Track Price →", width="stretch"):
                            _switch_workspace("📈 Price Tracking", product_key=sel_pk, competitor_key=str(top_c["product_key"]))
                    else:
                        u_col2.info("No Verified Match — Chưa có đối thủ khớp chuẩn.")
                        if u_col3.button("Track Price →", width="stretch"):
                            _switch_workspace("📈 Price Tracking", product_key=sel_pk)

                    if not pairs_df.is_empty():
                        # Deduplicate by seller using LOWEST verified comparable price (NEVER stack prices!)
                        seller_best = (
                            pairs_df.group_by("shop_name")
                            .agg(pl.col("listing_price").min().alias("lowest_price"))
                            .sort("lowest_price")
                        )
                        chart_rows = [{
                            "Người bán": f"Our Shop ({resolved['shop_name'][:18]})",
                            "Giá bán (VND)": float(sel_row["target_price"]),
                        }]
                        for sr in seller_best.iter_rows(named=True):
                            chart_rows.append({
                                "Người bán": str(sr["shop_name"] or "Competitor")[:24],
                                "Giá bán (VND)": float(sr["lowest_price"]),
                            })
                        fig = px.bar(
                            pl.DataFrame(chart_rows).to_pandas(),
                            x="Người bán",
                            y="Giá bán (VND)",
                            color="Người bán",
                            barmode="group",
                            title="So sánh giá bán thấp nhất theo Shop / Lowest Verified Price per Seller",
                            color_discrete_sequence=THEME["chart_palette"],
                            template=THEME["plotly_template"],
                        )
                        fig.update_layout(margin=dict(l=16, r=16, t=40, b=16), height=300, showlegend=False)
                        fig.update_yaxes(tickformat=",.0f")
                        st.plotly_chart(fig, width="stretch")

                        pairs_disp = pairs_df.with_columns(
                            pl.col("freshness_at").map_elements(_fmt_vn_time, return_dtype=pl.Utf8).alias("updated_vn")
                        ).select(["shop_name", "product_name", "listing_price", "price_gap_vnd", "price_gap_pct", "updated_vn", "product_link"])
                        st.dataframe(
                            pairs_disp.to_pandas(),
                            width="stretch",
                            hide_index=True,
                            column_config={
                                "shop_name": st.column_config.TextColumn("Competitor Shop"),
                                "product_name": st.column_config.TextColumn("Competitor Product", width="large"),
                                "listing_price": st.column_config.NumberColumn("Competitor Price", format="%,.0f ₫"),
                                "price_gap_vnd": st.column_config.NumberColumn("Price Gap VND", format="%+,.0f ₫"),
                                "price_gap_pct": st.column_config.NumberColumn("Price Gap %", format="%+.1f%%"),
                                "updated_vn": st.column_config.TextColumn("Last Updated"),
                                "product_link": st.column_config.LinkColumn("URL", display_text="Open"),
                            },
                        )

                    # Discovery + Manual URL Mapping Actions
                    if PUBLIC_READONLY_MODE:
                        st.info("Chế độ xem công khai / Public View: Chỉnh sửa mapping và thu thập hàng loạt được khóa để bảo vệ dữ liệu.")
                    else:
                        act_l, act_r = st.columns(2)
                        with act_l:
                            if st.button("Tìm đối thủ qua API / Discover Competitors"):
                                target_sub = df_all.filter(pl.col("product_key") == sel_pk)
                                with st.spinner("Đang tìm đối thủ qua Addlivetag API..."):
                                    disc_res = discover_competitors_for_unmatched(repo, target_sub, target_shop_id=sid, max_queries=3, per_query_limit=25)
                                st.success(f"Đã chạy {disc_res['queries_run']} truy vấn, phát hiện {disc_res['new_competitors_discovered']} sản phẩm đối thủ.")
                                st.rerun()

                        with act_r:
                            with st.form("manual_comp_url_form"):
                                comp_url_in = st.text_input("Gán link đối thủ / Map Competitor Product URL", placeholder="https://shopee.vn/...-i.123456.789012")
                                if st.form_submit_button("Save Competitor Mapping"):
                                    if not comp_url_in.strip():
                                        st.error("Vui lòng nhập Shopee Product URL của đối thủ.")
                                    else:
                                        with st.spinner("Đang lấy thông tin sản phẩm đối thủ..."):
                                            url_df = enrich_urls_via_addlivetag(comp_url_in.strip(), category_name="Pet Health")
                                        if url_df.is_empty():
                                            st.error("Không thể lấy dữ liệu từ URL này qua Addlivetag API.")
                                        else:
                                            cfg_use = repo.get_active_research_config("NEXGARD_FRONTLINE_VN") or ResearchConfig()
                                            enriched_comp = enrich_product_intelligence(url_df, cfg_use)
                                            repo.upsert_sellers(enriched_comp)
                                            repo.upsert_products(enriched_comp)
                                            repo.upsert_variants(enriched_comp)
                                            comp_pk = str(enriched_comp.item(0, "product_key"))
                                            group_key = str(sel_row.get("canonical_product_id") or f"manual_pair:{sel_pk}")
                                            t_src = df_all.filter(pl.col("product_key") == sel_pk).row(0, named=True)
                                            maps = [
                                                {"mapping_type": "manual_correction", "platform": "shopee_vn", "target_key": sel_pk, "field_name": "canonical_product_id", "override_value": group_key, "notes": "Manual competitor link"},
                                                {"mapping_type": "manual_correction", "platform": "shopee_vn", "target_key": comp_pk, "field_name": "canonical_product_id", "override_value": group_key, "notes": f"Mapped to {sel_pk}"},
                                            ]
                                            if t_src.get("pack_size_value") is None:
                                                maps.append({"mapping_type": "manual_correction", "platform": "shopee_vn", "target_key": sel_pk, "field_name": "pack_size_value", "override_value": "1"})
                                            if not t_src.get("target_animal"):
                                                maps.append({"mapping_type": "manual_correction", "platform": "shopee_vn", "target_key": sel_pk, "field_name": "target_animal", "override_value": "Dog"})
                                            repo.apply_manual_mappings(maps)
                                            st.success("Đã lưu đối chiếu đối thủ vào DuckDB.")
                                            st.rerun()

                    if not cand_df.is_empty():
                        with st.expander(f"Sản phẩm tương tự chưa xác nhận / Alternative Candidates ({cand_df.height})", expanded=False):
                            st.dataframe(
                                cand_df.select(["target_product_name", "candidate_shop_name", "candidate_product_name", "candidate_price", "title_similarity"]).head(30).to_pandas(),
                                width="stretch",
                                hide_index=True,
                                column_config={
                                    "target_product_name": st.column_config.TextColumn("Our Product"),
                                    "candidate_shop_name": st.column_config.TextColumn("Candidate Shop"),
                                    "candidate_product_name": st.column_config.TextColumn("Candidate Product"),
                                    "candidate_price": st.column_config.NumberColumn("Price", format="%,.0f ₫"),
                                    "title_similarity": st.column_config.NumberColumn("Similarity", format="%.2f"),
                                },
                            )

        # ==============================================================
        # 3. PRICE TRACKING (CONNECTED + CLEAN CHART + HONEST LABELS)
        # ==============================================================
        elif workspace == "Price Tracking":
            tracked = get_tracked_history_products(repo)
            if tracked.is_empty():
                st.info("Chưa có dữ liệu lịch sử giá / Price history unavailable.")
            else:
                prod_meta = df_all.select(["product_key", "product_name", "shop_name", "listing_price", "freshness_at"]).unique(subset=["product_key"])
                tracked_enriched = tracked.join(prod_meta.drop("product_name"), on="product_key", how="left")
                opts: dict[str, str] = {}
                ctx_pk = st.session_state.get("ctx_product_key")
                if ctx_pk and ctx_pk not in tracked_enriched["product_key"].to_list():
                    ctx_row = prod_meta.filter(pl.col("product_key") == ctx_pk)
                    if not ctx_row.is_empty():
                        cr = ctx_row.row(0, named=True)
                        opts[f"{cr['product_name'][:60]} — {cr.get('shop_name') or 'Shop'} (0 ngày)"] = ctx_pk
                for r in tracked_enriched.iter_rows(named=True):
                    opts[f"{r['product_name'][:60]} — {r.get('shop_name') or 'Shop'} ({r['pts']} ngày)"] = r["product_key"]
                opt_keys = list(opts.keys())
                def_p_idx = next((i for i, lbl in enumerate(opt_keys) if opts[lbl] == ctx_pk), 0)

                c_p, c_comp = st.columns(2)
                sel_lbl = c_p.selectbox("Sản phẩm / Product", opt_keys, index=def_p_idx)
                sel_pk = opts[sel_lbl]
                st.session_state["ctx_product_key"] = sel_pk

                comp_opts = {"(Không so sánh / None)": None}
                for r in tracked_enriched.filter(pl.col("product_key") != sel_pk).head(50).iter_rows(named=True):
                    comp_opts[f"{r['product_name'][:50]} — {r.get('shop_name') or 'Shop'}"] = r["product_key"]
                comp_keys = list(comp_opts.keys())
                ctx_ck = st.session_state.get("ctx_competitor_key")
                def_c_idx = next((i for i, lbl in enumerate(comp_keys) if comp_opts[lbl] == ctx_ck), 0)
                sel_comp_lbl = c_comp.selectbox("Đối thủ so sánh / Competitor", comp_keys, index=def_c_idx)
                comp_pk = comp_opts[sel_comp_lbl]

                ph_df = get_product_price_history(repo, sel_pk)
                if ph_df.is_empty():
                    st.info("Sản phẩm này chưa có dữ liệu lịch sử giá trong DuckDB.")
                else:
                    min_d = ph_df["obs_date"].min()
                    max_d = ph_df["obs_date"].max()
                    d_range = st.date_input("Khoảng thời gian / Date Range", value=(min_d, max_d), min_value=min_d, max_value=max_d)
                    if isinstance(d_range, tuple) and len(d_range) == 2:
                        ph_df = ph_df.filter((pl.col("obs_date") >= d_range[0]) & (pl.col("obs_date") <= d_range[1]))

                    if ph_df.is_empty():
                        st.info("Không có dữ liệu trong khoảng thời gian đã chọn.")
                    else:
                        ph_sorted = ph_df.sort("obs_date")
                        cur_row = prod_meta.filter(pl.col("product_key") == sel_pk)
                        obs_time_vn = _fmt_vn_time(cur_row.item(0, "freshness_at")) if not cur_row.is_empty() else "—"
                        latest_p = float(ph_sorted.item(-1, "price"))
                        first_p = float(ph_sorted.item(0, "price"))
                        low_p = float(ph_sorted["price"].min())
                        high_p = float(ph_sorted["price"].max())
                        chg_pct = ((latest_p - first_p) / first_p * 100.0) if first_p > 0 else 0.0

                        render_kpi_row([
                            ("Latest Reference Price (API)", f"{_fmt_vnd(latest_p)} ({obs_time_vn})"),
                            ("Lowest Price", _fmt_vnd(low_p)),
                            ("Highest Price", _fmt_vnd(high_p)),
                            ("Price Change", f"{chg_pct:+.1f}%"),
                        ])

                        chart_df = ph_sorted.select(["obs_date", "price", "original_price"]).rename({
                            "price": "Giá bán tham chiếu (VND)",
                            "original_price": "Giá gốc (VND)",
                        })
                        y_cols = ["Giá bán tham chiếu (VND)", "Giá gốc (VND)"]
                        if comp_pk:
                            c_ph = get_product_price_history(repo, comp_pk)
                            if not c_ph.is_empty():
                                c_ph = c_ph.select(["obs_date", "price"]).rename({"price": "Giá đối thủ (VND)"})
                                chart_df = chart_df.join(c_ph, on="obs_date", how="left")
                                y_cols.append("Giá đối thủ (VND)")
                            else:
                                st.info("Đối thủ được chọn chưa có lịch sử giá.")

                        render_line(chart_df, "obs_date", y_cols, "Lịch sử biến động giá / Price History", x_label="Ngày", y_label="Giá (VND)")

                        sel_item_id = sel_pk.split(":")[-1]
                        bau_cmp = repo.query_df(
                            "SELECT CASE WHEN campaign_id IS NULL THEN 'BAU' ELSE 'CAMPAIGN' END AS mode, "
                            "COUNT(*) AS pts, ROUND(AVG(listing_price), 0) AS avg_price "
                            "FROM intraday_price_observation WHERE product_id = ? GROUP BY mode",
                            [sel_item_id],
                        )
                        if not bau_cmp.is_empty() and bau_cmp.height >= 2:
                            st.subheader("BAU vs Campaign")
                            st.dataframe(bau_cmp.to_pandas(), width="stretch", hide_index=True)

        # ==============================================================
        # 4. SETTINGS (DATA, EXCEL, SCHEDULE, CAMPAIGN, DIAGNOSTICS)
        # ==============================================================
        elif workspace == "Settings":
            t_pm, t_ex, t_sch, t_camp, t_api = st.tabs([
                "Product Master & Brand",
                "Excel Import / Export",
                "Refresh Schedule",
                "Campaign Calendar",
                "API & Diagnostics",
            ])

            with t_pm:
                q = st.text_input("Tìm tên sản phẩm / Search product name")
                view = df_scope.filter(pl.col("product_name").str.to_lowercase().str.contains(q.lower())) if q else df_scope
                st.dataframe(
                    view.with_columns(
                        pl.col("freshness_at").map_elements(_fmt_vn_time, return_dtype=pl.Utf8).alias("updated_vn")
                    ).select([
                        "image_url", "product_name", "brand", "shop_name", "listing_price",
                        "pack_size_value", "pack_size_unit", "updated_vn", "product_link",
                    ]).head(300).to_pandas(),
                    width="stretch",
                    hide_index=True,
                    column_config={
                        "image_url": st.column_config.ImageColumn("Image", width="small"),
                        "listing_price": st.column_config.NumberColumn("Selling Price", format="%,.0f ₫"),
                        "updated_vn": st.column_config.TextColumn("Last Updated"),
                        "product_link": st.column_config.LinkColumn("URL", display_text="Open"),
                    },
                )
                st.subheader("Brand Summary")
                render_bar(get_brand_landscape(df_scope.filter(pl.col("brand") != "Unclassified")).head(12), "brand", "listings", "median_price", "Top Brands")

            with t_ex:
                if PUBLIC_READONLY_MODE:
                    st.info("Public View: Import Excel bị khóa; bạn vẫn có thể xem và tải báo cáo.")
                else:
                    b1, b2 = st.columns(2)
                    if b1.button("Import Manual Edits from Excel"):
                        st.success(f"Imported: {import_workbook_to_db(repo, EXCEL_PATH)}")
                    if b2.button("Export Master Workbook to Excel"):
                        st.success(f"Exported to {export_workbook_from_db(repo, EXCEL_PATH, import_existing_first=True)}")

            with t_sch:
                if PUBLIC_READONLY_MODE:
                    st.info("Public View: Chạy refresh thủ công bị khóa; lịch tự động chạy qua GitHub Actions / Admin.")
                elif st.button("Run Daily Price Refresh Now", type="primary"):
                    r_auto = run_autonomous_mode("daily_price_refresh", request_budget=2, max_items=100, repo=repo)
                    st.success(f"Completed: {r_auto['items_processed']} items refreshed in {r_auto['runtime_seconds']}s.")
                sched_df = get_schedule_job_states(repo)
                if not sched_df.is_empty():
                    st.dataframe(sched_df.to_pandas(), width="stretch", hide_index=True)
                else:
                    st.info("No scheduled runs logged yet.")

            with t_camp:
                ctx = get_active_campaign_context(repo)
                st.write(f"Operating Mode: **{ctx['operating_mode']}** (Asia/Ho_Chi_Minh)")
                if not PUBLIC_READONLY_MODE:
                    with st.form("camp_settings_form"):
                        c1, c2, c3 = st.columns(3)
                        c_id = c1.text_input("Campaign ID", value="camp_1212")
                        c_name = c2.text_input("Campaign Name", value="12.12 Campaign")
                        c_type = c3.selectbox("Type", CAMPAIGN_TYPES)
                        c4, c5, c6, c7 = st.columns(4)
                        c_start = c4.text_input("Start", value="2026-12-12 00:00:00")
                        c_end = c5.text_input("End", value="2026-12-12 23:59:59")
                        s_start = c6.text_input("Slot Start", value="12:00")
                        s_end = c7.text_input("Slot End", value="14:00")
                        if st.form_submit_button("Save Campaign"):
                            repo.upsert_campaign(c_id, c_name, c_type, c_start, c_end)
                            repo.upsert_time_slot(f"{c_id}_{s_start.replace(':', '')}", c_id, f"Slot {s_start}-{s_end}", s_start, s_end)
                            st.success("Campaign saved.")
                camp_df = get_campaign_calendar(repo)
                if not camp_df.is_empty():
                    st.dataframe(camp_df.to_pandas(), width="stretch", hide_index=True)

            with t_api:
                st.write(f"Addlivetag API Key Configured: **{'Yes' if bool(ADDLIVETAG_API_KEY) else 'No'}**")
                if not PUBLIC_READONLY_MODE and st.button("Sync Official Shopee Category Master"):
                    cats_df, cat_rep = fetch_official_shopee_categories()
                    up = repo.upsert_official_categories(cats_df)
                    repo.reconcile_official_vs_addlivetag()
                    st.success(f"Synced {up:,} official categories (depth {cat_rep['max_depth']}).")
                f_df = get_freshness_summary(repo)
                if not f_df.is_empty():
                    st.dataframe(f_df.to_pandas(), width="stretch", hide_index=True)
                ex_df = get_exceptions(repo, limit=100)
                if not ex_df.is_empty():
                    st.dataframe(ex_df.group_by(["rule_code", "severity", "status"]).len().sort("len", descending=True).to_pandas(), width="stretch", hide_index=True)
                with st.expander("Run History & Integrity", expanded=False):
                    st.dataframe(get_run_history(repo, limit=15).to_pandas(), width="stretch", hide_index=True)
                    st.json(get_integrity_reconciliation(repo))


if __name__ == "__main__":
    main()
