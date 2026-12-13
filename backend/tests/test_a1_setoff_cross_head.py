"""A1 part 1 (failing-test brief, owner-approved 2026-12): GST set-off must refuse illegal CGST <-> SGST cross-use.

Rule under test: CGST credit may cover only CGST or IGST liability; SGST credit may cover only SGST or IGST liability;
IGST credit may cover any head. The set-off stores credit used by credit head and cash payable by liability head, so
credit applied to a liability head h is `output[h] - payable[h]`.

Scope (owner decision Q-A1-1): the illegal cross-head prohibition only. The full order of utilisation (IGST first,
rule 88A) is NOT tested and NOT enforced here. These tests are written before any fix and must fail today for the
reason stated in each docstring: the figures are accepted (201) when they should be refused (409).

All amounts are paise. Ledger figures are seeded with direct SQL journals, exactly as the existing C6 tests do.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Reuse the existing C6 fixtures and helpers; nothing in test_c6.py is modified.
from test_c6 import (  # noqa: E402,F401
    assert_books_ok, clock, correct, env, journal_of, net, post, q, setoff, snapshot,
)


def seed(db, out, inp):
    """Seed month-end October 2026: output (CGST, SGST, IGST) and input credit (CGST, SGST, IGST), in paise."""
    oc, os_, oi = out
    ic, is_, ii = inp
    if oc + os_ + oi:
        post(db, "2026-10-15", ("1000", oc + os_ + oi, 0), ("2100", 0, oc), ("2101", 0, os_), ("2102", 0, oi))
    if ic + is_ + ii:
        post(db, "2026-10-20", ("1201", ic, 0), ("1202", is_, 0), ("1203", ii, 0), ("2000", 0, ic + is_ + ii))


def figures(used, payable):
    uc, us, ui = used
    pc, ps, pi = payable
    return dict(cgst_credit_used=uc, sgst_credit_used=us, igst_credit_used=ui,
                payable_cgst=pc, payable_sgst=ps, payable_igst=pi)


# (id, output C/S/I, input credit C/S/I, used C/S/I, payable C/S/I)
REFUSED = [
    ("1-cgst-credit-pays-sgst", (0, 100, 0), (100, 0, 0), (100, 0, 0), (0, 0, 0)),
    ("2-sgst-credit-pays-cgst", (100, 0, 0), (0, 100, 0), (0, 100, 0), (0, 0, 0)),
    ("3-cgst-credit-150-covers-sgst-50", (100, 100, 0), (150, 0, 0), (150, 0, 0), (0, 50, 0)),
    ("4-sgst-credit-150-covers-cgst-50", (100, 100, 0), (0, 150, 0), (0, 150, 0), (50, 0, 0)),
]

ACCEPTED = [
    ("A-igst-credit-pays-cgst-and-sgst", (100, 100, 0), (0, 0, 200), (0, 0, 200), (0, 0, 0)),
    ("B-cgst-credit-pays-igst", (0, 0, 100), (100, 0, 0), (100, 0, 0), (0, 0, 0)),
    ("C-own-head-credit-and-igst-payable", (100, 100, 100), (100, 100, 0), (100, 100, 0), (0, 0, 100)),
    ("D-each-head-pays-itself", (100, 100, 0), (100, 100, 0), (100, 100, 0), (0, 0, 0)),
]


@pytest.mark.parametrize("name,out,inp,used,payable", REFUSED, ids=[r[0] for r in REFUSED])
def test_set_off_refuses_illegal_cross_head_credit_use(env, clock, name, out, inp, used, payable):
    """RED today: every figure below satisfies the per-head limits and the totals tie, so it is accepted (201).
    Required: HTTP 409 and a message that names the CGST and SGST heads."""
    client, db = env
    seed(db, out, inp)
    clock("2026-12-05")
    before = snapshot(db)
    r = setoff(client, **figures(used, payable))
    assert r.status_code == 409, f"{name}: expected 409, got {r.status_code} {r.text}"
    detail = r.json()["detail"].upper()
    assert "CGST" in detail and "SGST" in detail, f"message must name the heads: {detail}"
    assert snapshot(db) == before


@pytest.mark.parametrize("name,out,inp,used,payable", ACCEPTED, ids=[r[0] for r in ACCEPTED])
def test_set_off_still_accepts_legal_credit_use(env, clock, name, out, inp, used, payable):
    """Control, expected GREEN today and after the fix: legal combinations must keep being accepted."""
    client, db = env
    seed(db, out, inp)
    clock("2026-12-05")
    r = setoff(client, **figures(used, payable))
    assert r.status_code == 201, f"{name}: {r.status_code} {r.text}"
    assert_books_ok(db)


def test_a_refused_cross_head_set_off_writes_nothing_and_does_not_use_up_the_idempotency_key(env, clock):
    """RED today (the first request is accepted). Required: refusal writes no gst_setoffs row, no journal, no audit row,
    consumes no idempotency key, and the same key can then be used with legal figures."""
    client, db = env
    seed(db, (100, 100, 0), (200, 0, 0))
    clock("2026-12-05")
    before = snapshot(db)
    bad = setoff(client, k="a1-key", **figures((200, 0, 0), (0, 0, 0)))          # CGST credit 200 pays CGST 100 + SGST 100
    assert bad.status_code == 409, f"{bad.status_code} {bad.text}"
    assert snapshot(db) == before
    assert q(db, "SELECT COUNT(*) FROM gst_setoffs") == [(0,)]
    assert q(db, "SELECT COUNT(*) FROM journal_entries WHERE source_type='gst_setoff'") == [(0,)]
    assert q(db, "SELECT COUNT(*) FROM idempotency_keys WHERE idempotency_key='a1-key'") == [(0,)]
    good = setoff(client, k="a1-key", **figures((100, 0, 0), (0, 100, 0)))        # legal: CGST credit pays CGST, SGST paid in cash
    assert good.status_code == 201, good.text


def test_a_cross_head_figure_is_refused_through_the_correction_path_and_the_recorded_set_off_is_unchanged(env, clock):
    """RED today (the correction is accepted). Required: correct_setoff shares the same validation; refusal leaves the
    recorded set-off and its journal exactly as they were."""
    client, db = env
    seed(db, (100, 100, 0), (200, 0, 0))
    clock("2026-12-05")
    first = setoff(client, **figures((100, 0, 0), (0, 100, 0)))
    assert first.status_code == 201, first.text
    before = snapshot(db)
    ledger = {c: net(db, c) for c in ("2100", "2101", "2102", "1201", "1202", "1203", "2200")}
    r = correct(client, **figures((200, 0, 0), (0, 0, 0)))
    assert r.status_code == 409, f"{r.status_code} {r.text}"
    assert snapshot(db) == before
    assert {c: net(db, c) for c in ledger} == ledger
    assert journal_of(db, "gst_setoff", "2026-10-31")


def test_existing_set_off_refusals_keep_their_status_and_wording(env, clock):
    """Control, expected GREEN today and after the fix: the refusals that already exist are not reworded."""
    client, db = env
    seed(db, (100, 100, 0), (100, 100, 0))
    clock("2026-12-05")
    over = setoff(client, **figures((300, 0, 0), (0, 0, 0)))                       # credit above the ledger
    assert over.status_code == 409 and "more than the input credit in the ledger" in over.json()["detail"]
    above = setoff(client, **figures((0, 0, 0), (200, 0, 0)))                      # payable above that head's output
    assert above.status_code == 409 and "is above the CGST output in the ledger" in above.json()["detail"]
    untied = setoff(client, **figures((100, 100, 0), (50, 0, 0)))                  # totals do not tie
    assert untied.status_code == 409 and "must equal the GST output in the ledger" in untied.json()["detail"]
