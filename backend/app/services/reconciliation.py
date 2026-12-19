"""Opening reconciliation report (prompt-pack C7). Read-only: nothing in this module writes to the database.

What is compared (spec section 16):
- WORKBOOK figures against the posted `opening` journal entry, by account: cash 1000, bank 1010, inventory 1100,
  customer receivables 1200, supplier payables 2000 and the equity account chosen for the opening (3000 or 9990),
  debit and credit side separately. Optional per-customer, per-supplier and per-item lists are compared one by one.
- CURRENT ledger balances are shown separately as information only. They move with every sale, so they are never
  compared with opening figures.
- Integrity checks that need no workbook: inventory ledger against stock value (reuses stock.reconciliation), customer
  balances against the 1200 ledger (reuses customer_receipts.receivables), supplier balances against the 2000 ledger,
  the opening entry against the master data and the opening stock movements.

A difference is reported, never corrected: V4 posts no adjustment to force a tie.
"""
from app.services import customer_receipts, opening, stock

SOURCE = "opening"
CATEGORIES = (("1000", "Cash"), ("1010", "Bank/UPI"), ("1100", "Inventory"),
              ("1200", "Customer Receivables"), ("2000", "Supplier Payables"),
              ("1201", "Input CGST"), ("1202", "Input SGST"), ("1203", "Input IGST"),
              ("2100", "Output CGST"), ("2101", "Output SGST"), ("2102", "Output IGST"),
              ("2200", "GST Payable"))
EQUITY = {"3000": "Owner Capital", "9990": "Opening Balance Suspense"}
NAMES = {**dict(CATEGORIES), **EQUITY}
GST_CODES = {"1201", "1202", "1203", "2100", "2101", "2102", "2200"}

HINTS = {
    "1000": "Correct the Opening_Balances cash row. V4 loads cash from the debit column only; a credit cash balance is not supported.",
    "1010": "Correct the Opening_Balances bank row. V4 loads bank from the debit column only; a credit bank balance is not supported.",
    "1100": "Correct Opening Stock or Purchase Price in Product_Master, or the Opening_Balances inventory row. V4 values each "
            "stock line at quantity x purchase price, rounded half-up to the paisa.",
    "1200": "Correct the Customers sheet Opening Balance column or the Opening_Balances receivables row "
            "(positive = customer owes us, negative = customer advance).",
    "2000": "Correct the Suppliers sheet Opening Balance column or the Opening_Balances payables row "
            "(positive = we owe the supplier, negative = we overpaid).",
    "1201": "Correct the Opening_Balances Input CGST debit row; opening GST credits are loaded only in the debit column.",
    "1202": "Correct the Opening_Balances Input SGST debit row; opening GST credits are loaded only in the debit column.",
    "1203": "Correct the Opening_Balances Input IGST debit row; opening GST credits are loaded only in the debit column.",
    "2100": "Correct the Opening_Balances Output CGST credit row; opening output tax is loaded only in the credit column.",
    "2101": "Correct the Opening_Balances Output SGST credit row; opening output tax is loaded only in the credit column.",
    "2102": "Correct the Opening_Balances Output IGST credit row; opening output tax is loaded only in the credit column.",
    "2200": "Correct the Opening_Balances GST Payable credit row; the combined account does not preserve a payable split by tax head.",
    "equity": "Correct the Opening_Balances figures so that the selected equity account equals assets minus liabilities "
              "(it is the balancing figure; the account is the one chosen for the import, not read from the workbook).",
    "other": "V4's opening entry posts only cash, bank, inventory, customer receivables, supplier payables, GST accounts and the selected "
             "equity account. Remove this figure from Opening_Balances or record it as a normal transaction after the opening.",
}
NOTE_CURRENT = ("Current ledger balances after every posting so far, shown for information only. They are not compared "
                "with the opening figures once trading has started.")


def money(paise: int) -> str:
    sign = "-" if paise < 0 else ""
    paise = abs(paise)
    return f"{sign}{paise // 100:,}.{paise % 100:02d}"


def workbook_figures(accounts) -> tuple[dict, list[str]]:
    """Sheet rows -> {code: (debit, credit)}; a code listed twice is a problem (the first row is kept)."""
    out, problems = {}, []
    for row in accounts or []:
        if row["code"] in out:
            problems.append(f"Account {row['code']} appears twice in the workbook figures; keep one row per account.")
            continue
        out[row["code"]] = (row["debit"], row["credit"])
    return out, problems


def compare_accounts(v4: dict, workbook: dict, *, exclude_codes=()) -> list[dict]:
    """Pure comparison of {code: (debit, credit)} that V4 holds (or is about to post) with the workbook figures.

    `workbook` = {"equity_account": "3000"|"9990", "accounts": [{"code", "debit", "credit"}]}.
    """
    sheet, _ = workbook_figures(workbook.get("accounts"))
    equity = workbook["equity_account"]
    excluded = set(exclude_codes)
    codes = [c for c, _ in CATEGORIES if c not in excluded] + [equity]
    codes += sorted(c for c, (d, cr) in sheet.items() if c not in codes and c not in excluded and (d or cr))
    rows = []
    for code in codes:
        wd, wc = sheet.get(code, (0, 0))
        vd, vc = v4.get(code, (0, 0))
        name = NAMES.get(code, f"Account {code}")
        ok = (wd, wc) == (vd, vc)
        row = {"account": code, "name": name, "workbook_debit": wd, "workbook_credit": wc, "v4_debit": vd, "v4_credit": vc,
               "difference_debit": vd - wd, "difference_credit": vc - wc, "ok": ok, "explain": None}
        if not ok:
            hint = HINTS.get(code) or (HINTS["equity"] if code == equity else HINTS["other"])
            absent = " (the workbook has no row for it)" if code not in sheet else ""
            row["explain"] = (f"{name} ({code}): workbook Dr {money(wd)} Cr {money(wc)}{absent}, V4 Dr {money(vd)} Cr {money(vc)}, "
                              f"difference Dr {money(vd - wd)} Cr {money(vc - wc)}. {hint} V4 does not post adjustments to force a tie.")
        rows.append(row)
    return rows


def _entry(db):
    return db.one("SELECT id, entry_date, memo FROM journal_entries WHERE source_type = :s AND reverses_entry_id IS NULL",
                  {"s": SOURCE})


def _opening_accounts(db, entry_id: int) -> dict:
    rows = db.all(
        "SELECT a.code, SUM(l.debit) AS debit, SUM(l.credit) AS credit FROM journal_lines l "
        "JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = :e GROUP BY a.code ORDER BY a.code", {"e": entry_id})
    return {r["code"]: (r["debit"], r["credit"]) for r in rows}


def _current_position(db) -> dict:
    rows = db.all("SELECT code, name, debit, credit, net FROM trial_balance WHERE code IN "
                  "('1000','1010','1100','1200','2000','1201','1202','1203','2100','2101','2102','2200','3000','9990') ORDER BY code")
    return {"note": NOTE_CURRENT, "accounts": [{"account": r["code"], "name": r["name"], "debit": r["debit"],
                                                "credit": r["credit"], "net": r["net"]} for r in rows]}


def _ledger_net(db, code: str) -> int:
    return db.one("SELECT COALESCE(SUM(l.debit - l.credit), 0) AS n FROM journal_lines l "
                  "JOIN journal_entries e ON e.id = l.entry_id JOIN accounts a ON a.id = l.account_id "
                  "WHERE e.status = 'posted' AND a.code = :c", {"c": code})["n"]


def _party_rows(masters, v4_by_id, listed, label):
    """One row per party that has a balance anywhere (master data, opening entry or the workbook list)."""
    rows, problems = [], []
    by_code = {m["code"]: m for m in masters}
    wb = None
    if listed is not None:
        wb = {}
        for p in listed:
            if p["code"] in wb:
                problems.append(f"{label} {p['code']} appears twice in the workbook list.")
            wb.setdefault(p["code"], p["balance"])
    codes = [m["code"] for m in masters if m["opening_balance"] or v4_by_id.get(m["id"]) or (wb and m["code"] in wb)]
    if wb:
        codes += [c for c in wb if c not in by_code]
    for code in codes:
        m = by_code.get(code)
        master = m["opening_balance"] if m else None
        v4 = v4_by_id.get(m["id"], 0) if m else None
        workbook = None if wb is None else wb.get(code, 0)
        ok = (m is not None and master == v4) and (workbook is None or workbook == v4)
        rows.append({"code": code, "name": m["name"] if m else None, "master_balance": master, "v4_balance": v4,
                     "workbook_balance": workbook, "difference": None if workbook is None or v4 is None else v4 - workbook, "ok": ok})
        if not ok:
            if m is None:
                problems.append(f"{label} {code} is in the workbook list but not in V4.")
            elif master != v4:
                problems.append(f"{label} {code}: master opening balance {money(master)} differs from the opening entry {money(v4)}.")
            else:
                problems.append(f"{label} {code}: workbook balance {money(workbook)} differs from the opening entry {money(v4)}. "
                                f"Correct the {label.lower()} opening balance in the workbook; V4 does not post adjustments.")
    return rows, problems


def _item_rows(db, listed):
    moved = {r["sku"]: r for r in db.all(
        "SELECT i.sku, SUM(m.qty_change_milli) AS qty, SUM(m.value_change) AS value FROM stock_movements m "
        "JOIN items i ON i.id = m.item_id WHERE m.reason = 'opening' GROUP BY i.id")}
    if listed is None:
        return [], [], moved
    wb, problems, rows = {}, [], []
    for it in listed:
        if it["sku"] in wb:
            problems.append(f"Item {it['sku']} appears twice in the workbook list.")
        wb.setdefault(it["sku"], it)
    for sku in [s for s in wb if wb[s]["qty_milli"] or wb[s]["value"] or s in moved] + [s for s in moved if s not in wb]:
        w, v = wb.get(sku), moved.get(sku)
        wq, wv = (w["qty_milli"], w["value"]) if w else (0, 0)
        vq, vv = (v["qty"], v["value"]) if v else (0, 0)
        ok = (wq, wv) == (vq, vv)
        rows.append({"sku": sku, "workbook_qty_milli": wq, "workbook_value": wv, "v4_qty_milli": vq, "v4_value": vv, "ok": ok})
        if not ok:
            problems.append(f"Item {sku}: workbook quantity {wq / 1000:g} / value {money(wv)} differs from V4 opening stock "
                            f"{vq / 1000:g} / {money(vv)}. Correct Opening Stock or Purchase Price; V4 does not post adjustments.")
    return rows, problems, moved


def _integrity(db, entry_id, party_problems, moved) -> tuple[dict, list[str]]:
    problems = []
    inv = stock.reconciliation(db)
    if inv["difference"] != 0:
        problems.append(f"Inventory ledger (1100) {money(inv['ledger_paise'])} differs from stock value {money(inv['stock_paise'])} "
                        f"by {money(inv['difference'])}.")
    for u in inv["unbalanced_entries"]:
        problems.append(f"Journal entry {u['entry_id']} does not balance (difference {money(u['diff'])}).")

    recv = customer_receipts.receivables(db)
    recv_bad = [{"code": r["code"], "balance": r["balance"], "ledger_balance": r["ledger_balance"]}
                for r in recv if r["ledger_balance"] != r["balance"]]
    recv_total, recv_ledger = sum(r["balance"] for r in recv), _ledger_net(db, "1200")
    receivables = {"ok": not recv_bad and recv_total == recv_ledger, "balances_total": recv_total,
                   "ledger_1200": recv_ledger, "mismatched_customers": recv_bad}
    for r in recv_bad:
        problems.append(f"Customer {r['code']}: balance {money(r['balance'])} differs from the 1200 ledger {money(r['ledger_balance'])}.")
    if recv_total != recv_ledger:
        problems.append(f"Customer balances total {money(recv_total)} but the 1200 ledger is {money(recv_ledger)}.")

    pay = db.all(
        "SELECT sb.supplier_id, sb.code, sb.balance, COALESCE((SELECT SUM(l.credit - l.debit) FROM journal_lines l "
        "JOIN journal_entries e ON e.id = l.entry_id JOIN accounts a ON a.id = l.account_id WHERE a.code = '2000' "
        "AND l.party_type = 'supplier' AND l.party_id = sb.supplier_id AND e.status = 'posted'), 0) AS ledger_balance "
        "FROM supplier_balance sb ORDER BY sb.supplier_id")
    pay_bad = [{"code": r["code"], "balance": r["balance"], "ledger_balance": r["ledger_balance"]}
               for r in pay if r["ledger_balance"] != r["balance"]]
    pay_total, pay_ledger = sum(r["balance"] for r in pay), -_ledger_net(db, "2000")
    payables = {"ok": not pay_bad and pay_total == pay_ledger, "balances_total": pay_total,
                "ledger_2000": pay_ledger, "mismatched_suppliers": pay_bad}
    for r in pay_bad:
        problems.append(f"Supplier {r['code']}: balance {money(r['balance'])} differs from the 2000 ledger {money(r['ledger_balance'])}.")
    if pay_total != pay_ledger:
        problems.append(f"Supplier balances total {money(pay_total)} but the 2000 ledger is {money(pay_ledger)}.")

    lines = db.one("SELECT COALESCE(SUM(debit), 0) AS dr, COALESCE(SUM(credit), 0) AS cr FROM journal_lines WHERE entry_id = :e",
                   {"e": entry_id})
    inv_line = db.one("SELECT COALESCE(SUM(l.debit - l.credit), 0) AS n FROM journal_lines l JOIN accounts a ON a.id = l.account_id "
                      "WHERE l.entry_id = :e AND a.code = '1100'", {"e": entry_id})["n"]
    moved_value = sum(m["value"] for m in moved.values())
    opening_entry = {"balanced": lines["dr"] == lines["cr"], "party_lines_match_masters": not party_problems,
                     "stock_movements_match_1100": moved_value == inv_line,
                     "opening_stock_value": moved_value, "opening_1100": inv_line}
    if not opening_entry["balanced"]:
        problems.append(f"The opening entry does not balance: debits {money(lines['dr'])}, credits {money(lines['cr'])}.")
    if not opening_entry["stock_movements_match_1100"]:
        problems.append(f"Opening stock movements total {money(moved_value)} but the opening entry holds {money(inv_line)} in 1100.")
    opening_entry["ok"] = all(opening_entry[k] for k in ("balanced", "party_lines_match_masters", "stock_movements_match_1100"))
    return {"inventory": {**inv, "ok": inv["ok"]}, "receivables": receivables, "payables": payables,
            "opening_entry": opening_entry, "unbalanced_entries": inv["unbalanced_entries"]}, problems


def opening_report(db, workbook: dict | None = None) -> dict:
    """The C7 report. `workbook` (optional) = {"equity_account", "accounts", "customers"?, "suppliers"?, "items"?}."""
    entry = _entry(db)
    report = {"opening": {"posted": entry is not None}, "compared": workbook is not None, "complete": True, "accounts": [],
              "parties": {"customers": [], "suppliers": []}, "items": [], "current_position": _current_position(db),
              "integrity": None, "problems": [], "warnings": []}
    if entry is None:
        report["problems"].append("The opening entry has not been posted, so there is nothing to reconcile yet.")
        report["ok"] = False
        return report
    report["opening"].update({"journal_entry_id": entry["id"], "as_of": entry["entry_date"]})
    gst = opening._gst_opening_record(db, entry["id"])
    gst["compared"] = gst["status"] == "verified" and workbook is not None
    report["gst_opening"] = gst
    if gst["status"] != "verified":
        report["complete"] = False
        report["warnings"].append(
            "GST opening position is unresolved and was not compared; the displayed GST position is not zero.")
    v4 = _opening_accounts(db, entry["id"])
    problems = report["problems"]

    if workbook is not None:
        _, dup = workbook_figures(workbook.get("accounts"))
        problems += dup
        report["accounts"] = compare_accounts(v4, workbook, exclude_codes=GST_CODES if gst["status"] != "verified" else ())
        if gst["status"] != "verified":
            sheet, _ = workbook_figures(workbook.get("accounts"))
            for code in sorted(GST_CODES):
                wd, wc = sheet.get(code, (0, 0))
                report["accounts"].append({"account": code, "name": NAMES[code], "workbook_debit": wd,
                                           "workbook_credit": wc, "v4_debit": None, "v4_credit": None,
                                           "difference_debit": None, "difference_credit": None, "ok": None,
                                           "explain": None})
        problems += [r["explain"] for r in report["accounts"] if r["ok"] is False]
    else:
        names = [c for c, _ in CATEGORIES if c not in GST_CODES] + [c for c in EQUITY if c in v4]
        for code in names:
            vd, vc = v4.get(code, (0, 0))
            report["accounts"].append({"account": code, "name": NAMES[code], "workbook_debit": None, "workbook_credit": None,
                                       "v4_debit": vd, "v4_credit": vc, "difference_debit": None, "difference_credit": None,
                                       "ok": None, "explain": None})
        for code in sorted(GST_CODES):
            vd, vc = v4.get(code, (0, 0)) if gst["status"] == "verified" else (None, None)
            report["accounts"].append({"account": code, "name": NAMES[code], "workbook_debit": None,
                                       "workbook_credit": None, "v4_debit": vd, "v4_credit": vc,
                                       "difference_debit": None, "difference_credit": None, "ok": None,
                                       "explain": None})

    lines = db.all("SELECT party_type, party_id, SUM(debit) AS dr, SUM(credit) AS cr FROM journal_lines "
                   "WHERE entry_id = :e AND party_type IS NOT NULL GROUP BY party_type, party_id", {"e": entry["id"]})
    cust_v4 = {l["party_id"]: l["dr"] - l["cr"] for l in lines if l["party_type"] == "customer"}
    supp_v4 = {l["party_id"]: l["cr"] - l["dr"] for l in lines if l["party_type"] == "supplier"}
    wb = workbook or {}
    cust_rows, cust_problems = _party_rows(db.all("SELECT id, code, name, opening_balance FROM customers ORDER BY id"),
                                           cust_v4, wb.get("customers"), "Customer")
    supp_rows, supp_problems = _party_rows(db.all("SELECT id, code, name, opening_balance FROM suppliers ORDER BY id"),
                                           supp_v4, wb.get("suppliers"), "Supplier")
    report["parties"] = {"customers": cust_rows, "suppliers": supp_rows}
    item_rows, item_problems, moved = _item_rows(db, wb.get("items"))
    report["items"] = item_rows
    integrity, integrity_problems = _integrity(db, entry["id"], cust_problems + supp_problems, moved)
    report["integrity"] = integrity
    problems += cust_problems + supp_problems + item_problems + integrity_problems
    report["ok"] = not problems
    return report
