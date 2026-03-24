"""
ETL Step 4 — Loader
===================
Loads clean CSVs into the SQLite data warehouse following the star schema.

Load order (respects FK dependencies):
  1. Dim_Date            — generated from today + 60 days
  2. Dim_Material        ← materials.csv
  3. Dim_Supplier        ← suppliers.csv
  4. Dim_Product         ← products.csv
  5. Bridge_BOM          ← bom.csv
  6. Fact_Inventory_Snap ← inventory.csv  (joined with dim keys)
  7. Supplier_Item       ← supplier_items.csv
  8. Fact_MPS            ← mps.csv

Fact_Material_Req and Fact_Procurement_Plan are populated by the DSS engine
(dss/reorder.py), not by this loader.

All loads are REPLACE — re-running is idempotent.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from warehouse.schema import get_connection, create_schema

CSV_DIR = Path("data/csv")


def _df(name: str) -> pd.DataFrame:
    path = CSV_DIR / f"{name}.csv"
    if not path.exists():
        raise FileNotFoundError(f"CSV not found: {path}")
    return pd.read_csv(path)


# ── dimension loaders ──────────────────────────────────────────────────────

def _load_dim_date(conn) -> None:
    """Generate Dim_Date from today to today+60 days."""
    today = date.today()
    rows = []
    for i in range(61):
        d = today + timedelta(days=i)
        rows.append({
            "date_key":        int(d.strftime("%Y%m%d")),
            "full_date":       d.isoformat(),
            "day":             d.day,
            "week":            d.isocalendar()[1],
            "month":           d.month,
            "quarter":         (d.month - 1) // 3 + 1,
            "year":            d.year,
            "working_day_flag": int(d.weekday() < 5),
        })
    df = pd.DataFrame(rows)
    df.to_sql("Dim_Date", conn, if_exists="replace", index=False)
    print(f"  Dim_Date        : {len(df)} rows")


def _load_dim_material(conn) -> None:
    df = _df("materials")
    df = df.rename(columns={
        "safety_stock_default": "safety_stock_default",
        "lead_time_default":    "lead_time_default",
    })
    cols = ["material_code", "material_name", "material_group",
            "uom", "sizespec", "lead_time_default", "safety_stock_default"]
    for c in cols:
        if c not in df.columns:
            df[c] = None
    df[cols].to_sql("Dim_Material", conn, if_exists="replace", index=False)
    print(f"  Dim_Material    : {len(df)} rows")


def _load_dim_supplier(conn) -> None:
    df = _df("suppliers")
    cols = ["supplier_number", "supplier_name", "supplier_type",
            "preferred_flag", "location"]
    for c in cols:
        if c not in df.columns:
            df[c] = None
    df[cols].to_sql("Dim_Supplier", conn, if_exists="replace", index=False)
    print(f"  Dim_Supplier    : {len(df)} rows")


def _load_dim_product(conn) -> None:
    df = _df("products")
    cols = ["product_code", "product_name", "product_type",
            "uom", "sizespec", "category"]
    for c in cols:
        if c not in df.columns:
            df[c] = None
    df[cols].to_sql("Dim_Product", conn, if_exists="replace", index=False)
    print(f"  Dim_Product     : {len(df)} rows")


def _load_bridge_bom(conn) -> None:
    """
    Load Bridge_BOM with surrogate keys resolved from dim tables.
    """
    bom = _df("bom")
    products  = pd.read_sql("SELECT rowid AS product_key, product_code  FROM Dim_Product",  conn)
    materials = pd.read_sql("SELECT rowid AS material_key, material_code FROM Dim_Material", conn)

    bom = (bom
           .merge(products,  on="product_code",  how="left")
           .merge(materials, on="material_code", how="left"))

    bom = bom.dropna(subset=["product_key", "material_key"])
    bom["product_key"]  = bom["product_key"].astype(int)
    bom["material_key"] = bom["material_key"].astype(int)

    cols = ["product_key", "material_key",
            "qty_per_finished_product", "scrap_factor"]
    bom[cols].to_sql("Bridge_BOM", conn, if_exists="replace", index=False)
    print(f"  Bridge_BOM      : {len(bom)} rows")


def _load_fact_inventory_snap(conn) -> None:
    """
    Fact_Inventory_Snap: one snapshot row per material for today.
    Joins with Dim_Date and Dim_Material to get surrogate keys.
    """
    inv = _df("inventory")
    mat_keys = pd.read_sql(
        "SELECT rowid AS material_key, material_code FROM Dim_Material", conn)
    today_key = int(date.today().strftime("%Y%m%d"))

    inv = inv.merge(mat_keys, on="material_code", how="left")
    inv = inv.dropna(subset=["material_key"])
    inv["material_key"] = inv["material_key"].astype(int)
    inv["date_key"]     = today_key
    inv["on_hand_qty"]  = inv["current_stock"]
    inv["reserved_qty"] = inv.get("reserved_qty", 0).fillna(0) if "reserved_qty" in inv else 0
    inv["available_qty"]   = inv["on_hand_qty"] - inv.get("reserved_qty", 0)
    inv["inventory_value"] = inv["on_hand_qty"] * inv.get("unit_cost", 0).fillna(0)

    cols = ["date_key", "material_key", "on_hand_qty",
            "reserved_qty", "available_qty", "inventory_value"]
    inv[cols].to_sql("Fact_Inventory_Snap", conn, if_exists="replace", index=False)
    print(f"  Fact_Inventory_Snap: {len(inv)} rows")


def _load_supplier_item(conn) -> None:
    si = _df("supplier_items")
    sup_keys = pd.read_sql(
        "SELECT rowid AS supplier_key, supplier_number FROM Dim_Supplier", conn)
    mat_keys = pd.read_sql(
        "SELECT rowid AS material_key, material_code FROM Dim_Material", conn)

    si = (si
          .merge(sup_keys, on="supplier_number", how="left")
          .merge(mat_keys, on="material_code",   how="left"))
    si = si.dropna(subset=["supplier_key", "material_key"])
    si["supplier_key"] = si["supplier_key"].astype(int)
    si["material_key"] = si["material_key"].astype(int)
    si["supplier_score"] = 0.0  # computed later by dss/supplier_score.py

    cols = ["supplier_key", "material_key", "unit_price",
            "lead_time_days", "min_order_qty",
            "reliability_score", "supplier_score"]
    si[cols].to_sql("Supplier_Item", conn, if_exists="replace", index=False)
    print(f"  Supplier_Item   : {len(si)} rows")


def _load_fact_mps(conn) -> None:
    """
    Fact_MPS: daily planned production quantities.
    date_key is resolved from Dim_Date (only dates in the 60-day window load).
    """
    mps = _df("mps")
    date_keys = pd.read_sql(
        "SELECT date_key, full_date FROM Dim_Date", conn)
    date_keys = date_keys.rename(columns={"full_date": "demand_date"})

    prod_keys = pd.read_sql(
        "SELECT rowid AS product_key, product_code FROM Dim_Product", conn)

    mps = (mps
           .merge(date_keys,  on="demand_date", how="inner")   # only dates in dim
           .merge(prod_keys,  on="product_code", how="left"))

    mps = mps.dropna(subset=["product_key"])
    mps["product_key"] = mps["product_key"].astype(int)

    cols = ["date_key", "product_key",
            "planned_qty", "released_qty", "completed_qty"]
    mps[cols].to_sql("Fact_MPS", conn, if_exists="replace", index=False)
    print(f"  Fact_MPS        : {len(mps)} rows")


# ── main entry point ───────────────────────────────────────────────────────

def load_to_warehouse() -> None:
    create_schema()
    conn = get_connection()
    try:
        with conn:
            _load_dim_date(conn)
            _load_dim_material(conn)
            _load_dim_supplier(conn)
            _load_dim_product(conn)
            _load_bridge_bom(conn)
            _load_fact_inventory_snap(conn)
            _load_supplier_item(conn)
            _load_fact_mps(conn)
    finally:
        conn.close()
    print("  Warehouse load complete.")
