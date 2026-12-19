"""The shop PC is Windows without the tzdata package: app code must not use zoneinfo (use the fixed IST offset)."""
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"


def test_app_code_does_not_import_or_use_zoneinfo():
    offenders = [str(p.relative_to(APP)) for p in APP.rglob("*.py")
                 if "zoneinfo" in p.read_text(encoding="utf-8").lower()]
    assert offenders == [], f"zoneinfo needs tzdata, which the Windows venv lacks: {offenders}"
