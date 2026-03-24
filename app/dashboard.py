"""
DSS Procurement Planning — Streamlit Dashboard
===============================================
Run:  streamlit run app/dashboard.py

Tabs:
  1. Tổng quan tồn kho  — trạng thái tồn kho tất cả nguyên liệu
  2. Dự báo POH         — biểu đồ POH 30 ngày theo nguyên liệu
  3. Cảnh báo đặt hàng  — nguyên liệu sắp dưới mức safety stock
  4. Xếp hạng nhà cung cấp — điểm số theo từng nguyên liệu
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
import streamlit as st

from warehouse.schema import get_connection, DB_PATH
from dss.poh import calculate_poh_all
from dss.reorder import run_dss, get_reorder_alerts
from dss.supplier_score import score_suppliers


# ── auto-init: chạy ETL + DSS nếu DB chưa tồn tại (dùng khi deploy cloud) ──
@st.cache_resource
def _auto_init():
    if not DB_PATH.exists():
        import sqlite3
        from etl.extractor import extract
        from etl.transformer import transform_all
        from etl.loader import load_to_warehouse
        with st.spinner("Khởi tạo dữ liệu lần đầu…"):
            extract(use_sample=True)
            transform_all()
            load_to_warehouse()
            run_dss()

_auto_init()

# ── cấu hình trang ─────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Hệ thống hỗ trợ quyết định mua hàng",
    page_icon="📦",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.title("Kế hoạch mua hàng — Hệ thống hỗ trợ quyết định (DSS)")
st.caption("Data Warehouse & Decision Support Systems | Demo")


# ── thanh điều khiển bên trái ───────────────────────────────────────────────
with st.sidebar:
    st.header("Điều khiển")

    run_btn = st.button("🔄 Chạy DSS Engine", type="primary", use_container_width=True)
    st.caption("Tính lại POH, cảnh báo đặt hàng và điểm nhà cung cấp.")

    st.divider()
    horizon = st.slider("Khoảng dự báo (ngày)", 7, 30, 30)
    st.divider()
    st.markdown("**Trọng số chấm điểm nhà cung cấp**")
    w_price = st.slider("Trọng số giá",              0.0, 1.0, 0.40, 0.05)
    w_lt    = st.slider("Trọng số thời gian giao hàng", 0.0, 1.0, 0.30, 0.05)
    w_rel   = st.slider("Trọng số độ tin cậy",       0.0, 1.0, 0.30, 0.05)
    total_w = w_price + w_lt + w_rel
    if abs(total_w - 1.0) > 0.01:
        st.warning(f"Tổng trọng số = {total_w:.2f} — cần bằng 1.0")


# ── hàm tải dữ liệu (có cache) ─────────────────────────────────────────────

@st.cache_data(ttl=60)
def load_inventory_overview() -> pd.DataFrame:
    conn = get_connection()
    df = pd.read_sql("""
        SELECT
            dm.material_code,
            dm.material_name,
            dm.material_group,
            dm.uom,
            dm.lead_time_default      AS lead_time_days,
            fi.on_hand_qty            AS current_stock,
            dm.safety_stock_default   AS safety_stock,
            fi.inventory_value,
            ROUND(fi.on_hand_qty / NULLIF(dm.safety_stock_default, 0) * 100, 1)
                                      AS stock_pct
        FROM   Fact_Inventory_Snap fi
        JOIN   Dim_Material        dm ON dm.rowid = fi.material_key
        ORDER  BY stock_pct ASC
    """, conn)
    conn.close()
    return df


@st.cache_data(ttl=60)
def load_poh(horizon_days: int) -> pd.DataFrame:
    return calculate_poh_all(horizon_days)


@st.cache_data(ttl=60)
def load_procurement_plan() -> pd.DataFrame:
    conn = get_connection()
    try:
        df = pd.read_sql("""
            SELECT
                dd.full_date          AS date,
                dm.material_code,
                dm.material_name,
                ds.supplier_name,
                fp.gross_requirement_qty,
                fp.beginning_on_hand_qty,
                fp.projected_on_hand_qty  AS poh,
                fp.safety_stock_qty       AS safety_stock,
                fp.net_requirement_qty,
                fp.recommended_order_qty,
                fp.lead_time_days,
                fp.shortage_flag
            FROM   Fact_Procurement_Plan fp
            JOIN   Dim_Date              dd ON dd.date_key  = fp.date_key
            JOIN   Dim_Material          dm ON dm.rowid     = fp.material_key
            LEFT   JOIN Dim_Supplier     ds ON ds.rowid     = fp.supplier_key
            ORDER  BY dm.material_code, dd.full_date
        """, conn)
    except Exception:
        df = pd.DataFrame()
    finally:
        conn.close()
    return df


@st.cache_data(ttl=60)
def load_supplier_scores(w_price: float, w_lt: float, w_rel: float) -> pd.DataFrame:
    # Truyền trọng số từ slider → score_suppliers() tính lại ngay lập tức
    return score_suppliers(w_price=w_price, w_lead_time=w_lt, w_reliability=w_rel)


# ── chạy DSS khi nhấn nút ──────────────────────────────────────────────────

if run_btn:
    with st.spinner("Đang chạy DSS Engine…"):
        run_dss(horizon_days=horizon)
    st.cache_data.clear()
    st.success("DSS Engine hoàn tất. Dashboard đã được cập nhật.")


# ── kiểm tra dữ liệu trong kho ─────────────────────────────────────────────

try:
    inv_df = load_inventory_overview()
    has_data = len(inv_df) > 0
except Exception:
    has_data = False

if not has_data:
    st.warning(
        "Chưa có dữ liệu trong kho. Hãy chạy `python main.py` trước, "
        "sau đó nhấn **Chạy DSS Engine** ở thanh bên."
    )
    st.stop()


# ── CÁC TAB ────────────────────────────────────────────────────────────────

tab1, tab2, tab3, tab4 = st.tabs([
    "Tổng quan tồn kho",
    "Dự báo POH",
    "Cảnh báo đặt hàng",
    "Nhà cung cấp",
])


# ════════════════════════════════════════════════════════════════════════════
# TAB 1 — Tổng quan tồn kho
# ════════════════════════════════════════════════════════════════════════════
with tab1:
    st.subheader("Trạng thái tồn kho hiện tại")

    col1, col2, col3, col4 = st.columns(4)

    total_items  = len(inv_df)
    critical_cnt = (inv_df["current_stock"] < inv_df["safety_stock"]).sum()
    warning_cnt  = (
        (inv_df["current_stock"] >= inv_df["safety_stock"]) &
        (inv_df["current_stock"] < inv_df["safety_stock"] * 1.2)
    ).sum()
    healthy_cnt  = total_items - critical_cnt - warning_cnt

    col1.metric("Tổng số nguyên liệu", total_items)
    col2.metric("🔴 Nguy hiểm (dưới safety stock)", int(critical_cnt))
    col3.metric("🟡 Cảnh báo (< 120% safety stock)", int(warning_cnt))
    col4.metric("🟢 Bình thường", int(healthy_cnt))

    st.divider()

    def _status(row):
        if row["current_stock"] < row["safety_stock"]:
            return "🔴 NGUY HIỂM"
        elif row["current_stock"] < row["safety_stock"] * 1.2:
            return "🟡 CẢNH BÁO"
        else:
            return "🟢 BÌNH THƯỜNG"

    display = inv_df.copy()
    display["status"] = display.apply(_status, axis=1)
    display["stock_pct"] = display["stock_pct"].apply(
        lambda x: f"{x:.0f}%" if pd.notna(x) else "—"
    )
    display["inventory_value"] = display["inventory_value"].apply(
        lambda x: f"{x:,.0f} VND" if pd.notna(x) else "—"
    )

    st.dataframe(
        display[[
            "material_code", "material_name", "material_group",
            "current_stock", "safety_stock", "stock_pct",
            "lead_time_days", "uom", "inventory_value", "status"
        ]].rename(columns={
            "material_code":  "Mã nguyên liệu",
            "material_name":  "Tên nguyên liệu",
            "material_group": "Nhóm",
            "current_stock":  "Tồn kho hiện tại",
            "safety_stock":   "Safety Stock",
            "stock_pct":      "% so với Safety Stock",
            "lead_time_days": "Lead Time (ngày)",
            "uom":            "Đơn vị",
            "inventory_value":"Giá trị tồn kho",
            "status":         "Trạng thái",
        }),
        use_container_width=True,
        hide_index=True,
    )

    fig = go.Figure()
    fig.add_bar(
        name="Tồn kho hiện tại",
        x=inv_df["material_code"],
        y=inv_df["current_stock"],
        marker_color=[
            "#e74c3c" if r["current_stock"] < r["safety_stock"]
            else "#f39c12" if r["current_stock"] < r["safety_stock"] * 1.2
            else "#2ecc71"
            for _, r in inv_df.iterrows()
        ],
    )
    fig.add_bar(
        name="Safety Stock",
        x=inv_df["material_code"],
        y=inv_df["safety_stock"],
        marker_color="rgba(0,0,0,0.15)",
    )
    fig.update_layout(
        barmode="overlay",
        title="Tồn kho hiện tại so với Safety Stock",
        xaxis_title="Nguyên liệu",
        yaxis_title="Số lượng (KG)",
        legend=dict(orientation="h"),
        height=400,
    )
    st.plotly_chart(fig, use_container_width=True)


# ════════════════════════════════════════════════════════════════════════════
# TAB 2 — Dự báo POH
# ════════════════════════════════════════════════════════════════════════════
with tab2:
    st.subheader("Dự báo POH (Projected On-Hand) — Khoảng 30 ngày")

    poh_all = load_poh(horizon)

    if poh_all.empty:
        st.info("Hãy nhấn 'Chạy DSS Engine' để tính toán dự báo POH.")
    else:
        materials = sorted(poh_all["material_code"].unique())
        selected_mat = st.selectbox("Chọn nguyên liệu", materials, key="poh_mat")

        poh_sub = poh_all[poh_all["material_code"] == selected_mat].copy()
        poh_sub["date"] = pd.to_datetime(poh_sub["date"])

        safety_val = float(poh_sub["safety_stock"].iloc[0])

        fig2 = go.Figure()

        shortage_days = poh_sub[poh_sub["shortage_flag"] == 1]
        if not shortage_days.empty:
            fig2.add_vrect(
                x0=shortage_days["date"].min(),
                x1=shortage_days["date"].max(),
                fillcolor="rgba(231,76,60,0.10)",
                line_width=0,
                annotation_text="⚠️ Vùng thiếu hàng",
                annotation_position="top left",
            )

        fig2.add_scatter(
            x=poh_sub["date"], y=poh_sub["poh"],
            mode="lines+markers",
            name="POH dự báo",
            line=dict(color="#3498db", width=2),
            marker=dict(size=4),
        )

        fig2.add_hline(
            y=safety_val,
            line_dash="dash",
            line_color="#e74c3c",
            annotation_text=f"Safety Stock ({safety_val:,.0f})",
            annotation_position="bottom right",
        )

        fig2.add_bar(
            x=poh_sub["date"], y=poh_sub["daily_demand"],
            name="Nhu cầu hàng ngày",
            marker_color="rgba(52,152,219,0.25)",
            yaxis="y2",
        )

        fig2.update_layout(
            title=f"Dự báo POH — {selected_mat}",
            xaxis_title="Ngày",
            yaxis=dict(title="Tồn kho (KG)", side="left"),
            yaxis2=dict(title="Nhu cầu hàng ngày (KG)", side="right",
                        overlaying="y", showgrid=False),
            legend=dict(orientation="h"),
            height=450,
        )
        st.plotly_chart(fig2, use_container_width=True)

        first_short = (
            poh_sub[poh_sub["shortage_flag"] == 1]["date"].min()
            if not shortage_days.empty else None
        )
        col_a, col_b, col_c = st.columns(3)
        col_a.metric("Tồn kho ban đầu", f"{poh_sub['beginning_poh'].iloc[0]:,.0f} KG")
        col_b.metric("Safety Stock", f"{safety_val:,.0f} KG")
        col_c.metric(
            "Ngày thiếu hàng đầu tiên",
            first_short.strftime("%d/%m/%Y") if first_short else "Không có trong kỳ dự báo"
        )

        with st.expander("📋 Bảng chi tiết theo ngày"):
            st.dataframe(
                poh_sub[["date", "beginning_poh", "daily_demand",
                          "poh", "safety_stock", "shortage_flag"]]
                .rename(columns={
                    "date":          "Ngày",
                    "beginning_poh": "Tồn kho đầu ngày",
                    "daily_demand":  "Nhu cầu trong ngày",
                    "poh":           "POH cuối ngày",
                    "safety_stock":  "Safety Stock",
                    "shortage_flag": "Thiếu hàng?",
                }),
                use_container_width=True,
                hide_index=True,
            )


# ════════════════════════════════════════════════════════════════════════════
# TAB 3 — Cảnh báo đặt hàng
# ════════════════════════════════════════════════════════════════════════════
with tab3:
    st.subheader("Cảnh báo đặt hàng")

    alerts = get_reorder_alerts()

    if alerts.empty:
        st.success("✅ Không có nguyên liệu nào cần đặt hàng trong kỳ dự báo.")
    else:
        overdue_cnt = int(alerts["overdue"].sum()) if "overdue" in alerts.columns else 0
        col_x, col_y = st.columns(2)
        col_x.metric("Số nguyên liệu cần đặt hàng", len(alerts))
        col_y.metric("Đơn hàng quá hạn (cần đặt ngay hôm nay!)", overdue_cnt)

        st.divider()

        for _, row in alerts.iterrows():
            severity = "🔴" if row.get("overdue") else "🟡"
            with st.container():
                st.markdown(
                    f"{severity} **{row['material_code']}** — {row.get('material_name', '')}"
                )
                c1, c2, c3, c4, c5 = st.columns(5)
                c1.metric("POH hiện tại",
                          f"{row.get('projected_on_hand_qty', 0):,.0f} KG")
                c2.metric("Safety Stock",
                          f"{row.get('safety_stock_qty', 0):,.0f} KG")
                c3.metric("Ngày thiếu hàng đầu tiên",
                          str(row["first_shortage_date"])[:10]
                          if pd.notna(row.get("first_shortage_date")) else "—")
                c4.metric("Cần đặt hàng trước ngày",
                          str(row.get("order_by_date", "—"))[:10])
                c5.metric("Số lượng đề xuất",
                          f"{row.get('recommended_order_qty', 0):,.0f} KG")

                st.caption(
                    f"Nhà cung cấp đề xuất: **{row.get('recommended_supplier', 'N/A')}** "
                    f"(Lead time: {row.get('lead_time_days', '—')} ngày)"
                )
                st.divider()

        csv_export = alerts.to_csv(index=False).encode()
        st.download_button(
            "⬇️ Tải danh sách đặt hàng (CSV)",
            data=csv_export,
            file_name="canh_bao_dat_hang.csv",
            mime="text/csv",
        )


# ════════════════════════════════════════════════════════════════════════════
# TAB 4 — Xếp hạng nhà cung cấp
# ════════════════════════════════════════════════════════════════════════════
with tab4:
    st.subheader("Xếp hạng nhà cung cấp theo nguyên liệu")

    scored = load_supplier_scores(w_price=w_price, w_lt=w_lt, w_rel=w_rel)

    if scored.empty:
        st.info("Hãy nhấn 'Chạy DSS Engine' để tính điểm nhà cung cấp.")
    else:
        mat_list = sorted(scored["material_code"].unique())
        sel_mat  = st.selectbox("Chọn nguyên liệu", mat_list, key="sup_mat")
        sub      = scored[scored["material_code"] == sel_mat].copy()
        sub      = sub.sort_values("supplier_score", ascending=False)

        sub_melt = sub[["supplier_name",
                        "price_score", "lead_time_score",
                        "reliability_score_norm"]].melt(
            id_vars="supplier_name",
            var_name="Tiêu chí",
            value_name="Điểm",
        )
        component_labels = {
            "price_score":            f"Giá (×{w_price:.0%})",
            "lead_time_score":        f"Lead Time (×{w_lt:.0%})",
            "reliability_score_norm": f"Độ tin cậy (×{w_rel:.0%})",
        }
        sub_melt["Tiêu chí"] = sub_melt["Tiêu chí"].map(component_labels)

        fig3 = px.bar(
            sub_melt,
            x="supplier_name", y="Điểm", color="Tiêu chí",
            barmode="group",
            title=f"Phân tích điểm theo tiêu chí — {sel_mat}",
            color_discrete_map={
                component_labels["price_score"]:            "#3498db",
                component_labels["lead_time_score"]:        "#2ecc71",
                component_labels["reliability_score_norm"]: "#e67e22",
            },
        )
        fig3.update_layout(
            xaxis_title="Nhà cung cấp",
            yaxis_title="Điểm thành phần (0–1)",
            yaxis_range=[0, 1],
            legend_title="Tiêu chí",
            height=380,
        )
        st.plotly_chart(fig3, use_container_width=True)

        fig4 = go.Figure(go.Bar(
            x=sub["supplier_name"],
            y=sub["supplier_score"],
            text=sub["supplier_score"].apply(lambda x: f"{x:.1f}"),
            textposition="outside",
            marker_color=[
                "#2ecc71" if row["recommended"] == 1 else "#95a5a6"
                for _, row in sub.iterrows()
            ],
        ))
        fig4.update_layout(
            title=f"Tổng điểm có trọng số — {sel_mat}  (xanh = được đề xuất)",
            xaxis_title="Nhà cung cấp",
            yaxis_title="Tổng điểm (thang 0–100)",
            yaxis_range=[0, 110],
            height=320,
        )
        st.plotly_chart(fig4, use_container_width=True)

        show_cols = {
            "supplier_name":           "Nhà cung cấp",
            "supplier_type":           "Phân loại",
            "unit_price":              "Đơn giá (VND)",
            "lead_time_days":          "Lead Time (ngày)",
            "min_order_qty":           "MOQ",
            "reliability_score":       "Độ tin cậy",
            "price_score":             "Điểm giá (0–1)",
            "lead_time_score":         "Điểm lead time (0–1)",
            "reliability_score_norm":  "Điểm độ tin cậy (0–1)",
            "supplier_score":          "⭐ Tổng điểm (0–100)",
        }
        display4 = sub[[c for c in show_cols if c in sub.columns]].rename(columns=show_cols)
        display4["Đơn giá (VND)"] = display4["Đơn giá (VND)"].apply(
            lambda x: f"{x:,.0f}" if pd.notna(x) else "—"
        )
        display4["Độ tin cậy"] = display4["Độ tin cậy"].apply(
            lambda x: f"{x:.0%}" if pd.notna(x) else "—"
        )
        st.dataframe(display4, use_container_width=True, hide_index=True)

        best = sub.iloc[0]
        st.success(
            f"✅ **Nhà cung cấp được đề xuất cho {sel_mat}:** "
            f"{best['supplier_name']} "
            f"(Tổng điểm: **{best['supplier_score']:.1f}/100** | "
            f"Đơn giá: {best['unit_price']:,.0f} VND | "
            f"Lead time: {best['lead_time_days']} ngày | "
            f"Độ tin cậy: {best['reliability_score']:.0%})"
        )
