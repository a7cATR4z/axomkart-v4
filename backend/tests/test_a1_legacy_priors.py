"""A1 Fix 2 compatibility with returns ALREADY POSTED under the Dec 11 (old) rounding.

The new method gives a return: share = round_half_up(original x (qty returned so far + this qty) / sold qty) - what earlier
returns actually took. It reads the saved `prior` totals, so it adapts to old-method history:
  * a piece that brings the line fully back takes EXACTLY original - prior, so the line always adds up when that is zero or more;
  * if old returns already took MORE than the original line held in a head (CGST, SGST, taxable or cost), that remainder would
    be negative. Nothing can make it non-negative without altering posted history, so the service refuses (HTTP 500, "nothing
    was saved") exactly as the old method did for the same line. No clamping, no rewriting of posted returns.
  * a part-return can also come out negative when old returns took more than the new cumulative target but still not more than
    the original; that is refused the same way, and returning everything that is left in one go still works.

`legacy_return_line_amounts` is the Dec 11 function copied verbatim from commit 6e82e468 (`sales_math.py`).
Nothing here changes the application, the schema or posted data.
"""
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import sales_returns  # noqa: E402
from app.services.money import div_half_up  # noqa: E402
from app.services.sales_math import return_line_amounts as new_return_line_amounts  # noqa: E402
from test_a1_return_shares import (  # noqa: E402,F401
    assert_valid_line, compositions, env, generated_line, line, q, return_body, sell_four_tiny_units,
)

SEED = 20261213
SAMPLES = 4000
HEADS = ("taxable", "cgst", "sgst", "cogs")


def legacy_return_line_amounts(sold_qty, line, prior, qty):
    """Dec 11 function, verbatim from commit 6e82e468bd8e1284ce17d5f0b92d445eade62d8f."""
    if prior["qty"] + qty == sold_qty:
        taxable = line["taxable"] - prior["taxable"]
        cgst = line["cgst"] - prior["cgst"]
        sgst = line["sgst"] - prior["sgst"]
        cogs = line["cogs"] - prior["cogs"]
    else:
        refund = div_half_up(line["line_total"] * qty, sold_qty)
        cgst = div_half_up(line["cgst"] * qty, sold_qty)
        sgst = div_half_up(line["sgst"] * qty, sold_qty)
        taxable = refund - cgst - sgst
        cogs = div_half_up(line["cogs"] * qty, sold_qty)
    return {"taxable": taxable, "cgst": cgst, "sgst": sgst, "igst": 0, "refund": taxable + cgst + sgst, "cogs": cogs}


def accepted(shares):
    """The service refuses a return when any share is negative (sales_returns._compute)."""
    return min(shares[h] for h in HEADS) >= 0


def replay(sold, ln, legacy_pieces, new_pieces):
    """Post `legacy_pieces` with the old method (only those the old service would have accepted), then `new_pieces` with the new one.
    Returns (state, prior, detail). state: 'no-history' (legacy prefix could never have been posted), 'ok', 'final-negative', 'mid-negative'."""
    prior = dict(qty=0, taxable=0, cgst=0, sgst=0, cogs=0)

    def add(s, qty):
        prior["qty"] += qty
        for h in HEADS:
            prior[h] += s[h]

    for qty in legacy_pieces:
        s = legacy_return_line_amounts(sold, ln, prior, qty)
        if not accepted(s):
            return "no-history", prior, None
        add(s, qty)
    for i, qty in enumerate(new_pieces):
        s = new_return_line_amounts(sold, ln, prior, qty)
        final = prior["qty"] + qty == sold
        if not accepted(s):
            if final:
                # identity: the final piece is exactly original - prior, so it is negative iff a head was already over-returned
                assert all(s[h] == ln[h] - prior[h] for h in HEADS)
                assert any(prior[h] > ln[h] for h in HEADS)
                # the Dec 11 method used the same remainder formula, so it could not finish this line either
                assert not accepted(legacy_return_line_amounts(sold, ln, prior, qty))
                return "final-negative", prior, (i, qty, s)
            return "mid-negative", prior, (i, qty, s)
        add(s, qty)
    return "ok", prior, None


def split_prefix(pieces, k):
    return pieces[:k], pieces[k:]


# ---------- the regression the owner asked for ----------
def test_old_returns_that_took_more_cgst_sgst_than_the_line_held_leave_a_negative_final_share():
    """Line 4 units: taxable 38, CGST 2, SGST 2, total 42. The old method posted three single-unit returns (CGST 1+1+1 = 3, SGST 3).
    The new final share for the last unit is CGST -1 and SGST -1, so it is not postable. This is the same line that the old method
    could not finish either (that was the A1 defect)."""
    ln = line(38, 2, 2, cogs=4)
    assert_valid_line(ln)
    state, prior, detail = replay(4000, ln, [1000, 1000, 1000], [1000])
    assert state == "final-negative", state
    assert (prior["cgst"], prior["sgst"]) == (3, 3)
    _i, _qty, s = detail
    assert (s["cgst"], s["sgst"]) == (-1, -1)


def test_a_line_whose_old_returns_did_not_over_return_is_finished_exactly_by_the_new_method():
    """Old method took 1 of 4 units (taxable 23, CGST 1, SGST 1); the new method then returns the other 3 in any split and the line adds up exactly."""
    ln = line(38, 2, 2, cogs=4)
    for new_pieces in ([3000], [1000, 2000], [2000, 1000], [1000, 1000, 1000]):
        state, prior, _ = replay(4000, ln, [1000], new_pieces)
        assert state == "ok", (new_pieces, state)
        assert (prior["taxable"], prior["cgst"], prior["sgst"], prior["cogs"], prior["qty"]) == (38, 2, 2, 4, 4000)


# ---------- the broad sweep: what can happen when old history meets the new method ----------
def sweep_cases():
    rng = random.Random(SEED)
    for _ in range(SAMPLES):
        units = rng.randint(2, 12)
        ln = generated_line(rng)
        assert_valid_line(ln)
        pieces, left = [], units
        while left:
            take = rng.randint(1, left)
            pieces.append(take * 1000)
            left -= take
        if len(pieces) < 2:
            continue
        k = rng.randint(1, len(pieces) - 1)
        yield units * 1000, ln, pieces, k


def exhaustive_cases():
    tax_splits = [line(t, c, s, cogs=k) for t, c, s, k in ((38, 2, 2, 4), (96, 2, 2, 50), (1, 1, 1, 0), (2, 1, 1, 1), (89, 5, 5, 30), (85, 7, 8, 60))]
    for units in range(2, 7):
        for ln in tax_splits:
            for pieces in compositions(units * 1000, 1000):
                for k in range(1, len(pieces)):
                    yield units * 1000, ln, pieces, k


@pytest.mark.parametrize("cases", [sweep_cases, exhaustive_cases], ids=["seeded-sweep", "exhaustive-1-to-6-units"])
def test_old_history_followed_by_new_returns_is_exact_or_refused_never_silently_wrong(cases):
    """For every legacy prefix the old service could have posted, followed by any new-method pieces:
      * a finished line adds up exactly (taxable, CGST, SGST, cost, quantity);
      * a final-piece negative happens only when a head was already over-returned (identity checked inside `replay`);
      * a mid-piece negative with nothing over-returned never blocks the line: returning all that is left in one go is accepted;
        a mid-piece negative with a head already over-returned is a stuck line, the same as a final-piece negative."""
    counts = {"ok": 0, "final-negative": 0, "mid-negative": 0, "no-history": 0}
    for sold, ln, pieces, k in cases():
        legacy, new = split_prefix(pieces, k)
        state, prior, detail = replay(sold, ln, legacy, new)
        counts[state] += 1
        if state == "ok":
            assert (prior["qty"], *(prior[h] for h in HEADS)) == (sold, *(ln[h] for h in HEADS)), (pieces, k)
        if state == "mid-negative":
            # rebuild the prior as it stood at the refused piece and check the whole remainder is still accepted
            i, _qty, _s = detail
            p = dict(qty=0, taxable=0, cgst=0, sgst=0, cogs=0)
            for j, qty in enumerate(pieces[: k + i]):
                s = (legacy_return_line_amounts if j < k else new_return_line_amounts)(sold, ln, p, qty)
                p["qty"] += qty
                for h in HEADS:
                    p[h] += s[h]
            rest = sold - p["qty"]
            whole = new_return_line_amounts(sold, ln, p, rest)
            if any(p[h] > ln[h] for h in HEADS):
                # a head was already over-returned before this piece: the line is stuck exactly like final-negative
                counts["stuck-mid"] = counts.get("stuck-mid", 0) + 1
                assert not accepted(whole), (pieces, k)
            else:
                # nothing over-returned: returning everything that is left in one go is accepted and finishes the line exactly
                counts["mid-escape"] = counts.get("mid-escape", 0) + 1
                # NEW refusal: the Dec 11 method would have accepted this same part-return, because its partial shares ignored history
                assert accepted(legacy_return_line_amounts(sold, ln, p, _qty))
                assert accepted(whole) and whole["cgst"] == ln["cgst"] - p["cgst"], (pieces, k)
    print(f"\nlegacy-prior outcomes ({cases.__name__}): {counts}")
    assert counts["ok"] > 0


# ---------- through the real API: old-method history, then the new method ----------
READ_ONLY_AUDIT_SQL = """
SELECT bl.id AS bill_line_id, bl.bill_id
FROM bill_lines bl
JOIN (SELECT bill_line_id, SUM(taxable) t, SUM(cgst) c, SUM(sgst) s, SUM(cogs) g
      FROM sales_return_lines GROUP BY bill_line_id) r ON r.bill_line_id = bl.id
WHERE r.t > bl.taxable OR r.c > bl.cgst OR r.s > bl.sgst OR r.g > bl.cogs
"""


def state_snapshot(db):
    return {t: q(db, f"SELECT COUNT(*) FROM {t}") for t in ("sales_returns", "sales_return_lines", "journal_entries", "journal_lines", "stock_movements")}


def test_api_old_method_returns_already_posted_then_the_new_method_finishes_the_line(env, monkeypatch):
    """Return 1 of 4 units under the OLD method (posted history), then void the rest under the NEW method.
    Required: accepted; refunds add up to the bill line exactly; books balance; the read-only audit finds no over-returned line."""
    client, db = env
    bill = sell_four_tiny_units(client)
    bl = client.get(f"/api/bills/{bill['id']}").json()["lines"][0]
    monkeypatch.setattr(sales_returns, "return_line_amounts", legacy_return_line_amounts)
    first = client.post("/api/returns", json=return_body(bill["id"], bl["id"], 1000), headers={"Idempotency-Key": "a1-legacy-1"})
    assert first.status_code == 201, first.text
    assert (first.json()["taxable"], first.json()["cgst"], first.json()["sgst"], first.json()["refund_amount"]) == (23, 1, 1, 25)
    monkeypatch.setattr(sales_returns, "return_line_amounts", new_return_line_amounts)
    rest = client.post("/api/returns", json=return_body(bill["id"], bl["id"], 3000), headers={"Idempotency-Key": "a1-legacy-2"})
    assert rest.status_code == 201, rest.text
    assert q(db, "SELECT SUM(taxable), SUM(cgst), SUM(sgst), SUM(qty_milli) FROM sales_return_lines") == [(96, 2, 2, 4000)]
    assert q(db, "SELECT SUM(refund_amount) FROM sales_returns") == [(100,)]
    assert q(db, "SELECT COUNT(*) FROM unbalanced_entries") == [(0,)]
    assert q(db, READ_ONLY_AUDIT_SQL) == []


def test_api_old_method_over_returned_cgst_sgst_is_refused_unchanged_and_found_by_the_read_only_audit(env, monkeypatch):
    """Three single-unit returns under the OLD method take CGST 3 and SGST 3 from a line that held 2 and 2.
    The new method must refuse the last unit (and a void): HTTP 500 'nothing was saved', nothing posted, nothing altered, nothing clamped.
    The read-only audit query lists exactly that line."""
    client, db = env
    bill = sell_four_tiny_units(client)
    bl = client.get(f"/api/bills/{bill['id']}").json()["lines"][0]
    monkeypatch.setattr(sales_returns, "return_line_amounts", legacy_return_line_amounts)
    for n in range(3):
        r = client.post("/api/returns", json=return_body(bill["id"], bl["id"], 1000), headers={"Idempotency-Key": f"a1-legacy-over-{n}"})
        assert r.status_code == 201, r.text
    assert q(db, "SELECT SUM(cgst), SUM(sgst) FROM sales_return_lines") == [(3, 3)]       # more than the line's 2 and 2
    monkeypatch.setattr(sales_returns, "return_line_amounts", new_return_line_amounts)
    before = state_snapshot(db)
    rows_before = q(db, "SELECT * FROM sales_return_lines ORDER BY id")
    last = client.post("/api/returns", json=return_body(bill["id"], bl["id"], 1000), headers={"Idempotency-Key": "a1-legacy-over-last"})
    assert last.status_code == 500 and "could not be split; nothing was saved" in last.json()["detail"], last.text
    assert state_snapshot(db) == before
    assert q(db, "SELECT * FROM sales_return_lines ORDER BY id") == rows_before
    assert q(db, READ_ONLY_AUDIT_SQL) == [(bl["id"], bill["id"])]
