"""
DSS Procurement Planning — CLI Entry Point
==========================================

Usage:
  python main.py                     # auto-detect Excel in current dir
  python main.py --excel path/to/file.xlsx
  python main.py --use-sample        # skip Excel, use generated sample data
  python main.py --use-sample --run-dss  # also run DSS engine after load

After loading, launch the dashboard:
  streamlit run app/dashboard.py
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# project root on PYTHONPATH so all modules resolve
sys.path.insert(0, str(Path(__file__).resolve().parent))


DEFAULT_EXCEL = "2. Production Planning - Final (2).xlsx"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="DSS Procurement Planning — ETL + Warehouse loader"
    )
    parser.add_argument(
        "--excel", type=str, default=DEFAULT_EXCEL,
        help=f"Path to input Excel file (default: {DEFAULT_EXCEL})"
    )
    parser.add_argument(
        "--use-sample", action="store_true",
        help="Skip Excel extraction and use auto-generated sample data"
    )
    parser.add_argument(
        "--run-dss", action="store_true",
        help="Run the DSS engine (POH + procurement plan) after loading"
    )
    args = parser.parse_args()

    print("=" * 55)
    print("  DSS Procurement Planning System")
    print("=" * 55)

    # ── Step 1: Extract ──────────────────────────────────────────────────
    print("\n[1/4] Extracting data...")
    from etl.extractor import extract
    extract(
        excel_path=args.excel if not args.use_sample else None,
        use_sample=args.use_sample,
    )

    # ── Step 2: Validate ─────────────────────────────────────────────────
    print("\n[2/4] Validating schemas...")
    from etl.validator import validate_all
    issues = validate_all()
    if issues:
        print("  WARNING — schema issues detected:")
        for issue in issues:
            print(f"    ✗ {issue}")
    else:
        print("  ✓ All schemas valid.")

    # ── Step 3: Transform ────────────────────────────────────────────────
    print("\n[3/4] Transforming data...")
    from etl.transformer import transform_all
    transform_all()

    # ── Step 4: Load ─────────────────────────────────────────────────────
    print("\n[4/4] Loading to data warehouse...")
    from etl.loader import load_to_warehouse
    load_to_warehouse()

    # ── Optional: run DSS ─────────────────────────────────────────────────
    if args.run_dss:
        print("\n[DSS] Running DSS engine...")
        from dss.reorder import run_dss
        plan = run_dss()
        print(f"\n  Procurement plan generated: {len(plan)} rows")

        alerts_df = plan[plan["shortage_flag"] == 1]
        if not alerts_df.empty:
            critical = alerts_df["material_code"].nunique()
            print(f"\n  ⚠️  REORDER ALERTS: {critical} material(s) will breach safety stock")
            for mat in alerts_df["material_code"].unique():
                row = alerts_df[alerts_df["material_code"] == mat].iloc[0]
                print(
                    f"     • {mat:12s}  first shortage: {row['date']}"
                    f"  | order qty: {row['recommended_order_qty']:,.0f}"
                    f"  | supplier: {row.get('supplier_name', 'N/A')}"
                )
        else:
            print("\n  ✓ No shortage alerts within the projection horizon.")

    print("\n" + "=" * 55)
    print("  Done!")
    print("  Launch dashboard:  streamlit run app/dashboard.py")
    print("=" * 55)


if __name__ == "__main__":
    main()
