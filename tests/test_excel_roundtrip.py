"""Tests for Excel workbook export/import roundtrip without overwriting manual edits."""

from pathlib import Path

import openpyxl

from src.config import ResearchConfig
from src.db.repository import MarketRepository
from src.excel_io.workbook import export_workbook_from_db, import_workbook_to_db
from src.pipeline import run_pipeline


def test_excel_roundtrip_preserves_manual_edits(tmp_path: Path):
    db_file = tmp_path / "excel_test.duckdb"
    xlsx_file = tmp_path / "mapping.xlsx"
    cfg = ResearchConfig(max_items=20, category_id="100631", category_name="Pet")

    run_pipeline(config=cfg, mode="seed", db_path=db_file, excel_path=xlsx_file, sync_excel=True)
    assert xlsx_file.exists()

    wb = openpyxl.load_workbook(xlsx_file)
    assert set(["Research Input", "Brand Mapping", "Product Mapping", "Manual Corrections", "Exception Review"]).issubset(
        set(wb.sheetnames)
    )

    # User edits Product Mapping row 2 override_brand
    ws_pm = wb["Product Mapping"]
    pk = ws_pm.cell(row=2, column=1).value
    headers = [ws_pm.cell(row=1, column=c).value for c in range(1, ws_pm.max_column + 1)]
    brand_col = headers.index("override_brand") + 1
    ws_pm.cell(row=2, column=brand_col).value = "CustomExcelBrand"
    wb.save(xlsx_file)

    with MarketRepository(db_file) as repo:
        stats = import_workbook_to_db(repo, xlsx_file)
        assert stats["manual_mappings_applied"] >= 1
        brand = repo.query_df("SELECT brand FROM product_master WHERE product_key = ?", [pk]).item(0, 0)
        assert brand == "CustomExcelBrand"

        # Re-export should keep the manual mapping in Manual Corrections and not overwrite product_master
        export_workbook_from_db(repo, xlsx_file, import_existing_first=True)
        brand_after = repo.query_df("SELECT brand FROM product_master WHERE product_key = ?", [pk]).item(0, 0)
        assert brand_after == "CustomExcelBrand"


def test_dashboard_imports_and_excel_export():
    from io import BytesIO
    import polars as pl
    from app.components import (
        df_to_excel_bytes,
        render_bar,
        render_box,
        render_histogram,
        render_insight_cards,
        render_kpi_row,
        render_line,
    )
    from app.theme import THEME, inject_saas_css
    import app.dashboard  # noqa: F401

    assert callable(df_to_excel_bytes)
    assert callable(inject_saas_css)
    assert THEME["colors"]["primary"] == "#2563EB"

    df = pl.DataFrame(
        {
            "product_name": ["NexGard Combo", "Frontline Plus"],
            "price_vnd": [285000, 195000],
            "tags": [["cat", "combo"], ["dog", "spot-on"]],
        }
    )
    raw = df_to_excel_bytes(df, "Benchmark")
    assert isinstance(raw, bytes) and len(raw) > 0

    wb = openpyxl.load_workbook(BytesIO(raw))
    assert "Benchmark" in wb.sheetnames
    ws = wb["Benchmark"]
    assert [ws.cell(row=1, column=c).value for c in range(1, 4)] == ["product_name", "price_vnd", "tags"]
    assert ws.cell(row=2, column=1).value == "NexGard Combo"
    assert ws.cell(row=2, column=2).value == 285000
