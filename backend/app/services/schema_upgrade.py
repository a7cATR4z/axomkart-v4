"""Applies the SQL of a schema revision to an open sqlite3 connection. Used by Alembic and by restore of an older archive,
so both run exactly the same statements. The caller owns the transaction: nothing here begins or commits."""
import sqlite3
from pathlib import Path

SQL_DIR = Path(__file__).resolve().parents[2] / "alembic" / "sql"
GST_SUPPLY_SQL = SQL_DIR / "0002_gst_supply.sql"
GST_FILING_SQL = SQL_DIR / "0003_gst_filing_controls.sql"
GST_DRAFT_SQL = SQL_DIR / "0004_gst_draft_corrections.sql"
GST_DRAFT_BILL_SQL = SQL_DIR / "0005_gst_draft_bill_corrections.sql"
SALES_RETURN_CREDIT_SQL = SQL_DIR / "0006_sales_return_credit.sql"
GST_SELLER_SNAPSHOT_SQL = SQL_DIR / "0007_gst_seller_snapshot_category.sql"


def statements(script: str) -> list[str]:
    """Split a script into complete statements (trigger bodies contain semicolons)."""
    out, buffer = [], ""
    for line in script.splitlines(keepends=True):
        if not buffer and (not line.strip() or line.lstrip().startswith("--")):
            continue
        buffer += line
        if sqlite3.complete_statement(buffer):
            out.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        raise ValueError("The migration script ends with an incomplete statement")
    return out


def _apply(con: sqlite3.Connection, path: Path) -> None:
    for statement in statements(path.read_text(encoding="utf-8")):
        con.execute(statement)


def apply_gst_supply(con: sqlite3.Connection) -> None:
    _apply(con, GST_SUPPLY_SQL)


def apply_gst_filing_controls(con: sqlite3.Connection) -> None:
    _apply(con, GST_FILING_SQL)


def apply_gst_draft_corrections(con: sqlite3.Connection) -> None:
    _apply(con, GST_DRAFT_SQL)


def apply_gst_draft_bill_corrections(con: sqlite3.Connection) -> None:
    _apply(con, GST_DRAFT_BILL_SQL)


def apply_sales_return_credit(con: sqlite3.Connection) -> None:
    _apply(con, SALES_RETURN_CREDIT_SQL)


def apply_gst_seller_snapshot_category(con: sqlite3.Connection) -> None:
    _apply(con, GST_SELLER_SNAPSHOT_SQL)


def upgrade_to_head(con: sqlite3.Connection, revision: str) -> None:
    """Every step an older revision still needs. The caller owns the one transaction around all of them."""
    if revision == "0001_schema_baseline":
        apply_gst_supply(con)
    if revision in ("0001_schema_baseline", "0002_gst_supply"):
        apply_gst_filing_controls(con)
    if revision in ("0001_schema_baseline", "0002_gst_supply", "0003_gst_filing_controls"):
        apply_gst_draft_corrections(con)
    if revision in ("0001_schema_baseline", "0002_gst_supply", "0003_gst_filing_controls",
                    "0004_gst_draft_corrections"):
        apply_gst_draft_bill_corrections(con)
    if revision in ("0001_schema_baseline", "0002_gst_supply", "0003_gst_filing_controls",
                    "0004_gst_draft_corrections", "0005_gst_draft_bill_corrections"):
        apply_sales_return_credit(con)
    if revision in ("0001_schema_baseline", "0002_gst_supply", "0003_gst_filing_controls",
                    "0004_gst_draft_corrections", "0005_gst_draft_bill_corrections",
                    "0006_sales_return_credit"):
        apply_gst_seller_snapshot_category(con)
