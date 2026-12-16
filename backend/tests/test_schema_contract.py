import hashlib
import os
from pathlib import Path
import subprocess
import sys


def test_frozen_schema_contract_reports_exact_expected_count(tmp_path: Path):
    project_root = Path(__file__).resolve().parents[2]
    schema_source = project_root / "schema.sql"
    expected_sha256 = "4bf22a6ec349176c884354617b1125b8a6895d308be1972cf8446ab4b95b7a79"
    actual_sha256 = hashlib.sha256(schema_source.read_bytes()).hexdigest()
    assert actual_sha256 == expected_sha256, (
        f"Frozen schema SHA-256 mismatch: expected {expected_sha256}, got {actual_sha256}"
    )
    contract_source = Path(__file__).parent / "test_schema.py"

    (tmp_path / "schema.sql").write_bytes(schema_source.read_bytes())
    (tmp_path / "test_schema.py").write_bytes(contract_source.read_bytes())

    result = subprocess.run(
        [sys.executable, "test_schema.py"],
        cwd=tmp_path,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    print(result.stdout)
    assert result.returncode == 0, result.stdout
    assert "173 passed, 0 failed" in result.stdout, result.stdout
