# Ready history compiler

## Calendar and identity compatibility candidate (2026-12-16)

Copied from AR-app #826 at commit `19ce9e96e35c29d12e383a093dbce79ddea033ee`.
Compiler SHA-256 is `e93ea8cc988985a2edf3c1167d6b8034eb1c04a7b336daf0caeb23aceea1791e`.
The v1 tier contract is shared with the Python auditor and the native reader.
The retained fixture must reproduce exactly with only the compiler receipt changed.
Production activation requires the compatible reader and protected release evidence.
The earlier candidate entries below describe historical pins.

### Eligibility and unsupported scope

The current core and original evidence retain conflicting balance evidence.
Only balance scopes reconstructable from the two scalar endpoints can
participate in v1 historical tiers. An unrepresentable row is excluded from
the historical catalogue and exact moves for that date, with exact alerts
disabled. The gap remains until an extended reader can preserve nested
balance semantics. The archived source and original observation remain intact.

Mortgage history keeps explicit LVR endpoints in the source catalogue when
they differ from the label. The ready projection translates those endpoints
to the existing interval syntax before the signed compiler groups cohorts.
An invalid interval blocks preparation. Equivalent labels can collapse into
one cohort only after source validation. Prices retain their multiplicity
across overlapping spans. Conflicting evidence on the same date stops
preparation. A conditional deposit ribbon stays conditional when an explicit
rate structure disagrees. The input catalogue is unchanged.

### Protected Android readback and catalogue replay

[Build 600](https://github.com/yanniedog/AR-app/actions/runs/49787703094)
published Android 1.0.544 from `3409b7df9cc731af2b84db8e93ef5ce57a5c9319`.
The compiler, compiler manifest and v1 identity contract match those source
bytes. Both [universal](https://github.com/yanniedog/AR-app/releases/tag/app-v1.0.544)
and [ARM](https://github.com/yanniedog/AR-app/releases/tag/app-arm-v1.0.544)
APKs passed digest and signature verification. The embedded Android bundle
SHA-256 was `14d9ce80a8734ed7dd11249847e368f40fbf4a77f4b998c23744dab0f472c5d6`
on both channels. Each contained one current and one legacy `ee91ff24` pin.

Recompiling the published catalogues for 12 December r1, 15 December r1 and
16 December r2 yielded exactly the same output as the preceding Android
compiler `67485b6c` except for the compiler digest. The older published
`ee91ff24` assets have two fewer mortgage cohorts per edition. The retained
product histories, source dates and the per-provider daily price multiplicities
agree across those outputs. Savings and TD cohorts also match. Preserve the
pinned original editions and their classification differences. These checks
do not grant a deployment or qualify an altered financial observation.

## Expanded-source compatibility candidate (2026-11-14)

The current pair is copied byte-for-byte from AR-app PR486, reviewed source
commit `8d41bd9aa7122c26908a696a86265d3a8451e5fb`, compiler SHA-256
`ee91ff248a3afc6b6e99cbe45f588ee621a210a01efdea1f5c197a52e6233ab3`.
The compiler changes only the original-source provenance size ceiling to 512 MiB,
matching the bounded producer reader; history/cohort semantics remain unchanged.
The paired app also accepts a finite 1 MiB compact startup core and size-aware
30–180 second download deadlines. Global download/inflation limits are unchanged.
The app explicitly retains the
previous `c6d1ff...` compiler as compatible while the producer rolls forward.
Regenerating the retained real fixture changes only its compiler receipt.

This is a source candidate: release qualification, exact copied-byte comparison,
supervised expanded payload/app validation and deployment are separate gates.
Do not publish expanded history until the compatible app is released and verified.
The older entries below remain historical evidence, not the current compiler pin.

## Current proposed producer artifact (2026-10-31)

The compiler and manifest in this checkout are exact Git blobs from AR-app
release `app-v1.0.256`, source commit
`0f217f0a573dd072c019bef93b26f3b71d038d7d`. The compiler SHA-256 is
`c6d1ff733a579a5fef1d17105922aee20bf73d96e66adc60aaa637ff2c1cec9b`.
Use this pair for regeneration and candidate validation; the older pins below
are historical records, not alternative current artifacts.

The released app's unchanged validator accepts output from this compiler.
Independent compilation of the verified October 31 catalogue matches the
released app's TypeScript compiler exactly, with source dates, products and
cohorts preserved. This establishes local compatibility, not Pi commissioning:
the producer change is not deployed, a corrected public revision has not been
published, and device acceptance has not been established by these tests.
Complete controlled deployment and publication acceptance before treating this
producer artifact as commissioned. See `docs/PACKED_BANK_HISTORY.md`.

## Artifact regeneration and validation

`compiler.cjs` is a generated standalone artifact from the reviewed AR-app
TypeScript source, including its exact access and feature classifiers. It is
intentionally retained as one executable bundle rather than manually splitting
generated code; authored code remains in AR-app. Node.js 24 or newer is required.
The compiler does not access the network, credentials or production storage.

Regenerate from the matching AR-app checkout after deterministic `mobile/`
dependency installation:

```sh
cd mobile
node scripts/export-history-ready-compiler.cjs
node scripts/export-history-ready-compiler.cjs --check
```

Copy both `mobile/contracts/history-ready/compiler.cjs` and
`compiler-manifest.json` here without changing bytes. The manifest records source
and exporter hashes. The producer checks the artifact SHA before each invocation;
the CLI stamps that SHA into the compiled result. Both repositories preserve
literal artifact bytes across Windows and Linux checkout.

The default CLI reads a raw validated historical catalogue on stdin and writes
ready cohorts/products to stdout. `--validate` checks ready input against the
same bounds and exact compiler SHA, returning `{"valid":true}` only on success.
Inputs, outputs and runtime are bounded by the Python integration. Failures defer
publication. The consumer must support this reviewed compiler pin before adopting
a new producer artifact. Do not regenerate it as an incidental deployment step.

`tests/fixtures/history-ready-real.json` is reproduced from retained real CDR
observations by the producer tests and also exercises authenticated service
readback. The app additionally checks exhaustive profile parity and native
processing performance. Neither a compiler hash nor tests prove publication.

Bundled third-party code retains the licenses in this directory.

## Historical LVR interval candidate (2026-10-15)

The October 15 LVR interval change exported compiler SHA-256
`7d717bdf3a86289876a1c5dee238df1d0e79df0634feaa0a499b2199246ab5d7`
from the matching AR-app source. Its producer and consumer copies were identical;
its retained-real fixture was regenerated from unchanged source observations.
This was a reviewed-code compatibility candidate, not a commissioned APK.
The consumer was AR-app PR #400; this compiler was exported from source commit
`cbf88fbc8cca5c3e1fb3f71c1b85780a9e1228b5`.
It integrated the redesigned consumer from AR-app main at that time and superseded
the uncommissioned `19ab1892...` candidate in AR-local PR #932; the retained-real
output changed only its compiler receipt, preserving its source observations
and prepared semantics. It also included the reviewed app corrections for
choosing the narrowest interval and filtering calculated LVR per rate without
saved-profile fallback outside published bounds. A candidate pin is not evidence
of publication.
At that time, publication required the matching app consumer to be separately
released and verified. The October 12 evidence below did not commission that
October 15 candidate. Neither historical record commissions the proposed
October 31 producer. See `docs/LVR_INTERVAL_CONTRACT.md`.

## Historical commissioned consumer evidence (2026-10-12)

This section preserves the October 12 record; it does not describe the artifact
currently in this checkout or commission the proposed October 31 producer.
The producer artifact at that time was copied byte-for-byte from AR-app's reviewed compiler
with SHA-256 `5f27f0b70b89efe7adf76d0d93a97b2c779e1953ff870efd018c14961fa17a6e`.
Both recorded commissioned app sources carried those compiler and manifest bytes:

| Consumer | AR-app source commit |
| --- | --- |
| Universal Android | `e2e375368bf5963eb6619748f806b41689c3d176` |
| ARM Android | `4fd25f679539db50a99623bb7558d0d4e95b64a9` |

The corresponding shipped Android bundles were independently read back with
SHA-256 `8a22721a42e9d797419b096082691bb509c235e2f05a24bde436285087ac6e1a`
(universal) and `f79b6ce4c554f271afaef3af620fca335465d57c34d323557c3b4a211c27fa53`
(ARM). Each contains the new compiler pin once and the previous pin zero times.
Bundle hashes identify this readback; they do not establish device acceptance.

This compiler includes the ordinary-employment eligibility correction from
[AR-app #360](https://github.com/yanniedog/AR-app/pull/360), commit
`a112964183b6bfccf2e16ff0b09812dbeaf03400`. The previous `fbd65b58...` pin has
different classification semantics and is not an accepted equivalent. The
retained-real fixture is regenerated from the unchanged source observations;
for those observations, only its compiler receipt changes.

Consumers enforce an exact compiler pin. Older apps with the previous pin
reject the new optional prepared asset and retain their bundled/retained
fallback; they do not gain fresh prepared history from it. The legacy raw
catalogue and optional packed catalogue remain available to consumers that
support those formats. Core data remains independently usable. A later compiler
update requires a matching reviewed consumer and a new compatibility check;
changing this producer artifact alone is insufficient.

The independent consumer-pin regression in `tests/test_app_payload_history_ready.py`
must advance with that reviewed contract. Run the exporter `--check` in a
checkout with its own deterministic dependency installation: a dependency
junction into another checkout changes generated module paths even when all
dependency bytes match.
