"""The API refuses to start unless the database has exactly one alembic_version row equal to the current head.

Each case starts the real FastAPI application in a child process so the lifespan check and the process exit are real.
The guard is read-only: a refused or accepted start must leave the database folder byte-for-byte unchanged.
"""
import hashlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.services.backup_restore import EXPECTED_ALEMBIC_REVISION  # noqa: E402

UPGRADE_COMMAND = "alembic -c backend/alembic.ini upgrade head"
STARTUP = """
from fastapi.testclient import TestClient
from app.main import app
with TestClient(app):
    pass
"""


def make_db(path: Path, *, schema: bool = True, table: bool = True, rows=()) -> Path:
    con = sqlite3.connect(path)
    try:
        if schema:
            con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
        if table:
            con.execute(
                "CREATE TABLE alembic_version "
                "(version_num VARCHAR(32) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
            )
            for revision in rows:
                con.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
        con.commit()
    finally:
        con.close()
    return path


def start(path: Path, extra_env=None):
    env = {k: v for k, v in os.environ.items() if k not in ("DATABASE_URL", "AXOMKART_AUTH_KEY_FILE")}
    env["DATABASE_URL"] = f"sqlite:///{path.as_posix()}"
    env["PYTHONPATH"] = str(BACKEND) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-c", STARTUP],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=60,
        check=False,
    )


def folder_snapshot(folder: Path):
    return {
        entry.name: hashlib.sha256(entry.read_bytes()).hexdigest()
        for entry in sorted(folder.iterdir())
        if entry.is_file()
    }


def case_db(tmp_path: Path, name: str, **options) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    return make_db(folder / "live.db", **options)


def assert_refused(result, path: Path, before=None, folder: Path | None = None):
    output = result.stdout or ""
    assert result.returncode != 0, output
    assert EXPECTED_ALEMBIC_REVISION in output, output
    assert UPGRADE_COMMAND in output, output
    if folder is not None:
        assert folder_snapshot(folder) == before, (folder_snapshot(folder), before)
    if path is not None and before is None:
        assert not path.exists() and not list(path.parent.iterdir()), list(path.parent.iterdir())


def test_startup_accepts_exactly_one_current_head_revision_without_touching_files(tmp_path):
    db = case_db(tmp_path, "head", rows=[EXPECTED_ALEMBIC_REVISION])
    before = folder_snapshot(db.parent)
    result = start(db)
    assert result.returncode == 0, result.stdout
    assert folder_snapshot(db.parent) == before


@pytest.mark.parametrize(
    "name,options",
    [
        ("no_versions_table", {"schema": True, "table": False}),
        ("empty_versions_table", {"schema": True, "table": True, "rows": []}),
        ("older_revision", {"schema": True, "table": True, "rows": ["0005_gst_draft_bill_corrections"]}),
        ("unknown_revision", {"schema": True, "table": True, "rows": ["9999_future"]}),
        ("two_revision_rows", {"schema": True, "table": True, "rows": [EXPECTED_ALEMBIC_REVISION, "9999_future"]}),
    ],
)
def test_startup_refuses_any_database_without_exactly_the_one_current_revision(tmp_path, name, options):
    db = case_db(tmp_path, name, **options)
    before = folder_snapshot(db.parent)
    result = start(db)
    assert_refused(result, db, before=before, folder=db.parent)


def test_startup_refuses_a_missing_database_without_creating_it(tmp_path):
    folder = tmp_path / "missing"
    folder.mkdir()
    db = folder / "live.db"
    result = start(db)
    assert_refused(result, db)


def test_startup_refuses_a_database_that_is_not_sqlite_without_touching_it(tmp_path):
    folder = tmp_path / "corrupt"
    folder.mkdir()
    db = folder / "live.db"
    db.write_bytes(b"not a sqlite database")
    before = folder_snapshot(folder)
    result = start(db)
    assert_refused(result, db, before=before, folder=folder)


def test_startup_has_no_environment_bypass_for_an_older_revision(tmp_path):
    db = case_db(tmp_path, "no-bypass", rows=["0005_gst_draft_bill_corrections"])
    before = folder_snapshot(db.parent)
    result = start(db, {
        "AXOMKART_SKIP_SCHEMA_CHECK": "1",
        "AXOMKART_SKIP_STARTUP_REVISION_CHECK": "1",
        "AXOMKART_ALLOW_UNMIGRATED": "1",
        "AXOMKART_AUTO_UPGRADE": "1",
    })
    assert_refused(result, db, before=before, folder=db.parent)


def test_guard_refuses_a_symlinked_database_path_before_opening_sqlite(tmp_path, monkeypatch):
    """A configured database file that is a symlink must be refused without opening or changing any database file."""
    from app.services import schema_guard

    real = make_db(tmp_path / "real.db", rows=[])
    writer = sqlite3.connect(real)
    try:
        writer.execute("INSERT INTO alembic_version VALUES (?)", (EXPECTED_ALEMBIC_REVISION,))
        writer.commit()
        real_wal = Path(str(real) + "-wal")
        assert real_wal.is_file() and real_wal.stat().st_size > 0
        assert Path(str(real) + "-shm").exists()

        link = tmp_path / "link.db"
        try:
            os.symlink(real, link)
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
                pytest.skip(f"native file symlink creation unavailable on Windows (WinError 1314): {exc}")
            raise

        before = folder_snapshot(tmp_path)
        opened = []

        def forbidden_connect(*args, **kwargs):
            opened.append(args)
            raise AssertionError("guard opened SQLite before refusing a symlinked database path")

        monkeypatch.setattr(schema_guard.sqlite3, "connect", forbidden_connect)
        with pytest.raises(RuntimeError) as refused:
            schema_guard.require_current_revision(f"sqlite:///{link.as_posix()}")
        message = str(refused.value)
        assert "symlink" in message.lower(), message
        assert "DATABASE_URL" in message, message
        assert opened == []
        assert folder_snapshot(tmp_path) == before
    finally:
        writer.close()


def test_guard_reads_the_current_revision_from_wal_on_a_direct_database_path(tmp_path):
    """A direct database path with the required revision only in WAL must still start normally."""
    from app.services import schema_guard

    real = make_db(tmp_path / "real.db", rows=[])
    writer = sqlite3.connect(real)
    try:
        writer.execute("INSERT INTO alembic_version VALUES (?)", (EXPECTED_ALEMBIC_REVISION,))
        writer.commit()
        real_wal = Path(str(real) + "-wal")
        assert real_wal.is_file() and real_wal.stat().st_size > 0
        assert Path(str(real) + "-shm").exists()

        immutable = sqlite3.connect(real.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            assert immutable.execute("SELECT version_num FROM alembic_version").fetchall() == []
        finally:
            immutable.close()

        schema_guard.require_current_revision(f"sqlite:///{real.as_posix()}")
        assert real_wal.is_file() and real_wal.stat().st_size > 0
        assert Path(str(real) + "-shm").exists()
    finally:
        writer.close()


def test_guard_never_unlinks_sidecars_or_hides_rows_committed_by_a_concurrent_connection(tmp_path, monkeypatch):
    """Opening and reading a normal connection while the guard connects/closes must not lose its later commit."""
    from app.services import schema_guard

    db = make_db(tmp_path / "race.db", rows=[EXPECTED_ALEMBIC_REVISION])
    sidecars = [Path(str(db) + suffix) for suffix in ("-wal", "-shm", "-journal")]
    assert not any(path.exists() for path in sidecars), [(p.name, p.stat().st_size) for p in db.parent.iterdir()]

    real_connect = sqlite3.connect
    concurrent = []
    unlink_calls = []
    original_unlink = Path.unlink

    class GuardConnection:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, *args, **kwargs):
            return self._inner.execute(*args, **kwargs)

        def close(self):
            # The race: a second normal connection opens, reads and stays open while the guard probe ends.
            second = real_connect(db)
            assert second.execute("SELECT COUNT(*) FROM settings").fetchone()[0] > 0
            concurrent.append(second)
            self._inner.close()

    def connect(*args, **kwargs):
        return GuardConnection(real_connect(*args, **kwargs))

    def recording_unlink(self, *args, **kwargs):
        unlink_calls.append(self.name)
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(schema_guard.sqlite3, "connect", connect)
    monkeypatch.setattr(Path, "unlink", recording_unlink)
    try:
        schema_guard.require_current_revision(f"sqlite:///{db.as_posix()}")
        assert len(concurrent) == 1
        writer = concurrent[0]
        writer.execute("INSERT INTO settings(key, value) VALUES ('guard_race_probe', 'committed')")
        writer.commit()

        probe = (
            "import sqlite3, sys\n"
            "con = sqlite3.connect(sys.argv[1])\n"
            "print(con.execute(\"SELECT value FROM settings WHERE key = 'guard_race_probe'\").fetchall())\n"
            "con.close()\n"
        )
        observed = subprocess.run(
            [sys.executable, "-c", probe, str(db)],
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=60,
            check=False,
        )
        assert observed.returncode == 0, observed.stdout
        assert observed.stdout.strip() == "[('committed',)]", observed.stdout
        assert unlink_calls == [], f"guard attempted to unlink sidecars: {unlink_calls}"
    finally:
        for connection in concurrent:
            connection.close()
        monkeypatch.undo()
