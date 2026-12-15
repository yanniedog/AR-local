# Pi publication retry

The daily capture remains at 01:00 Australia/Hobart. The observer stays read-only.
The optional retry timer runs on the Pi and uses the daily publisher's existing
environment. It needs no inbound SSH session or additional release credentials.

The service checks the rolling manifest and dates index in a bounded child.
A stale rolling date takes priority. When the feed is current it can recover an
indexed gap back to the standing publication cutoff. Each invocation attempts at
most one source. The selected export must pass the same ledger, marker, contract
and source checks as ordinary publication. There is no collection, relabelling,
manual waiver or replacement of the selected generation.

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
through 23:50 Hobart time. No missed ticks are replayed on boot. A 35-minute
execution limit plus 45 seconds for cleanup fits before the 00:30 cutoff.
Actual upload attempts remain subject to the shared per-source cooldown.
Unavailable controls, missing captures and publisher failures require follow-up.
