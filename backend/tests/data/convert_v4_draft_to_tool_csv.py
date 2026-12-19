#!/usr/bin/env python3
"""TEST-ONLY harness: convert the synthetic V4 draft JSON to Offline Tool section CSVs.

Not a production exporter feature. Scope is deliberately narrow - the exact sections
present in gstr1-v4-draft-synthetic-for-offline-tool.json (one B2B invoice + doc_issue):
  * B2B      -> "b2b,sez,de.csv" template headers (one row per rate, as in the template)
  * doc_issue-> "docs.csv" template headers (doc_num 1 rows only)
Any other section in the source JSON (or an inv_typ other than "R") fails loudly
instead of being silently dropped or guessed. Receiver Name is the synthetic
fixture's snapshot name ("Buyer", see the generating test bill) because the JSON
payload itself carries no receiver name.

Usage: python convert_v4_draft_to_tool_csv.py [draft.json] [out-dir]
Defaults: sibling gstr1-v4-draft-synthetic-for-offline-tool.json / same directory.
"""
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/
from app.services.gst_states import state_name  # noqa: E402

B2B_HEADERS = ["GSTIN/UIN of Recipient", "Receiver Name", "Invoice Number", "Invoice date",
               "Invoice Value", "Place Of Supply", "Reverse Charge", "Applicable % of Tax Rate",
               "Invoice Type", "E-Commerce GSTIN", "Rate", "Taxable Value", "Cess Amount"]
DOCS_HEADERS = ["Nature of Document", "Sr. No. From", "Sr. No. To", "Total Number", "Cancelled"]
RECEIVER_NAME = "Buyer"          # synthetic fixture snapshot name (not in the JSON payload)
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _num(value):
    number = float(value)
    return str(int(number)) if number == int(number) else ("%.2f" % number).rstrip("0").rstrip(".")


def _tool_date(ddmmyyyy: str) -> str:
    """dd-mm-yyyy (JSON) -> dd-Mon-yyyy (manual-required CSV/Excel import format)."""
    day, month, year = ddmmyyyy.split("-")
    return f"{day}-{MONTHS[int(month) - 1]}-{year}"


def convert(source: Path) -> dict:
    payload = json.loads(source.read_text(encoding="utf-8-sig"))
    unsupported = [k for k in payload if k in ("nil", "cdnr", "b2cl", "b2cs")]
    if unsupported:
        raise SystemExit(f"harness scope is B2B + doc_issue only; unsupported sections present: {unsupported}")
    if payload.get("hsn"):
        print("warning: hsn section present but NOT converted by this harness (separate hsn CSV, out of scope)",
              file=sys.stderr)

    b2b_rows = []
    for group in payload.get("b2b") or []:
        for inv in group.get("inv") or []:
            if inv.get("inv_typ") != "R":
                raise SystemExit(f"unsupported inv_typ {inv.get('inv_typ')!r} (only R = Regular B2B is in scope)")
            for item in inv.get("itms") or []:
                det = item["itm_det"]
                b2b_rows.append([
                    group["ctin"], RECEIVER_NAME, inv["inum"], _tool_date(inv["idt"]), _num(inv["val"]),
                    f"{inv['pos']}-{state_name(inv['pos'])}", inv.get("rchrg", "N"), "", "Regular B2B", "",
                    _num(det["rt"]), _num(det["txval"]), _num(det.get("csamt", 0)),
                ])

    doc_rows = []
    for entry in (payload.get("doc_issue") or {}).get("doc_det") or []:
        if entry.get("doc_num") != 1:
            raise SystemExit(f"unsupported doc_num {entry.get('doc_num')!r} (only invoices doc_num 1 is in scope)")
        for doc in entry.get("docs") or []:
            doc_rows.append([entry["doc_typ"], doc["from"], doc["to"], doc["totnum"], doc["cancel"]])
    return {"b2b": b2b_rows, "docs": doc_rows}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    here = Path(__file__).resolve().parent
    source = Path(argv[0]) if argv else here / "gstr1-v4-draft-synthetic-for-offline-tool.json"
    out_dir = Path(argv[1]) if len(argv) > 1 else source.parent
    converted = convert(source)
    b2b_path = out_dir / "gstr1-v4-draft-synthetic-b2b-for-offline-tool.csv"
    docs_path = out_dir / "gstr1-v4-draft-synthetic-docs-for-offline-tool.csv"
    with b2b_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(B2B_HEADERS)
        writer.writerows(converted["b2b"])
    with docs_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(DOCS_HEADERS)
        writer.writerows(converted["docs"])
    print(json.dumps({"source": str(source), "b2b_csv": str(b2b_path), "b2b_rows": len(converted["b2b"]),
                      "docs_csv": str(docs_path), "docs_rows": len(converted["docs"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
