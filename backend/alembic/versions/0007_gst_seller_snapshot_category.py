"""Seller snapshot and supply category on GST bills. Additive only; existing rows stay NULL (no backfill)."""
import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.services.schema_upgrade import apply_gst_seller_snapshot_category  # noqa: E402

revision = "0007_gst_seller_snapshot_category"
down_revision = "0006_sales_return_credit"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    if connection.dialect.name != "sqlite":
        raise RuntimeError("AxomKart V4 supports SQLite only")
    raw = connection.connection.driver_connection
    if not raw.in_transaction:            # upgrading a database that is already at 0006
        raw.execute("BEGIN IMMEDIATE")
    try:
        apply_gst_seller_snapshot_category(raw)
    except BaseException:
        raw.rollback()
        raise


def downgrade():
    raise RuntimeError("Revision 0007 is irreversible: recover from the verified backup taken before the upgrade.")
