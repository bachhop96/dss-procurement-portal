"""
DSS — POH Calculator
====================
Computes Projected On-Hand (POH) for each material over a 30-day horizon.

Formula (rolling):
  POH(0) = current_stock  (from Fact_Inventory_Snap)
  POH(t) = POH(t-1) - gross_requirement(t) + planned_receipt(t)

Where:
  gross_requirement(t) = sum of scrap-adjusted material demand on day t
                         derived from Fact_Material_Req
  planned_receipt(t)   = 0 for now (no open POs in demo)

Returns a DataFrame with one row per (material, date) in the horizon.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from warehouse.schema import get_connection

HORIZON_DAYS = 30


def _load_material_requirements(conn, horizon_start: date, horizon_end: date) -> pd.DataFrame:
    """
    Load Fact_Material_Req for the projection window.
    Joined with Dim_Material to get material_code.
    """
    sql = """
        SELECT
            dd.full_date         AS req_date,
            dm.material_code,
            COALESCE(SUM(fr.scrap_adjusted_qty), 0) AS daily_demand
        FROM   Fact_Material_Req fr
        JOIN   Dim_Date          dd ON dd.date_key    = fr.date_key
        JOIN   Dim_Material      dm ON dm.rowid       = fr.material_key
        WHERE  dd.full_date BETWEEN :start AND :end
        GROUP  BY dd.full_date, dm.material_code
    """
    df = pd.read_sql(sql, conn,
                     params={"start": horizon_start.isoformat(),
                             "end":   horizon_end.isoformat()})
    df["req_date"] = pd.to_datetime(df["req_date"])
    return df


def _load_inventory_snap(conn) -> pd.DataFrame:
    """Current on-hand stock per material (latest snapshot)."""
    sql = """
        SELECT
            dm.material_code,
            fi.on_hand_qty     AS current_stock,
            dm.safety_stock_default AS safety_stock,
            dm.lead_time_default    AS lead_time_days
        FROM   Fact_Inventory_Snap fi
        JOIN   Dim_Material        dm ON dm.rowid = fi.material_key
        WHERE  fi.date_key = (SELECT MAX(date_key) FROM Fact_Inventory_Snap)
    """
    return pd.read_sql(sql, conn)


def calculate_poh_all(horizon_days: int = HORIZON_DAYS) -> pd.DataFrame:
    """
    Calculate POH for ALL materials over `horizon_days` days from today.
    Returns a DataFrame with columns:
      material_code, date, poh, beginning_poh, daily_demand,
      planned_receipt, safety_stock, shortage_flag
    """
    today = date.today()
    horizon_end = today + timedelta(days=horizon_days)

    conn = get_connection()
    try:
        inv = _load_inventory_snap(conn)
        req = _load_material_requirements(conn, today, horizon_end)
    finally:
        conn.close()

    if inv.empty:
        return pd.DataFrame()

    all_rows = []
    date_range = [today + timedelta(days=i) for i in range(horizon_days + 1)]

    for _, mat_row in inv.iterrows():
        code          = mat_row["material_code"]
        poh           = float(mat_row["current_stock"])
        safety_stock  = float(mat_row["safety_stock"])
        lead_time     = int(mat_row["lead_time_days"])

        # daily demand series for this material
        mat_req = req[req["material_code"] == code].copy()
        demand_by_date: dict[date, float] = {}
        if not mat_req.empty:
            for _, r in mat_req.iterrows():
                demand_by_date[r["req_date"].date()] = float(r["daily_demand"])

        # use average daily demand as fallback for days with no explicit requirement
        avg_daily = (
            sum(demand_by_date.values()) / len(demand_by_date)
            if demand_by_date else 0.0
        )

        for i, d in enumerate(date_range):
            beginning_poh   = poh
            daily_demand    = demand_by_date.get(d, avg_daily)
            planned_receipt = 0.0    # no open POs in demo

            poh = max(0.0, beginning_poh - daily_demand + planned_receipt)

            all_rows.append({
                "material_code":   code,
                "date":            d.isoformat(),
                "day_index":       i,
                "beginning_poh":   round(beginning_poh, 2),
                "daily_demand":    round(daily_demand, 2),
                "planned_receipt": planned_receipt,
                "poh":             round(poh, 2),
                "safety_stock":    safety_stock,
                "lead_time_days":  lead_time,
                "shortage_flag":   int(poh < safety_stock),
            })

    return pd.DataFrame(all_rows)
