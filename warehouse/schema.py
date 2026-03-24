"""
Warehouse DDL — matches the star schema in fact-table-schema.jpg.

Tables (exact names from diagram):
  Dimensions : Dim_Date, Dim_Material, Dim_Supplier, Dim_Product
  Bridge     : Bridge_BOM
  Facts      : Fact_MPS, Fact_Inventory_Snap, Fact_Material_Req,
               Fact_Procurement_Plan

Flow:
  Fact_MPS × Bridge_BOM  →  Fact_Material_Req
  Fact_Material_Req + Fact_Inventory_Snap + Dim_Supplier
                         →  Fact_Procurement_Plan   (DSS output)
"""

import sqlite3
from pathlib import Path

DB_PATH = Path("warehouse/dw.db")


CREATE_STATEMENTS = [

    # ── Dim_Date ─────────────────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS Dim_Date (
        date_key        INTEGER PRIMARY KEY,   -- YYYYMMDD integer
        full_date       TEXT    NOT NULL UNIQUE,
        day             INTEGER NOT NULL,
        week            INTEGER NOT NULL,
        month           INTEGER NOT NULL,
        quarter         INTEGER NOT NULL,
        year            INTEGER NOT NULL,
        working_day_flag INTEGER NOT NULL DEFAULT 1   -- 1=weekday, 0=weekend
    )
    """,

    # ── Dim_Material ─────────────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS Dim_Material (
        material_key        INTEGER PRIMARY KEY AUTOINCREMENT,
        material_code       TEXT    NOT NULL UNIQUE,
        material_name       TEXT,
        material_group      TEXT,
        uom                 TEXT    DEFAULT 'KG',
        sizespec            TEXT,
        lead_time_default   INTEGER DEFAULT 3,
        safety_stock_default REAL   DEFAULT 0
    )
    """,

    # ── Dim_Supplier ─────────────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS Dim_Supplier (
        supplier_key    INTEGER PRIMARY KEY AUTOINCREMENT,
        supplier_number TEXT    NOT NULL UNIQUE,
        supplier_name   TEXT,
        supplier_type   TEXT,
        preferred_flag  INTEGER DEFAULT 0,
        location        TEXT
    )
    """,

    # ── Dim_Product ──────────────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS Dim_Product (
        product_key     INTEGER PRIMARY KEY AUTOINCREMENT,
        product_code    TEXT    NOT NULL UNIQUE,
        product_name    TEXT,
        product_type    TEXT,
        uom             TEXT    DEFAULT 'EA',
        sizespec        TEXT,
        category        TEXT
    )
    """,

    # ── Bridge_BOM ───────────────────────────────────────────────────────
    # One row per (product, material) pair.
    # qty_per_finished_product: how much material (in uom) to make 1 unit of product.
    """
    CREATE TABLE IF NOT EXISTS Bridge_BOM (
        bom_key                 INTEGER PRIMARY KEY AUTOINCREMENT,
        product_key             INTEGER NOT NULL,
        material_key            INTEGER NOT NULL,
        qty_per_finished_product REAL   NOT NULL DEFAULT 1,
        scrap_factor            REAL    NOT NULL DEFAULT 0,
        FOREIGN KEY (product_key)  REFERENCES Dim_Product(product_key),
        FOREIGN KEY (material_key) REFERENCES Dim_Material(material_key)
    )
    """,

    # ── Fact_MPS ─────────────────────────────────────────────────────────
    # Master Production Schedule: planned production qty per product per day.
    """
    CREATE TABLE IF NOT EXISTS Fact_MPS (
        mps_key         INTEGER PRIMARY KEY AUTOINCREMENT,
        date_key        INTEGER NOT NULL,
        product_key     INTEGER NOT NULL,
        planned_qty     REAL    DEFAULT 0,
        released_qty    REAL    DEFAULT 0,
        completed_qty   REAL    DEFAULT 0,
        FOREIGN KEY (date_key)    REFERENCES Dim_Date(date_key),
        FOREIGN KEY (product_key) REFERENCES Dim_Product(product_key)
    )
    """,

    # ── Fact_Inventory_Snap ──────────────────────────────────────────────
    # One snapshot per material per date (typically daily).
    """
    CREATE TABLE IF NOT EXISTS Fact_Inventory_Snap (
        snap_key        INTEGER PRIMARY KEY AUTOINCREMENT,
        date_key        INTEGER NOT NULL,
        material_key    INTEGER NOT NULL,
        on_hand_qty     REAL    DEFAULT 0,
        reserved_qty    REAL    DEFAULT 0,
        available_qty   REAL    DEFAULT 0,    -- on_hand - reserved
        inventory_value REAL    DEFAULT 0,    -- on_hand × unit_cost
        FOREIGN KEY (date_key)     REFERENCES Dim_Date(date_key),
        FOREIGN KEY (material_key) REFERENCES Dim_Material(material_key)
    )
    """,

    # ── Fact_Material_Req ────────────────────────────────────────────────
    # Gross material requirements (exploded from MPS × BOM).
    """
    CREATE TABLE IF NOT EXISTS Fact_Material_Req (
        req_key                 INTEGER PRIMARY KEY AUTOINCREMENT,
        date_key                INTEGER NOT NULL,
        material_key            INTEGER NOT NULL,
        gross_requirement_qty   REAL    DEFAULT 0,
        scrap_adjusted_qty      REAL    DEFAULT 0,   -- gross × (1 + scrap_factor)
        FOREIGN KEY (date_key)     REFERENCES Dim_Date(date_key),
        FOREIGN KEY (material_key) REFERENCES Dim_Material(material_key)
    )
    """,

    # ── Fact_Procurement_Plan ────────────────────────────────────────────
    # DSS output: one row per (material, supplier, date) in projection window.
    """
    CREATE TABLE IF NOT EXISTS Fact_Procurement_Plan (
        plan_key                INTEGER PRIMARY KEY AUTOINCREMENT,
        date_key                INTEGER NOT NULL,
        material_key            INTEGER NOT NULL,
        supplier_key            INTEGER,               -- NULL until supplier selected
        gross_requirement_qty   REAL    DEFAULT 0,
        projected_on_hand_qty   REAL    DEFAULT 0,    -- POH(t)
        beginning_on_hand_qty   REAL    DEFAULT 0,    -- POH(t-1) i.e. start of day
        safety_stock_qty        REAL    DEFAULT 0,
        net_requirement_qty     REAL    DEFAULT 0,    -- max(0, safety_stock - POH)
        planned_receipt_qty     REAL    DEFAULT 0,    -- incoming orders
        recommended_order_qty   REAL    DEFAULT 0,    -- qty to order
        planned_release_qty     REAL    DEFAULT 0,    -- order placed lead_time days before
        lead_time_days          INTEGER DEFAULT 0,
        shortage_flag           INTEGER DEFAULT 0,    -- 1 if POH < safety_stock
        FOREIGN KEY (date_key)     REFERENCES Dim_Date(date_key),
        FOREIGN KEY (material_key) REFERENCES Dim_Material(material_key),
        FOREIGN KEY (supplier_key) REFERENCES Dim_Supplier(supplier_key)
    )
    """,

    # ── Supplier_Item ────────────────────────────────────────────────────
    # Which supplier can supply which material, at what price / lead time.
    # (Not in the diagram, but needed for supplier scoring.)
    """
    CREATE TABLE IF NOT EXISTS Supplier_Item (
        si_key              INTEGER PRIMARY KEY AUTOINCREMENT,
        supplier_key        INTEGER NOT NULL,
        material_key        INTEGER NOT NULL,
        unit_price          REAL    DEFAULT 0,
        lead_time_days      INTEGER DEFAULT 3,
        min_order_qty       REAL    DEFAULT 0,
        reliability_score   REAL    DEFAULT 0,   -- 0-1
        supplier_score      REAL    DEFAULT 0,   -- weighted 0-1 (DSS output)
        FOREIGN KEY (supplier_key)  REFERENCES Dim_Supplier(supplier_key),
        FOREIGN KEY (material_key)  REFERENCES Dim_Material(material_key)
    )
    """,
]


def get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def create_schema():
    """Create all tables (idempotent — uses CREATE IF NOT EXISTS)."""
    conn = get_connection()
    with conn:
        for stmt in CREATE_STATEMENTS:
            conn.execute(stmt)
    conn.close()
    print(f"  Schema ready → {DB_PATH}")
