"""GST set-off, set-off correction and GST payment (C6).

Set-off. The amounts are the accountant's approved figures and are only ENTERED here: nothing is calculated or allocated.
The credit-to-liability allocation order is not coded and no allocation matrix is stored (the frozen schema has none). The
journal needs only the per-head totals the schema does hold:
    Dr Output CGST 2100 / SGST 2101 / IGST 2102   the ledger balance of each head through period_end (cleared in full)
    Cr Input  CGST 1201 / SGST 1202 / IGST 1203   the credit used on each head (entered)
    Cr GST Payable 2200                           the sum of the three payable figures (entered)
It balances only when output = credit used + payable, so the service refuses figures that do not tie to the ledger instead of
guessing; it also refuses credit above the input balance and cash payable above that head's output. Unused credit stays in the
input accounts and carries forward. A set-off is dated period_end, must be later than every earlier set-off, and the month must be over.

Correction. The schema allows one set-off per period_end and has no triggers on gst_setoffs, so a correction is: reverse the
current journal (reverses_entry_id), post a replacement journal from the new figures, update the one gst_setoffs row in place,
and write an audit_log row holding the old and new figures and the reason, all in one transaction. Only the latest set-off can
be corrected, only while its period is not locked, and never if GST Payable would fall below what has already been paid.
The row itself keeps no history: the history is the journal chain plus the append-only audit log.

Payment. Dr 2200, Cr Cash 1000 or Bank/UPI 1010, dated today, never more than the 2200 balance.
"""
from datetime import date, timedelta

from app.services import c6_support as support
from app.services.errors import ServiceError
from app.services.ledger import MODE_ACCOUNT, atomic, next_document_no, post_journal

SETOFF_ENDPOINT = "POST /api/gst/setoffs"
CORRECTION_ENDPOINT = "POST /api/gst/setoffs/{period_end}/corrections"
PAYMENT_ENDPOINT = "POST /api/gst/payments"
ROLES = ("owner", "manager")
HEADS = ("igst", "cgst", "sgst")
OUTPUT = {"cgst": "2100", "sgst": "2101", "igst": "2102"}
INPUT = {"cgst": "1201", "sgst": "1202", "igst": "1203"}
USED = {h: f"{h}_credit_used" for h in HEADS}
PAYABLE = {h: f"payable_{h}" for h in HEADS}
FIGURE_KEYS = tuple(USED.values()) + tuple(PAYABLE.values())
SETOFF_COLUMNS = "id, period_end, " + ", ".join(FIGURE_KEYS) + ", journal_entry_id, created_at, created_by"


# ---------- set-off: figures and journal ----------
def _figures(body: dict) -> dict:
    return {k: body[k] for k in FIGURE_KEYS}


def _position(db, period_end: str) -> tuple[dict, dict]:
    output = {h: -support.ledger_net(db, OUTPUT[h], upto=period_end) for h in HEADS}      # credit-normal
    available = {h: support.ledger_net(db, INPUT[h], upto=period_end) for h in HEADS}      # debit-normal
    return output, available


def _validate(db, period_end: str, fig: dict) -> dict:
    """Refuse figures that cannot form a balanced, sensible journal. Returns the output cleared per head."""
    output, available = _position(db, period_end)
    for h in HEADS:
        if output[h] < 0:
            raise ServiceError(409, f"Output {h.upper()} is a negative balance ({output[h]} paise) at {period_end}; "
                                    "that case is not supported, ask the accountant how it is to be handled")
        if available[h] < 0:
            raise ServiceError(409, f"Input {h.upper()} credit is a negative balance ({available[h]} paise) at {period_end}")
    for h in HEADS:
        if fig[USED[h]] > available[h]:
            raise ServiceError(409, f"{h.upper()} credit used {fig[USED[h]]} is more than the input credit in the ledger ({available[h]})")
    for h in HEADS:
        if fig[PAYABLE[h]] > output[h]:
            raise ServiceError(409, f"Payable {h.upper()} {fig[PAYABLE[h]]} is above the {h.upper()} output in the ledger ({output[h]})")
    total_output = sum(output.values())
    used, payable = sum(fig[USED[h]] for h in HEADS), sum(fig[PAYABLE[h]] for h in HEADS)
    if total_output == 0:
        raise ServiceError(409, f"Nothing to set off: there is no GST output liability in the ledger at {period_end}")
    if used + payable != total_output:
        raise ServiceError(409, f"Credit used plus payable must equal the GST output in the ledger: output {total_output} "
                                f"(CGST {output['cgst']}, SGST {output['sgst']}, IGST {output['igst']}) but credit used {used} + payable {payable} = {used + payable}")
    _refuse_cross_head_credit(output, fig)
    return output


def _refuse_cross_head_credit(output: dict, fig: dict) -> None:
    """CGST credit may pay only CGST or IGST output, and SGST credit only SGST or IGST output; IGST credit may pay any head.

    Credit covers `output[h] - payable[h]` of each head. With the totals already tied, a legal allocation exists exactly
    when CGST output is covered by CGST + IGST credit and SGST output by SGST + IGST credit. This refuses only the illegal
    CGST <-> SGST cross-use. It does NOT enforce the full order of utilisation (IGST first, rule 88A): V4's set-off figures
    are entered from, and reconciled to, the GST Portal, which remains the authority.
    """
    covered = {h: output[h] - fig[PAYABLE[h]] for h in HEADS}
    for h, other in (("cgst", "sgst"), ("sgst", "cgst")):
        allowed = fig[USED[h]] + fig[USED["igst"]]
        if covered[h] > allowed:
            raise ServiceError(409, f"{h.upper()} output covered by credit is {covered[h]} paise, but only {allowed} paise of "
                                    f"{h.upper()} and IGST credit is used; {other.upper()} credit cannot pay {h.upper()} output "
                                    f"(CGST credit cannot pay SGST, and SGST credit cannot pay CGST)")


def _journal_lines(output: dict, fig: dict) -> list[tuple]:
    lines = [(OUTPUT[h], output[h], 0, None, None) for h in HEADS]
    lines += [(INPUT[h], 0, fig[USED[h]], None, None) for h in HEADS]
    lines.append(("2200", 0, sum(fig[PAYABLE[h]] for h in HEADS), None, None))
    return lines


def _memo(period_end: str, fig: dict, suffix: str = "") -> str:
    used = ", ".join(f"{h.upper()} {fig[USED[h]]}" for h in HEADS)
    pay = ", ".join(f"{h.upper()} {fig[PAYABLE[h]]}" for h in HEADS)
    return f"GST set-off {period_end}{suffix} (accountant's figures) credit used: {used}; payable: {pay}"


def _check_period_end(db, period_end: str) -> None:
    day = support.real_date(period_end, "period_end")
    if (day + timedelta(days=1)).day != 1:
        raise ServiceError(422, "period_end must be the last day of a month")
    if period_end > support.today_ist():
        raise ServiceError(400, "A month cannot be set off before it has ended")
    support.require_open_period(db, period_end)


def _corrections(db, period_end: str) -> int:
    return db.one("SELECT COUNT(*) AS n FROM journal_entries WHERE source_type = 'gst_setoff_reversal' AND source_ref LIKE :p",
                  {"p": f"{period_end}#%"})["n"]


# ---------- set-off: reading ----------
def _setoff_document(db, row: dict) -> dict:
    entry = db.one("SELECT journal_no FROM journal_entries WHERE id = :id", {"id": row["journal_entry_id"]})
    cleared = {h: 0 for h in HEADS}
    for line in db.all("SELECT a.code AS code, SUM(l.debit) AS d FROM journal_lines l JOIN accounts a ON a.id = l.account_id "
                       "WHERE l.entry_id = :e GROUP BY a.code", {"e": row["journal_entry_id"]}):
        for h in HEADS:
            if line["code"] == OUTPUT[h]:
                cleared[h] = line["d"]
    return {**row, "journal_no": entry["journal_no"], "output_cleared": cleared, "corrections": _corrections(db, row["period_end"]),
            "authentication_note": support.AUTH_NOTE}


def get_setoff(db, period_end: str) -> dict:
    row = db.one(f"SELECT {SETOFF_COLUMNS} FROM gst_setoffs WHERE period_end = :p", {"p": period_end})
    if row is None:
        raise ServiceError(404, "GST set-off not found for that period")
    return _setoff_document(db, row)


def list_setoffs(db) -> list[dict]:
    return [_setoff_document(db, r) for r in db.all(f"SELECT {SETOFF_COLUMNS} FROM gst_setoffs ORDER BY period_end DESC")]


# ---------- set-off: create ----------
def create_setoff(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    key = support.require_key(idempotency_key)
    digest = support.request_hash(body)
    period_end, fig = body["period_end"], _figures(body)
    with atomic(db, immediate=True):
        prior = support.replay(db, key, SETOFF_ENDPOINT, digest)
        if prior is not None:
            return prior, True
        support.require_role(db, body["user_id"], ROLES, "Posting user")
        support.require_opening_gst_resolved(db)
        _check_period_end(db, period_end)
        if db.one("SELECT 1 AS x FROM gst_setoffs WHERE period_end = :p", {"p": period_end}):
            raise ServiceError(409, f"A set-off for {period_end} is already recorded; use a correction to change it")
        latest = db.one("SELECT MAX(period_end) AS m FROM gst_setoffs")["m"]
        if latest and period_end <= latest:
            raise ServiceError(409, f"A set-off must be later than the latest one recorded ({latest})")
        output = _validate(db, period_end, fig)
        entry_id = post_journal(db, journal_no=f"JE-GSTSO-{period_end}", entry_date=period_end, source_type="gst_setoff",
                                source_ref=period_end, memo=_memo(period_end, fig), posted_by=body["user_id"],
                                lines=_journal_lines(output, fig))
        db.execute(
            f"INSERT INTO gst_setoffs(period_end, {', '.join(FIGURE_KEYS)}, journal_entry_id, created_at, created_by) "
            f"VALUES (:pe, {', '.join(':' + k for k in FIGURE_KEYS)}, :j, :at, :by)",
            {"pe": period_end, **fig, "j": entry_id, "at": support.now(), "by": body["user_id"]})
        document = get_setoff(db, period_end)
        support.finish(db, key=key, endpoint=SETOFF_ENDPOINT, digest=digest, user_id=body["user_id"], action="gst_setoff",
                       reference=period_end, document=document, amount=sum(fig[PAYABLE[h]] for h in HEADS))
        return document, False


# ---------- set-off: correction ----------
def _require_payable_covers_payments(db) -> None:
    """Running balance of GST Payable 2200 (credit - debit) at the end of every date must never be negative."""
    rows = db.all(
        "SELECT e.entry_date AS d, SUM(l.credit) - SUM(l.debit) AS n FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id "
        "JOIN accounts a ON a.id = l.account_id WHERE e.status = 'posted' AND a.code = '2200' GROUP BY e.entry_date ORDER BY e.entry_date")
    running = 0
    for r in rows:
        running += r["n"]
        if running < 0:
            raise ServiceError(409, f"The corrected set-off would leave GST payable {-running} paise short on {r['d']}: "
                                    "payments already paid are more than it. Nothing was changed")


def correct_setoff(db, period_end: str, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    key = support.require_key(idempotency_key)
    digest = support.request_hash({"period_end": period_end, **body})
    support.real_date(period_end, "period_end")
    new = _figures(body)
    with atomic(db, immediate=True):
        prior = support.replay(db, key, CORRECTION_ENDPOINT, digest)
        if prior is not None:
            return prior, True
        support.require_role(db, body["user_id"], ROLES, "Posting user")
        support.require_opening_gst_resolved(db)
        row = db.one(f"SELECT {SETOFF_COLUMNS} FROM gst_setoffs WHERE period_end = :p", {"p": period_end})
        if row is None:
            raise ServiceError(404, "GST set-off not found for that period")
        latest = db.one("SELECT MAX(period_end) AS m FROM gst_setoffs")["m"]
        if period_end != latest:
            raise ServiceError(409, f"Only the latest set-off ({latest}) can be corrected")
        support.require_open_period(db, period_end)
        old = _figures(row)
        if new == old:
            raise ServiceError(409, "The figures are the same as the recorded set-off; nothing to correct")
        if db.one("SELECT 1 AS x FROM journal_entries WHERE reverses_entry_id = :e", {"e": row["journal_entry_id"]}):
            raise ServiceError(409, "The current set-off journal has already been reversed")

        number = _corrections(db, period_end) + 1
        original = db.one("SELECT journal_no FROM journal_entries WHERE id = :id", {"id": row["journal_entry_id"]})
        swapped = [(ln["code"], ln["credit"], ln["debit"], ln["party_type"], ln["party_id"]) for ln in db.all(
            "SELECT a.code AS code, l.debit AS debit, l.credit AS credit, l.party_type AS party_type, l.party_id AS party_id "
            "FROM journal_lines l JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = :e ORDER BY l.id", {"e": row["journal_entry_id"]})]
        post_journal(db, journal_no=f"JE-GSTSO-{period_end}-X{number}", entry_date=period_end, source_type="gst_setoff_reversal",
                     source_ref=f"{period_end}#{number}", posted_by=body["user_id"],
                     memo=f"Reversal of {original['journal_no']}: {body['reason']}", lines=swapped,
                     reverses_entry_id=row["journal_entry_id"])
        output = _validate(db, period_end, new)                    # against the ledger with the old set-off reversed
        replacement = post_journal(db, journal_no=f"JE-GSTSO-{period_end}-R{number}", entry_date=period_end, source_type="gst_setoff",
                                   source_ref=f"{period_end}#{number}", posted_by=body["user_id"],
                                   memo=_memo(period_end, new, f" correction {number}"), lines=_journal_lines(output, new))
        db.execute("UPDATE gst_setoffs SET " + ", ".join(f"{k} = :{k}" for k in FIGURE_KEYS) + ", journal_entry_id = :j WHERE id = :id",
                   {**new, "j": replacement, "id": row["id"]})
        _require_payable_covers_payments(db)
        document = {"period_end": period_end, "correction_no": number, "reason": body["reason"], "previous": old,
                    "reversed_journal_no": original["journal_no"], "setoff": get_setoff(db, period_end),
                    "approval_status": support.VERIFIED, "authentication_note": support.AUTH_NOTE}
        document["replacement_journal_no"] = document["setoff"]["journal_no"]
        support.finish(db, key=key, endpoint=CORRECTION_ENDPOINT, digest=digest, user_id=body["user_id"],
                       action="gst_setoff_correction", reference=f"{period_end}#{number}", document=document,
                       amount=sum(new[PAYABLE[h]] for h in HEADS))
        return document, False


# ---------- payment ----------
def _payment_document(db, row: dict) -> dict:
    entry = db.one("SELECT journal_no FROM journal_entries WHERE id = :id", {"id": row["journal_entry_id"]})
    return {**row, "journal_no": entry["journal_no"], "authentication_note": support.AUTH_NOTE}


PAYMENT_COLUMNS = "id, payment_no, payment_date, amount, mode, challan_reference, journal_entry_id, created_by"


def get_payment(db, payment_no: str) -> dict:
    row = db.one(f"SELECT {PAYMENT_COLUMNS} FROM gst_payments WHERE payment_no = :n", {"n": payment_no})
    if row is None:
        raise ServiceError(404, "GST payment not found")
    return _payment_document(db, row)


def list_payments(db, limit: int) -> list[dict]:
    return [_payment_document(db, r) for r in db.all(f"SELECT {PAYMENT_COLUMNS} FROM gst_payments ORDER BY id DESC LIMIT :l", {"l": limit})]


def create_payment(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    key = support.require_key(idempotency_key)
    digest = support.request_hash(body)
    with atomic(db, immediate=True):
        prior = support.replay(db, key, PAYMENT_ENDPOINT, digest)
        if prior is not None:
            return prior, True
        support.require_role(db, body["user_id"], ROLES, "Posting user")
        support.require_opening_gst_resolved(db)
        today = support.today_ist()
        support.require_open_period(db, today)
        payable = -support.ledger_net(db, "2200", upto=today)
        if body["amount"] > payable:
            raise ServiceError(409, f"The payment {body['amount']} is more than the GST payable balance ({payable} paise)")
        if body["mode"] == "cash":
            support.require_cash(db, body["amount"], today)
        payment_no = next_document_no(db, "gst_payment", "GP-")
        entry_id = post_journal(
            db, journal_no=f"JE-GSTP-{payment_no[3:]}", entry_date=today, source_type="gst_payment", source_ref=payment_no,
            memo=f"GST payment {payment_no}" + (f" challan {body['challan_reference']}" if body.get("challan_reference") else ""),
            posted_by=body["user_id"], lines=[("2200", body["amount"], 0, None, None), (MODE_ACCOUNT[body["mode"]], 0, body["amount"], None, None)])
        payment_id = db.execute(
            "INSERT INTO gst_payments(payment_no, payment_date, amount, mode, challan_reference, journal_entry_id, created_by) "
            "VALUES (:n, :d, :a, :m, :c, :j, :by)",
            {"n": payment_no, "d": today, "a": body["amount"], "m": body["mode"], "c": body.get("challan_reference"),
             "j": entry_id, "by": body["user_id"]}).lastrowid
        document = _payment_document(db, db.one(f"SELECT {PAYMENT_COLUMNS} FROM gst_payments WHERE id = :id", {"id": payment_id}))
        support.finish(db, key=key, endpoint=PAYMENT_ENDPOINT, digest=digest, user_id=body["user_id"], action="gst_payment",
                       reference=payment_no, document=document, amount=body["amount"])
        return document, False
