"""Manual operating expenses and a ledger-derived Profit & Loss report."""
from app.services import c6_support as support
from app.services.errors import ServiceError
from app.services.ledger import atomic, next_document_no, post_journal

CREATE_ENDPOINT = "POST /api/expenses"
REVERSE_ENDPOINT = "POST /api/expenses/{expense_id}/reversal"
MANUAL_CATEGORIES = ("5100", "5200", "5300", "5400", "5500")
def _expense_row(db, expense_id: int) -> dict:
    row = db.one(
        "SELECT e.id AS expense_id, e.source_ref AS expense_no, e.entry_date, e.memo AS description, e.posted_by, "
        "category.code AS category_code, category.name AS category_name, expense_line.debit AS amount, "
        "CASE WHEN e.memo LIKE '[manual-expense:cash] %' THEN 'cash' "
        "WHEN e.memo LIKE '[manual-expense:upi] %' THEN 'upi' "
        "WHEN e.memo LIKE '[manual-expense:bank] %' THEN 'bank' ELSE 'unknown' END AS mode, "
        "reversal.id AS reversal_id, reversal.source_ref AS reversal_no, reversal.entry_date AS reversal_date, "
        "reversal.memo AS reversal_memo "
        "FROM journal_entries e "
        "JOIN journal_lines expense_line ON expense_line.entry_id=e.id AND expense_line.debit>0 "
        "JOIN accounts category ON category.id=expense_line.account_id AND category.type='Expense' "
        "JOIN journal_lines cash_line ON cash_line.entry_id=e.id AND cash_line.credit>0 "
        "JOIN accounts cash_account ON cash_account.id=cash_line.account_id "
        "LEFT JOIN journal_entries reversal ON reversal.reverses_entry_id=e.id AND "
        "reversal.source_type='manual_expense_reversal' AND reversal.status='posted' "
        "WHERE e.id=:id AND e.source_type='manual_expense' AND e.status='posted' AND e.reverses_entry_id IS NULL "
        "ORDER BY reversal.id LIMIT 1", {"id": expense_id})
    if row is None:
        raise ServiceError(404, "Expense not found")
    reversal = None
    if row["reversal_id"] is not None:
        prefix = f"Reversal of {row['expense_no']}: "
        memo = row["reversal_memo"] or ""
        reason = memo[len(prefix):] if memo.startswith(prefix) else memo
        reversal = {"expense_id": row["reversal_id"], "reference": row["reversal_no"],
                    "entry_date": row["reversal_date"], "reason": reason}
    marker = f"[manual-expense:{row['mode']}] "
    description = row["description"][len(marker):] if row["description"].startswith(marker) else row["description"]
    return {"expense_id": row["expense_id"], "expense_no": row["expense_no"], "entry_date": row["entry_date"],
            "category_code": row["category_code"], "category_name": row["category_name"], "amount": row["amount"],
            "mode": row["mode"], "description": description, "posted_by": row["posted_by"],
            "status": "reversed" if reversal else "posted", "reversal": reversal}


def _validate_expense(body: dict) -> None:
    if body.get("category_code") not in MANUAL_CATEGORIES:
        raise ServiceError(422, "Choose an expense category from 5100 through 5500")
    if body.get("mode") not in ("cash", "upi", "bank"):
        raise ServiceError(422, "Payment mode must be cash, upi, or bank")
    amount = body.get("amount")
    if type(amount) is not int or not 1 <= amount <= 100_000_000_000:
        raise ServiceError(422, "Amount must be integer paise from 1 through 100000000000")
    description = body.get("description")
    if not isinstance(description, str) or not 1 <= len(description.strip()) <= 200:
        raise ServiceError(422, "Description must contain 1 to 200 nonblank characters")


def create_expense(db, body: dict, idempotency_key: str | None) -> tuple[dict, bool]:
    key = support.require_key(idempotency_key)
    _validate_expense(body)
    digest = support.request_hash(body)
    with atomic(db, immediate=True):
        support.require_role(db, body["user_id"], ("owner", "manager"), "Posting user")
        prior = support.replay(db, key, CREATE_ENDPOINT, digest)
        if prior is not None:
            return prior, True
        today = support.today_ist()
        support.require_open_period(db, today)
        category = db.one("SELECT code FROM accounts WHERE code=:code AND type='Expense'", {"code": body["category_code"]})
        if category is None:
            raise ServiceError(422, "Expense category is not available")
        if body["mode"] == "cash":
            support.require_cash(db, body["amount"], today)

        number = next_document_no(db, "manual_expense", "EX-")
        account = "1000" if body["mode"] == "cash" else "1010"
        entry_id = post_journal(
            db, journal_no=f"JE-{number}", entry_date=today, source_type="manual_expense", source_ref=number,
            memo=f"[manual-expense:{body['mode']}] {body['description'].strip()}", posted_by=body["user_id"],
            lines=[(body["category_code"], body["amount"], 0, None, None),
                   (account, 0, body["amount"], None, None)],
        )
        document = _expense_row(db, entry_id)
        support.finish(db, key=key, endpoint=CREATE_ENDPOINT, digest=digest, user_id=body["user_id"],
                       action="manual_expense", reference=number, document=document, amount=body["amount"])
        return document, False


def reverse_expense(db, expense_id: int, reason: str, user_id: int, idempotency_key: str | None) -> tuple[dict, bool]:
    key = support.require_key(idempotency_key)
    normalized_reason = reason.strip() if isinstance(reason, str) else ""
    if not 1 <= len(normalized_reason) <= 200:
        raise ServiceError(422, "A reversal reason of 1 to 200 nonblank characters is required")
    body = {"expense_id": expense_id, "reason": normalized_reason, "user_id": user_id}
    digest = support.request_hash(body)
    with atomic(db, immediate=True):
        support.require_role(db, user_id, ("owner",), "Reversing user")
        prior = support.replay(db, key, REVERSE_ENDPOINT, digest)
        if prior is not None:
            return prior, True
        original = db.one(
            "SELECT id, source_ref, entry_date FROM journal_entries "
            "WHERE id=:id AND source_type='manual_expense' AND reverses_entry_id IS NULL AND status='posted'",
            {"id": expense_id})
        if original is None:
            raise ServiceError(404, "Original manual expense not found")
        if db.one("SELECT id FROM journal_entries WHERE reverses_entry_id=:id AND status='posted' LIMIT 1",
                  {"id": expense_id}):
            raise ServiceError(409, "This expense has already been reversed")
        today = support.today_ist()
        support.require_open_period(db, today)
        original_lines = db.all(
            "SELECT a.code, l.debit, l.credit, l.party_type, l.party_id FROM journal_lines l "
            "JOIN accounts a ON a.id=l.account_id WHERE l.entry_id=:id ORDER BY l.id", {"id": expense_id})
        amount = sum(line["debit"] for line in original_lines if line["debit"])
        number = next_document_no(db, "manual_expense_reversal", "EXR-")
        reversal_id = post_journal(
            db, journal_no=f"JE-{number}", entry_date=today, source_type="manual_expense_reversal",
            source_ref=number, memo=f"Reversal of {original['source_ref']}: {normalized_reason}",
            posted_by=user_id,
            lines=[(line["code"], line["credit"], line["debit"], line["party_type"], line["party_id"])
                   for line in original_lines], reverses_entry_id=expense_id,
        )
        document = {"expense_id": expense_id, "reversal_id": reversal_id, "reference": number,
                    "entry_date": today, "source_type": "manual_expense_reversal",
                    "reverses_entry_id": expense_id, "reason": normalized_reason, "amount": amount}
        support.finish(db, key=key, endpoint=REVERSE_ENDPOINT, digest=digest, user_id=user_id,
                       action="manual_expense_reversal", reference=number, document=document, amount=amount)
        return document, False


def list_expenses(db, user_id: int, limit: int = 100) -> list[dict]:
    support.require_role(db, user_id, ("owner", "manager"), "Report reader")
    rows = db.all(
        "SELECT e.id FROM journal_entries e WHERE e.source_type='manual_expense' AND e.status='posted' "
        "AND e.reverses_entry_id IS NULL ORDER BY e.entry_date DESC,e.id DESC LIMIT :limit", {"limit": limit})
    return [_expense_row(db, row["id"]) for row in rows]


def profit_and_loss(db, user_id: int, start_date: str, end_date: str) -> dict:
    support.require_role(db, user_id, ("owner", "manager"), "Report reader")
    start = support.real_date(start_date, "start_date")
    end = support.real_date(end_date, "end_date")
    if start > end:
        raise ServiceError(422, "start_date must be on or before end_date")
    # The filtered journal subquery applies date and source exclusions before account aggregation.
    accounts = db.all(
        "SELECT a.code,a.name,a.type,COALESCE(SUM(j.debit),0) AS debit,COALESCE(SUM(j.credit),0) AS credit "
        "FROM accounts a LEFT JOIN (SELECT l.account_id,l.debit,l.credit FROM journal_lines l "
        "JOIN journal_entries e ON e.id=l.entry_id WHERE e.status='posted' AND e.entry_date>=:start "
        "AND e.entry_date<=:end AND e.source_type NOT IN ('opening','fy_close')) j ON j.account_id=a.id "
        "WHERE a.type IN ('Income','Expense') GROUP BY a.id ORDER BY a.code",
        {"start": start.isoformat(), "end": end.isoformat()})
    detail = [{"code": row["code"], "name": row["name"], "type": row["type"], "debit": row["debit"],
               "credit": row["credit"], "net": row["debit"] - row["credit"]} for row in accounts]
    income = sum(row["credit"] - row["debit"] for row in accounts if row["type"] == "Income")
    net_sales = sum(row["credit"] - row["debit"] for row in accounts if row["code"] in ("4000", "4100"))
    cogs = sum(row["debit"] - row["credit"] for row in accounts if row["code"] == "5000")
    other_income = sum(row["credit"] - row["debit"] for row in accounts
                       if row["type"] == "Income" and row["code"] not in ("4000", "4100"))
    operating_expenses = sum(row["debit"] - row["credit"] for row in accounts
                             if row["type"] == "Expense" and row["code"] != "5000")
    gross_profit = net_sales - cogs
    total_expenses = sum(row["debit"] - row["credit"] for row in accounts if row["type"] == "Expense")
    return {"start_date": start.isoformat(), "end_date": end.isoformat(), "generated_at": support.now(),
            "net_sales": net_sales, "cogs": cogs, "gross_profit": gross_profit, "other_income": other_income,
            "operating_expenses": operating_expenses, "net_profit": income - total_expenses, "accounts": detail}
