"""Bill-level draft corrections (recipient GSTIN) for the GSTR-1 preview. Joins the transaction 0004 left open, so 0001 -> 0005 is all or nothing."""
import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.services.schema_upgrade import apply_gst_draft_bill_corrections  # noqa: E402

revision = "0005_gst_draft_bill_corrections"
down_revision = "0004_gst_draft_corrections"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    if connection.dialect.name != "sqlite":
        raise RuntimeError("AxomKart V4 supports SQLite only")
    raw = connection.connection.driver_connection
    if not raw.in_transaction:            # upgrading a database that is already at 0004
        raw.execute("BEGIN IMMEDIATE")
    try:
        apply_gst_draft_bill_corrections(raw)
    except BaseException:
        raw.rollback()
        raise


def downgrade():
    raise RuntimeError("Revision 0005 is irreversible: recover from the verified backup taken before the upgrade.")
