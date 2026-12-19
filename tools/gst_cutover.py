#!/usr/bin/env python3
"""Go-live step for the GST rules (IGST, sale-time snapshots, V4/ invoice numbers). Written once; it cannot be undone.

  python tools/gst_cutover.py status
  python tools/gst_cutover.py set --by <active owner user id>

Set DATABASE_URL as for the API. Stop the API and take a verified backup first. `set` asks for a typed confirmation.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.db.engine import build_engine  # noqa: E402
from app.services import c6_support, gst_supply  # noqa: E402
from app.services.db import Db  # noqa: E402
from app.services.ledger import atomic, now_ist  # noqa: E402

CONFIRMATION = "SWITCH ON GST BILLING PERMANENTLY"


def health(db) -> dict:
    row = db.one("SELECT value FROM settings WHERE key = :k", {"k": gst_supply.CUTOVER_KEY})
    cutover = None if row is None else row["value"]
    count = lambda sql, **p: db.one(sql, p)["n"]
    return {
        "cutover": cutover,
        "bills_after_cutover_without_snapshot": 0 if cutover is None else count(
            "SELECT COUNT(*) AS n FROM bills b WHERE b.bill_at >= :c AND NOT EXISTS (SELECT 1 FROM bill_gst g WHERE g.bill_id = b.id)",
            c=cutover),
        "legacy_bills": count("SELECT COUNT(*) AS n FROM bills b WHERE NOT EXISTS (SELECT 1 FROM bill_gst g WHERE g.bill_id = b.id)"),
        "active_zero_rate_items_unclassified": count(
            "SELECT COUNT(*) AS n FROM items WHERE active = 1 AND gst_rate_bp = 0 AND tax_class IS NULL"),
    }


def set_cutover(db, user_id: int) -> str:
    with atomic(db, immediate=True):
        user = db.one("SELECT role, active FROM users WHERE id = :id", {"id": user_id})
        if user is None or not user["active"] or user["role"] != "owner":
            raise SystemExit("--by must be an active owner")
        if db.one("SELECT 1 AS f FROM settings WHERE key = :k", {"k": gst_supply.CUTOVER_KEY}):
            raise SystemExit("The GST cutover is already set and cannot be changed")
        gst_supply.shop_identity(db)          # refuses a missing, invalid or wrong-state shop GSTIN
        at = now_ist()
        db.execute("INSERT INTO settings(key, value) VALUES (:k, :v)", {"k": gst_supply.CUTOVER_KEY, "v": at})
        c6_support.audit(db, user_id=user_id, action="gst_cutover_set", reference=at, details={"cutover_at": at})
    return at


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    sub.add_parser("set").add_argument("--by", type=int, required=True)
    args = parser.parse_args(argv)
    engine = build_engine()
    try:
        with engine.connect() as conn:
            db = Db(conn)
            if args.command == "set":
                print(json.dumps(health(db), indent=2))
                db.rollback()
                if input(f"This cannot be undone. Type exactly: {CONFIRMATION}  > ") != CONFIRMATION:
                    print("Nothing was changed.")
                    return 1
                print("GST rules are in force from", set_cutover(db, args.by))
            print(json.dumps(health(db), indent=2))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
