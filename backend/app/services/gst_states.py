"""GST state and union-territory codes for the A5 GST tax invoice (V4 GST invoice step 3).

Source: compiled from the published GST state-code lists of Tally, ClearTax, Zoho Books and Razorpay, which agree
with each other (read 2026-11-30). It was NOT copied from gst.gov.in: the owner must verify it against the official
list. Points to know:
* 26 is the merged Dadra and Nagar Haveli and Daman and Diu; 25 (old Daman and Diu) is kept as a legacy label.
* 28 is the old undivided Andhra Pradesh; the current code is 37. 28 is kept as a legacy label because older
  GSTINs may still start with it.
* 97 is Other Territory and 99 is Centre Jurisdiction.
"""

STATES = (
    ("01", "Jammu and Kashmir"), ("02", "Himachal Pradesh"), ("03", "Punjab"), ("04", "Chandigarh"),
    ("05", "Uttarakhand"), ("06", "Haryana"), ("07", "Delhi"), ("08", "Rajasthan"), ("09", "Uttar Pradesh"),
    ("10", "Bihar"), ("11", "Sikkim"), ("12", "Arunachal Pradesh"), ("13", "Nagaland"), ("14", "Manipur"),
    ("15", "Mizoram"), ("16", "Tripura"), ("17", "Meghalaya"), ("18", "Assam"), ("19", "West Bengal"),
    ("20", "Jharkhand"), ("21", "Odisha"), ("22", "Chhattisgarh"), ("23", "Madhya Pradesh"), ("24", "Gujarat"),
    ("25", "Daman and Diu (old code)"), ("26", "Dadra and Nagar Haveli and Daman and Diu"),
    ("27", "Maharashtra"), ("28", "Andhra Pradesh (before division)"), ("29", "Karnataka"), ("30", "Goa"),
    ("31", "Lakshadweep"), ("32", "Kerala"), ("33", "Tamil Nadu"), ("34", "Puducherry"),
    ("35", "Andaman and Nicobar Islands"), ("36", "Telangana"), ("37", "Andhra Pradesh"), ("38", "Ladakh"),
    ("97", "Other Territory"), ("99", "Centre Jurisdiction"),
)

_BY_CODE = dict(STATES)


def state_name(code) -> str | None:
    return _BY_CODE.get(str(code or "").strip())


def state_line(code) -> str:
    """\"Assam - 18\"; an unknown code prints the code alone."""
    code = str(code or "").strip()
    name = _BY_CODE.get(code)
    return f"{name} - {code}" if name else code
