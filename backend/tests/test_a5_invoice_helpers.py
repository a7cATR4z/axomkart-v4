"""A5 GST tax invoice (V4 GST invoice step 3), pure helpers: written before the code (design v3, tests 1-7).

These tests fix the small interface the build must provide:

* ``app.services.amount_words.rupees_in_words(paise) -> str``
* ``app.services.gst_states``: ``STATES`` (tuple of ``(code, name)``), ``state_name(code) -> str | None``,
  ``state_line(code) -> str`` ("Assam - 18"; an unknown code prints the code alone)
* ``app.services.invoice_data``: ``hsn_groups(lines)``, ``total_quantity_milli(lines)``, ``item_count(lines)``,
  ``half_rate_text(gst_rate_bp)``

No money maths happens here: every figure is a saved value, so the helpers only group, sum or spell.
"""
import random
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


# ---------- 1. amount in words ----------
@pytest.mark.parametrize(("paise", "expected"), [
    (10000, "INR One Hundred Only"),
    (101, "INR One and One Paisa Only"),
    (5, "INR Five Paise Only"),
    (5035068, "INR Fifty Thousand Three Hundred Fifty and Sixty Eight Paise Only"),
    (10000000, "INR One Lakh Only"),
    (1000000000, "INR One Crore Only"),
    (12345678905, "INR Twelve Crore Thirty Four Lakh Fifty Six Thousand Seven Hundred Eighty Nine and Five Paise Only"),
    (99900, "INR Nine Hundred Ninety Nine Only"),
    (100000, "INR One Thousand Only"),
    (9999900, "INR Ninety Nine Thousand Nine Hundred Ninety Nine Only"),
])
def test_amount_in_words_known_values(paise, expected):
    from app.services.amount_words import rupees_in_words

    assert rupees_in_words(paise) == expected


_UNITS = {
    "One": 1, "Two": 2, "Three": 3, "Four": 4, "Five": 5, "Six": 6, "Seven": 7, "Eight": 8, "Nine": 9, "Ten": 10,
    "Eleven": 11, "Twelve": 12, "Thirteen": 13, "Fourteen": 14, "Fifteen": 15, "Sixteen": 16, "Seventeen": 17,
    "Eighteen": 18, "Nineteen": 19, "Twenty": 20, "Thirty": 30, "Forty": 40, "Fifty": 50, "Sixty": 60,
    "Seventy": 70, "Eighty": 80, "Ninety": 90,
}
_SCALES = {"Thousand": 1000, "Lakh": 100000, "Crore": 10000000}


def _words_to_int(words: str) -> int:
    """Test-side parser, independent of the code under test."""
    total = current = 0
    for token in words.split():
        if token in _UNITS:
            current += _UNITS[token]
        elif token == "Hundred":
            current *= 100
        elif token in _SCALES:
            total += current * _SCALES[token]
            current = 0
        else:
            raise AssertionError(f"unexpected word {token!r} in {words!r}")
    return total + current


def _parse_words_to_paise(text: str) -> int:
    assert text.startswith("INR ") and text.endswith(" Only"), text
    body = text[len("INR "):-len(" Only")]
    if body.endswith(" Paisa") or body.endswith(" Paise"):
        body = body.rsplit(" ", 1)[0]
        if " and " in body:
            rupee_words, paise_words = body.rsplit(" and ", 1)
            return _words_to_int(rupee_words) * 100 + _words_to_int(paise_words)
        return _words_to_int(body)
    return _words_to_int(body) * 100


def test_amount_in_words_round_trips_for_a_sweep_of_values():
    from app.services.amount_words import rupees_in_words

    values = set(range(1, 2001))
    values.update(range(2001, 10_000_001, 9973))
    rng = random.Random(20261129)
    values.update(rng.randrange(1, 100_000_000_000) for _ in range(3000))
    for paise in sorted(values):
        assert _parse_words_to_paise(rupees_in_words(paise)) == paise, paise


def test_exactly_one_paisa_reads_paisa_and_other_values_read_paise():
    from app.services.amount_words import rupees_in_words

    assert rupees_in_words(1) == "INR One Paisa Only"
    assert rupees_in_words(2).endswith("Two Paise Only")
    assert rupees_in_words(10001).endswith("and One Paisa Only")


# ---------- 2. state table ----------
def test_state_table_codes_are_unique_two_digit_text():
    from app.services.gst_states import STATES

    codes = [code for code, _ in STATES]
    assert len(codes) == len(set(codes))
    assert all(len(code) == 2 and code.isdigit() for code in codes)
    assert all(name.strip() for _, name in STATES)


@pytest.mark.parametrize(("code", "name"), [
    ("18", "Assam"), ("27", "Maharashtra"), ("07", "Delhi"), ("19", "West Bengal"),
    ("29", "Karnataka"), ("33", "Tamil Nadu"),
])
def test_state_table_spot_checks(code, name):
    from app.services.gst_states import state_line, state_name

    assert state_name(code) == name
    assert state_line(code) == f"{name} - {code}"


def test_special_codes_exist_and_unknown_code_prints_the_code_alone():
    from app.services.gst_states import state_line, state_name

    assert state_name("97") and state_name("99")      # names must come from the official list
    assert state_name("ZZ") is None
    assert state_line("ZZ") == "ZZ"


# ---------- 4. HSN grouping ----------
def _line(hsn, rate_bp, taxable, cgst, sgst, **extra):
    return {"hsn": hsn, "gst_rate_bp": rate_bp, "taxable": taxable, "cgst": cgst, "sgst": sgst, "igst": 0,
            "line_total": taxable + cgst + sgst, **extra}


def _by_key(groups):
    return {(g["hsn"], g["rate_bp"]): g for g in groups}


def test_hsn_is_trimmed_before_grouping_and_kept_as_text():
    from app.services.invoice_data import hsn_groups

    groups = _by_key(hsn_groups([_line(" 1006 ", 500, 1000, 25, 25), _line("1006", 500, 2000, 50, 50),
                                 _line("0902", 500, 500, 12, 12)]))
    assert set(groups) == {("1006", 500), ("0902", 500)}
    assert groups[("1006", 500)]["taxable"] == 3000
    assert groups[("1006", 500)]["cgst"] == 75
    assert groups[("1006", 500)]["sgst"] == 75
    assert groups[("1006", 500)]["total_tax"] == 150
    assert isinstance(groups[("0902", 500)]["hsn"], str) and groups[("0902", 500)]["hsn"] == "0902"


def test_same_hsn_at_two_rates_and_two_hsns_at_one_rate_give_separate_rows():
    from app.services.invoice_data import hsn_groups

    assert len(hsn_groups([_line("1905", 500, 100, 2, 2), _line("1905", 1800, 100, 9, 9)])) == 2
    assert len(hsn_groups([_line("1905", 500, 100, 2, 2), _line("1006", 500, 100, 2, 2)])) == 2


def test_blank_hsn_groups_under_a_dash():
    from app.services.invoice_data import hsn_groups

    groups = _by_key(hsn_groups([_line("", 500, 100, 2, 2), _line(None, 500, 100, 2, 2), _line("  ", 500, 100, 2, 2)]))
    assert set(groups) == {("-", 500)}
    assert groups[("-", 500)]["taxable"] == 300


def test_group_totals_equal_the_bill_and_sixty_lines_are_not_capped():
    from app.services.invoice_data import hsn_groups

    lines = [_line(f"{1000 + (i % 30)}", 500 if i % 2 else 1200, 1000 + i, 20 + i % 7, 20 + i % 7) for i in range(60)]
    groups = hsn_groups(lines)
    assert len(groups) == len({(f"{1000 + (i % 30)}", 500 if i % 2 else 1200) for i in range(60)})
    assert len(groups) > 20
    assert sum(g["taxable"] for g in groups) == sum(l["taxable"] for l in lines)
    assert sum(g["cgst"] for g in groups) == sum(l["cgst"] for l in lines)
    assert sum(g["sgst"] for g in groups) == sum(l["sgst"] for l in lines)


# ---------- 5. quantity rule ----------
def test_quantity_sums_when_every_unit_matches_ignoring_case_and_spacing():
    from app.services.invoice_data import total_quantity_milli

    assert total_quantity_milli([{"unit": "kg", "qty_milli": 1500}, {"unit": " KG ", "qty_milli": 250},
                                 {"unit": "Kg", "qty_milli": 1}]) == 1751


def test_quantity_is_omitted_when_units_are_mixed():
    from app.services.invoice_data import total_quantity_milli

    assert total_quantity_milli([{"unit": "kg", "qty_milli": 1000}, {"unit": "box", "qty_milli": 1000}]) is None


# ---------- 6. item count ----------
def test_item_count_counts_a_batch_split_item_once():
    from app.services.invoice_data import item_count

    lines = [{"item_id": 1, "batch_id": 10}, {"item_id": 1, "batch_id": 11}, {"item_id": 2, "batch_id": None}]
    assert item_count(lines) == 2


# ---------- 7. half rate ----------
@pytest.mark.parametrize(("bp", "text"), [(500, "2.5%"), (1200, "6%"), (125, "0.625%"), (0, "0%"), (1800, "9%")])
def test_half_rate_display(bp, text):
    from app.services.invoice_data import half_rate_text

    assert half_rate_text(bp) == text
