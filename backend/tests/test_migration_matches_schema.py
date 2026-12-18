"""Verify Alembic's baseline produces the same SQLite schema as schema.sql."""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path


def _schema_objects(database_path: Path):
    with sqlite3.connect(database_path) as connection:
        return connection.execute(
            """
            SELECT type, name, tbl_name, sql
            FROM sqlite_master
            WHERE name NOT LIKE 'sqlite_%'
              AND name != 'alembic_version'
            ORDER BY type, name
            """
        ).fetchall()


def test_alembic_baseline_matches_direct_schema_application(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    direct_db = tmp_path / "direct.db"
    migrated_db = tmp_path / "migrated.db"

    with sqlite3.connect(direct_db) as connection:
        connection.executescript((project_root / "schema.sql").read_text(encoding="utf-8"))

    env = {**os.environ, "DATABASE_URL": f"sqlite:///{migrated_db.as_posix()}"}
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "alembic",
            "-c",
            str(project_root / "backend" / "alembic.ini"),
            "upgrade",
            "head",
        ],
        cwd=project_root,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    assert result.returncode == 0, result.stdout
    assert _schema_objects(migrated_db) == _schema_objects(direct_db)


def test_alembic_records_version_and_second_upgrade_is_a_noop(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    db = tmp_path / "v.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db.as_posix()}"}
    cmd = [sys.executable, "-m", "alembic", "-c",
           str(project_root / "backend" / "alembic.ini"), "upgrade", "head"]
    for _ in range(2):
        result = subprocess.run(cmd, cwd=project_root, env=env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
        assert result.returncode == 0, result.stdout
    with sqlite3.connect(db) as connection:
        rows = connection.execute("SELECT version_num FROM alembic_version").fetchall()
    assert rows == [("0007_gst_seller_snapshot_category",)]
