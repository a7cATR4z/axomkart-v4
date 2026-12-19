"""Amount in words for the A5 GST tax invoice (V4 GST invoice step 3).

Indian grouping (thousand, lakh, crore) from integer paise; no floats.
"INR One Hundred Only", "INR One and One Paisa Only", "INR Five Paise Only".
"""

_ONES = ("Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen "
         "Seventeen Eighteen Nineteen").split()
_TENS = "_ _ Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def _below_100(n: int) -> str:
    if n < 20:
        return _ONES[n]
    return _TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else "")


def _below_1000(n: int) -> str:
    hundreds, rest = divmod(n, 100)
    parts = []
    if hundreds:
        parts.append(_ONES[hundreds] + " Hundred")
    if rest:
        parts.append(_below_100(rest))
    return " ".join(parts)


def _rupee_words(n: int) -> str:
    parts = []
    for divisor, name in ((10_000_000, "Crore"), (100_000, "Lakh"), (1000, "Thousand")):
        quotient, n = divmod(n, divisor)
        if quotient:
            parts.append(_rupee_words(quotient) + " " + name)
    if n:
        parts.append(_below_1000(n))
    return " ".join(parts)


def rupees_in_words(paise: int) -> str:
    paise = int(paise)
    if paise < 0:
        raise ValueError("amount in words needs a non-negative amount")
    rupees, cents = divmod(paise, 100)
    if not rupees and not cents:
        return "INR Zero Only"
    parts = []
    if rupees:
        parts.append(_rupee_words(rupees))
    if cents:
        unit = "Paisa" if cents == 1 else "Paise"
        parts.append(("and " if rupees else "") + _below_100(cents) + " " + unit)
    return "INR " + " ".join(parts) + " Only"
