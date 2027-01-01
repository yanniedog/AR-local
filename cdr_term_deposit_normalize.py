"""Focused term-deposit duration and payment-cadence normalisation."""
from __future__ import annotations

import math
import re
from typing import Any, Mapping, Optional

_YEARS_AND_MONTHS = re.compile(r"^P(\d+)Y(\d+)M$", re.IGNORECASE)
_ISO_DURATION = re.compile(r"^P(\d+)([DMYW])$", re.IGNORECASE)
_MONTH_RE = re.compile(r"(\d+)\s*(?:MONTH|MTH|MO)", re.IGNORECASE)
_DAY_RE = re.compile(r"(\d+)\s*DAY", re.IGNORECASE)
_YEAR_RE = re.compile(r"(\d+)\s*YEAR", re.IGNORECASE)

PAYMENT_FREQUENCY_CADENCES = {
    "P14D": "fortnightly", "P2W": "fortnightly",
    "P28D": "four_weekly", "P4W": "four_weekly",
    "P1M": "monthly", "P3M": "quarterly", "P6M": "semi_annually",
    "P12M": "annually", "P1Y": "annually",
}

_PAYMENT_LABELS = {
    "fortnightly": "fortnightly", "every 14 days": "fortnightly",
    "four weekly": "four_weekly", "four-weekly": "four_weekly", "every 28 days": "four_weekly",
    "monthly": "monthly", "quarterly": "quarterly", "half yearly": "semi_annually",
    "half-yearly": "semi_annually", "semi-annually": "semi_annually", "6 monthly": "semi_annually",
    "annually": "annually", "at maturity": "at_maturity", "on maturity": "at_maturity",
}
_PAYMENT_STATEMENT = re.compile(
    r"interest (?:paid )?(" + "|".join(_PAYMENT_LABELS) + r")\.?"
)
_OTHER_PAYMENT = re.compile(
    r"\b(?:fees?|charges?|amounts?|credits?|funds|principal) (?:(?:is|are|was|were|must be|will be) )?(?:paid|payable|credited)\b"
)
_PAYMENT_PROSE = re.compile(
    r"\b(?:interest\b.*\b(?:paid|payment|maturity|fortnightly|weekly|monthly|quarterly|annually|annual|semi[- ]annually)"
    r"|(?:paid|payable|credited))\b"
)
_INCOME_PLUS_MONTHLY_DISCLOSURE = "make a regular income on your savings with interest paid monthly."
_INVESTMENT_PLUS_DISCLOSURE = (
    "make a solid return on your investment with interest paid on maturity or annually if your term is greater than 12 months."
)
_EXACT_PAYMENT_DISCLOSURES = {
    "12 months - interest paid fortnightly (every 14 days)": "fortnightly",
    "interest paid - fortnightly or monthly as nominated and balance on maturity": "fortnightly_or_monthly",
}


def _lower(text: Any) -> str:
    return str(text or "").strip().lower()


def _payment_text(value: str, duration: Any) -> str:
    """Strip a term prefix only when it names this rate's exact duration."""
    text = " ".join(value.lower().split())
    offer = re.fullmatch(
        r"rate for a ([1-9][0-9]{0,3})(?: - ([1-9][0-9]{0,3}))? month term, (interest paid .+)", text)
    if offer and isinstance(duration, str) and duration.isascii():
        first, last = _duration_order(f"P{offer[1]}M", duration), _duration_order(f"P{offer[2] or offer[1]}M", duration)
        if first is not None and last is not None and first <= 0 <= last:
            return offer[3]
    match = re.fullmatch(r"([0-9]{1,4}) (days?|months?)(?:,\s*(?:,\s*)?| td )(interest .+)", text)
    if match and isinstance(duration, str) and duration.isascii():
        unit = match[2][0].upper()
        if _duration_order(f"P{match[1]}{unit}", duration) == 0:
            return match[3]
    prefix, separator, disclosure = text.partition(" interest paid ")
    if not separator:
        return text
    years = re.fullmatch(r"(\d+) years?", prefix)
    days = re.fullmatch(r"(\d+) - (\d+) days", prefix)
    term = str(duration or "").strip().upper()
    if ((years and term == f"P{years[1]}Y")
            or (days and term == f"P{days[1]}D - P{days[2]}D")):
        return f"interest paid {disclosure}"
    return text


def _valid_months(value: float) -> Optional[float]:
    return value if math.isfinite(value) and 0 < value <= 1200 else None


def _positive_number(value: str) -> Optional[float]:
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _days_in_months(days: float) -> Optional[float]:
    if not math.isfinite(days) or days <= 0:
        return None
    # Preserve sub-month terms and match JavaScript Math.round for positive ties.
    return _valid_months(days / 30 if days < 30 else math.floor(days / 30 + 0.5))


def parse_term_months(duration: Any) -> Optional[float]:
    t = str(duration or "").strip().upper()
    compound = _YEARS_AND_MONTHS.fullmatch(t)
    if compound and len(compound[1]) <= 4 and len(compound[2]) <= 2:
        years, trailing_months = int(compound[1]), int(compound[2])
        if trailing_months < 12:
            return _valid_months(float(years * 12 + trailing_months))
        return None
    match = _ISO_DURATION.fullmatch(t)
    if match:
        number = _positive_number(match.group(1))
        if number is None:
            return None
        unit = match.group(2).upper()
        if unit == "M":
            return _valid_months(number)
        if unit == "D":
            return _days_in_months(number)
        if unit == "Y":
            return _valid_months(number * 12)
        if unit == "W":
            return _days_in_months(number * 7)

    month = _MONTH_RE.search(t)
    if month:
        number = _positive_number(month.group(1))
        return _valid_months(number) if number is not None else None
    day = _DAY_RE.search(t)
    if day:
        number = _positive_number(day.group(1))
        return _days_in_months(number) if number is not None else None
    year = _YEAR_RE.search(t)
    if year:
        number = _positive_number(year.group(1))
        return _valid_months(number * 12) if number is not None else None

    number = _positive_number(t)
    return _valid_months(number) if number is not None else None

def _product_payment_disclosure(description, app_type, cadence, term_months, rate_term):
    if app_type not in {"maturity", "at_maturity"}:
        return None
    description = _lower(description)
    if description == _INCOME_PLUS_MONTHLY_DISCLOSURE and cadence == "monthly":
        return "monthly"
    if (description == _INVESTMENT_PLUS_DISCLOSURE and cadence == "annually"
            and term_months in range(13, 37) and _lower(rate_term) == f"p{int(term_months)}m"):
        return "annually"
    return None


def _iso_duration_parts(value: Any) -> Optional[tuple[str, int]]:
    """Parse a single ISO period into a unit bucket and count."""
    text = str(value or "").strip().upper()
    compound = _YEARS_AND_MONTHS.fullmatch(text)
    if compound:
        months = parse_term_months(text)
        return ("month", int(months)) if months is not None else None
    match = re.fullmatch(r"P(\d{1,4})([DMWY])", text)
    if not match or int(match[1]) == 0:
        return None
    unit = match[2]
    return ("day" if unit in "DW" else "month", int(match[1]) * {"W": 7, "Y": 12}.get(unit, 1))


def _duration_order(interval: str, term: Any) -> Optional[int]:
    """Compare ISO periods without converting calendar months to days."""
    a, b = _iso_duration_parts(interval), _iso_duration_parts(term)
    return a[1] - b[1] if a and b and a[0] == b[0] else None


def _resolved_term_ref(item: Mapping[str, Any], term_months: Optional[float]) -> Any:
    """Prefer structured additionalValue; else a whole-month caller-resolved term."""
    raw = item.get("additionalValue")
    if _iso_duration_parts(raw):
        return raw
    if (term_months is not None and math.isfinite(term_months)
            and float(term_months) == int(term_months) and 0 < term_months <= 1200):
        return f"P{int(term_months)}M"
    return raw


def _maturity_from_interval(frequency: str, term_ref: Any) -> str:
    """Accept maturity only when the interval is comparable and not shorter."""
    order = _duration_order(frequency, term_ref)
    if order is not None:
        return "unknown" if order < 0 else "at_maturity"
    # Valid but incomparable units (for example days versus months) cannot establish maturity.
    if _iso_duration_parts(frequency) and _iso_duration_parts(term_ref):
        return "unknown"
    return "at_maturity"


def _collapse_ws(value: str) -> str:
    return " ".join(value.lower().split())


def normalize_interest_payment(item: Mapping[str, Any], term_months: Optional[float], *,
                               product_description: str = "",
                               pnb15_exact_quarterly: bool = False) -> str:
    app_type = _lower(item.get("applicationType"))
    frequency = re.sub(r"^P0+(?=[1-9]\d*[DMWY]$)", "P", str(item.get("applicationFrequency") or "").strip().upper())
    cadence = PAYMENT_FREQUENCY_CADENCES.get(frequency)
    term_ref = _resolved_term_ref(item, term_months)
    text = [item.get("additionalInfo")]
    tiers = item.get("tiers")
    if isinstance(tiers, list):
        text.extend(tier.get("additionalInfo") for tier in tiers if isinstance(tier, Mapping))
    explicit = set()
    reviewed_override = False
    unreviewed_payment_prose = False
    for value in text:
        if not isinstance(value, str):
            continue
        # Reviewed exact P&N15 source and canonical product body, ordinal 0, only P60M.
        # Keep raw MATURITY/P3M conflict and 35-month tier boundary unchanged.
        if (pnb15_exact_quarterly and value == item.get("additionalInfo")
                and value == "Choice of term 36 - 60 months with interest paid quarterly"
                and product_description == "Take control of your investment with a term deposit from P&N Bank, offering a guaranteed rate of return and a high level of security."
                and item.get("depositRateType") == "FIXED"
                and item.get("rate") == "0.0335" and item.get("calculationFrequency") == "P1D"
                and item.get("additionalValue") == "P60M" and term_months == 60
                and item.get("applicationType") == "MATURITY" and item.get("applicationFrequency") == "P3M"
                and "currency" not in item):
            explicit.add("quarterly")
            continue
        confirmed = _confirmed_payment(value, item, app_type, frequency)
        if confirmed:
            explicit.add(confirmed)
            continue
        collapsed = _collapse_ws(value)
        exact = _EXACT_PAYMENT_DISCLOSURES.get(collapsed)
        match = _PAYMENT_STATEMENT.fullmatch(_payment_text(value, item.get("additionalValue")))
        if (match and collapsed in {"interest paid monthly", "12 months, interest paid monthly"}
                and frequency == "P6M" and term_months == 12
                and app_type in {"maturity", "periodic"}):
            explicit.add("monthly")
            reviewed_override = True
        elif exact:
            explicit.add(exact)
        elif match:
            explicit.add(_PAYMENT_LABELS[match[1]])
        elif _PAYMENT_PROSE.search(_OTHER_PAYMENT.sub("", collapsed)):
            unreviewed_payment_prose = True
    disclosure = _product_payment_disclosure(product_description, app_type, cadence, term_months, item.get("additionalValue"))
    if disclosure:
        explicit.add(disclosure)
    if unreviewed_payment_prose or len(explicit) > 1:
        return "unknown"
    named = next(iter(explicit), None)
    if app_type == "periodic" and cadence and _iso_duration_parts(term_ref) and not _period_fits(frequency, term_ref):
        return "unknown"
    if reviewed_override:
        return named or "unknown"
    if named == "fortnightly_or_monthly":
        return named if app_type == "periodic" and cadence in {"fortnightly", "monthly"} else "unknown"
    if app_type in {"maturity", "at_maturity"}:
        if named and named != "at_maturity":
            return named if named == cadence else "unknown"
        return _maturity_from_interval(frequency, term_ref)
    if named:
        if app_type == "periodic" and cadence and named != cadence:
            if named != "at_maturity" or not term_months or parse_term_months(frequency) != term_months:
                return "unknown"
        if app_type == "periodic" and named == "at_maturity":
            order = _duration_order(frequency, term_ref)
            if order is not None and order < 0:
                return "unknown"
        return named
    if app_type == "periodic" and not cadence and _duration_order(frequency, term_ref) == 0:
        return "at_maturity"
    return cadence or "unknown"


_BALANCE_STATEMENT = re.compile(
    r"balance \$[\d,]+ (?:or more|to \$[\d,]+) - i\d+ interest paid (every month|monthly|every 6 months|at maturity)"
)
_TERM_STATEMENT = re.compile(
    r"(\d{1,4})(?: to less than (\d{1,4}))? months?(?: special)? - interest paid "
    r"(on maturity|annually|6 monthly and on maturity)"
)
_RATE_BASIS = (
    " interest rates expressed as annual percentage rates. the interest rates shown are for an amount of "
    "$500 to $3,000,000 for personal customers. for commercial customers the interest rates shown are "
    "for an amount of $500 to $1,000,000."
)
_CONFIRMED_PAYMENTS = {
    "every month": "monthly", "monthly": "monthly", "every 6 months": "semi_annually",
    "6 monthly and on maturity": "semi_annually", "annually": "annually",
    "on maturity": "at_maturity", "at maturity": "at_maturity",
}


_DAILY_PAYMENT = re.compile(
    r"(?:minimum investment amount and account balance is \$1000\. )?"
    r"interest is calculated on the daily closing balance of your account and paid (monthly|at the end of the term)\."
)
_TERM_SUFFIX = re.compile(r"interest paid (at maturity|annually)\s*-\s*([1-9][0-9]{0,3}) months?")
_FIXED_PAYMENT = re.compile(
    r"([1-9][0-9]{0,3}) (day|month) fixed term deposit with interest paid (at maturity|monthly|annually)"
)
_PERIODIC_OPTION = re.compile(
    r"([1-9][0-9]{0,3}) month term option - (annual|6 monthly) interest payment option\. "
    r"(6|12) monthly interest is paid evenly (6|12) months and at maturity\.(?: rate is on per annum basis\.)?"
)
_DEFERRED_INTEREST = (
    "where terms exceed 12 months, interest is capitalised annually. interest payable in respect of the last "
    "12 months or part thereof is added to the balance at maturity."
)


def _payment_statement(text: str, item: Mapping[str, Any]) -> Optional[str]:
    """Read a complete clause. Never convert calendar months to estimated days."""
    term = item.get("additionalValue")
    if text == "a term deposit that pays interest on maturity":
        return "at_maturity"
    if text == "a term deposit that pays interest monthly":
        return "monthly"
    # Annual percentage is a quote basis, not an annual payment instruction.
    if text == _RATE_BASIS.strip():
        if item.get("applicationType") == "MATURITY":
            return "at_maturity"
        if item.get("applicationType") == "PERIODIC":
            return PAYMENT_FREQUENCY_CADENCES.get(item.get("applicationFrequency"))
    if text == _DEFERRED_INTEREST:
        order = _duration_order("P12M", term)
        if order is not None and order >= 0 and item.get("applicationType") == "MATURITY":
            return "at_maturity"
    daily = _DAILY_PAYMENT.fullmatch(text)
    if daily and item.get("calculationFrequency") == "P1D":
        return "monthly" if daily[1] == "monthly" else "at_maturity"
    fixed = _FIXED_PAYMENT.fullmatch(text)
    if fixed and _duration_order(f"P{fixed[1]}{fixed[2][0].upper()}", term) == 0:
        return _PAYMENT_LABELS[fixed[3]]
    suffix = _TERM_SUFFIX.fullmatch(text)
    if suffix and _duration_order(f"P{suffix[2]}M", term) == 0:
        return _PAYMENT_LABELS[suffix[1]]
    if re.fullmatch(r"interest (?:is )?paid on maturity into a (?:beyond bank savings account of your choice|nominated account)\.", text):
        return "at_maturity"
    if text == "interest is paid 6 monthly into a nominated account.":
        return "semi_annually"
    option = _PERIODIC_OPTION.fullmatch(text)
    if option and _duration_order(f"P{option[1]}M", term) == 0:
        interval = "12" if option[2] == "annual" else "6"
        if interval == option[3] == option[4] and int(interval) <= int(option[1]):
            return "annually" if interval == "12" else "semi_annually"
    return None


def _corroborated_statement(text: str, item: Mapping[str, Any], app_type: str, frequency: str) -> Optional[str]:
    term = item.get("additionalValue")
    if not isinstance(item.get("applicationType"), str) or not isinstance(term, str) or not term.isascii():
        return None
    if "applicationFrequency" in item and not (isinstance(item["applicationFrequency"], str)
                                              and item["applicationFrequency"].isascii()):
        return None
    label = _payment_statement(text, item)
    if not label or not _iso_duration_parts(term) or (label != "at_maturity" and not _period_fits(frequency, term)):
        return None
    if label == "at_maturity":
        if app_type == "maturity" and "applicationFrequency" not in item:
            return label
        if app_type == "maturity" and text == _DEFERRED_INTEREST and _duration_order("P12M", frequency) == 0:
            return label
        if app_type in {"periodic", "maturity"} and _duration_order(frequency, term) == 0:
            return label
        return None
    return label if app_type == "periodic" and PAYMENT_FREQUENCY_CADENCES.get(frequency) == label else None


def _period_fits(frequency: str, term: Any) -> bool:
    """Require at least one payment. Bound mixed units without assuming a start date."""
    order = _duration_order(frequency, term)
    if order is not None:
        return order <= 0
    interval, duration = _iso_duration_parts(frequency), _iso_duration_parts(term)
    if not interval or not duration:
        return False
    if interval[0] == "day":
        return interval[1] <= 28 * duration[1]
    # Maximum calendar span of each supported monthly payment interval.
    return {1: 31, 3: 92, 6: 184, 12: 366}.get(interval[1], float("inf")) <= duration[1]


def _confirmed_payment(value: str, item: Mapping[str, Any], app_type: str, frequency: str) -> Optional[str]:
    """Recognise complete disclosures only when the structured payment fields corroborate them."""
    text = _collapse_ws(value)
    term_ref = item.get("additionalValue")
    if app_type == "periodic" and _iso_duration_parts(term_ref) and not _period_fits(frequency, term_ref):
        return None
    corroborated = _corroborated_statement(text, item, app_type, frequency)
    if corroborated:
        return corroborated
    explicit_periodic = {
        "a term deposit that pays interest annually": "annually",
        "these rates only apply to retail deposits and are offered if the member nominates for interest to be paid monthly.": "monthly",
    }.get(text)
    if explicit_periodic and app_type == "periodic" and PAYMENT_FREQUENCY_CADENCES.get(frequency) == explicit_periodic:
        return explicit_periodic
    term = re.fullmatch(r"P([1-9]\d{0,3})([MY])", str(item.get("additionalValue") or "").upper())
    if not term:
        return None
    months = int(term[1]) * (12 if term[2] == "Y" else 1)
    balance = _BALANCE_STATEMENT.fullmatch(text)
    period = _TERM_STATEMENT.fullmatch(text)
    if balance:
        phrase = balance[1]
    elif period and int(period[1]) == months and (not period[2] or months < int(period[2])):
        phrase = period[3]
    elif text.endswith(_RATE_BASIS):
        clause = re.fullmatch(r"(?:(\d{1,4}) months )?interest paid (monthly|annually|at maturity)\.",
                              text.removesuffix(_RATE_BASIS))
        if not clause or (clause[1] and int(clause[1]) != months):
            return None
        phrase = clause[2]
    else:
        return None
    label = _CONFIRMED_PAYMENTS[phrase]
    if label == "at_maturity":
        # Only calendar units are exact here; parse_term_months approximates days and weeks.
        same_term = re.fullmatch(r"P\d+(?:M|Y(?:\d+M)?)", frequency) and parse_term_months(frequency) == months
        return label if app_type in {"maturity", "at_maturity"} and (not frequency or same_term) else None
    return label if app_type == "periodic" and PAYMENT_FREQUENCY_CADENCES.get(frequency) == label else None
