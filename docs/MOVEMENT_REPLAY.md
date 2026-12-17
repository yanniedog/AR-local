# Replay published rate movements

Use a private copy of the [verified release mirror](IMMUTABLE_HISTORY_CENSUS.md).
Include the selected cores and manifests for every date between each change
and the edition showing it. Obtain the index digest independently of the
mirror and preserve the expected movement counts with the review evidence.

For the 17 December 2026 index, the following command checks the four
regression editions. It makes no network requests or writes to the mirror.

```sh
python app_payload_movement_audit.py MIRROR \
  --index-sha256 3e888d9670fb041d0e591392177b26dd632754d338a528072ffff0b007b712cd \
  --edition 2026-12-12=4140 --edition 2026-12-15=3930 \
  --edition 2026-12-16=3949 --edition 2026-12-17=4007
```

The immutable selections for those dates were r1, r1, r2 and r1. The replay
also needs the intervening editions back to 12 October. A revised index or
corrective edition needs a fresh pin and reviewed counts. Use an explicit
zero to audit a present, empty movement table. Never infer a zero count from
a missing table.

The command verifies each claimed product and position in its own edition.
For every earlier day, it matches the financial fields from the
[version 1 identity contract](../contracts/rate-tier-identity-v1.json).
Positions can change. A missing product, duplicate identity, reused position,
ineligible tier or changed rate breaks the chain. Dates of the change must be
adjacent. The resulting price must persist through the edition date. The
comparison uses the producer's exact decimal-to-percentage wire conversion.

* Exit 0 means every requested claim matched. The JSON report includes the
  expected edition counts, matches, index digest and inspected file hashes.
* Exit 1 means at least one claim failed. The report identifies the first
  failure encountered walking back from each affected edition.
* Exit 2 means the replay could not complete, for example because a required
  observation was unavailable or a digest or input count differed. Discard
  incomplete output on any execution error.

A match covers **published v1 movements**. Independently validate original
bank response digests, observation dates and rate positions before approving
a correction. A count cannot establish that the publisher discovered every
possible change. Keep v2, dashboard and signed client checks separate.

Run `python -m pytest tests/test_movement_audit.py tests/test_app_payload_history_census.py tests/test_tier_identity_contract.py tests/test_app_payload_bank_rates.py -q`.
The fixture retains one Maitland Mutual Limited 24-month term deposit from
the 15–17 December selected cores and its actual 17 December change. Negative
controls alter isolated copies to exercise failures.
