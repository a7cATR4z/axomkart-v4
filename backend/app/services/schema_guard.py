"""Read-only startup check of the database's Alembic revision.

The API refuses to start unless the database has exactly one alembic_version row equal to the current head.
Nothing here writes, creates or upgrades the database file: upgrading is always an explicit Alembic command.
"""
import sqlite3
from pathlib import Path

from sqlalchemy.engine import make_url

from app.services.backup_restore import EXPECTED_ALEMBIC_REVISION

UPGRADE_COMMAND = "python -m alembic -c backend/alembic.ini upgrade head"


def _refusal(detail: str) -> RuntimeError:
    return RuntimeError(
        f"AxomKart cannot start: {detail}. "
        f"The database must be at schema revision {EXPECTED_ALEMBIC_REVISION}. "
        f"Stop the API, back up the database and its auth key, then run: {UPGRADE_COMMAND}"
    )


def _database_file(database_url: str) -> Path:
    try:
        url = make_url(database_url)
    except Exception as exc:
        raise _refusal(f"DATABASE_URL is not valid ({type(exc).__name__})") from exc
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        raise _refusal("DATABASE_URL must point at a SQLite database file")
    return Path(url.database)


def require_current_revision(database_url: str) -> None:
    """Raise a clear RuntimeError unless the configured database is at exactly EXPECTED_ALEMBIC_REVISION."""
    configured_path = _database_file(database_url)
    if configured_path.is_symlink():
        raise _refusal(
            f"database path {configured_path} is a symlink; set DATABASE_URL to the real database file path directly"
        )
    if not configured_path.is_file():
        raise _refusal(f"database file {configured_path} does not exist")
    try:
        db_path = configured_path.resolve()
    except (OSError, RuntimeError) as exc:
        raise _refusal(
            f"database file {configured_path} could not be resolved ({type(exc).__name__}: {exc})"
        ) from exc
    sidecars = [Path(str(db_path) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    query = "?mode=ro" if any(path.exists() for path in sidecars) else "?mode=ro&immutable=1"
    try:
        con = sqlite3.connect(db_path.as_uri() + query, uri=True)
    except sqlite3.Error as exc:
        raise _refusal(f"database file {db_path} could not be opened ({type(exc).__name__}: {exc})") from exc
    try:
        try:
            rows = con.execute("SELECT version_num FROM alembic_version").fetchall()
        except sqlite3.Error as exc:
            raise _refusal(f"database {db_path} has no readable alembic_version ({type(exc).__name__}: {exc})") from exc
    finally:
        con.close()
    if len(rows) != 1:
        raise _refusal(f"alembic_version has {len(rows)} rows; exactly one is required")
    found = rows[0][0]
    if found != EXPECTED_ALEMBIC_REVISION:
        raise _refusal(f"database revision is {found!r}")
