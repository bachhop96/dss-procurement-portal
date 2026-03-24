"""
DSS — Supplier Scorer
=====================
Scores every supplier for each material using a weighted formula:

  score = 0.40 × price_score
        + 0.30 × lead_time_score
        + 0.30 × reliability_score

Where (all normalised to 0-1, higher = better):
  price_score       = 1 - (price - min_price) / (max_price - min_price)
                      (lower price → higher score; 1.0 if only one supplier)
  lead_time_score   = 1 - (lt - min_lt) / (max_lt - min_lt)
                      (shorter lead time → higher score)
  reliability_score = raw value already in [0, 1]

Results are written back to Supplier_Item.supplier_score in the DW.
Returns a DataFrame ready for the dashboard.
"""

from __future__ import annotations

import pandas as pd
from warehouse.schema import get_connection

DEFAULT_WEIGHTS = {"price": 0.40, "lead_time": 0.30, "reliability": 0.30}


def _load_supplier_items(conn) -> pd.DataFrame:
    sql = """
        SELECT
            si.rowid            AS si_key,
            ds.supplier_number,
            ds.supplier_name,
            ds.supplier_type,
            ds.preferred_flag,
            dm.material_code,
            dm.material_name,
            si.unit_price,
            si.lead_time_days,
            si.min_order_qty,
            si.reliability_score
        FROM   Supplier_Item si
        JOIN   Dim_Supplier  ds ON ds.rowid = si.supplier_key
        JOIN   Dim_Material  dm ON dm.rowid = si.material_key
    """
    return pd.read_sql(sql, conn)


def _normalise_min_max(series: pd.Series, invert: bool = False) -> pd.Series:
    """Min-max normalise. If invert=True, lower raw value → higher score."""
    mn, mx = series.min(), series.max()
    if mx == mn:
        return pd.Series([1.0] * len(series), index=series.index)
    normed = (series - mn) / (mx - mn)
    return 1 - normed if invert else normed


def score_suppliers(
    w_price: float = DEFAULT_WEIGHTS["price"],
    w_lead_time: float = DEFAULT_WEIGHTS["lead_time"],
    w_reliability: float = DEFAULT_WEIGHTS["reliability"],
) -> pd.DataFrame:
    """
    Compute weighted scores for all supplier×material pairs.

    Trọng số mặc định: price=0.40, lead_time=0.30, reliability=0.30
    Có thể truyền trọng số tùy chỉnh từ UI (slider trên dashboard).

    Persists scores to Supplier_Item table (dùng trọng số mặc định khi persist).
    Returns scored DataFrame với cột supplier_score thang 0–100.
    """
    # Normalize weights so they always sum to 1 (tránh lỗi khi người dùng kéo slider lệch)
    total = w_price + w_lead_time + w_reliability
    if total <= 0:
        total = 1.0
    wp  = w_price      / total
    wlt = w_lead_time  / total
    wr  = w_reliability / total

    conn = get_connection()
    try:
        df = _load_supplier_items(conn)
        if df.empty:
            return df

        scored_rows = []

        for material_code, group in df.groupby("material_code"):
            g = group.copy()

            # Bước 1: chuẩn hóa min-max từng tiêu chí trong nhóm cùng nguyên liệu
            g["price_score"]            = _normalise_min_max(g["unit_price"],     invert=True)
            g["lead_time_score"]        = _normalise_min_max(g["lead_time_days"], invert=True)
            g["reliability_score_norm"] = _normalise_min_max(g["reliability_score"])

            # Bước 2: tính tổng điểm có trọng số, thang 0–100
            g["supplier_score"] = (
                (wp * g["price_score"] + wlt * g["lead_time_score"] + wr * g["reliability_score_norm"])
                * 100
            ).round(1)

            g["rank"]        = g["supplier_score"].rank(ascending=False, method="min").astype(int)
            g["recommended"] = (g["rank"] == 1).astype(int)

            scored_rows.append(g)

        result = pd.concat(scored_rows, ignore_index=True)

        # Persist về DB chỉ khi dùng trọng số mặc định
        if abs(wp - DEFAULT_WEIGHTS["price"]) < 0.001:
            with conn:
                for _, row in result.iterrows():
                    conn.execute(
                        "UPDATE Supplier_Item SET supplier_score = ? WHERE rowid = ?",
                        (float(row["supplier_score"]), int(row["si_key"]))
                    )

    finally:
        conn.close()

    return result


def get_best_supplier(material_code: str) -> dict | None:
    """Return the top-ranked supplier for a given material code."""
    df = score_suppliers()
    sub = df[df["material_code"] == material_code]
    if sub.empty:
        return None
    best = sub.loc[sub["supplier_score"].idxmax()]
    return best.to_dict()
