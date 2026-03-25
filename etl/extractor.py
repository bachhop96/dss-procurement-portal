"""
ETL Step 1 — Extractor
======================
Reads the source Excel file and writes 5 clean CSVs to data/csv/:
  - materials.csv   → Dim_Material
  - suppliers.csv   → Dim_Supplier + Supplier_Item
  - products.csv    → Dim_Product
  - bom.csv         → Bridge_BOM
  - mps.csv         → Fact_MPS  (daily production plan / customer demand)

Falls back to sample data when:
  - use_sample=True is passed, OR
  - the Excel file is missing / a sheet cannot be parsed.

Excel sheet mapping (for "2. Production Planning - Final (2).xlsx"):
  Sheet "3.Thống kê tổng hợp NCC"  → suppliers / supplier_item
  Sheet "1. Direct Material …"      → materials + BOM
  Sheet "1. Item code"              → products
  Sheet "8.Customer demand"         → MPS (finished-goods demand proxy)
  Sheet "Thống kê giao hàng"        → delivery history → reliability score
"""

from __future__ import annotations

import warnings
from pathlib import Path
from datetime import date, timedelta

import pandas as pd

warnings.filterwarnings("ignore", category=UserWarning, module="openpyxl")

CSV_DIR = Path("data/csv")
SAMPLE_DIR = Path("data/sample")


# ── helpers ────────────────────────────────────────────────────────────────

def _save(df: pd.DataFrame, name: str, dest: Path = CSV_DIR) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / f"{name}.csv"
    df.to_csv(path, index=False)
    print(f"    saved {len(df):>4} rows → {path}")


def _read_sheet(wb_path: str, sheet: str, header: int = 0) -> pd.DataFrame | None:
    """Read one sheet; return None on any error."""
    try:
        return pd.read_excel(wb_path, sheet_name=sheet, header=header)
    except Exception:
        return None


# ── real-Excel parsers ─────────────────────────────────────────────────────

def _parse_materials(wb_path: str) -> pd.DataFrame | None:
    """
    Sheet "1. Direct Material (MasterData)", master-data sub-table.
    Layout: rows 0-1 are merged/group headers; row 1 is the actual header row.
    Master data section starts at column index 25.
    """
    try:
        raw = pd.read_excel(wb_path,
                            sheet_name="1. Direct Material (MasterData)",
                            header=None)
        # Row 1 (0-indexed) contains actual column names
        # Master data block: cols 25–31 (Product number, MOQ, LT, DVT, SS, Max)
        # We identify the block by finding 'Product number' in row 1
        header_row = raw.iloc[1].tolist()
        # find the column index of 'Product number' in the master data section (after col 20)
        col_start = None
        for i, val in enumerate(header_row):
            if i > 20 and str(val).strip() == "Product number":
                col_start = i
                break
        if col_start is None:
            return None

        col_map = {
            col_start:     "material_code",
            col_start + 1: "min_order_qty",
            col_start + 2: "lead_time_default",
            col_start + 3: "uom",
            col_start + 4: "safety_stock_default",
            col_start + 5: "max_stock",
        }

        data = raw.iloc[3:, list(col_map.keys())].copy()
        data.columns = list(col_map.values())
        data = data.dropna(subset=["material_code"])
        data = data[data["material_code"].astype(str).str.startswith("DM")]

        # derive name from item-code sheet if possible
        items = _read_sheet(wb_path, "1. Item code", header=0)
        if items is not None:
            items.columns = [str(c).strip() for c in items.columns]
            code_col = items.columns[0]
            name_col = items.columns[1] if len(items.columns) > 1 else None
            type_col = items.columns[2] if len(items.columns) > 2 else None
            if name_col:
                name_map = dict(zip(items[code_col].astype(str),
                                    items[name_col].astype(str)))
                data["material_name"] = data["material_code"].astype(str).map(name_map)
            if type_col:
                group_map = dict(zip(items[code_col].astype(str),
                                     items[type_col].astype(str)))
                data["material_group"] = data["material_code"].astype(str).map(group_map)

        data["lead_time_default"] = pd.to_numeric(
            data["lead_time_default"], errors="coerce").fillna(3).astype(int)
        data["safety_stock_default"] = pd.to_numeric(
            data["safety_stock_default"], errors="coerce").fillna(0)
        data["max_stock"] = pd.to_numeric(
            data["max_stock"], errors="coerce").fillna(0)
        data["min_order_qty"] = pd.to_numeric(
            data["min_order_qty"], errors="coerce").fillna(0)

        data = data.reset_index(drop=True)
        return data[["material_code", "material_name", "material_group",
                     "uom", "safety_stock_default", "max_stock",
                     "lead_time_default", "min_order_qty"]].head(20)
    except Exception:
        return None


def _parse_suppliers(wb_path: str) -> pd.DataFrame | None:
    """
    Sheet "3.Thống kê tổng hợp NCC" — supplier × material mapping.
    Joined with "Thống kê giao hàng" for reliability scores.
    """
    try:
        raw = pd.read_excel(wb_path,
                            sheet_name="3.Thống kê tổng hợp NCC",
                            header=0)
        raw.columns = [str(c).strip().replace("\n", " ") for c in raw.columns]

        col_map = {
            raw.columns[0]: "material_code",
            raw.columns[1]: "material_name",
            raw.columns[2]: "supplier_number",
            raw.columns[3]: "supplier_name",
            raw.columns[4]: "location",
            raw.columns[5]: "uom",
            raw.columns[6]: "min_order_qty",
            raw.columns[7]: "unit_price",
            raw.columns[8]: "lead_time_min",
            raw.columns[9]: "lead_time_max",
            raw.columns[10]: "priority",
        }
        df = raw.rename(columns=col_map)[list(col_map.values())].copy()
        df = df.dropna(subset=["material_code", "supplier_number"])
        df = df[df["material_code"].astype(str).str.startswith("DM")]

        # average lead time
        df["lead_time_min"] = pd.to_numeric(df["lead_time_min"], errors="coerce").fillna(2)
        df["lead_time_max"] = pd.to_numeric(df["lead_time_max"], errors="coerce").fillna(5)
        df["lead_time_days"] = ((df["lead_time_min"] + df["lead_time_max"]) / 2).round().astype(int)
        df["unit_price"] = pd.to_numeric(df["unit_price"], errors="coerce").fillna(0)
        df["min_order_qty"] = pd.to_numeric(df["min_order_qty"], errors="coerce").fillna(0)

        # reliability from delivery history
        reliability = _parse_reliability(wb_path)
        if reliability is not None:
            df = df.merge(reliability, on="supplier_name", how="left")
            df["reliability_score"] = df["reliability_score"].fillna(0.85)
        else:
            # fallback: Core=0.95, Cost=0.88, Backup=0.75
            priority_map = {"Core": 0.95, "Cost": 0.88, "Backup": 0.75}
            df["reliability_score"] = (
                df["priority"].map(priority_map).fillna(0.80)
            )

        df["supplier_type"] = df["priority"].map(
            {"Core": "Primary", "Cost": "Secondary", "Backup": "Backup"}
        ).fillna("Secondary")
        df["preferred_flag"] = (df["priority"] == "Core").astype(int)

        return df.reset_index(drop=True)
    except Exception:
        return None


def _parse_reliability(wb_path: str) -> pd.DataFrame | None:
    """
    Sheet "Thống kê giao hàng" — compute per-supplier reliability (0-1).
    Uses 'On-time' column: mean on-time rate per supplier.
    """
    try:
        raw = pd.read_excel(wb_path,
                            sheet_name="Thống kê giao hàng",
                            header=0)
        raw.columns = [str(c).strip() for c in raw.columns]
        raw = raw.dropna(subset=["Supplier"])

        # Map abbreviation → full name via supplier sheet
        sup_raw = _read_sheet(wb_path, "2. Supplier", header=0)
        if sup_raw is not None:
            sup_raw.columns = [str(c).strip() for c in sup_raw.columns]
            # col 0 = supplier number, col 1 = supplier name
            sup_map = dict(zip(
                sup_raw.iloc[:, 1].astype(str).str.upper(),
                sup_raw.iloc[:, 1].astype(str)
            ))
        else:
            sup_map = {}

        raw["On-time"] = pd.to_numeric(raw.get("On-time", 0), errors="coerce").fillna(0)
        raw["Defect %"] = pd.to_numeric(raw.get("Defect %", 0), errors="coerce").fillna(0)

        # reliability = on-time rate × (1 - avg defect rate)
        grp = raw.groupby("Supplier").agg(
            on_time_rate=("On-time", "mean"),
            avg_defect=("Defect %", "mean")
        ).reset_index()
        grp["reliability_score"] = (
            grp["on_time_rate"] * (1 - grp["avg_defect"])
        ).clip(0, 1)

        # try to match abbreviation to full supplier names from supplier sheet
        sup_full = _read_sheet(wb_path, "2. Supplier", header=0)
        if sup_full is not None:
            sup_full.columns = [str(c).strip() for c in sup_full.columns]
            name_col = sup_full.columns[1]
            sup_names = sup_full[name_col].dropna().astype(str).tolist()

            def match_full_name(abbrev: str) -> str:
                abbrev_up = abbrev.upper()
                for name in sup_names:
                    if abbrev_up in name.upper():
                        return name
                return abbrev

            grp["supplier_name"] = grp["Supplier"].apply(match_full_name)
        else:
            grp["supplier_name"] = grp["Supplier"]

        return grp[["supplier_name", "reliability_score"]]
    except Exception:
        return None


def _parse_products(wb_path: str) -> pd.DataFrame | None:
    """Sheet "1. Item code" — all products (finished goods)."""
    try:
        raw = pd.read_excel(wb_path, sheet_name="1. Item code", header=0)
        raw.columns = [str(c).strip() for c in raw.columns]
        raw = raw.dropna(subset=[raw.columns[0]])

        df = pd.DataFrame({
            "product_code": raw.iloc[:, 0].astype(str),
            "product_name": raw.iloc[:, 1].astype(str) if raw.shape[1] > 1 else "",
            "product_type": raw.iloc[:, 2].astype(str) if raw.shape[1] > 2 else "",
            "uom": raw.iloc[:, 4].astype(str) if raw.shape[1] > 4 else "EA",
            "category": raw.iloc[:, 3].astype(str) if raw.shape[1] > 3 else "",
        })
        # Keep only finished-good codes (start with TI or TP or TIUB)
        df = df[
            df["product_code"].str.startswith(("TI", "TP", "TIUB"))
        ].head(30).reset_index(drop=True)
        return df
    except Exception:
        return None


def _parse_mps(wb_path: str) -> pd.DataFrame | None:
    """
    Sheet "8.Customer demand" — daily demand per finished product.
    Layout: row 0 = section header; row 1 = column names; row 2 = descriptions.
    Relevant cols: Mã sản phẩm, Ngày nhận đơn (order date), Số lượng (qty).
    We treat each order as a daily production requirement.
    """
    try:
        raw = pd.read_excel(wb_path,
                            sheet_name="8.Customer demand",
                            header=None)
        # Row 1 (0-indexed) has column names
        col_headers = raw.iloc[1].tolist()
        data = raw.iloc[3:].copy()
        data.columns = col_headers
        data.columns = [str(c).strip() if c else f"col_{i}"
                        for i, c in enumerate(data.columns)]

        # Find relevant columns by Vietnamese names
        def find_col(candidates):
            for c in candidates:
                if c in data.columns:
                    return c
            return None

        item_col = find_col(["Mã sản phẩm", "mã tp"])
        date_col = find_col(["Ngày nhận đơn", "Kỳ hạn"])
        qty_col  = find_col(["Số lượng"])

        if not all([item_col, qty_col]):
            return None

        df = data[[item_col, date_col, qty_col]].copy() if date_col else data[[item_col, qty_col]].copy()
        df.columns = (["product_code", "demand_date", "planned_qty"]
                      if date_col else ["product_code", "planned_qty"])
        df = df.dropna(subset=["product_code", "planned_qty"])
        df["product_code"] = df["product_code"].astype(str).str.strip()
        df = df[df["product_code"].str.startswith(("TI", "TP", "TIUB"))]
        df["planned_qty"] = pd.to_numeric(df["planned_qty"], errors="coerce").fillna(0)

        if "demand_date" in df.columns:
            df["demand_date"] = pd.to_datetime(df["demand_date"], errors="coerce")
            # Shift dates to be relative to today (keep day-of-year pattern)
            today = pd.Timestamp.today().normalize()
            if df["demand_date"].notna().any():
                min_date = df["demand_date"].min()
                shift = today - min_date
                df["demand_date"] = df["demand_date"] + shift
        else:
            # distribute evenly across next 30 days
            today = pd.Timestamp.today().normalize()
            dates = [today + timedelta(days=i % 30) for i in range(len(df))]
            df["demand_date"] = dates

        df["demand_date"] = df["demand_date"].dt.strftime("%Y-%m-%d")
        df["released_qty"] = 0
        df["completed_qty"] = 0
        return df.reset_index(drop=True).head(200)
    except Exception:
        return None


# ── sample-data generator ──────────────────────────────────────────────────

def _generate_samples() -> None:
    """
    Create realistic sample CSVs in data/sample/.
    Uses actual item/supplier codes observed in the real Excel file.
    Stock levels are deliberately mixed (some healthy, some critical)
    so the DSS demo shows meaningful reorder alerts.
    """
    today = date.today()

    # ── materials ──────────────────────────────────────────────────────────
    materials = pd.DataFrame([
        # code,    name,                  group,           uom, ss,    max,    lt, moq
        ("DM001", "TUMA-B",  "Base Resin Black",  "KG", 10000, 30000, 3, 5000),
        ("DM002", "TUMA-BU", "Base Resin Blue",   "KG",  8000, 25000, 2, 5000),
        ("DM003", "TUMA-W",  "Base Resin White",  "KG", 10000, 30000, 3, 5000),
        ("DM004", "TUMB-1",  "Color Mix Black",   "KG",  3000, 10000, 4, 2000),
        ("DM005", "TUMB-2",  "Color Mix Blue",    "KG",  3000, 10000, 4, 2000),
        ("DM006", "TUMB-W",  "Color Mix White",   "KG",  2500,  8000, 3, 2000),
    ], columns=["material_code", "material_name", "material_group",
                "uom", "safety_stock_default", "max_stock",
                "lead_time_default", "min_order_qty"])
    _save(materials, "materials", SAMPLE_DIR)

    # ── inventory (current snapshot) ─────────────────────────────────────
    # Mix: DM001 healthy, DM002 BELOW safety, DM003 about to breach,
    #      DM004 OK, DM005 BELOW safety, DM006 OK
    inventory = pd.DataFrame([
        # code,    current_stock, unit_cost,  as_of_date
        ("DM001",  5000,  75000.0, today),
        ("DM002",     0,  73000.0, today),   # BELOW safety 8000
        ("DM003", 12000,  74000.0, today),   # will breach in ~10 days
        ("DM004",  4500,  80000.0, today),
        ("DM005",  2200,  82000.0, today),   # BELOW safety 3000
        ("DM006",  3500,  78000.0, today),
    ], columns=["material_code", "current_stock", "unit_cost", "as_of_date"])
    _save(inventory, "inventory", SAMPLE_DIR)

    # ── suppliers ─────────────────────────────────────────────────────────
    suppliers = pd.DataFrame([
        # sup_num, name,                   type,        preferred, location
        ("100001", "Á Đông ADG",           "Primary",   1, "TP.HCM"),
        ("100002", "Hữu Duyên Thành",      "Secondary", 0, "TP.HCM"),
        ("100003", "Nhựa Đông Á",          "Secondary", 0, "Bình Dương"),
        ("100004", "Polyme Việt",          "Backup",    0, "Đồng Nai"),
        ("100005", "TPC Vina",             "Primary",   1, "TP.HCM"),
    ], columns=["supplier_number", "supplier_name", "supplier_type",
                "preferred_flag", "location"])
    _save(suppliers, "suppliers", SAMPLE_DIR)

    # ── supplier_item (price, lead time, reliability per supplier×material) ─
    supplier_items = pd.DataFrame([
        # sup_num,  mat_code, price,  lt,  moq,   reliability
        ("100001", "DM001", 75000.0, 3, 5000, 0.95),
        ("100002", "DM001", 73000.0, 2, 5000, 0.88),
        ("100003", "DM001", 74500.0, 4, 3000, 0.80),
        ("100001", "DM002", 75000.0, 3, 5000, 0.95),
        ("100002", "DM002", 72000.0, 2, 5000, 0.88),
        ("100005", "DM002", 71500.0, 3, 5000, 0.92),
        ("100001", "DM003", 74000.0, 3, 5000, 0.95),
        ("100003", "DM003", 72500.0, 4, 3000, 0.80),
        ("100005", "DM003", 73000.0, 3, 5000, 0.92),
        ("100002", "DM004", 80000.0, 2, 2000, 0.88),
        ("100004", "DM004", 77000.0, 5, 2000, 0.75),
        ("100002", "DM005", 82000.0, 2, 2000, 0.88),
        ("100004", "DM005", 79000.0, 5, 2000, 0.75),
        ("100001", "DM006", 78000.0, 3, 2000, 0.95),
        ("100003", "DM006", 76500.0, 4, 2000, 0.80),
    ], columns=["supplier_number", "material_code", "unit_price",
                "lead_time_days", "min_order_qty", "reliability_score"])
    _save(supplier_items, "supplier_items", SAMPLE_DIR)

    # ── products ──────────────────────────────────────────────────────────
    products = pd.DataFrame([
        ("TIUB01B-20",  "Plastic Pipe 1.0mm 20m",  "Finished Good", "EA", "01", "Pipe"),
        ("TIUB01B-100", "Plastic Pipe 1.0mm 100m", "Finished Good", "EA", "01", "Pipe"),
        ("TIUB01B-500", "Plastic Pipe 1.0mm 500m", "Finished Good", "EA", "01", "Pipe"),
        ("TIUB02B-100", "Plastic Pipe 2.0mm 100m", "Finished Good", "EA", "02", "Pipe"),
        ("TIUB02B-500", "Plastic Pipe 2.0mm 500m", "Finished Good", "EA", "02", "Pipe"),
        ("TIUB01BU-100","Plastic Pipe 1.0mm Blue 100m","Finished Good","EA","01","Pipe"),
        ("TIUB02W-100", "Plastic Pipe 2.0mm White 100m","Finished Good","EA","02","Pipe"),
    ], columns=["product_code", "product_name", "product_type",
                "uom", "sizespec", "category"])
    _save(products, "products", SAMPLE_DIR)

    # ── BOM (qty of material per 1 finished product) ──────────────────────
    # Rule: material KG = length(m) × diameter_factor × (1 + scrap 2%)
    bom = pd.DataFrame([
        # product,         material, qty_per_unit, scrap
        ("TIUB01B-20",   "DM001", 0.90,  0.02),  # 0.045 kg/m × 20m
        ("TIUB01B-100",  "DM001", 4.50,  0.02),  # 0.045 × 100
        ("TIUB01B-500",  "DM001", 22.50, 0.02),  # 0.045 × 500
        ("TIUB02B-100",  "DM001", 5.40,  0.02),  # 0.054 × 100
        ("TIUB02B-500",  "DM001", 27.00, 0.02),
        ("TIUB01BU-100", "DM002", 4.50,  0.02),  # blue resin
        ("TIUB02W-100",  "DM003", 5.40,  0.02),  # white resin
        ("TIUB01B-100",  "DM004", 0.10,  0.01),  # small color additive
        ("TIUB01BU-100", "DM005", 0.10,  0.01),
        ("TIUB02W-100",  "DM006", 0.10,  0.01),
    ], columns=["product_code", "material_code",
                "qty_per_finished_product", "scrap_factor"])
    _save(bom, "bom", SAMPLE_DIR)

    # ── MPS — daily production plan for next 30 days ───────────────────────
    # Qty per product per day (realistic production volumes)
    daily_plan = {
        "TIUB01B-100":  160,
        "TIUB01B-500":  20,
        "TIUB02B-100":  30,
        "TIUB01BU-100": 25,
        "TIUB02W-100":  15,
        "TIUB01B-20":   80,
        "TIUB02B-500":  10,
    }
    rows = []
    for i in range(30):
        d = (today + timedelta(days=i)).isoformat()
        for prod, qty in daily_plan.items():
            import random
            variance = random.randint(-5, 5)
            rows.append({
                "product_code": prod,
                "demand_date": d,
                "planned_qty": max(0, qty + variance),
                "released_qty": 0,
                "completed_qty": 0,
            })
    mps = pd.DataFrame(rows)
    _save(mps, "mps", SAMPLE_DIR)

    print("  Sample CSVs generated in data/sample/")


# ── main entry point ───────────────────────────────────────────────────────

def extract(excel_path: str | None = None, use_sample: bool = False) -> None:
    """
    Main extractor entry point.
    1. If use_sample → copy sample CSVs to data/csv/
    2. Else try to parse real Excel → write to data/csv/
    3. If any table fails → fall back to sample for that table.
    """
    # Always generate samples (they double as docs and fallback)
    _generate_samples()

    if use_sample:
        _copy_samples_to_csv()
        return

    if not excel_path or not Path(excel_path).exists():
        print(f"  Excel not found ({excel_path}). Using sample data.")
        _copy_samples_to_csv()
        return

    print(f"  Reading Excel: {excel_path}")
    extracted_any = False

    # materials
    mat = _parse_materials(excel_path)
    if mat is not None and len(mat) > 0:
        _save(mat, "materials")
        # Inventory snapshot: join with sample inventory
        # (real file has no clean current_stock column; use sample values)
        sample_inv = pd.read_csv(SAMPLE_DIR / "inventory.csv")
        merged_inv = mat[["material_code"]].merge(
            sample_inv, on="material_code", how="left"
        ).fillna({"current_stock": 5000, "unit_cost": 75000})
        merged_inv["as_of_date"] = date.today().isoformat()
        _save(merged_inv, "inventory")
        extracted_any = True
    else:
        print("  materials: parse failed → using sample")
        _copy_one("materials")
        _copy_one("inventory")

    # suppliers
    sup = _parse_suppliers(excel_path)
    if sup is not None and len(sup) > 0:
        # split into dim_supplier and supplier_items
        dim_sup = sup[["supplier_number", "supplier_name",
                       "supplier_type", "preferred_flag",
                       "location"]].drop_duplicates("supplier_number")
        _save(dim_sup, "suppliers")

        si = sup[["supplier_number", "material_code",
                  "unit_price", "lead_time_days",
                  "min_order_qty", "reliability_score"]]
        _save(si, "supplier_items")
        extracted_any = True
    else:
        print("  suppliers: parse failed → using sample")
        _copy_one("suppliers")
        _copy_one("supplier_items")

    # products
    prod = _parse_products(excel_path)
    if prod is not None and len(prod) > 0:
        _save(prod, "products")
        extracted_any = True
    else:
        print("  products: parse failed → using sample")
        _copy_one("products")

    # bom — always use sample (BOM is spread across complex nested sheets)
    _copy_one("bom")

    # MPS / customer demand
    mps = _parse_mps(excel_path)
    if mps is not None and len(mps) > 0:
        _save(mps, "mps")
        extracted_any = True
    else:
        print("  mps: parse failed → using sample")
        _copy_one("mps")

    if extracted_any:
        print("  Extraction from Excel complete.")


def _copy_samples_to_csv() -> None:
    for name in ["materials", "inventory", "suppliers",
                 "supplier_items", "products", "bom", "mps"]:
        _copy_one(name)


def _copy_one(name: str) -> None:
    src = SAMPLE_DIR / f"{name}.csv"
    if src.exists():
        dst = CSV_DIR / f"{name}.csv"
        CSV_DIR.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
        print(f"    copied sample → {dst}")
