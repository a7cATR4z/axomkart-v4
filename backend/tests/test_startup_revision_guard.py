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
