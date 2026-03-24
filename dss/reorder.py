"""
DSS — Reorder Engine
====================
Combines POH projections with safety-stock rules and supplier data
to populate Fact_Material_Req and Fact_Procurement_Plan.

Step 1 — Explode MPS through BOM → Fact_Material_Req
  gross_req(material, date)   = SUM over products of
                                  MPS.planned_qty × BOM.qty_per_unit
  scrap_adjusted_qty          = gross_req × (1 + BOM.scrap_factor)

Step 2 — Build Fact_Procurement_Plan
  For each (material, date) in the 30-day horizon:
    beginning_poh  = POH(t-1)
    projected_poh  = POH(t)
    shortage_flag  = 1 if projected_poh < safety_stock
    net_req        = max(0, safety_stock - projected_poh)
    recommended_order_qty  = net_req  (rounded up to min_order_qty)
    planned_release_date   = trigger_date - lead_time_days

Step 3 — Assign best supplier per material.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from warehouse.schema import get_connection
from dss.poh import calculate_poh_all, HORIZON_DAYS
from dss.supplier_score import score_suppliers


# ── Step 1: explode MPS × BOM → Fact_Material_Req ─────────────────────────

def build_material_requirements(conn) -> None:
    """
    Joins Fact_MPS and Bridge_BOM to compute daily gross material requirements.
    Inserts results into Fact_Material_Req.
    """
    sql_explode = """
        SELECT
            mps.date_key,
            bom.material_key,
            SUM(mps.planned_qty * bom.qty_per_finished_product)
                AS gross_requirement_qty,
            SUM(mps.planned_qty
                * bom.qty_per_finished_product
                * (1 + bom.scrap_factor))
                AS scrap_adjusted_qty
        FROM   Fact_MPS   mps
        JOIN   Bridge_BOM bom ON bom.product_key = mps.product_key
        GROUP  BY mps.date_key, bom.material_key
    """
    df = pd.read_sql(sql_explode, conn)
    if df.empty:
        print("  Fact_Material_Req: no MPS data to explode")
        return

    df.to_sql("Fact_Material_Req", conn, if_exists="replace", index=False)
    print(f"  Fact_Material_Req  : {len(df)} rows")


# ── Step 2: build procurement plan ────────────────────────────────────────

def build_procurement_plan(conn, poh_df: pd.DataFrame,
                           scored_suppliers: pd.DataFrame) -> None:
    """
    Builds Fact_Procurement_Plan from the POH projection.
    One row per (material_key, date_key) in the horizon.
    """
    if poh_df.empty:
        print("  Fact_Procurement_Plan: no POH data")
        return

    # Get surrogate keys
    mat_keys = pd.read_sql(
        "SELECT rowid AS material_key, material_code FROM Dim_Material", conn)
    date_keys = pd.read_sql(
        "SELECT date_key, full_date FROM Dim_Date", conn)

    # Best supplier per material
    best_sup = (
        scored_suppliers
        .loc[scored_suppliers.groupby("material_code")["supplier_score"].idxmax()]
        [["material_code", "supplier_number"]]
    )
    sup_keys = pd.read_sql(
        "SELECT rowid AS supplier_key, supplier_number FROM Dim_Supplier", conn)
    best_sup = best_sup.merge(sup_keys, on="supplier_number", how="left")

    # Min order quantities per material
    moq_df = pd.read_sql("""
        SELECT dm.material_code, MIN(si.min_order_qty) AS min_order_qty
        FROM   Supplier_Item si
        JOIN   Dim_Material  dm ON dm.rowid = si.material_key
        GROUP  BY dm.material_code
    """, conn)

    plan = (
        poh_df
        .merge(mat_keys,  on="material_code",         how="left")
        .merge(date_keys.rename(columns={"full_date": "date"}),
               on="date", how="left")
        .merge(best_sup,  on="material_code",         how="left")
        .merge(moq_df,    on="material_code",         how="left")
    )

    plan["min_order_qty"] = plan["min_order_qty"].fillna(0)

    # Net requirement: how much we're short vs safety stock
    plan["net_requirement_qty"] = (
        (plan["safety_stock"] - plan["poh"]).clip(lower=0)
    ).round(2)

    # Round up to min order qty
    def _round_up_to_moq(row):
        net = row["net_requirement_qty"]
        moq = row["min_order_qty"]
        if net <= 0 or moq <= 0:
            return net
        import math
        return math.ceil(net / moq) * moq

    plan["recommended_order_qty"] = plan.apply(_round_up_to_moq, axis=1)

    # planned_receipt and planned_release (offset by lead time)
    plan["planned_receipt_qty"] = 0.0

    plan = plan.rename(columns={
        "poh":           "projected_on_hand_qty",
        "beginning_poh": "beginning_on_hand_qty",
        "safety_stock":  "safety_stock_qty",
        "daily_demand":  "gross_requirement_qty",
    })

    cols = [
        "date_key", "material_key", "supplier_key",
        "gross_requirement_qty", "projected_on_hand_qty",
        "beginning_on_hand_qty", "safety_stock_qty",
        "net_requirement_qty", "planned_receipt_qty",
        "recommended_order_qty", "lead_time_days",
        "shortage_flag",
    ]
    for c in cols:
        if c not in plan.columns:
            plan[c] = None

    out = plan[cols].dropna(subset=["date_key", "material_key"])
    out["date_key"]     = out["date_key"].astype(int)
    out["material_key"] = out["material_key"].astype(int)
    out["supplier_key"] = pd.to_numeric(
        out["supplier_key"], errors="coerce").astype("Int64")

    # planned_release_qty: mark the day the order must be PLACED
    # = recommended_order_qty shifted back by lead_time_days
    out["planned_release_qty"] = 0.0
    out.to_sql("Fact_Procurement_Plan", conn, if_exists="replace", index=False)
    print(f"  Fact_Procurement_Plan: {len(out)} rows")


# ── main entry point ───────────────────────────────────────────────────────

def run_dss(horizon_days: int = HORIZON_DAYS) -> pd.DataFrame:
    """
    Full DSS pipeline:
      1. Score suppliers
      2. Explode MPS → material requirements
      3. Calculate POH
      4. Build procurement plan
    Returns the Fact_Procurement_Plan as a DataFrame for the dashboard.
    """
    print("  [DSS] Scoring suppliers...")
    scored = score_suppliers()

    print("  [DSS] Computing POH...")
    poh_df = calculate_poh_all(horizon_days)

    conn = get_connection()
    try:
        with conn:
            print("  [DSS] Building material requirements...")
            build_material_requirements(conn)

            print("  [DSS] Building procurement plan...")
            build_procurement_plan(conn, poh_df, scored)

        # Return the plan with human-readable labels
        plan = pd.read_sql("""
            SELECT
                dd.full_date          AS date,
                dm.material_code,
                dm.material_name,
                ds.supplier_name,
                ds.supplier_number,
                fp.gross_requirement_qty,
                fp.beginning_on_hand_qty,
                fp.projected_on_hand_qty,
                fp.safety_stock_qty,
                fp.net_requirement_qty,
                fp.recommended_order_qty,
                fp.lead_time_days,
                fp.shortage_flag
            FROM   Fact_Procurement_Plan fp
            JOIN   Dim_Date              dd ON dd.date_key    = fp.date_key
            JOIN   Dim_Material          dm ON dm.rowid       = fp.material_key
            LEFT   JOIN Dim_Supplier     ds ON ds.rowid       = fp.supplier_key
            ORDER  BY dm.material_code, dd.full_date
        """, conn)
    finally:
        conn.close()

    return plan


def get_reorder_alerts() -> pd.DataFrame:
    """
    Returns only the rows where shortage_flag = 1,
    with the earliest trigger date per material.
    Used for the Reorder Alerts panel in the dashboard.
    """
    conn = get_connection()
    try:
        alerts = pd.read_sql("""
            SELECT
                dm.material_code,
                dm.material_name,
                dm.lead_time_default       AS lead_time_days,
                fp.safety_stock_qty,
                MIN(dd.full_date)          AS first_shortage_date,
                fp.projected_on_hand_qty,
                fp.recommended_order_qty,
                ds.supplier_name           AS recommended_supplier,
                ds.supplier_number
            FROM   Fact_Procurement_Plan fp
            JOIN   Dim_Date              dd ON dd.date_key    = fp.date_key
            JOIN   Dim_Material          dm ON dm.rowid       = fp.material_key
            LEFT   JOIN Dim_Supplier     ds ON ds.rowid       = fp.supplier_key
            WHERE  fp.shortage_flag = 1
            GROUP  BY dm.material_code
            ORDER  BY first_shortage_date
        """, conn)
    finally:
        conn.close()

    if alerts.empty:
        return alerts

    # Compute order_date = first_shortage_date - lead_time_days
    alerts["first_shortage_date"] = pd.to_datetime(alerts["first_shortage_date"])
    alerts["order_by_date"] = (
        alerts["first_shortage_date"] -
        pd.to_timedelta(alerts["lead_time_days"], unit="D")
    )
    # Flag if order is overdue
    today = pd.Timestamp.today().normalize()
    alerts["overdue"] = alerts["order_by_date"] < today
    return alerts
