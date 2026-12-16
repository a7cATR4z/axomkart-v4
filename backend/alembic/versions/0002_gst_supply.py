"""GST supply snapshot, delivery fields and 0% classification. One real transaction: it applies fully or not at all."""
import sys
from pathlib import Path

from alembic import op

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.services.schema_upgrade import apply_gst_supply  # noqa: E402

revision = "0002_gst_supply"
down_revision = "0001_schema_baseline"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    if connection.dialect.name != "sqlite":
        raise RuntimeError("AxomKart V4 supports SQLite only")
    raw = connection.connection.driver_connection
    # env.py runs with transactional_ddl=False and pysqlite does not open a transaction for DDL, so open one here. It is left
    # open on purpose: env.py commits it together with Alembic's version row, and a failure rolls both back.
    if raw.in_transaction:
        raw.commit()                      # 0001's version row, when both revisions run in one go
    raw.execute("BEGIN IMMEDIATE")
    try:
        apply_gst_supply(raw)
    except BaseException:
        raw.rollback()
        raise


def downgrade():
    raise RuntimeError("Revision 0002 is irreversible: recover from the verified backup taken before the upgrade.")
