"""HSN master conversion (tools/hsn_master_convert.py): portal .xlsx/.csv -> exporter JSON.

Fixtures here are synthetic test inputs only; no production codes are invented.)
"""
import io
import json
import sys
import zipfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(ROOT / "tools"))

from tools.hsn_master_convert import main  # noqa: E402


def _xlsx_bytes():
    shared = ["HSN Code", "Description", "1702", "Other sugars", "1701", "Other dairy", "BAD1", "0901", "Fish"]
    def sst(idx):
        return f'<c r="A{{}}" t="s"><v>{idx}</v></c>'
    rows = []
    rows.append("<row>" + sst(0).format(1) + f'<c r="B1" t="s"><v>1</v></c>' + "</row>")
    rows.append("<row>" + f'<c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c>' + "</row>")
    rows.append("<row>" + f'<c r="A3" t="s"><v>4</v></c><c r="B3" t="s"><v>5</v></c>' + "</row>")
    rows.append("<row>" + f'<c r="A4" t="s"><v>2</v></c><c r="B4" t="s"><v>3</v></c>' + "</row>")  # duplicate 1702
    rows.append("<row>" + f'<c r="A5" t="s"><v>6</v></c><c r="B5" t="s"><v>5</v></c>' + "</row>")  # BAD1 invalid
    rows.append("<row>" + f'<c r="A6" t="s"><v>7</v></c><c r="B6" t="s"><v>8</v></c>' + "</row>")
    sheet = ('<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
             "<sheetData>" + "".join(rows) + "</sheetData></worksheet>")
    strings = ("<?xml version=\"1.0\"?><sst xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\">" +
               "".join(f"<si><t>{s}</t></si>" for s in shared) + "</sst>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/sharedStrings.xml", strings)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


def test_convert_xlsx_dedupes_and_reports(tmp_path):
    source = tmp_path / "HSN_List.xlsx"
    source.write_bytes(_xlsx_bytes())
    dest = tmp_path / "gst_hsn_master.json"
    assert main([str(source), str(dest)]) == 0
    entries = json.loads(dest.read_text(encoding="utf-8"))
    assert entries == [
        {"code": "0901", "description": "Fish"},
        {"code": "1701", "description": "Other dairy"},
        {"code": "1702", "description": "Other sugars"},
    ]


def test_convert_csv(tmp_path):
    source = tmp_path / "hsn.csv"
    source.write_text("HSN,Description\n1702,Other sugars\n1702,Duplicate row\n", encoding="utf-8")
    dest = tmp_path / "out.json"
    assert main([str(source), str(dest)]) == 0
    assert json.loads(dest.read_text(encoding="utf-8")) == [{"code": "1702", "description": "Other sugars"}]


def _two_sheet_bytes():
    shared = ["SAC_CD", "SAC_Description", "995411", "Construction services",
              "HSN_CD", "HSN_Description", "1702", "Other sugars", "2307 00", "Wine lees grouped"]
    def sheet(rows_xml):
        return ('<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>" + rows_xml + "</sheetData></worksheet>")
    sac = sheet('<row><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                '<row><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>')
    hsn = sheet('<row><c r="A1" t="s"><v>4</v></c><c r="B1" t="s"><v>5</v></c></row>'
                '<row><c r="A2" t="s"><v>6</v></c><c r="B2" t="s"><v>7</v></c></row>'
                '<row><c r="A3" t="s"><v>8</v></c><c r="B3" t="s"><v>7</v></c></row>')
    workbook = ('<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                '<sheet name="SAC_MSTR" sheetId="1" r:id="rId1"/><sheet name="HSN_MSTR" sheetId="2" r:id="rId2"/>'
                "</sheets></workbook>")
    rels = ('<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Target="worksheets/sheet2.xml"/></Relationships>')
    strings = ("<?xml version=\"1.0\"?><sst xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\">" +
               "".join(f"<si><t>{s}</t></si>" for s in shared) + "</sst>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", rels)
        zf.writestr("xl/sharedStrings.xml", strings)
        zf.writestr("xl/worksheets/sheet1.xml", sac)
        zf.writestr("xl/worksheets/sheet2.xml", hsn)
    return buf.getvalue()


def test_convert_selects_named_sheet_and_skips_explicit_codes(tmp_path):
    source = tmp_path / "HSN_SAC.xlsx"
    source.write_bytes(_two_sheet_bytes())
    dest = tmp_path / "out.json"
    assert main(["--sheet", "HSN_MSTR", "--skip-code", "2307 00", str(source), str(dest)]) == 0
    assert json.loads(dest.read_text(encoding="utf-8")) == [{"code": "1702", "description": "Other sugars"}]


def test_installed_production_master():
    path = BACKEND / "app" / "data" / "gst_hsn_master.json"
    entries = json.loads(path.read_text(encoding="utf-8"))
    by_code = {entry["code"]: entry["description"] for entry in entries}
    assert len(entries) == 21933 and len(by_code) == 21933
    assert by_code["1702"].startswith("OTHER SUGARS")
    assert by_code["230700"] == "WINE LEES, ARGOL"
    assert by_code["251400"].startswith("SLATE, WHETHER OR NOT")
    assert "2307 00" not in by_code and "2514 00" not in by_code
    assert "995411" not in by_code           # SAC_MSTR excluded
    assert by_code["01"] == "LIVE ANIMALS"   # leading zero preserved


def test_convert_malformed_input_fails_closed(tmp_path):
    source = tmp_path / "broken.xlsx"
    source.write_text("not a workbook", encoding="utf-8")
    dest = tmp_path / "out.json"
    assert main([str(source), str(dest)]) == 2
    assert not dest.exists()
