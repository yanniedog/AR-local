"""Reference rates for the Bank of Sydney foreign-currency account."""
from itertools import takewhile
import re

from cdr_public_rates_reference_common import AdapterUnresolved, html, reference
from cdr_terms.identity import digest


HEADING = "Foreign Currency Account Interest Rates"
HEADER = ["Amount", "USD $", "EUR \u20ac", "GBP \xa3"]
PRODUCT = "USD Foreign Currency Account"
RATE = re.compile(r"(\d+(?:\.\d+)?)% p\.a\.")


def banksyd_foreign_currency(body: bytes, context: dict) -> dict:
    page = html(body)
    header_rows = [index for index, row in enumerate(page.rows) if row == HEADER]
    if len(header_rows) != 1 or sum(text.strip() == HEADING for text in page.fragments) != 1:
        raise AdapterUnresolved("foreign_currency_reference_table_unverified")
    first = header_rows[0] + 1
    rows = list(takewhile(lambda row: len(row) == len(HEADER), page.rows[first:]))
    if len(rows) != 6 or len({row[0] for row in rows}) != len(rows):
        raise AdapterUnresolved("foreign_currency_reference_bands_unverified")

    rates, evidence = [], []
    for index, (band, usd, eur, gbp) in enumerate(rows, 1):
        values = [RATE.fullmatch(cell) for cell in (usd, eur, gbp)]
        if not band or not all(values):
            raise AdapterUnresolved("foreign_currency_reference_rate_unresolved")
        rate, source = reference(context, "usd_foreign_currency_account", PRODUCT, values[0][1],
                                 {"table": HEADING, "row": index, "column": HEADER[1], "balanceBand": band},
                                 scope={"custom": "currency=USD", "balance": band})
        rates.append(rate)
        evidence.append(source)

    return {"referenceRates": rates, "evidence": evidence,
            "semanticSha256": digest([HEADING, HEADER, [row[0] for row in rows], "percentage_per_annum"])}
