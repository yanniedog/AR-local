"""Reviewed investment mortgage rate references from Community First's official schedule."""
from __future__ import annotations

from html.parser import HTMLParser
import re

from cdr_public_rates_reference_common import (
    AdapterUnresolved, australian_date, pdf_pages, percent, reference, semantic_text,
)
from cdr_terms.identity import digest


_BOOST = "Boost Package Investment Home Loan"
_ADVANTAGE = "Community Advantage Investment Home Loan"
_ADVANTAGE_SCOPE = f"{_ADVANTAGE} – with LMI waiver for eligible applicants up to a maximum 90% LVR"
_DATE = r"\d{1,2} [A-Za-z]+ \d{4}"
_RATE = r"\d{1,3}\.\d{1,2}"
_COLUMNS = (
    "Home loans", "Investment", "Maximum", "80% LVR", "Rate (%p.a.)",
    "Comparison rate", "(%p.a.)**", "Maximum", "95% LVR", "Rate (%p.a.)",
    "Comparison rate", "(%p.a.)**", "Principal & Interest",
)
_ADVANTAGE_COLUMNS = ("Home loans", "Investment Rate (%p.a.) Comparison rate (%p.a.)**", "Principal and Interest")


class _ScheduleLinks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.href, self.title, self.heading, self.matches = None, [], False, []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template", "noscript"}:
            self.hidden += 1
        if self.hidden:
            return
        if tag == "a":
            attributes = dict(attrs)
            self.href = (None if "hidden" in attributes or attributes.get("aria-hidden") == "true"
                         else attributes.get("href"))
            self.title = []
        if tag == "h3":
            self.heading = True

    def handle_data(self, data):
        if not self.hidden and self.href and self.heading:
            self.title.append(data)

    def handle_endtag(self, tag):
        if self.hidden:
            if tag in {"script", "style", "template", "noscript"}:
                self.hidden -= 1
            return
        if tag == "h3":
            self.heading = False
        if tag == "a":
            if self.href and semantic_text("".join(self.title)) == "Loans interest rate schedule":
                self.matches.append(self.href)
            self.href, self.title = None, []


def commfcu_latest(body: bytes, context: dict) -> dict:
    if context["sourceUrl"] != context["url"] or not 0 < len(body) <= 1024**2:
        raise AdapterUnresolved("commfcu_reference_index_unverified")
    parser = _ScheduleLinks()
    parser.feed(body.decode("utf-8"))
    parser.close()
    if parser.matches != [context["commfcuDatedSourceUrl"]]:
        raise AdapterUnresolved("commfcu_current_loan_schedule_changed")
    return {"referenceRates": [], "evidence": [], "semanticSha256": digest(parser.matches)}


def _rates(lines: list[str], heading: str, label: str, width: int) -> tuple[str, ...]:
    positions = [i for i, line in enumerate(lines) if line == heading]
    if len(positions) != 1:
        raise AdapterUnresolved("commfcu_reference_family_unverified")
    # The reviewed family consists of Variable followed by 1/2/3-year rows.
    rows = lines[positions[0] + 1:positions[0] + 5]
    labels = ("Variable", "1 year fixed", "2 year fixed", "3 year fixed")
    if len(rows) != 4 or any(not re.fullmatch(rf"{name}[#^]?(?: {_RATE}){{{width}}}", row)
                             for name, row in zip(labels, rows)):
        raise AdapterUnresolved("commfcu_reference_rows_changed")
    matches = [tuple(row.split()[-width:]) for row in rows if row.startswith(label + " ")]
    if len(matches) != 1:
        raise AdapterUnresolved("commfcu_reference_term_unverified")
    return matches[0]


def _quote(context, family: str, months: int, cap: str, rate: str, comparison: str,
           heading: str, effective: str, quoted_as_at: str) -> tuple[dict, dict]:
    percent(comparison)
    label = f"{family} {months // 12}-year fixed P&I, maximum {cap}% LVR"
    scope = {"purpose": "INVESTMENT", "repayment": "PRINCIPAL_AND_INTEREST", "termMonths": str(months),
             "lvr": cap, "qualification": "NEW_LOANS_OR_SWITCHES"}
    locator = {"page": 2, "section": "Investment principal and interest", "heading": heading,
               "comparisonRatePercent": comparison, "maximumLvrPercent": cap,
               "scheduleEffectiveFrom": effective, "ratesQuotedAsAt": quoted_as_at,
               "comparisonBasis": "150000 AUD over 25 years", "offerScope": "new loans and switches"}
    item, source = reference(context, label, label, rate, locator, effective_from=effective, scope=scope)
    lvr = next(entry for entry in item["conditions"] if entry["field"] == "lvr")
    lvr.pop("value")
    lvr.update(operator="bounds", maximum=cap, maximumInclusive=True)
    return item, source


def commfcu_mortgage(body: bytes, context: dict) -> dict:
    if context["sourceUrl"] != context["url"] or context["sections"] != ["Mortgage"]:
        raise AdapterUnresolved("commfcu_reference_schedule_unverified")
    pages = pdf_pages(body, expected_pages=3)
    dates = [re.findall(rf"^Effective ({_DATE})\s*$", page, re.MULTILINE) for page in pages]
    if any(len(found) != 1 or australian_date(found[0])[:10] != context["commfcuEffectiveDate"] for found in dates):
        raise AdapterUnresolved("commfcu_reference_effective_date_changed")
    effective = australian_date(dates[1][0])
    lines = [semantic_text(line) for line in pages[1].splitlines() if line.strip()]
    footer = " ".join(lines)
    footnotes = re.findall(r"Rates are current as at (\d{2}/\d{2}/\d{2}) and are for new loans and switches only\.", footer)
    if len(footnotes) != 1 or "on a loan amount of $150,000 over a loan term of 25 years." not in footer:
        raise AdapterUnresolved("commfcu_reference_conditions_unverified")
    quoted_as_at = australian_date(footnotes[0][:-2] + "20" + footnotes[0][-2:])
    if quoted_as_at > effective:
        raise AdapterUnresolved("commfcu_reference_conditions_unverified")
    if any(lines.count(heading) != 1 for heading in ("Principal & Interest", "Principal and Interest")):
        raise AdapterUnresolved("commfcu_reference_repayment_scope_changed")
    if lines.count("Interest Only") != 2:
        raise AdapterUnresolved("commfcu_reference_repayment_scope_changed")
    principal = lines.index("Principal & Interest")
    interest = lines.index("Interest Only")
    advantage = lines.index("Principal and Interest")
    advantage_end = len(lines) - 1 - lines[::-1].index("Interest Only")
    if (tuple(lines[principal + 1 - len(_COLUMNS):principal + 1]) != _COLUMNS
            or tuple(lines[advantage + 1 - len(_ADVANTAGE_COLUMNS):advantage + 1]) != _ADVANTAGE_COLUMNS
            or not principal < interest < advantage < advantage_end):
        raise AdapterUnresolved("commfcu_reference_columns_changed")
    boost = _rates(lines[principal + 1:interest], _BOOST, "1 year fixed#", 4)
    standard = _rates(lines[advantage + 1:advantage_end], _ADVANTAGE_SCOPE, "2 year fixed^", 2)
    results = [_quote(context, family, months, cap, rate, comparison, heading, effective, quoted_as_at)
               for family, months, cap, rate, comparison, heading in (
                   (_BOOST, 12, "80", *boost[:2], _BOOST),
                   (_BOOST, 12, "95", *boost[2:], _BOOST),
                   (_ADVANTAGE, 24, "90", *standard, _ADVANTAGE_SCOPE),
               )]
    shape = [re.sub(rf"(?: {_RATE})+$", " $RATES", line) if re.match(r"^(Variable|[123] year fixed|Boost Package Investment reference rate)", line)
             else re.sub(rf"^Effective {_DATE}$", "Effective $DATE", line) for line in lines]
    return {"referenceRates": [rate for rate, _ in results], "evidence": [source for _, source in results],
            "semanticSha256": digest(shape)}
