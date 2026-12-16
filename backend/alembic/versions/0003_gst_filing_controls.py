"""Classification records and the filed-period record. Joins the transaction 0002 left open, so 0001 -> 0003 is all or nothing."""
import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.services.schema_upgrade import apply_gst_filing_controls  # noqa: E402

revision = "0003_gst_filing_controls"
down_revision = "0002_gst_supply"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    if connection.dialect.name != "sqlite":
        raise RuntimeError("AxomKart V4 supports SQLite only")
    raw = connection.connection.driver_connection
    if not raw.in_transaction:            # upgrading a database that is already at 0002
        raw.execute("BEGIN IMMEDIATE")
    try:
        apply_gst_filing_controls(raw)
    except BaseException:
        raw.rollback()
        raise


def downgrade():
    raise RuntimeError("Revision 0003 is irreversible: recover from the verified backup taken before the upgrade.")
