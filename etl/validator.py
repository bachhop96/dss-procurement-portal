"""
ETL Step 2 — Validator
======================
Checks that all CSV files in data/csv/ have the required columns
and basic data quality (no null keys, positive quantities, etc.).

Returns a list of issue strings (empty = all good).
"""

from __future__ import annotations
from pathlib import Path
import pandas as pd

CSV_DIR = Path("data/csv")

# Required columns per file
REQUIRED_COLUMNS: dict[str, list[str]] = {
    "materials":      ["material_code", "safety_stock_default", "lead_time_default"],
    "inventory":      ["material_code", "current_stock"],
    "suppliers":      ["supplier_number", "supplier_name"],
    "supplier_items": ["supplier_number", "material_code",
                       "unit_price", "lead_time_days", "reliability_score"],
    "products":       ["product_code"],
    "bom":            ["product_code", "material_code", "qty_per_finished_product"],
    "mps":            ["product_code", "demand_date", "planned_qty"],
}


def validate_all() -> list[str]:
    """Return list of validation issues. Empty = pass."""
    issues: list[str] = []

    for name, required_cols in REQUIRED_COLUMNS.items():
        path = CSV_DIR / f"{name}.csv"

        # ── file exists ──────────────────────────────────────────────────
        if not path.exists():
            issues.append(f"MISSING FILE: {path}")
            continue

        df = pd.read_csv(path)

        # ── required columns ─────────────────────────────────────────────
        missing = [c for c in required_cols if c not in df.columns]
        if missing:
            issues.append(f"{name}.csv: missing columns {missing}")
            continue

        # ── no empty rows ────────────────────────────────────────────────
        key_col = required_cols[0]
        null_keys = df[key_col].isna().sum()
        if null_keys:
            issues.append(f"{name}.csv: {null_keys} null values in '{key_col}'")

        # ── positive numeric constraints ─────────────────────────────────
        numeric_checks = {
            "inventory":      [("current_stock", 0)],
            "supplier_items": [("unit_price", 0), ("lead_time_days", 0),
                               ("reliability_score", 0)],
            "bom":            [("qty_per_finished_product", 0)],
            "mps":            [("planned_qty", 0)],
        }
        for col, minimum in numeric_checks.get(name, []):
            if col in df.columns:
                bad = (pd.to_numeric(df[col], errors="coerce").fillna(0) < minimum).sum()
                if bad:
                    issues.append(
                        f"{name}.csv: {bad} rows with {col} < {minimum}"
                    )

        # ── reliability score 0-1 ────────────────────────────────────────
        if name == "supplier_items" and "reliability_score" in df.columns:
            out_of_range = (
                (pd.to_numeric(df["reliability_score"], errors="coerce") > 1) |
                (pd.to_numeric(df["reliability_score"], errors="coerce") < 0)
            ).sum()
            if out_of_range:
                issues.append(
                    f"supplier_items.csv: {out_of_range} rows with "
                    f"reliability_score outside [0, 1]"
                )

        if not issues:
            pass  # each file validated silently

    return issues
