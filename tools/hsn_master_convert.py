#!/usr/bin/env python3
"""Convert a GST Portal Table-12 HSN Codes List (.xlsx or .csv) to the exporter's JSON master.

Usage:
  python tools/hsn_master_convert.py <HSN-list.xlsx|csv> <backend/app/data/gst_hsn_master.json>

Standard library only. Codes are taken verbatim from the source file - nothing is
invented or substituted. Duplicate codes are counted (first description wins);
rows whose code is not 2-8 digits are reported as parse errors and skipped.
Prints a JSON summary (source sha256, counts); exits 2 on malformed input.
"""
import csv
import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path
import xml.etree.ElementTree as ET

HSN_RE = re.compile(r"^[0-9]{2,8}$")
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}


def _xlsx_rows(data: bytes, sheet_name=None):
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.findall("m:si", NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
        if sheet_name is None:
            sheet_path = next((n for n in names if n.startswith("xl/worksheets/sheet")), None)
        else:
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            relmap = {rel.get("Id"): rel.get("Target") for rel in rels}
            rid = next((s.get(f"{{{NS['r']}}}id") for s in wb.iter(f"{{{NS['m']}}}sheet")
                        if s.get("name") == sheet_name), None)
            if rid is None or rid not in relmap:
                raise ValueError(f"sheet {sheet_name!r} not found in workbook")
            target = relmap[rid].lstrip("/")
            sheet_path = target if target.startswith("xl/") else "xl/" + target
        if sheet_path is None:
            raise ValueError("no worksheet in workbook")
        sheet_name = sheet_path
        root = ET.fromstring(zf.read(sheet_name))
    rows = []
    for row in root.iter(f"{{{NS['m']}}}row"):
        cells = {}
        for cell in row.findall("m:c", NS):
            ref = cell.get("r", "")
            col = re.match(r"([A-Z]+)", ref)
            if not col:
                continue
            idx = 0
            for ch in col.group(1):
                idx = idx * 26 + (ord(ch) - 64)
            value_el = cell.find("m:v", NS)
            text = ""
            if cell.get("t") == "s" and value_el is not None and value_el.text is not None:
                text = shared[int(value_el.text)] if int(value_el.text) < len(shared) else ""
            elif cell.get("t") == "inlineStr":
                text = "".join(t.text or "" for t in cell.iter(f"{{{NS['m']}}}t"))
            elif value_el is not None:
                text = value_el.text or ""
            cells[idx - 1] = text.strip()
        if cells:
            rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
    return rows


def _csv_rows(text: str):
    return [row for row in csv.reader(io.StringIO(text))]


def convert(source: Path, sheet=None, skip_codes=()) -> dict:
    data = source.read_bytes()
    skip = {str(c) for c in skip_codes}
    summary = {"source": str(source), "source_sha256": hashlib.sha256(data).hexdigest(),
               "sheet": sheet, "codes": 0, "duplicates": 0,
               "skipped_explicit": [], "parse_errors": []}
    suffix = source.suffix.lower()
    if suffix == ".xlsx":
        rows = _xlsx_rows(data, sheet_name=sheet)
    elif suffix == ".csv":
        rows = _csv_rows(data.decode("utf-8-sig"))
    else:
        raise ValueError(f"unsupported source type {suffix!r} (expected .xlsx or .csv)")
    if not rows:
        raise ValueError("source has no rows")

    def norm(cell):
        return re.sub(r"[^a-z0-9]", "", str(cell).lower())

    header = [norm(c) for c in rows[0]]
    code_col = next((i for i, h in enumerate(header) if "hsn" in h or h in ("code", "hscode", "hsccode")), None)
    desc_col = next((i for i, h in enumerate(header) if "desc" in h), None)
    start = 1 if code_col is not None else 0
    if code_col is None:
        code_col, desc_col = 0, 1

    entries, seen = [], {}
    for offset, row in enumerate(rows[start:], start=start + 1):
        code = str(row[code_col]).strip() if code_col < len(row) else ""
        if not code:
            continue
        if code in skip:
            desc_skip = str(row[desc_col]).strip() if desc_col is not None and desc_col < len(row) else ""
            summary["skipped_explicit"].append({"row": offset, "code": code, "description": desc_skip})
            continue
        if not HSN_RE.fullmatch(code):
            summary["parse_errors"].append({"row": offset, "value": code, "reason": "code is not 2-8 digits"})
            continue
        desc = str(row[desc_col]).strip() if desc_col is not None and desc_col < len(row) else ""
        if code in seen:
            summary["duplicates"] += 1
            if not seen[code]["description"] and desc:
                seen[code]["description"] = desc
            continue
        entry = {"code": code, "description": desc}
        seen[code] = entry
        entries.append(entry)
    entries.sort(key=lambda e: e["code"])
    summary["codes"] = len(entries)
    summary["entries"] = entries
    return summary


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    sheet, skip_codes, positional = None, [], []
    i = 0
    while i < len(argv):
        if argv[i] == "--sheet" and i + 1 < len(argv):
            sheet = argv[i + 1]
            i += 2
        elif argv[i] == "--skip-code" and i + 1 < len(argv):
            skip_codes.append(argv[i + 1])
            i += 2
        else:
            positional.append(argv[i])
            i += 1
    if len(positional) != 2:
        print("usage: hsn_master_convert.py [--sheet NAME] [--skip-code CODE ...] <HSN-list.xlsx|csv> <output.json>",
              file=sys.stderr)
        return 2
    source, dest = Path(positional[0]), Path(positional[1])
    try:
        summary = convert(source, sheet=sheet, skip_codes=skip_codes)
    except Exception as exc:  # malformed input: fail closed, write nothing
        print(json.dumps({"source": str(source), "error": f"{type(exc).__name__}: {exc}"}))
        return 2
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(summary.pop("entries"), ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
