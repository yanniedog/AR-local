# Pi publication retry

The daily capture remains at 01:00 Australia/Hobart. The observer stays read-only.
The optional retry timer runs on the Pi and uses the daily publisher's existing
environment. It needs no inbound SSH session or additional release credentials.

The service checks the rolling manifest and dates index in a bounded child.
Today's eligible source takes priority. It also checks pending work for
already indexed dates, including alias confirmation and an interrupted v2
outlook. An active cooldown preserves that source while other eligible
dates can progress. The standing cutoff is 29 October 2026. Each invocation
attempts at most one source. The selected export must pass the same ledger, marker, contract
and source checks as ordinary publication. There is no collection, relabelling,
manual waiver or replacement of the selected generation.

## Failure handling

* The observer only reports status. The 1,100-second daily repair service
  declines a full publication before spending its retry reservation.
* The publisher authenticates the selected archive, assets, original controls
  and index before reusing a revision. It rechecks the index at the end.
  Additional pricing, terms, executable or evidence inputs require a build.
  Identical encrypted aliases and valid receipts stay in place.
* Check the logged decoded history size against 4,194,304 bytes and the
  projected free asset slots before the next release. GitHub allows
  [1,000 assets per release](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases).
  Alias uploads stop before adding files if inventory is unavailable or the
  batch will exceed that limit. Preserve all earlier assets. Any migration
  must separately prove preservation and compatibility with shipped clients.
* The v1 process gets 1,800 seconds. Macro refresh gets 180 seconds and the
  v2 worker gets 720 seconds. On 15 December the two recovery jobs ran for
  37m07s and 37m42s. The second v2 selector appeared 466 seconds after its
  manifest timestamp. The earlier 35-minute service would have cut both short.
* A failed or interrupted v2 operation leaves its observation pending. A
  matching child exit and a confirmed receipt for the same attempt are both
  required. A historical date behind a newer rolling release has no new
  outlook to publish. A missing handoff is a hold, never an exemption.
* Inspect the dated settlement, retry state and pending pointer together.
  A verified v1 with a held sidecar remains public. Never clear a marker,
  reset cooldowns, change encryption or recapture in order to settle a date.

## Commissioning

Use the controlled Pi deployment and recovery procedure for the approved
revision. Rendering does not install or activate the units. Use the daily
service's actual checkout, data, portable, home, user and group values when
running `pi_payload_archive_units.py --publication-retry` with its required
path and identity arguments and a new review output directory. Do not combine
this with the archive-only `--since` option.

Before activation, verify the rendered pair with `systemd-analyze verify`.
Check the installed shared queue recognises the service, the service runs
as the daily user, and its publication configuration is available. Do not
extract or transfer the publisher key. Follow the deployment runbook to admit
one service invocation under queue supervision before enabling the timer.
Keep the GitHub backfill restricted to its dedicated identity.
Require terminal natural and manual ingest units and idle backup units,
including Drive and daily archive, before selection and again before launch.
The installed archive-only renderer remains available with `--since`.

## Acceptance and rollback

- Inspect the actual queue claim, execution outcome and timer next firing.
  Confirm that an eligible stale date is served from the original capture.
- Verify the dated manifest, selected revision, public ciphertext receipt,
  app-delivery manifest and dates index. Confirm the app fetches the new core
  and its hash agrees with the manifest. Record any remaining provider gaps.
- Check the Pi dashboard, run the repository's Pi acceptance checks and verify
  the next natural ingest and backup independently.
- If acceptance fails, stop the timer through the controlled deployment path.
  Let an active service finish or use the supervised stop procedure. Keep the
  original capture, pending intentions, retry clocks and release evidence.

The timer checks at 03:50 then at 20 and 50 minutes past each hour from 04:20
through 23:20 Hobart time. No missed ticks are replayed on boot. A 50-minute
execution limit plus 45 seconds for cleanup fits before the 00:30 cutoff.
Actual upload attempts remain subject to the shared per-source cooldown.
Unavailable controls, missing captures and publisher failures require follow-up.
