"""Apply the frozen 0001 schema (schema_0001_frozen.sql) without translating or modifying it."""
from pathlib import Path

from alembic import op

revision = "0001_schema_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    schema_path = Path(__file__).resolve().parents[3] / "schema_0001_frozen.sql"
    if not schema_path.is_file():
        raise FileNotFoundError(f"Expected frozen schema file at {schema_path}")

    connection = op.get_bind()
    if connection.dialect.name != "sqlite":
        raise RuntimeError("AxomKart V4 schema baseline supports SQLite only")

    # sqlite3.executescript is used deliberately: schema.sql contains PRAGMAs
    # and multiple DDL statements, and is applied verbatim as raw SQL.
    raw_connection = connection.connection.driver_connection
    raw_connection.executescript(schema_path.read_text(encoding="utf-8"))


def downgrade():
    raise RuntimeError("The AxomKart schema baseline is intentionally irreversible.")
