"""Dated, reference-only quotes from Bank of China Australia's official tables."""
from __future__ import annotations

from datetime import datetime, timedelta
from html.parser import HTMLParser
import re
from urllib.parse import urljoin

from cdr_public_rates_reference_common import (
    AdapterUnresolved, PublicHTML, australian_date, reference, semantic_text,
)
from cdr_terms.identity import digest

INDEX = "https://www.bankofchina.com/au/en/bocinfo/bi5/index.html"
DATE = r"\d{1,2} [A-Za-z]+ \d{4}"
TOPICS = {
    "owner": r"Home Loan Interest Rates? Owner Occupied Property",
    "investment": r"Home Loan Interest Rates? Investment Property",
    "deposits": r"Interest Rates for Individual Client Deposit",
}
# Footnote number carrying the new-borrower promotion on each mortgage notice.
PROMOTION_FOOTNOTE = {"owner": "3", "investment": "2"}
QUOTE = re.compile(r"([0-9]+(?:\.[0-9]+)?)%([0-9*^]*)")


class _IndexLinks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.href = None
        self.text = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.text = []

    def handle_data(self, data):
        if self.href:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.links.append((self.href, semantic_text("".join(self.text))))
            self.href = None


class _RatePage(PublicHTML):
    def __init__(self):
        super().__init__()
        self.table_depth = 0
        self.layout = []
        self.notes = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.table_depth += 1
        if tag in {"table", "tr", "td", "th"}:
            values = dict(attrs)
            self.layout.append((tag, values.get("rowspan"), values.get("colspan")))
        super().handle_starttag(tag, attrs)

    def handle_data(self, data):
        super().handle_data(data)
        if not self.hidden and not self.table_depth:
            self.notes.append(data)

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag == "table":
            self.table_depth -= 1


def _document(body, parser):
    if not body or len(body) > 1024 * 1024:
        raise AdapterUnresolved("invalid_boc_reference_document_size")
    parser.feed(body.decode("utf-8"))
    parser.close()
    return parser


def _exact_url(context):
    if context["sourceUrl"] != context["url"]:
        raise AdapterUnresolved("boc_reference_source_url_changed")


def boc_latest(body, context):
    """Refuse a dated page once its own category points at a newer letter."""
    _exact_url(context)
    topic = context["bocTopic"]
    links = _document(body, _IndexLinks()).links
    entries = []
    for href, text in links:
        url = urljoin(INDEX, href)
        match = re.fullmatch(rf'{TOPICS[topic]} \(Effective from ({DATE})\)', text)
        dated_url = re.fullmatch(r"https://www\.bankofchina\.com/au/en/bocinfo/bi5/\d{6}/t\d{8}_\d+\.html", url)
        if match:
            if not dated_url:
                raise AdapterUnresolved("boc_index_link_outside_reviewed_scope")
            entries.append((datetime.fromisoformat(australian_date(match[1])), url))
        elif dated_url and not any(re.fullmatch(rf'{title} \(Effective from {DATE}\)', text)
                                   for title in TOPICS.values()):
            raise AdapterUnresolved("boc_index_notice_title_changed")
    if not entries:
        raise AdapterUnresolved("boc_latest_rate_notice_missing")
    newest = max(day for day, _ in entries)
    urls = {url for day, url in entries if day == newest}
    if urls != {context["bocDatedSourceUrl"]} or newest.date().isoformat() != context["bocEffectiveDate"]:
        raise AdapterUnresolved("boc_latest_rate_notice_changed")
    return {"referenceRates": [], "evidence": [], "semanticSha256": digest([topic, sorted(urls)])}


def _dated(body, topic, context):
    _exact_url(context)
    page = _document(body, _RatePage())
    notes = semantic_text(" ".join(page.notes))
    found = re.search(rf'{TOPICS[topic]} \(Effective from ({DATE})\)', notes)
    if not found:
        raise AdapterUnresolved("boc_reference_effective_date_missing")
    date = australian_date(found[1])
    if date[:10] != context["bocEffectiveDate"]:
        raise AdapterUnresolved("boc_reference_effective_date_changed")
    rows = [[QUOTE.sub(r"$RATE%\2", cell) for cell in row] for row in page.rows]
    shape = digest([page.layout, rows, notes.replace(found[1], "$EFFECTIVE_DATE")])
    return page.rows, notes, date, shape


def _quote(value):
    parsed = QUOTE.fullmatch(value)
    if not parsed:
        raise AdapterUnresolved("boc_reference_percentage_changed")
    return parsed[1]


def _bounded_condition(rate, field, **bounds):
    item = next(c for c in rate["conditions"] if c["field"] == field)
    item.pop("value")
    item.update(operator="bounds", **bounds)


def _balance_bounds(amount):
    value = r"(?:[\d,]+(?:\.\d+)?|5 MIL)"
    clean = lambda text: text.replace(",", "").replace("5 MIL", "5000000")
    if match := re.fullmatch(rf"({value}) to ({value})", amount):
        return {"minimum": clean(match[1]), "maximum": clean(match[2]),
                "minimumInclusive": True, "maximumInclusive": True}
    if match := re.fullmatch(rf"({value}) and over", amount):
        return {"minimum": clean(match[1]), "minimumInclusive": True}
    if match := re.fullmatch(rf"Less than ({value})", amount):
        return {"maximum": clean(match[1]), "maximumInclusive": False}
    raise AdapterUnresolved("boc_reference_balance_scope_changed")


def boc_mortgage(body, context):
    topic = context["bocTopic"]
    if topic not in {"owner", "investment"} or context["sections"] != ["Mortgage"]:
        raise AdapterUnresolved("boc_reference_mortgage_scope_changed")
    rows, notes, effective, shape = _dated(body, topic, context)
    rates, evidence = [], []
    lvr = repayment = ""
    for ordinal, row in enumerate(rows):
        if len(row) == 1 and row[0].startswith("Current Offers for "):
            caption = "".join(row[0].split()).replace("＜", "<")
            if caption.endswith("(LVR≤80%)"):
                lvr = "at most 80%"
            elif caption.endswith("(80%<LVR≤90%)"):
                lvr = "over 80% to 90%"
            else:
                raise AdapterUnresolved("boc_reference_lvr_scope_changed")
            repayment = ""
            continue
        if not row or row[0] in {"Repayment Type", "Annual percentage rate"}:
            continue
        if len(row) == 5:
            label, *row = row
            repayment = {"Principal and Interest": "PRINCIPAL_AND_INTEREST",
                         "Interest Only2": "INTEREST_ONLY", "Interest Only3": "INTEREST_ONLY"}.get(label)
        if not lvr or not repayment or len(row) != 4:
            raise AdapterUnresolved("boc_reference_mortgage_table_changed")
        name, quote, comparison, benefit = row
        scope = {"purpose": "OWNER_OCCUPIED" if topic == "owner" else "INVESTMENT",
                 "repayment": repayment, "lvr": lvr, "qualification": "Australian income assessment applies"}
        if fixed := re.fullmatch(r"([1-5]) Year Fixed Rate", name):
            scope["termMonths"] = str(int(fixed[1]) * 12)
        locator = {"tableRow": ordinal, "column": "Annual percentage rate",
                   "sourceCell": quote, "comparisonRateCell": comparison, "otherBenefits": benefit}
        offer_end = None
        if PROMOTION_FOOTNOTE[topic] in (QUOTE.fullmatch(quote) or [None, None, ""])[2]:
            # The topic's promotional footnote restricts the discount offers; keep it with the rate.
            offer = re.search(rf"Rates available for applications received from ({DATE}) to ({DATE}) "
                              rf"and settled (?:on or )?before ({DATE})\. These rates are available for new borrowers only "
                              r"and are not available to applicants wanting to switch from their existing home loan "
                              r"with the Bank", notes.replace(" ", " "))
            if not offer:
                raise AdapterUnresolved("boc_reference_discount_offer_scope_changed")
            offer_end = _offer_expiry(offer[1], offer[2], effective)
            scope["customerCategory"] = "New borrowers only; not available to switch an existing Bank of China home loan"
            scope["qualification"] += (f"; applications received {offer[1]} to {offer[2]}; "
                                       f"settled before {offer[3]}")
            locator["offerNote"] = offer[0]
        rate, source = reference(context, name, name, _quote(quote), locator,
                                 effective_from=effective, effective_to=offer_end, scope=scope)
        _bounded_condition(rate, "lvr", maximum="80" if lvr == "at most 80%" else "90", maximumInclusive=True,
                           **({} if lvr == "at most 80%" else {"minimum": "80", "minimumInclusive": False}))
        rates.append(rate)
        evidence.append(source)
    if len(rates) != 32:
        raise AdapterUnresolved("boc_reference_mortgage_inventory_changed")
    return {"referenceRates": rates, "evidence": evidence, "semanticSha256": shape}


def _offer_expiry(start, end, effective):
    if australian_date(start) != effective:
        raise AdapterUnresolved("boc_reference_offer_start_changed")
    final_day = datetime.fromisoformat(australian_date(end))
    if final_day < datetime.fromisoformat(effective):
        raise AdapterUnresolved("boc_reference_offer_dates_invalid")
    return (final_day + timedelta(days=1)).isoformat()


def _deposit_quote(context, effective, name, currency, band, raw, locator, *,
                   term=None, qualification=None, expiry=None):
    scope = {"custom": f"currency={currency}", "balance": band}
    if term:
        field, number = term
        scope[field] = number
    if qualification:
        scope["qualification"] = qualification
    rate, source = reference(context, name, name, _quote(raw), {
        **locator, "sourceCell": raw, "currency": currency, "balanceBand": band,
    }, effective_from=effective, effective_to=expiry, scope=scope)
    _bounded_condition(rate, "balance", **_balance_bounds(band))
    return rate, source


def _terms(day_term, months):
    return ([("termDays", day_term)] if day_term else []) + [("termMonths", month) for month in months]


def _term_rows(rows, notes, effective):
    required = {
        0: ["Standard Term Deposit"], 8: ["Special Term Deposit"], 12: ["Long Term Deposit"],
        17: ["Currency", "Deposit Amount", "Days", "Months"], 25: ["Special CNY Term Deposit"],
    }
    if any(rows[n] != value for n, value in required.items()) or "Term Deposit Account Interest Rate per Annum - AUD" not in notes:
        raise AdapterUnresolved("boc_reference_term_table_changed")
    specs = [
        ("Standard Term Deposit", "AUD", 3, 8, _terms(rows[2][0], rows[2][1:])),
        ("Special Term Deposit", "AUD", 11, 12, _terms(None, rows[10])),
        ("Long Term Deposit", "AUD", 15, 17, _terms(None, rows[14])),
        ("Foreign Currency Term Deposit", None, 19, 25, _terms(rows[18][0], rows[18][1:])),
        ("Special CNY Term Deposit", None, 28, 29, _terms(None, rows[27])),
    ]
    for name, currency, start, end, terms in specs:
        for ordinal in range(start, end):
            row = rows[ordinal]
            if row[0] in {"USD", "HKD", "CNY"}:
                currency, *row = row
            band, *prices = row
            if not currency or len(prices) != len(terms):
                raise AdapterUnresolved("boc_reference_term_row_changed")
            qualification = expiry = offer_note = None
            if "Loyal Customers^" in band:
                band = band.removesuffix("Loyal Customers^")
                offer = re.search(rf"Loyal Customers are customers who roll over a 1 Month Term Deposit "
                                  rf"between ({DATE}) and ({DATE}) by auto-rollover and maintain a balance "
                                  r"of \$1,000 or more for the deposit term", notes)
                if not offer:
                    raise AdapterUnresolved("boc_reference_loyalty_scope_changed")
                qualification = "Automatically roll over a 1-month term deposit during the promotion and maintain the minimum"
                expiry = _offer_expiry(offer[1], offer[2], effective)
                offer_note = offer[0]
            for column, (term, cell) in enumerate(zip(terms, prices), 1):
                if cell not in {"", "N/A"}:
                    locator = {"tableRow": ordinal, "column": column}
                    if offer_note:
                        locator["offerNote"] = offer_note
                    yield name, currency, band, cell, locator, term, qualification, expiry


def _savings_rows(rows, notes, effective):
    if rows[29] != ["Currency", "Demand Deposit Account", "Cheque Account"] or rows[36] != [
            "AUD", "Online Saver Account", "Overseas Student Account"]:
        raise AdapterUnresolved("boc_reference_savings_table_changed")
    for start, end, names in ((31, 36, rows[29][1:]), (38, 41, rows[36][1:])):
        currency = "AUD"
        for ordinal in range(start, end):
            row = rows[ordinal]
            if row[0] in {"AUD", "USD", "HKD", "CNY"}:
                currency, *row = row
            pairs = list(zip(row[::2], row[1::2]))
            if not pairs or len(pairs) > len(names) or (len(row) % 2 and row[-1]):
                raise AdapterUnresolved("boc_reference_savings_row_changed")
            for column, (name, (band, cell)) in enumerate(zip(names, pairs), 1):
                if cell not in {"", "N/A"}:
                    yield name, currency, band, cell, {"tableRow": ordinal, "column": column}, None, None, None
    if rows[41] != ["AUD", "*Special Offer New Customers+Online Saver Account"]:
        raise AdapterUnresolved("boc_reference_savings_offer_changed")
    offer = re.search(r"\*Rate applies from .*?if the daily account balance .*? no other special offer or bonus rate applies", notes)
    entry = re.search(rf"\+A New Customer is a customer who .*?activates a Debit Card "
                      rf"within the Promotion Period ({DATE}) and ({DATE})", notes)
    if not offer or not entry:
        raise AdapterUnresolved("boc_reference_savings_offer_scope_changed")
    band, cell = rows[43]
    yield ("Online Saver Account - New Customers Special Offer", "AUD", band, cell,
           {"tableRow": 43, "column": 1, "offerNote": offer[0], "newCustomerNote": entry[0]},
           None, "New customers with a debit card activated during the promotion; qualifying daily balance for four months; no other special offer or bonus",
           _offer_expiry(entry[1], entry[2], effective))


def boc_deposit(body, context):
    rows, notes, effective, shape = _dated(body, "deposits", context)
    if len(rows) != 44:
        raise AdapterUnresolved("boc_reference_deposit_inventory_changed")
    if context["sections"] == ["TD"]:
        source_rows = _term_rows(rows, notes, effective)
    elif context["sections"] == ["Savings"]:
        source_rows = _savings_rows(rows, notes, effective)
    else:
        raise AdapterUnresolved("boc_reference_deposit_scope_changed")
    rates, evidence = [], []
    for name, currency, band, raw, locator, term, qualification, expiry in source_rows:
        rate, source = _deposit_quote(context, effective, name, currency, band, raw, locator,
                                      term=term, qualification=qualification, expiry=expiry)
        rates.append(rate)
        evidence.append(source)
    if not rates:
        raise AdapterUnresolved("boc_reference_deposit_table_empty")
    return {"referenceRates": rates, "evidence": evidence, "semanticSha256": shape}
