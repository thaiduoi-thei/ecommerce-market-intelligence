"""Market Intelligence V2 — Multi-Brand, Multi-Shop & Smart Benchmarking Dashboard."""

from __future__ import annotations

import importlib
import re
import sys
import time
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
    get_promotion_records,
    get_run_history,
    get_schedule_job_states,
    get_tracked_history_products,
)
from src.autonomous.campaign import CAMPAIGN_TYPES, get_active_campaign_context
from src.autonomous.runner import run_autonomous_mode
from src.collectors.shopee_category_guide import fetch_official_shopee_categories
from src.config import ADDLIVETAG_API_KEY, ADMIN_PASSWORD, DB_PATH, EXCEL_PATH, PUBLIC_READONLY_MODE, ResearchConfig
from src.db.repository import MarketRepository
from src.excel_io.workbook import export_workbook_from_db, import_workbook_to_db
from src.intelligence.adaptive_discovery import generate_initial_keywords
from src.intelligence.canonical import enrich_urls_via_addlivetag
from src.intelligence.product_intel import enrich_product_intelligence
from src.intelligence.shop_benchmark import (
    classify_seller_tier,
    compute_shop_benchmarks,
    discover_competitors_for_unmatched,
    discover_shop_products,
    get_competitor_pairs_for_product,
    get_relevant_competitors_for_product,
    parse_shop_input,
    resolve_shop_identity,
    suggest_generic_keywords,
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
    "Quick (20 items)": 20,
    "Standard (40 items)": 40,
    "Deep (100 items)": 100,
}


@st.cache_data(ttl=120, show_spinner=False)
def _load_cached_master(_db_str: str) -> pl.DataFrame:
    with MarketRepository(DB_PATH) as r:
        return get_master_products(r, category_filter="All")


@st.cache_data(ttl=120, show_spinner=False)
def _load_cached_categories(_db_str: str) -> list[str]:
    with MarketRepository(DB_PATH) as r:
        return get_available_categories(r)


@st.cache_data(ttl=120, show_spinner=False)
def _load_cached_tracked(_db_str: str) -> pl.DataFrame:
    with MarketRepository(DB_PATH) as r:
        return get_tracked_history_products(r)


def _is_write_allowed() -> bool:
    if not PUBLIC_READONLY_MODE:
        return True
    return bool(st.session_state.get("admin_unlocked", False))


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


def _switch_workspace(
    target_nav_key: str,
    shop_input: str | None = None,
    product_key: str | None = None,
    competitor_keys: list[str] | None = None,
) -> None:
    st.session_state["pending_nav"] = target_nav_key
    if shop_input is not None:
        st.session_state["ctx_shop_input"] = shop_input
    if product_key is not None:
        st.session_state["ctx_product_key"] = product_key
    if competitor_keys is not None:
        st.session_state["ctx_competitor_keys"] = competitor_keys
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

    db_key = str(DB_PATH)
    df_all = _load_cached_master(db_key)
    categories = _load_cached_categories(db_key)

    with MarketRepository(DB_PATH) as repo:
        with st.sidebar:
            st.markdown("### Market Intelligence")
            st.caption("Shopee Vietnam • V2")
            nav_choice = st.radio("Workspace", NAV_KEYS, key="nav_choice", label_visibility="collapsed")
            workspace = NAV_ITEMS[nav_choice]

            st.markdown("---")
            st.markdown("**Phạm vi / Scope**")
            default_cat_idx = categories.index("All") if "All" in categories else 0
            selected_cat = st.selectbox("Danh mục / Category", categories, index=default_cat_idx)
            df_scope = df_all if selected_cat == "All" else df_all.filter(pl.col("category_name") == selected_cat)

        st.title(workspace)

        # ==============================================================
        # 1. MARKET RESEARCH (MULTI-BRAND / MULTI-SHOP PROFILES + 3 SCOPES)
        # ==============================================================
        if workspace == "Market Research":
            saved_profiles = repo.list_research_configs()
            profile_map = {p.config_id: p for p in saved_profiles}
            profile_opts = list(profile_map.keys()) + ["+ New Profile"]
            def_prof = "BOEHRINGER_VN" if "BOEHRINGER_VN" in profile_opts else ("NEXGARD_FRONTLINE_VN" if "NEXGARD_FRONTLINE_VN" in profile_opts else 0)
            def_idx = profile_opts.index(def_prof) if isinstance(def_prof, str) else 0

            p_col1, p_col2 = st.columns([3, 1])
            sel_prof = p_col1.selectbox("Saved Research Profile", profile_opts, index=def_idx)
            active_cfg = ResearchConfig(config_id="NEW_BRAND_PROFILE") if sel_prof == "+ New Profile" else profile_map[sel_prof]
            st.session_state["active_profile_shops"] = active_cfg.specific_shop_ids

            with st.expander("Cấu hình Profile & Multi-Shop Input / Profile Setup", expanded=(sel_prof == "+ New Profile")):
                c1, c2, c3 = st.columns([1.5, 1.5, 1])
                prof_id_in = c1.text_input("Profile ID", value=active_cfg.config_id)
                brands_in = c2.text_input("Brand Name(s)", value=", ".join(active_cfg.reference_brands), placeholder="VD: Boehringer, NexGard, Frontline")
                platform_in = c3.selectbox("Platform", ["shopee_vn"], index=0)

                c4, c5 = st.columns(2)
                shops_text = c4.text_area(
                    "Shop IDs / URLs / Usernames (mỗi dòng 1 Shop)",
                    value="\n".join(active_cfg.specific_shop_ids),
                    height=95,
                    placeholder="959222388\n39373808",
                )
                kw_text = c5.text_input(
                    "Brand / Product Keywords (phân cách dấu phẩy)",
                    value=", ".join(active_cfg.seed_keywords),
                    placeholder="VD: Heartgard, NexGard",
                )
                auto_gen_kws = suggest_generic_keywords(
                    brand_names=[b.strip() for b in brands_in.split(",") if b.strip()],
                    category_name=active_cfg.category_name or "Pet Health",
                    limit=4,
                )
                gen_kw_text = c5.text_input(
                    "Generic Competitor Keywords (không chứa Brand, để tìm đối thủ cùng loại)",
                    value=", ".join(active_cfg.excluded_keywords) if False else ", ".join(auto_gen_kws),
                    placeholder="VD: nhỏ gáy thú cưng, viên nhai trị ve",
                )

                # Official Category Cascade
                l1_df = get_official_categories_by_parent(repo, level=1)
                cat_id_sel, cat_name_sel, subcat_sel = active_cfg.category_id or "100631", active_cfg.category_name or "Pet Health", active_cfg.subcategory_name or ""
                if not l1_df.is_empty():
                    cl1, cl2, cdep = st.columns([2, 2, 1])
                    l1_opts = {str(r["category_name"]): r for r in l1_df.iter_rows(named=True)}
                    sel_l1 = cl1.selectbox("Official Category (L1)", ["(Keep Profile)"] + list(l1_opts.keys()))
                    if sel_l1 != "(Keep Profile)":
                        r1 = l1_opts[sel_l1]
                        cat_id_sel, cat_name_sel = str(r1["category_id"]), str(r1["category_name"])
                        l2_df = get_official_categories_by_parent(repo, level=2, parent_id=r1["category_id"])
                        if not l2_df.is_empty():
                            l2_opts = {str(r["category_name"]): r for r in l2_df.iter_rows(named=True)}
                            sel_l2 = cl2.selectbox("Subcategory (L2)", ["(All)"] + list(l2_opts.keys()))
                            if sel_l2 != "(All)":
                                subcat_sel = str(l2_opts[sel_l2]["category_name"])
                    depth_label = cdep.selectbox("Research Depth", list(DEPTH_PRESETS.keys()), index=1)
                else:
                    depth_label = st.selectbox("Research Depth", list(DEPTH_PRESETS.keys()), index=1)

                sc1, sc2, sc3 = st.columns(3)
                scope_own = sc1.checkbox("1. Own Brand / Shop Tracking", value=True)
                scope_dist = sc2.checkbox("2. Distributor / Reseller Discovery", value=True)
                scope_comp = sc3.checkbox("3. Competitor Discovery", value=True)

                b_save, b_run = st.columns(2)
                shop_lines = [ln.strip() for ln in shops_text.splitlines() if ln.strip()]
                kw_list = [k.strip() for k in kw_text.split(",") if k.strip()]
                gen_kw_list = [k.strip() for k in gen_kw_text.split(",") if k.strip()]
                combined_kws = list(dict.fromkeys(
                    (kw_list if (scope_own or scope_dist) else [])
                    + (gen_kw_list if scope_comp else [])
                )) or kw_list or gen_kw_list

                if b_save.button("Save / Update Profile"):
                    if not _is_write_allowed():
                        st.warning("Public View: Mở khóa Admin trong Settings để lưu Profile.")
                    else:
                        new_cfg = ResearchConfig(
                            config_id=prof_id_in.strip() or "CUSTOM_PROFILE",
                            platform=platform_in,
                            category_id=cat_id_sel,
                            category_name=cat_name_sel,
                            subcategory_name=subcat_sel,
                            seed_keywords=kw_list,
                            reference_brands=[b.strip() for b in brands_in.split(",") if b.strip()],
                            specific_shop_ids=shop_lines,
                            max_items=DEPTH_PRESETS[depth_label],
                            category_rules=active_cfg.category_rules,
                        )
                        repo.upsert_research_config(new_cfg)
                        st.cache_data.clear()
                        st.success(f"Đã lưu Profile `{new_cfg.config_id}` ({len(shop_lines)} shops, {len(kw_list)} keywords).")
                        st.rerun()

                if b_run.button("Save & Run One-Click Research", type="primary"):
                    if not _is_write_allowed():
                        st.warning("Public View: Mở khóa Admin trong Settings để chạy Live Research.")
                    else:
                        with st.spinner("Đang lưu Profile, thu thập đa Shop, tìm nhà bán & đối thủ..."):
                            parsed_sids = [parse_shop_input(s).get("value", s) for s in shop_lines if parse_shop_input(s).get("value")]
                            cfg_run = ResearchConfig(
                                config_id=prof_id_in.strip() or "CUSTOM_PROFILE",
                                platform=platform_in,
                                category_id=cat_id_sel,
                                category_name=cat_name_sel,
                                subcategory_name=subcat_sel,
                                seed_keywords=combined_kws or [cat_name_sel],
                                reference_brands=[b.strip() for b in brands_in.split(",") if b.strip()],
                                specific_shop_ids=parsed_sids,
                                max_items=DEPTH_PRESETS[depth_label],
                                category_rules=active_cfg.category_rules,
                            )
                            repo.upsert_research_config(cfg_run)
                            shop_reports = []
                            for s_in in shop_lines:
                                sr = discover_shop_products(repo, s_in, keywords=combined_kws, category_name=cat_name_sel, max_items=DEPTH_PRESETS[depth_label])
                                shop_reports.append(sr)
                            run_res = run_pipeline(config=cfg_run, mode="auto", sync_excel=False, repo=repo)
                            st.session_state["active_profile_shops"] = parsed_sids
                            if parsed_sids:
                                st.session_state["ctx_shop_input"] = parsed_sids[0]
                            st.cache_data.clear()
                            st.session_state["last_v2_research"] = {
                                "shop_reports": shop_reports,
                                "run_res": run_res,
                                "kw_list": combined_kws,
                            }
                            st.rerun()

            # Quick Ad-hoc Search Bar (always usable on cached DB; live API when Admin/Local)
            st.markdown("---")
            q_col1, q_col2 = st.columns([3, 1])
            quick_kw = q_col1.text_input("Tìm nhanh trong danh mục / Quick Filter (Keywords or Shop ID)", placeholder="VD: Heartgard, NexGard, 267127101, 959222388")
            run_live_kw = q_col2.button("Search Live API", disabled=not _is_write_allowed())
            if run_live_kw and quick_kw.strip():
                with st.spinner("Đang thu thập từ Addlivetag API..."):
                    cfg_q = ResearchConfig(
                        config_id=active_cfg.config_id,
                        category_id=cat_id_sel,
                        category_name=cat_name_sel,
                        seed_keywords=[k.strip() for k in quick_kw.split(",") if k.strip()],
                        reference_brands=active_cfg.reference_brands,
                        max_items=20,
                        category_rules=active_cfg.category_rules,
                    )
                    run_res = run_pipeline(config=cfg_q, mode="auto", sync_excel=False, repo=repo)
                    st.cache_data.clear()
                    st.session_state["last_v2_research"] = {"shop_reports": [], "run_res": run_res, "kw_list": cfg_q.seed_keywords}
                    st.rerun()

            last_v2 = st.session_state.get("last_v2_research")
            if last_v2:
                rr = last_v2.get("run_res") or {}
                if rr:
                    render_kpi_row([
                        ("API Records", f"{rr.get('items_discovered', 0):,}"),
                        ("Products Upserted", f"{rr.get('products_upserted', 0):,}"),
                        ("Sellers Upserted", f"{rr.get('sellers_upserted', 0):,}"),
                        ("Mode", str(rr.get("mode", "auto")).upper()),
                    ])
                for sr in last_v2.get("shop_reports") or []:
                    if sr.get("coverage_limitation"):
                        st.warning(f"Shop `{sr['shop_id']}`: {sr['coverage_limitation']}")
                    else:
                        st.success(f"Shop `{sr['shop_id']}` ({sr['shop_name']}): {sr['verified_shop_listings']} listings verified.")

            # Filter view by active profile or quick search
            view_df = df_all
            if quick_kw.strip():
                q_low = quick_kw.strip().lower()
                view_df = view_df.filter(
                    pl.col("product_name").str.to_lowercase().str.contains(re.escape(q_low))
                    | (pl.col("shop_id") == quick_kw.strip())
                    | pl.col("brand").str.to_lowercase().str.contains(re.escape(q_low))
                )
            elif active_cfg.seed_keywords or active_cfg.specific_shop_ids:
                pats = [re.escape(k.lower()) for k in active_cfg.seed_keywords if k]
                cond = pl.col("shop_id").is_in(active_cfg.specific_shop_ids) if active_cfg.specific_shop_ids else pl.lit(False)
                if pats:
                    cond = cond | pl.col("product_name").str.to_lowercase().str.contains("|".join(pats))
                filtered_p = view_df.filter(cond)
                if not filtered_p.is_empty():
                    view_df = filtered_p

            # Classify into 3 scopes
            target_sids = set(active_cfg.specific_shop_ids)
            ref_brands_low = {b.lower() for b in active_cfg.reference_brands}
            view_enriched = view_df.with_columns([
                pl.struct(["seller_type", "shop_name"]).map_elements(
                    lambda r: classify_seller_tier(r["seller_type"], r["shop_name"]), return_dtype=pl.Utf8
                ).alias("seller_tier"),
                pl.struct(["pack_size_value", "pack_size_unit"]).map_elements(
                    lambda r: _fmt_pack(r["pack_size_value"], r["pack_size_unit"]), return_dtype=pl.Utf8
                ).alias("pack_size"),
                pl.col("freshness_at").map_elements(_fmt_vn_time, return_dtype=pl.Utf8).alias("updated_vn"),
            ])

            own_df = view_enriched.filter(pl.col("shop_id").is_in(list(target_sids))) if target_sids else pl.DataFrame()
            dist_df = view_enriched.filter(
                (~pl.col("shop_id").is_in(list(target_sids)))
                & (pl.col("brand").str.to_lowercase().is_in(list(ref_brands_low)) if ref_brands_low else pl.lit(True))
            )
            comp_df = view_enriched.filter(
                (~pl.col("shop_id").is_in(list(target_sids)))
                & (~pl.col("brand").str.to_lowercase().is_in(list(ref_brands_low)) if ref_brands_low else pl.lit(False))
            )

            t_own, t_dist, t_comp = st.tabs([
                f"Own Brand / Shops ({own_df.height})",
                f"Distributors & Resellers ({dist_df.height})",
                f"Competitors ({comp_df.height})",
            ])
            show_cols = ["image_url", "product_name", "brand", "shop_name", "seller_tier", "listing_price", "pack_size", "updated_vn", "product_link"]
            col_cfg = {
                "image_url": st.column_config.ImageColumn("Image", width="small"),
                "product_name": st.column_config.TextColumn("Product", width="large"),
                "seller_tier": st.column_config.TextColumn("Seller Tier"),
                "listing_price": st.column_config.NumberColumn("Reference Price", format="%,.0f ₫"),
                "pack_size": st.column_config.TextColumn("Pack Size"),
                "updated_vn": st.column_config.TextColumn("Last Updated"),
                "product_link": st.column_config.LinkColumn("URL", display_text="Open"),
            }
            with t_own:
                if own_df.is_empty():
                    st.info("Chưa có dữ liệu cho Shop mục tiêu trong bộ lọc hiện tại. Dùng tab Competitor Benchmark để Discover Shop Products.")
                else:
                    st.dataframe(own_df.select(show_cols).head(200).to_pandas(), width="stretch", hide_index=True, column_config=col_cfg)
            with t_dist:
                st.dataframe(dist_df.select(show_cols).head(200).to_pandas(), width="stretch", hide_index=True, column_config=col_cfg)
            with t_comp:
                st.dataframe(comp_df.select(show_cols).head(200).to_pandas(), width="stretch", hide_index=True, column_config=col_cfg)

            if not view_enriched.is_empty():
                st.markdown("---")
                prod_choices = {
                    f"{r['product_name'][:65]} — {r.get('shop_name') or 'Shop'} ({_fmt_vnd(r.get('listing_price'))})": r
                    for r in view_enriched.head(100).iter_rows(named=True)
                }
                c_sel, c_b1, c_b2, c_exp = st.columns([3, 1.2, 1.2, 1.2])
                chosen_lbl = c_sel.selectbox("Chọn sản phẩm / Select Product", list(prod_choices.keys()), label_visibility="collapsed")
                chosen_row = prod_choices[chosen_lbl]
                if c_b1.button("Benchmark →", width="stretch"):
                    _switch_workspace("⚔️ Competitor Benchmark", shop_input=str(chosen_row.get("shop_id") or "959222388"), product_key=str(chosen_row["product_key"]))
                if c_b2.button("Track Price →", width="stretch"):
                    _switch_workspace("📈 Price Tracking", product_key=str(chosen_row["product_key"]))
                c_exp.download_button(
                    "Export Excel",
                    data=df_to_excel_bytes(view_enriched.select(["product_name", "brand", "shop_name", "seller_tier", "listing_price", "pack_size", "updated_vn", "product_link"]).head(500), "Research"),
                    file_name="market_research_v2.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    width="stretch",
                )

            with st.expander("View Research History", expanded=False):
                st.dataframe(get_run_history(repo, limit=15).to_pandas(), width="stretch", hide_index=True)

        # ==============================================================
        # 2. COMPETITOR BENCHMARK (MULTI-SHOP + DISCOVER SHOP 267127101)
        # ==============================================================
        elif workspace == "Competitor Benchmark":
            prof_shops = st.session_state.get("active_profile_shops") or ["959222388"]
            c1, c2, c3 = st.columns([1.5, 2, 1.2])
            quick_shop = c1.selectbox("Profile Shops", ["(Custom Input)"] + prof_shops)
            default_shop_val = quick_shop if quick_shop != "(Custom Input)" else st.session_state.get("ctx_shop_input", "959222388")
            shop_in = c2.text_input("Target Shop (ID / URL / Username)", value=default_shop_val)
            st.session_state["ctx_shop_input"] = shop_in
            match_mode = c3.selectbox("Matching Mode", ["Exact Product Match", "Alternative Product Benchmark"])

            resolved = resolve_shop_identity(repo, shop_in, allow_live_probe=False)
            sid = str(resolved.get("shop_id") or parse_shop_input(shop_in).get("value") or "")
            bench_df, b_sum, cand_df = compute_shop_benchmarks(df_all, target_shop_id=sid, matching_mode=match_mode)

            st.markdown(f"**Target Shop:** {resolved.get('shop_name') or sid} (`{sid}`)")
            render_kpi_row([
                ("Target SKUs", f"{b_sum['total_target_products']:,}"),
                ("Exact Matches", f"{b_sum['matched_products']:,} ({b_sum['matching_coverage_pct']}%)"),
                ("Alternative Candidates", f"{b_sum.get('fuzzy_candidates_count', 0):,}"),
                ("Mode", "Exact" if match_mode == "Exact Product Match" else "Alternative"),
            ])

            if bench_df.is_empty():
                st.warning(
                    f"Shop `{sid}` hiện có 0 sản phẩm trong cơ sở dữ liệu (thiếu coverage, không đồng nghĩa Shop không bán hàng)."
                )
                d_col1, d_col2 = st.columns([1.5, 2.5])
                if d_col1.button("Discover / Fetch Shop Products", type="primary", disabled=not _is_write_allowed()):
                    with st.spinner(f"Đang thử thu thập sản phẩm cho Shop {sid} qua Addlivetag API..."):
                        d_res = discover_shop_products(repo, shop_in)
                        st.cache_data.clear()
                        st.session_state["last_shop_disc"] = d_res
                        st.rerun()
                if not _is_write_allowed():
                    d_col2.info("Public View: Mở khóa Admin trong Settings để chạy Live Discovery hoặc import Product URLs.")
                last_sd = st.session_state.get("last_shop_disc")
                if last_sd and last_sd.get("shop_id") == sid:
                    if last_sd.get("status") == "INVALID_SHOP":
                        st.error(last_sd.get("coverage_limitation") or "Shop ID / URL không hợp lệ.")
                    elif last_sd.get("coverage_limitation"):
                        st.info(last_sd["coverage_limitation"])
                    else:
                        st.success(f"Đã thu thập {last_sd['listings_collected']} sản phẩm ({last_sd['verified_shop_listings']} thuộc Shop {sid}).")

                if _is_write_allowed():
                    with st.form("import_shop_urls_fallback"):
                        urls_in = st.text_area("Fallback: Nhập Shopee Product URLs của Shop này (mỗi link 1 dòng)", placeholder="https://shopee.vn/product/267127101/...")
                        if st.form_submit_button("Fetch & Save Shop Products"):
                            if urls_in.strip():
                                with st.spinner("Đang enrich từ Addlivetag batch API..."):
                                    u_df = enrich_urls_via_addlivetag(urls_in.strip(), category_name="Pet Health")
                                if u_df.is_empty():
                                    st.error("Không lấy được dữ liệu từ các URL đã nhập.")
                                else:
                                    cfg_u = repo.get_active_research_config("BOEHRINGER_VN") or ResearchConfig()
                                    enr = enrich_product_intelligence(u_df, cfg_u)
                                    repo.run_write_with_retry(lambda: (repo.upsert_sellers(enr), repo.upsert_products(enr), repo.upsert_variants(enr)))
                                    st.cache_data.clear()
                                    st.success(f"Đã lưu {enr.height} sản phẩm vào Product Master.")
                                    st.rerun()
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
                    pl.col("freshness_at").map_elements(_fmt_vn_time, return_dtype=pl.Utf8).alias("updated_vn"),
                ])

                only_matched = st.checkbox("Chỉ hiển thị sản phẩm đã khớp đối thủ / Show Matched Only", value=False)
                table_src = view_b.filter(pl.col("comp_seller_count") > 0) if only_matched else view_b

                st.dataframe(
                    table_src.select(["image_url", "product_name", "target_price", "comp_shop_name", "comp_selling_price", "price_gap_pct"]).to_pandas(),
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
                    "product_name", "pack_size", "target_price", "comp_shop_name", "comp_product_name",
                    "comp_selling_price", "price_gap_vnd", "price_gap_pct", "price_index", "updated_vn", "product_link", "comp_product_link",
                ])
                st.download_button(
                    "Export Benchmark (.xlsx)",
                    data=df_to_excel_bytes(export_df, "Benchmark"),
                    file_name=f"benchmark_{sid}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )

                st.markdown("---")
                st.subheader("Chi tiết sản phẩm & Đối chiếu thông minh / Product Details")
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
                rel_df = get_relevant_competitors_for_product(df_all, sel_pk, include_category_related=True)

                d1, d2, d3, d4, d5 = st.columns(5)
                d1.metric("Pack Size", sel_row["pack_size"])
                d2.metric("Our Price", _fmt_vnd(sel_row["target_price"]))
                d3.metric("Price Gap VND", f"{sel_row['price_gap_vnd']:+,.0f} ₫" if sel_row["price_gap_vnd"] is not None else "No Verified Match")
                d4.metric("Price Index", f"{sel_row['price_index']:.1f}" if sel_row["price_index"] is not None else "—")
                d5.metric("Last Updated", sel_row["updated_vn"])

                u1, u2 = st.columns([3, 1])
                u1.markdown(f"**Our Product URL:** [{sel_row['product_name'][:55]}...]({sel_row['product_link']})" if sel_row.get("product_link") else "**Our Product URL:** —")
                top_comp_keys = pairs_df["product_key"].to_list()[:3] if not pairs_df.is_empty() else (rel_df["product_key"].to_list()[:3] if not rel_df.is_empty() else [])
                if u2.button("Track Price →", width="stretch"):
                    _switch_workspace("📈 Price Tracking", product_key=sel_pk, competitor_keys=top_comp_keys)

                if not pairs_df.is_empty():
                    seller_best = pairs_df.group_by("shop_name").agg(pl.col("listing_price").min().alias("lowest_price")).sort("lowest_price")
                    chart_rows = [{"Người bán": f"Our Shop ({(resolved.get('shop_name') or sid)[:18]})", "Giá bán (VND)": float(sel_row["target_price"])}]
                    for sr in seller_best.iter_rows(named=True):
                        chart_rows.append({"Người bán": str(sr["shop_name"] or "Competitor")[:24], "Giá bán (VND)": float(sr["lowest_price"])})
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

                if not rel_df.is_empty():
                    with st.expander(f"Resellers & Comparable Competitors ({rel_df.height})", expanded=True):
                        st.dataframe(
                            rel_df.select(["match_tier", "confidence_score", "seller_tier", "shop_name", "product_name", "listing_price", "price_gap_pct", "matching_reason", "product_link"]).head(30).to_pandas(),
                            width="stretch",
                            hide_index=True,
                            column_config={
                                "match_tier": st.column_config.TextColumn("Match Tier"),
                                "confidence_score": st.column_config.NumberColumn("Conf.", format="%.2f"),
                                "seller_tier": st.column_config.TextColumn("Seller Tier"),
                                "listing_price": st.column_config.NumberColumn("Price", format="%,.0f ₫"),
                                "price_gap_pct": st.column_config.NumberColumn("Gap %", format="%+.1f%%"),
                                "product_link": st.column_config.LinkColumn("URL", display_text="Open"),
                            },
                        )

                if not _is_write_allowed():
                    st.info("Chế độ xem công khai / Public View: Chỉnh sửa mapping và thu thập hàng loạt được khóa để bảo vệ dữ liệu.")
                else:
                    act_l, act_r = st.columns(2)
                    with act_l:
                        if st.button("Tìm thêm đối thủ qua API / Discover Competitors"):
                            target_sub = df_all.filter(pl.col("product_key") == sel_pk)
                            with st.spinner("Đang tìm đối thủ qua Addlivetag API..."):
                                disc_res = discover_competitors_for_unmatched(repo, target_sub, target_shop_id=sid, max_queries=3, per_query_limit=25)
                            st.cache_data.clear()
                            st.success(f"Đã chạy {disc_res['queries_run']} truy vấn, phát hiện {disc_res['new_competitors_discovered']} sản phẩm đối thủ.")
                            st.rerun()
                    with act_r:
                        with st.form("manual_comp_url_form"):
                            comp_url_in = st.text_input("Gán link đối thủ / Map Competitor Product URL", placeholder="https://shopee.vn/...-i.123456.789012")
                            if st.form_submit_button("Save Competitor Mapping"):
                                if comp_url_in.strip():
                                    url_df = enrich_urls_via_addlivetag(comp_url_in.strip(), category_name="Pet Health")
                                    if url_df.is_empty():
                                        st.error("Không thể lấy dữ liệu từ URL này.")
                                    else:
                                        cfg_u = repo.get_active_research_config("BOEHRINGER_VN") or ResearchConfig()
                                        enr_c = enrich_product_intelligence(url_df, cfg_u)
                                        repo.run_write_with_retry(lambda: (repo.upsert_sellers(enr_c), repo.upsert_products(enr_c), repo.upsert_variants(enr_c)))
                                        comp_pk = str(enr_c.item(0, "product_key"))
                                        group_key = str(sel_row.get("canonical_product_id") or f"manual_pair:{sel_pk}")
                                        repo.apply_manual_mappings([
                                            {"mapping_type": "manual_correction", "platform": "shopee_vn", "target_key": sel_pk, "field_name": "canonical_product_id", "override_value": group_key, "notes": "Manual pair"},
                                            {"mapping_type": "manual_correction", "platform": "shopee_vn", "target_key": comp_pk, "field_name": "canonical_product_id", "override_value": group_key, "notes": f"Mapped to {sel_pk}"},
                                        ])
                                        st.cache_data.clear()
                                        st.success("Đã lưu mapping vào cơ sở dữ liệu.")
                                        st.rerun()

        # ==============================================================
        # 3. PRICE TRACKING (SMART RELEVANT COMPETITORS + MULTI-SELECT)
        # ==============================================================
        elif workspace == "Price Tracking":
            tracked = _load_cached_tracked(db_key)
            if tracked.is_empty():
                st.info("Chưa có dữ liệu lịch sử giá / Price history unavailable.")
            else:
                prod_meta = df_all.select(["product_key", "product_name", "brand", "shop_name", "seller_type", "pack_size_value", "pack_size_unit", "listing_price", "freshness_at"]).unique(subset=["product_key"])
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

                c_p, c_flt = st.columns([2.5, 1.5])
                sel_lbl = c_p.selectbox("Target Product", opt_keys, index=def_p_idx)
                sel_pk = opts[sel_lbl]
                st.session_state["ctx_product_key"] = sel_pk

                # Reset competitor selection when target product changes
                if st.session_state.get("pt_last_target") != sel_pk:
                    st.session_state["pt_last_target"] = sel_pk
                    st.session_state["pt_comp_multi"] = st.session_state.pop("ctx_competitor_keys", [])

                match_filter_mode = c_flt.selectbox(
                    "Competitor Filter",
                    ["Exact & Comparable Only", "Include Category Related", "Search All Market"],
                )

                if match_filter_mode == "Search All Market":
                    mkt_q = st.text_input("Tìm sản phẩm toàn thị trường / Market Search", placeholder="Nhập tên sản phẩm...")
                    cand_pool = prod_meta.filter(pl.col("product_key") != sel_pk)
                    if mkt_q.strip():
                        cand_pool = cand_pool.filter(pl.col("product_name").str.to_lowercase().str.contains(re.escape(mkt_q.strip().lower())))
                    comp_opts = {
                        f"[{r.get('brand') or '—'}] {r['product_name'][:45]} — {r.get('shop_name') or 'Shop'} ({_fmt_vnd(r.get('listing_price'))})": r["product_key"]
                        for r in cand_pool.head(40).iter_rows(named=True)
                    }
                else:
                    rel_df = get_relevant_competitors_for_product(
                        df_all, sel_pk, include_category_related=(match_filter_mode == "Include Category Related")
                    )
                    comp_opts = {}
                    for r in rel_df.iter_rows(named=True):
                        pk_sz = _fmt_pack(r.get("pack_size_value"), r.get("pack_size_unit"))
                        lbl = f"[{r['match_tier']} | {r['seller_tier']}] {r['shop_name']} — {r['product_name'][:40]} ({pk_sz} • {_fmt_vnd(r['listing_price'])})"
                        comp_opts[lbl] = r["product_key"]

                valid_comp_labels = list(comp_opts.keys())
                # Keep only valid pre-selected keys
                default_comp_lbls = [
                    lbl for lbl, pk in comp_opts.items()
                    if pk in (st.session_state.get("pt_comp_multi") or [])
                ][:3]
                if not comp_opts:
                    st.info("Không có đối thủ Exact Match / Comparable trong danh mục cho sản phẩm này (đã tự động ẩn các sản phẩm không liên quan như pate, thức ăn mèo, cát mèo).")
                sel_comp_lbls = st.multiselect(
                    "Compare Competitors / Distributors (Multi-select)",
                    valid_comp_labels,
                    default=default_comp_lbls,
                )
                sel_comp_pks = [comp_opts[l] for l in sel_comp_lbls]
                st.session_state["pt_comp_multi"] = sel_comp_pks

                ph_df = get_product_price_history(repo, sel_pk)
                if ph_df.is_empty():
                    st.info("Sản phẩm này chưa có dữ liệu lịch sử giá đa ngày trong cơ sở dữ liệu.")
                else:
                    min_d, max_d = ph_df["obs_date"].min(), ph_df["obs_date"].max()
                    d_range = st.date_input("Date Range", value=(min_d, max_d), min_value=min_d, max_value=max_d)
                    if isinstance(d_range, tuple) and len(d_range) == 2:
                        ph_df = ph_df.filter((pl.col("obs_date") >= d_range[0]) & (pl.col("obs_date") <= d_range[1]))

                    if not ph_df.is_empty():
                        ph_sorted = ph_df.sort("obs_date")
                        cur_row = prod_meta.filter(pl.col("product_key") == sel_pk)
                        obs_time_vn = _fmt_vn_time(cur_row.item(0, "freshness_at")) if not cur_row.is_empty() else "—"
                        latest_p = float(ph_sorted.item(-1, "price"))
                        first_p = float(ph_sorted.item(0, "price"))
                        low_p, high_p = float(ph_sorted["price"].min()), float(ph_sorted["price"].max())
                        chg_pct = ((latest_p - first_p) / first_p * 100.0) if first_p > 0 else 0.0

                        render_kpi_row([
                            ("Latest Reference Price (API)", f"{_fmt_vnd(latest_p)} ({obs_time_vn})"),
                            ("Lowest Price", _fmt_vnd(low_p)),
                            ("Highest Price", _fmt_vnd(high_p)),
                            ("Price Change", f"{chg_pct:+.1f}%"),
                        ])
                        st.caption("Lưu ý: Giá hiển thị là Reference / Observed Listing Price từ API, không giả định là giá checkout cuối cùng sau voucher.")

                        chart_df = ph_sorted.select(["obs_date", "price", "original_price"]).rename({
                            "price": "Target Reference Price (VND)",
                            "original_price": "Target Original Price (VND)",
                        })
                        y_cols = ["Target Reference Price (VND)", "Target Original Price (VND)"]
                        comp_summary_rows = []
                        for c_pk in sel_comp_pks:
                            c_meta = prod_meta.filter(pl.col("product_key") == c_pk)
                            c_name = f"{c_meta.item(0, 'shop_name')} ({c_meta.item(0, 'product_name')[:22]})" if not c_meta.is_empty() else c_pk
                            c_ph = get_product_price_history(repo, c_pk)
                            if not c_ph.is_empty():
                                c_ph_r = c_ph.select(["obs_date", "price"]).rename({"price": c_name})
                                chart_df = chart_df.join(c_ph_r, on="obs_date", how="left")
                                y_cols.append(c_name)
                            if not c_meta.is_empty():
                                cp = float(c_meta.item(0, "listing_price") or 0.0)
                                gap_p = round((latest_p - cp) / cp * 100.0, 2) if cp > 0 else None
                                comp_summary_rows.append({
                                    "Seller": c_meta.item(0, "shop_name"),
                                    "Product": c_meta.item(0, "product_name"),
                                    "Observed Price": cp,
                                    "Price Gap %": gap_p,
                                    "Last Updated": _fmt_vn_time(c_meta.item(0, "freshness_at")),
                                })

                        render_line(chart_df, "obs_date", y_cols, "Multi-Product Price History", x_label="Ngày", y_label="Giá (VND)")

                        if comp_summary_rows:
                            st.subheader("Distributor & Competitor Price Comparison")
                            st.dataframe(
                                pl.DataFrame(comp_summary_rows).to_pandas(),
                                width="stretch",
                                hide_index=True,
                                column_config={
                                    "Observed Price": st.column_config.NumberColumn("Observed Price", format="%,.0f ₫"),
                                    "Price Gap %": st.column_config.NumberColumn("Price Gap %", format="%+.1f%%"),
                                },
                            )

                        st.download_button(
                            "Export Price Tracking (.xlsx)",
                            data=df_to_excel_bytes(chart_df, "PriceTracking"),
                            file_name="price_tracking_export.xlsx",
                            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        )

        # ==============================================================
        # 4. SETTINGS (CONNECTIONS, AUTOMATION, MASTER, HISTORY)
        # ==============================================================
        elif workspace == "Settings":
            t_conn, t_pm, t_ex, t_sch, t_camp = st.tabs([
                "Connections & Admin",
                "Product Master & Brand",
                "Excel Import / Export",
                "Refresh Schedule",
                "Campaign Calendar",
            ])

            with t_conn:
                st.write(f"Database Backend: **{'MotherDuck Cloud' if str(DB_PATH).startswith('md:') else 'Local DuckDB'}**")
                st.write(f"Addlivetag API Key Configured: **{'Yes' if bool(ADDLIVETAG_API_KEY) else 'No'}**")
                st.write(f"Access Mode: **{'Public Read-Only' if not _is_write_allowed() else 'Admin / Read-Write'}**")
                if PUBLIC_READONLY_MODE and ADMIN_PASSWORD:
                    if not st.session_state.get("admin_unlocked"):
                        with st.form("admin_unlock_form"):
                            pin_in = st.text_input("Admin Password / PIN", type="password")
                            if st.form_submit_button("Unlock Admin Writes"):
                                if pin_in == ADMIN_PASSWORD:
                                    st.session_state["admin_unlocked"] = True
                                    st.success("Admin mode unlocked for this session.")
                                    st.rerun()
                                else:
                                    st.error("Invalid Admin Password.")
                    else:
                        if st.button("Lock Admin Mode"):
                            st.session_state["admin_unlocked"] = False
                            st.rerun()

                if _is_write_allowed() and st.button("Sync Official Shopee Category Master"):
                    cats_df, cat_rep = fetch_official_shopee_categories()
                    up = repo.upsert_official_categories(cats_df)
                    repo.reconcile_official_vs_addlivetag()
                    st.success(f"Synced {up:,} official categories (depth {cat_rep['max_depth']}).")

                with st.expander("Run History & Integrity", expanded=False):
                    st.dataframe(get_run_history(repo, limit=15).to_pandas(), width="stretch", hide_index=True)
                    st.json(get_integrity_reconciliation(repo))

            with t_pm:
                q = st.text_input("Tìm tên sản phẩm / Search product name")
                view = df_scope.filter(pl.col("product_name").str.to_lowercase().str.contains(q.lower())) if q else df_scope
                st.dataframe(
                    view.with_columns(pl.col("freshness_at").map_elements(_fmt_vn_time, return_dtype=pl.Utf8).alias("updated_vn"))
                    .select(["image_url", "product_name", "brand", "shop_name", "listing_price", "pack_size_value", "pack_size_unit", "updated_vn", "product_link"])
                    .head(300)
                    .to_pandas(),
                    width="stretch",
                    hide_index=True,
                    column_config={
                        "image_url": st.column_config.ImageColumn("Image", width="small"),
                        "listing_price": st.column_config.NumberColumn("Selling Price", format="%,.0f ₫"),
                        "updated_vn": st.column_config.TextColumn("Last Updated"),
                        "product_link": st.column_config.LinkColumn("URL", display_text="Open"),
                    },
                )
                render_bar(get_brand_landscape(df_scope.filter(pl.col("brand") != "Unclassified")).head(12), "brand", "listings", "median_price", "Top Brands")

            with t_ex:
                if not _is_write_allowed():
                    st.info("Public View: Import Excel bị khóa; bạn vẫn có thể xem và tải báo cáo.")
                else:
                    b1, b2 = st.columns(2)
                    if b1.button("Import Manual Edits from Excel"):
                        st.cache_data.clear()
                        st.success(f"Imported: {import_workbook_to_db(repo, EXCEL_PATH)}")
                    if b2.button("Export Master Workbook to Excel"):
                        st.success(f"Exported to {export_workbook_from_db(repo, EXCEL_PATH, import_existing_first=True)}")

            with t_sch:
                if not _is_write_allowed():
                    st.info("Public View: Chạy refresh thủ công bị khóa.")
                elif st.button("Run Daily Price Refresh Now", type="primary"):
                    r_auto = run_autonomous_mode("daily_price_refresh", request_budget=2, max_items=100, repo=repo)
                    st.cache_data.clear()
                    st.success(f"Completed: {r_auto['items_processed']} items refreshed in {r_auto['runtime_seconds']}s.")
                sched_df = get_schedule_job_states(repo)
                if not sched_df.is_empty():
                    st.dataframe(sched_df.to_pandas(), width="stretch", hide_index=True)

            with t_camp:
                ctx = get_active_campaign_context(repo)
                st.write(f"Operating Mode: **{ctx['operating_mode']}** (Asia/Ho_Chi_Minh)")
                if _is_write_allowed():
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


if __name__ == "__main__":
    main()
