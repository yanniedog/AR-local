"""Macquarie TD001MBLTDA001, provider publication dated 24 November 2026.
Source: https://api.macquariebank.io/cds-au/v1/banking/products/TD001MBLTDA001
Retail table: https://www.macquarie.com.au/everyday-banking/term-deposits.html
"""

from cdr_ribbon_normalize import ribbon_columns_for_bank_rate_row


def test_published_macquarie_one_year_payment_options():
    offers = [
        ('0.0550', 'MATURITY', 'P12M', 'at_maturity'),
        ('0.0537', 'PERIODIC', 'P1M', 'monthly'),
        ('0.0539', 'PERIODIC', 'P3M', 'quarterly'),
        ('0.0543', 'PERIODIC', 'P6M', 'semi_annually'),
    ]
    for rate, application, frequency, expected in offers:
        item = {"rate": rate, "depositRateType": "FIXED", "additionalValue": "P12M",
                "applicationType": application, "applicationFrequency": frequency}
        flat = {"term": "P12M", "product_name": "Macquarie Term Deposit", "product_category": "TERM_DEPOSITS"}
        result = ribbon_columns_for_bank_rate_row("TD", "deposit", flat, item)
        assert result["interest_payment"] == expected
        assert expected.upper() in result["taxonomy_path"].split(".")
