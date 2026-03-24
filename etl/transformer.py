"""
ETL Step 3 — Transformer
========================
Reads raw CSVs from data/csv/, applies cleaning rules,
and writes clean CSVs back to data/csv/ (in-place).

Transformations:
  - Strip whitespace from string columns
  - Parse dates to YYYY-MM-DD
  - Coerce numerics; fill NaN with 0 or sensible defaults
  - Deduplicate rows
  - Clamp reliability_score to [0, 1]
  - Derive available_qty = current_stock (no reservations for demo)
  - Derive inventory_value = current_stock × unit_cost
"""

from __future__ import annotations
from pathlib import Path
import pandas as pd

CSV_DIR = Path("data/csv")


def _load(name: str) -> pd.DataFrame:
    return pd.read_csv(CSV_DIR / f"{name}.csv")


def _save(df: pd.DataFrame, name: str) -> None:
    df.to_csv(CSV_DIR / f"{name}.csv", index=False)


def _strip_strings(df: pd.DataFrame) -> pd.DataFrame:
    for col in df.select_dtypes(include="object").columns:
        df[col] = df[col].astype(str).str.strip().replace("nan", pd.NA)
    return df


# ── per-table transformers ─────────────────────────────────────────────────

def transform_materials(df: pd.DataFrame) -> pd.DataFrame:
    df = _strip_strings(df)
    df["material_code"] = df["material_code"].str.upper()
    df["safety_stock_default"] = pd.to_numeric(
        df.get("safety_stock_default", 0), errors="coerce").fillna(0)
    df["lead_time_default"] = pd.to_numeric(
        df.get("lead_time_default", 3), errors="coerce").fillna(3).astype(int)
    df["uom"] = df.get("uom", "KG").fillna("KG")
    df["max_stock"] = pd.to_numeric(
        df.get("max_stock", 0), errors="coerce").fillna(0)
    df["min_order_qty"] = pd.to_numeric(
        df.get("min_order_qty", 0), errors="coerce").fillna(0)
    return df.drop_duplicates(subset=["material_code"]).reset_index(drop=True)


def transform_inventory(df: pd.DataFrame) -> pd.DataFrame:
    df = _strip_strings(df)
    df["material_code"] = df["material_code"].str.upper()
    df["current_stock"] = pd.to_numeric(
        df["current_stock"], errors="coerce").fillna(0).clip(lower=0)
    df["unit_cost"] = pd.to_numeric(
        df.get("unit_cost", 0), errors="coerce").fillna(0)
    df["as_of_date"] = pd.to_datetime(
        df.get("as_of_date", pd.Timestamp.today()), errors="coerce"
    ).dt.strftime("%Y-%m-%d")
    # derived columns
    df["available_qty"]    = df["current_stock"]          # no reservations
    df["reserved_qty"]     = 0
    df["inventory_value"]  = df["current_stock"] * df["unit_cost"]
    return df.drop_duplicates(subset=["material_code"]).reset_index(drop=True)


def transform_suppliers(df: pd.DataFrame) -> pd.DataFrame:
    df = _strip_strings(df)
    df["supplier_number"] = df["supplier_number"].astype(str)
    df["preferred_flag"]  = pd.to_numeric(
        df.get("preferred_flag", 0), errors="coerce").fillna(0).astype(int)
    return df.drop_duplicates(subset=["supplier_number"]).reset_index(drop=True)


def transform_supplier_items(df: pd.DataFrame) -> pd.DataFrame:
    df = _strip_strings(df)
    df["supplier_number"] = df["supplier_number"].astype(str)
    df["material_code"]   = df["material_code"].str.upper()
    df["unit_price"]      = pd.to_numeric(df["unit_price"], errors="coerce").fillna(0)
    df["lead_time_days"]  = pd.to_numeric(
        df["lead_time_days"], errors="coerce").fillna(3).astype(int)
    df["min_order_qty"]   = pd.to_numeric(
        df["min_order_qty"], errors="coerce").fillna(0)
    df["reliability_score"] = pd.to_numeric(
        df["reliability_score"], errors="coerce").fillna(0).clip(0, 1)
    return df.drop_duplicates(
        subset=["supplier_number", "material_code"]
    ).reset_index(drop=True)


def transform_products(df: pd.DataFrame) -> pd.DataFrame:
    df = _strip_strings(df)
    df["product_code"] = df["product_code"].str.upper()
    df["uom"] = df.get("uom", "EA").fillna("EA")
    return df.drop_duplicates(subset=["product_code"]).reset_index(drop=True)


def transform_bom(df: pd.DataFrame) -> pd.DataFrame:
    df = _strip_strings(df)
    df["product_code"]  = df["product_code"].str.upper()
    df["material_code"] = df["material_code"].str.upper()
    df["qty_per_finished_product"] = pd.to_numeric(
        df["qty_per_finished_product"], errors="coerce").fillna(0).clip(lower=0)
    df["scrap_factor"] = pd.to_numeric(
        df.get("scrap_factor", 0), errors="coerce").fillna(0).clip(0, 1)
    return df.drop_duplicates(
        subset=["product_code", "material_code"]
    ).reset_index(drop=True)


def transform_mps(df: pd.DataFrame) -> pd.DataFrame:
    df = _strip_strings(df)
    df["product_code"] = df["product_code"].str.upper()
    df["demand_date"] = pd.to_datetime(
        df["demand_date"], errors="coerce"
    ).dt.strftime("%Y-%m-%d")
    df["planned_qty"]    = pd.to_numeric(df["planned_qty"],    errors="coerce").fillna(0).clip(lower=0)
    df["released_qty"]   = pd.to_numeric(df.get("released_qty",   0), errors="coerce").fillna(0)
    df["completed_qty"]  = pd.to_numeric(df.get("completed_qty",  0), errors="coerce").fillna(0)
    df = df.dropna(subset=["demand_date"])
    return df.reset_index(drop=True)


# ── main entry point ───────────────────────────────────────────────────────

_TRANSFORMERS = {
    "materials":      transform_materials,
    "inventory":      transform_inventory,
    "suppliers":      transform_suppliers,
    "supplier_items": transform_supplier_items,
    "products":       transform_products,
    "bom":            transform_bom,
    "mps":            transform_mps,
}


def transform_all() -> None:
    for name, fn in _TRANSFORMERS.items():
        path = CSV_DIR / f"{name}.csv"
        if not path.exists():
            print(f"  SKIP {name}.csv (not found)")
            continue
        df = pd.read_csv(path)
        df = fn(df)
        _save(df, name)
        print(f"  transformed {name}.csv → {len(df)} rows")
