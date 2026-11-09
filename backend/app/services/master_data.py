"""Shared master-data helpers."""
from app.services.db import Db
from app.services.ledger import atomic


def next_party_code(conn, table: str, sequence: str, prefix: str) -> str:
    if table not in {"customers", "suppliers"}:
        raise ValueError("Unsupported party table")
    db = Db(conn)
    with atomic(db, immediate=True):
        db.execute(
            "INSERT OR IGNORE INTO document_sequences(document_type,prefix,next_number) "
            "VALUES (:type,:prefix,1)",
            {"type": sequence, "prefix": prefix},
        )
        while True:
            db.execute(
                "UPDATE document_sequences SET next_number=next_number+1 WHERE document_type=:type",
                {"type": sequence},
            )
            row = db.one(
                "SELECT prefix,next_number-1 AS number FROM document_sequences WHERE document_type=:type",
                {"type": sequence},
            )
            code = f"{row['prefix']}{row['number']:03d}"
            if db.one(f"SELECT id FROM {table} WHERE code=:code", {"code": code}) is None:
                return code
