"""Deposit amount boundaries must survive export and core projection."""
from decimal import Decimal

import pytest

from app_payload_tier_identity import project_core_rate, tier_signature
from cdr_ribbon_normalize import ribbon_columns_for_bank_rate_row


def bounds(section, *tiers):
    return ribbon_columns_for_bank_rate_row(section, "deposit", {}, {"tiers": list(tiers)})


@pytest.mark.parametrize("section", ["Savings", "TD"])
@pytest.mark.parametrize("minimum,method", [
    # 17 Dec 2026, AMP Cash Manager rate 4 and ING Savings Booster rate 2.
    ("5000000.01", "WHOLE_BALANCE"),
    ("2000000.01", "PER_TIER"),
])
def test_maximum_is_not_rounded_to_the_next_dollar(section, minimum, method):
    tier = dict(unitOfMeasure="DOLLAR", rateApplicationMethod=method,
                minimumValue=minimum, maximumValue="999999999999.99")
    row = bounds(section, tier)
    assert row["balance_max"] == tier["maximumValue"]
    assert row["balance_min"] == minimum
    core = project_core_rate(row, section)
    assert Decimal(core["balance_max"]) == Decimal(tier["maximumValue"])
    assert tier_signature(core) != tier_signature({**core, "balance_max": "1000000000000"})


@pytest.mark.parametrize("lower,upper,expected", [
    (0, "", ("0", "")),
    ("00100.00", "1.00000000000000000001", ("100", "1.00000000000000000001")),
    (1e-10, "1e+12", ("0.0000000001", "1000000000000")),
    (False, "NaN", ("", "")),
    ("-Infinity", "1e999999999", ("", "")),
    ("1e-999999999", " ", ("", "")),
])
def test_export_preserves_zero_fraction_and_unknown_as_distinct(lower, upper, expected):
    row = bounds("Savings", dict(unitOfMeasure="AMOUNT", minimumValue=lower, maximumValue=upper))
    assert (row["balance_min"], row["balance_max"]) == expected


def test_scalar_columns_still_come_from_one_applicable_tier():
    row = bounds("TD", {"unitOfMeasure": "MONTH", "minimumValue": 1},
                 {"minimumValue": "0.00"}, {"maximumValue": "100"})
    assert (row["balance_min"], row["balance_max"]) == ("0", "")
