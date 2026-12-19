"""A1 part 2 (failing-test brief, owner-approved): partial-return shares never negative, exact in total.

Sales returns only (owner decision); purchase returns are not touched or tested.
Quantities are in MILLI-UNITS: 1 unit = 1,000, so "1-12 whole units" means 1,000-12,000.

Method accepted by the owner (Q-A1-2): cumulative per-head shares; a partial refund may differ by a few paise from a
single proportional rounding of the line total. What these tests require, whatever method the fix uses:
  1. every share (taxable, cgst, sgst, refund, cogs) is zero or more;
  2. over a full set of returns the shares add up exactly to the original line;
  3. refund == taxable + cgst + sgst for every return;
  4. proportionality sanity bound: each partial taxable/cgst/sgst/cogs share within 1 paisa of the exact proportional
     share, and the refund within 3 paise (the refund is the sum of three per-head increments, each within 1 paisa).
     NOTE FOR THE OWNER: the brief says "within 2 paise"; with the accepted cumulative per-head method a refund can
     legitimately differ by up to just under 3 paise, so a 2-paise bound could fail a correct fix. This is kept as its
     own separate test so it can be adjusted without touching properties 1-3, 5 and 6;
  5. igst stays 0 (no IGST behaviour here);
  6. the refund shown by /api/returns/preview equals the refund that posts.

Every line, hand-written or generated, must be internally valid first: taxable + cgst + sgst == line_total, all >= 0.
These tests are written before the fix and must fail today only where stated.
"""
import itertools
import random
import sqlite3
import sys
from fractions import Fraction
from pathlib import Path
from uuid import uuid4

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services.sales_math import return_line_amounts  # noqa: E402

HEADS = ("taxable", "cgst", "sgst", "refund", "cogs")
SWEEP_SEED = 20261212
SWEEP_SAMPLES = 3000


# ---------- validity and generators ----------
def line(taxable, cgst, sgst, cogs=0):
    return {"taxable": taxable, "cgst": cgst, "sgst": sgst, "line_total": taxable + cgst + sgst, "cogs": cogs}


def assert_valid_line(ln):
    assert ln["taxable"] >= 0 and ln["cgst"] >= 0 and ln["sgst"] >= 0 and ln["cogs"] >= 0, ln
    assert ln["taxable"] + ln["cgst"] + ln["sgst"] == ln["line_total"], f"invalid test line: {ln}"


def compositions(total, step):
    """All ordered ways to split `total` (a multiple of `step`) into positive multiples of `step`."""
    units = total // step
    for mask in range(1 << (units - 1)):
        piece, out = 1, []
        for i in range(units - 1):
            if mask >> i & 1:
                out.append(piece * step)
                piece = 1
            else:
                piece += 1
        out.append(piece * step)
        yield out


def run_returns(sold_milli, ln, pieces):
    """Apply the pieces in order exactly as sales_returns._compute does; return (shares, problems)."""
    assert sum(pieces) == sold_milli
    prior = dict(qty=0, taxable=0, cgst=0, sgst=0, cogs=0)
    shares, problems = [], []
    for q in pieces:
        s = return_line_amounts(sold_milli, ln, prior, q)
        shares.append(s)
        for h in HEADS:
            if s[h] < 0:
                problems.append(("core", f"{h} negative ({s[h]}) when returning {q} of {sold_milli} in {pieces}"))
            exact = Fraction((ln["line_total"] if h == "refund" else ln[h]) * q, sold_milli)
            if abs(Fraction(s[h]) - exact) > (3 if h == "refund" else 1):
                problems.append(("prox", f"{h} share {s[h]} is more than {3 if h == 'refund' else 1} paise from exact {float(exact):.3f} (return {q} of {sold_milli})"))
        if s["refund"] != s["taxable"] + s["cgst"] + s["sgst"]:
            problems.append(("core", f"refund {s['refund']} != taxable+cgst+sgst in return {q} of {sold_milli}"))
        if s.get("igst", 0) != 0:
            problems.append(("core", f"igst {s['igst']} must stay 0"))
        prior["qty"] += q
        for h in ("taxable", "cgst", "sgst", "cogs"):
            prior[h] += s[h]
    for h, want in (("taxable", ln["taxable"]), ("cgst", ln["cgst"]), ("sgst", ln["sgst"]),
                    ("refund", ln["line_total"]), ("cogs", ln["cogs"])):
        got = sum(s[h] for s in shares)
        if got != want:
            problems.append(("core", f"{h} shares add up to {got}, original is {want} (pieces {pieces})"))
    return shares, problems


def failures(problems, kind):
    return [text for tag, text in problems if tag == kind]


def generated_line(rng):
    """A valid random line: total 1-200 paise, CGST and SGST chosen so taxable is zero or more."""
    total = rng.randint(1, 200)
    cgst = rng.randint(0, total // 2)
    sgst = rng.randint(0, (total - cgst) // 2 if rng.random() < 0.5 else cgst)
    sgst = min(sgst, total - cgst)
    return line(total - cgst - sgst, cgst, sgst, cogs=rng.randint(0, total))


# ---------- the generator and the hand-written cases are themselves valid ----------
HAND_WRITTEN = {
    "known failing case": (4000, line(38, 2, 2, cogs=4)),
    "tiny 3-paise line": (3000, line(1, 1, 1)),
    "fractional 2.5 units": (2500, line(38, 2, 2, cogs=4)),
}


def test_hand_written_cases_are_internally_valid():
    for name, (_sold, ln) in HAND_WRITTEN.items():
        assert_valid_line(ln)
    assert HAND_WRITTEN["known failing case"][1]["line_total"] == 42


def test_the_generator_never_produces_an_invalid_line():
    rng = random.Random(SWEEP_SEED)
    for _ in range(SWEEP_SAMPLES):
        assert_valid_line(generated_line(rng))


# ---------- named cases (exhaustive) ----------
@pytest.mark.parametrize("pieces", [[1000] * 4, [2000, 1000, 1000], [1000, 3000], [3000, 1000]],
                         ids=lambda p: "+".join(str(x) for x in p))
def test_known_failing_case_shares_are_never_negative_and_add_up(pieces):
    """4 units, taxable 38, CGST 2, SGST 2, total 42. RED today for 1000+1000+1000+1000 only: three CGST/SGST
    shares of 0.5 each round UP to 1, so the last return gets -1. The other splits are controls (green today)."""
    sold, ln = HAND_WRITTEN["known failing case"]
    _shares, problems = run_returns(sold, ln, pieces)
    assert not failures(problems, "core"), "; ".join(failures(problems, "core"))


@pytest.mark.parametrize("pieces", [[1000, 1000, 1000]], ids=lambda p: "+".join(map(str, p)))
def test_tiny_three_paise_line_never_goes_negative_in_any_head(pieces):
    """taxable 1, CGST 1, SGST 1, total 3, three units returned one at a time. RED today: rounding the total and each
    head independently makes the last TAXABLE share negative, which is why the head shares must be built per head."""
    sold, ln = HAND_WRITTEN["tiny 3-paise line"]
    _shares, problems = run_returns(sold, ln, pieces)
    assert not failures(problems, "core"), "; ".join(failures(problems, "core"))


@pytest.mark.parametrize("pieces", [[500] * 5, [1500, 1000], [500, 2000], [1000, 500, 1000]], ids=lambda p: "+".join(map(str, p)))
def test_fractional_quantity_returns(pieces):
    """Sold 2.5 units (2500 milli-units) in pieces of 500/1000/1500/2000. Reported as run; green today unless it shows a problem."""
    sold, ln = HAND_WRITTEN["fractional 2.5 units"]
    _shares, problems = run_returns(sold, ln, pieces)
    assert not failures(problems, "core"), "; ".join(failures(problems, "core"))


# ---------- broader sweep, kept tractable ----------
TAX_SPLITS = [line(t, c, s, cogs=k) for t, c, s, k in (
    (1, 1, 1, 0), (2, 1, 1, 1), (38, 2, 2, 4), (96, 2, 2, 50), (89, 5, 5, 30), (85, 7, 8, 60),
    (160, 6, 6, 100), (167, 16, 16, 90), (3, 0, 0, 1), (0, 1, 1, 0),
)]


def exhaustive_runs():
    for units in range(1, 7):
        for ln in TAX_SPLITS:
            for pieces in compositions(units * 1000, 1000):
                yield units, ln, pieces


def sweep_runs():
    rng = random.Random(SWEEP_SEED)
    for _ in range(SWEEP_SAMPLES):
        units = rng.randint(1, 12)
        ln = generated_line(rng)
        assert_valid_line(ln)
        pieces, left = [], units
        while left:
            take = rng.randint(1, left)
            pieces.append(take * 1000)
            left -= take
        yield units, ln, pieces


def collect(runs, kind):
    bad, n = [], 0
    for units, ln, pieces in runs:
        n += 1
        _s, problems = run_returns(units * 1000, ln, pieces)
        found = failures(problems, kind)
        if found:
            bad.append((units, ln, pieces, found[0]))
    return bad, n


@pytest.mark.parametrize("kind,label", [("core", "non-negative, exact in total, refund = heads, igst 0"),
                                        ("prox", "proportionality bound (1 paisa per head, 3 for the refund)")])
def test_exhaustive_small_splits_one_to_six_units_against_fixed_tax_splits(kind, label):
    """Every composition of 1-6 whole units (1,000-6,000 milli-units) against a fixed list of tax splits chosen to include
    the rounding boundaries. Reports one property family per test: core = properties 1, 2, 3, 5; prox = property 4."""
    for ln in TAX_SPLITS:
        assert_valid_line(ln)
    bad, runs = collect(exhaustive_runs(), kind)
    assert not bad, f"[{label}] {len(bad)} of {runs} runs broke it; first: {bad[0]}"


@pytest.mark.parametrize("kind,label", [("core", "non-negative, exact in total, refund = heads, igst 0"),
                                        ("prox", "proportionality bound (1 paisa per head, 3 for the refund)")])
def test_fixed_seed_sweep_over_the_full_ranges(kind, label):
    """Seed 20261212, 3000 samples: sold 1-12 units (1,000-12,000 milli-units), totals 1-200 paise, each sample a random
    valid tax split and a random composition. Reproducible. core = properties 1, 2, 3, 5; prox = property 4."""
    bad, n = collect(sweep_runs(), kind)
    assert not bad, f"[{label}] seed {SWEEP_SEED}: {len(bad)} of {n} samples broke it; first: {bad[0]}"


# ---------- API level ----------
SEED = """
INSERT INTO users(id,name,role) VALUES (1,'Owner','owner'),(2,'Cashier','cashier'),(3,'Viewer','viewer'),(4,'Manager','manager');
INSERT INTO suppliers(id,code,name,state_code,credit_days) VALUES (1,'SUP001','Distributor','18',15);
INSERT INTO items(id,sku,name,unit,sell_price,gst_rate_bp) VALUES (1,'TINY','Tiny item','Pack',25,500);
"""


@pytest.fixture()
def env(tmp_path):
    from authkit import authed_client, stamp_revision

    from app.db.deps import get_conn
    from app.db.engine import build_engine
    from app.main import app

    db_path = tmp_path / "test.db"
    con = sqlite3.connect(db_path)
    con.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    con.executescript(SEED)
    con.commit()
    con.close()
    test_engine = build_engine(f"sqlite:///{db_path.as_posix()}")

    def override():
        with test_engine.connect() as conn:
            yield conn

    app.dependency_overrides[get_conn] = override
    stamp_revision(db_path)
    with authed_client(app, db_path, tmp_path) as client:
        yield client, db_path
    app.dependency_overrides.clear()
    test_engine.dispose()


def q(db_path, sql, params=()):
    con = sqlite3.connect(db_path)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def sell_four_tiny_units(client):
    """4 units at 25 paise, 5% inclusive: line total 100, CGST 2, SGST 2, taxable 96 (checked below)."""
    purchase = client.post("/api/purchases", json={
        "supplier_id": 1, "bill_no": "TINY-1", "bill_date": "2026-11-01", "supply_type": "intra",
        "payment_mode": "cash", "lines": [{"item_id": 1, "qty_milli": 10000, "unit_cost": 10}],
    }).json()
    assert client.post(f"/api/purchases/{purchase['id']}/review", json={"user_id": 1}).status_code == 200
    assert client.post(f"/api/purchases/{purchase['id']}/post", json={"user_id": 1}).status_code == 200
    bill = client.post("/api/bills", json={
        "cashier_id": 2, "lines": [{"item_id": 1, "qty_milli": 4000}], "payments": [{"mode": "cash", "amount": 100}],
    }, headers={"Idempotency-Key": f"a1-bill-{uuid4()}"})
    assert bill.status_code == 201, bill.text
    return bill.json()


def return_body(bill_id, line_id, qty_milli):
    return {"bill_id": bill_id, "cashier_id": 2, "approved_by": 4, "refund_mode": "cash",
            "lines": [{"bill_line_id": line_id, "qty_milli": qty_milli}]}


def test_four_single_unit_returns_through_the_api_all_post_and_match_the_preview(env):
    """RED today: the fourth return is refused with 500 'return amounts could not be split'. Required: all four post,
    each preview equals the refund that posts, each return journal balances, the cumulative movement on
    4100/2100/2101 equals the original sale, and a further return is refused as nothing left."""
    client, db = env
    bill = sell_four_tiny_units(client)
    detail = client.get(f"/api/bills/{bill['id']}").json()
    bl = detail["lines"][0]
    assert (bl["taxable"], bl["cgst"], bl["sgst"], bl["line_total"]) == (96, 2, 2, 100), "setup line is not the intended tiny-tax case"
    problems, posted = [], []
    for n in range(1, 5):
        body = return_body(bill["id"], bl["id"], 1000)
        prev = client.post("/api/returns/preview", json=body)
        if prev.status_code != 200:
            problems.append(f"return {n}: preview {prev.status_code} {prev.text[:120]}")
            break
        res = client.post("/api/returns", json=body, headers={"Idempotency-Key": f"a1-ret-{n}-{uuid4()}"})
        if res.status_code != 201:
            problems.append(f"return {n}: post {res.status_code} {res.text[:160]}")
            break
        doc = res.json()
        posted.append(doc)
        if prev.json()["refund_amount"] != doc["refund_amount"]:
            problems.append(f"return {n}: preview refund {prev.json()['refund_amount']} != posted {doc['refund_amount']}")
    assert not problems, "; ".join(problems)
    assert sum(d["refund_amount"] for d in posted) == 100
    assert sum(d["cgst"] for d in posted) == 2 and sum(d["sgst"] for d in posted) == 2 and sum(d["taxable"] for d in posted) == 96
    assert all(min(d["taxable"], d["cgst"], d["sgst"]) >= 0 for d in posted)
    assert q(db, "SELECT COUNT(*) FROM unbalanced_entries") == [(0,)]
    moved = dict(q(db, "SELECT a.code, SUM(l.debit) FROM journal_lines l JOIN journal_entries e ON e.id=l.entry_id "
                       "JOIN accounts a ON a.id=l.account_id WHERE e.source_type='sales_return' GROUP BY a.code"))
    assert (moved["4100"], moved["2100"], moved["2101"]) == (96, 2, 2)
    again = client.post("/api/returns", json=return_body(bill["id"], bl["id"], 1000), headers={"Idempotency-Key": f"a1-ret-x-{uuid4()}"})
    assert again.status_code == 400 and "left to return" in again.json()["detail"]
