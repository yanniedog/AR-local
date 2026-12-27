# AR-local — Australian rates data producer and dashboard

Compare Australian home loan, savings, and term-deposit rates on a Pi-hosted web
dashboard. This repository owns CDR ingest, data integrity, payload publication,
and the local dashboard.

Agent workflow (Git/PR/bots/Pi verify — aligned with AustralianRates, no Cloudflare):
**`WORKFLOW.md`** and **`AGENTS.md`**.

If the PR is behind `main`, update the branch and review the new head first.
From that checkout, run `npm run pr:gates:check -- --pr <n>`. Once it passes,
run `npm run pr:merge -- --pr <n> --no-sync` to squash the verified head.
The required `bot-feedback-gate` checks applicable
product CI and substantive review feedback. Reviewer presence is advisory.
See the [merge policy](.github/MERGE_POLICY.md) for repository settings.

Future agents should also start with **`docs/UNIVERSAL_ROADMAP.md`**. It
captures the Pi/LAN/SSD portability model, the banking-only scope, and the
AustralianRates dashboard parity contract.

Before any Pi ingest, payload, database, backup, canary, deployment, or rollback
operation, read **`docs/PI_INGEST_PAYLOAD_RECOVERY_RUNBOOK.md` in full**, then
read **`docs/PI_INGEST_PAYLOAD_RECOVERY_HANDOFF.md` in full** and resume only
from its last chronological entry. The runbook controls mandatory stop,
evidence, and rollback gates; the append-only handoff ledger records current
phase, accepted evidence, and the exact next action.

## Installable app

The Expo app, APK builds, updater, and app releases are owned by
**[yanniedog/AR-app](https://github.com/yanniedog/AR-app)**. Install the current
Android build from the **[AR-app install release](https://github.com/yanniedog/AR-app/releases/tag/app-apk-latest)**
or review the **[AR-app setup and release instructions](https://github.com/yanniedog/AR-app#readme)**.

AR-local publishes production data payloads via **`app_payload.py`** to this
repository's **`app-payload-latest`** rolling release and immutable
**`app-payload-<date>`** history releases. See **`docs/MOBILE_APP.md`** for the
cross-repository contract and **`docs/HANDOFF.md`** for producer operations.

> **Picking up recovery work (any LLM/agent)?** Read the controlled runbook and
> **`docs/PI_INGEST_PAYLOAD_RECOVERY_HANDOFF.md`** before the general
> **`docs/HANDOFF.md`**. The recovery handoff is the authoritative resume ledger;
> the general handoff explains the broader Pi→GitHub producer flow.

## Easiest Start

Double-click:

```text
START_HERE.cmd
```

Or from a terminal (Windows, Linux, Raspberry Pi):

```powershell
python .\start_here.py
```

The launcher detects the host (Windows PC vs Raspberry Pi vs other Linux) and
shows a short header. Menu:

```text
1. Run/update today's rate data
2. Force rerun today's rate data
3. Rebuild Excel/JSON/SQLite for latest run
4. Open dashboard
5. Install or adjust daily schedule (20:00 UTC)
6. Check GitHub / git: developer update, or protected Pi update status
7. Show database summary
8. Boot daily update service (systemd user): enable / disable / status  [Linux/Pi when systemd is available]
0. Exit
```

On Raspberry Pi and other non-Windows or unidentified hosts (including any
checkout under `/srv/ar-local`), menu option 6 is **status only**. The
launcher deliberately does not infer safety from an unavailable device-tree model.
It shows this checkout's exact commit, the
current main commit from a direct, unauthenticated GitHub HTTPS API read,
and the guarded deployment steps. The isolated network worker has a 15-second
process timeout; unavailable evidence is reported as UNKNOWN.
It never fetches objects, pulls, restarts services, or approves deployment.
The same view is available without the menu:

```text
python start_here.py --action pi-update-status
```

Exit 0 means commit IDs match, 1 means they differ, and 2 means the comparison
is unavailable. This compares only the checkout running the launcher; running
it on a laptop does **not** measure the Pi. Even matching IDs do not establish
working-tree integrity, running-service revision, recovery, or canary acceptance.
To update production, follow [quality admission](docs/PI_QUALITY_ADMISSION.md)
then the existing [protected deployment workflow](https://github.com/yanniedog/AR-local/actions/workflows/pi-deploy-on-main.yml)
and [CI access runbook](docs/CI_PI_ACCESS.md). No generic pull or service restart
replaces that process. Ordinary Windows developer checkouts retain the normal
fast-forward-only pull on verified fixed local drives; ambiguous Git routing,
non-Windows hosts and redirected drives remain status-only. Git mutations are
bound to the verified checkout and Git metadata directories, pinned during the
operation. This is not a sandbox against privileged changes inside those directories.

On the operator laptop, sign into the repository owner's normal github.com
GitHub CLI (`gh auth login`), then use one read-only preparation command:

```text
npm run pi:update:plan
```

It verifies the owner login, checks current GitHub main and exhaustively reads
the four existing approval identifiers. Environment-token and alternate
gh-config sessions are deliberately not used. If an exact-main approval packet
is present, it checks all four workflows sharing the guarded deployment
concurrency group (including both backfills) and validates the immutable canary
receipt, then prepares the workflow's dry-run command without manual hash entry.
Missing, conflicting, stale or unverified evidence produces one next action
(exit 2), with a safe diagnostic category for read errors. The default output
also lists the missing/conflicting approval identifier names or the active guarded
workflow run IDs, when applicable, so no second command is needed. It never
prints approval values in those HOLD states. Machine-readable output is available
with `python ar_local_pi_update_plan.py --json`.

This command never contacts the Pi, dispatches or deploys anything. A prepared
packet is not deployment acceptance: installed/root-plan validity and expiry
must still be verified by the existing protected process, and even a subsequent
dry run requires its existing authorization. Do not start a second operation
while a guarded operation is active; a pending run can be replaced by a later
dispatch. Retain the exact run ID from any separately authorized dispatch;
never blindly repeat it or infer it from a commit alone. Reuse only eligible
evidence under [CDR quality audit reuse](docs/CDR_QUALITY_AUDIT_REUSE.md).

Schedule option 5: on Windows it registers a Task Scheduler job with a **UTC
calendar trigger** at **20:00 UTC** (DST-stable via XML). On Linux/Pi it installs a **user**
crontab block with `CRON_TZ=UTC` and `20:00` daily, running `cdr_daily.py`
with the shared worker count from `ar_local_launcher_constants.py`.

`START_HERE.cmd` only falls back to `py -3` when `python` is missing (**errorlevel
9009**), not when `start_here.py` exits with an error.

Boot option 8: installs a **systemd user** oneshot unit that runs `cdr_daily.py`
on boot. The daily run is skipped for the current local day if `.daily-state/<date>.done.json`
already exists (same rule as a normal daily run). User units run at boot only if
lingering is enabled for your account, e.g. `loginctl enable-linger $USER` on
the Pi.

Non-interactive shortcuts (same as before):

```powershell
.\START_HERE.ps1 -Action daily
python .\start_here.py --action dashboard
```

The first full run can take a while because it fetches product detail JSON from
every discovered provider. Later runs resume and skip completed detail files.

Database summary (menu 7) uses `runs/<latest>/_exports/local-cdr.sqlite` by
default; override with env `AR_LOCAL_DB` if needed. `PRAGMA quick_check` is **skipped**
by default (large DBs); set `AR_LOCAL_DB_QUICK_CHECK=1` or `DB_QUICK_CHECK=1` to run it.

## Raspberry Pi 5 deployment

The Pi runtime is designed to keep high-churn build writes off the microSD card.
On Raspberry Pi, `cdr_daily.py` automatically stages raw fetches and export
building under `/dev/shm/ar-local-<uid>`, then copies only the completed
`_exports` tree into the configured data root. Completed generated artifacts are
not pruned.

The Pi deployment is self-contained under one portable root:

- portable root: `/srv/ar-local`
- app repo: `/srv/ar-local/AR-local`
- AustralianRates shell assets repo: `/srv/ar-local/australianrates`
- durable data: `/srv/ar-local/data`
- durable runs and SQLite exports: `/srv/ar-local/data/runs/<date>/_exports`
- daily state: `/srv/ar-local/data/state`

`/srv/ar-local` can be a normal microSD directory during initial setup, then
later be replaced by a USB SSD or Pi 5 SSD HAT mount. The service paths stay the
same, so copying the whole `/srv/ar-local` tree to the SSD and mounting the SSD
at `/srv/ar-local` keeps the app, site assets, runs, state, and database files
together without reconfiguration.

The app reads `AR_LOCAL_PORTABLE_ROOT` and `AR_LOCAL_DATA_ROOT`. If
`AR_LOCAL_DATA_ROOT` is not set on Raspberry Pi, durable data defaults to
`/srv/ar-local/data`.

Install system packages and systemd units from any bootstrap checkout:

```sh
git clone https://github.com/yanniedog/AR-local.git /tmp/AR-local-bootstrap
cd /tmp/AR-local-bootstrap
sh deploy/pi/install-pi-systemd.sh /srv/ar-local
```

The installer clones or updates the runtime repos inside `/srv/ar-local`; the
bootstrap checkout is not used by the installed services.

To use a different portable root or explicit repo/data paths:

```sh
sh deploy/pi/install-pi-systemd.sh /mnt/ar-local-ssd
sh deploy/pi/install-pi-systemd.sh /mnt/ar-local-ssd /mnt/ar-local-ssd/AR-local /mnt/ar-local-ssd/australianrates /mnt/ar-local-ssd/data
```

The installer renders the systemd units for the current Linux user, repo path,
adjacent AustralianRates checkout, portable root, and data root before
installing them under `/etc/systemd/system`. It also installs and enables
Avahi with mDNS host name `ar`, so the dashboard is available as
`http://ar.local/` on LANs that pass mDNS (nginx port 80). Keep the Pi IP stable with a
router DHCP reservation or equivalent static-IP setup.

The Pi daily timer (`deploy/pi/ar-local-daily.timer`) runs the banking rate update at
**20:00 UTC** each day via `pi_daily_sync.py --banks-only`. The service exits
non-zero when the banking export has zero rates, so systemd records a failed
unit instead of treating an empty export as success.

`deploy/pi/ar-local-daily-watchdog.timer` runs every 15 minutes and checks
whether the most recent scheduled daily update has produced a valid banking
export. If the 20:00 UTC run is missing after a 30-minute grace period and the
daily service is not already active, it runs the same `pi_daily_sync.py
--banks-only` path directly as the Pi app user.

When sudo is not available for installing root units, install the catch-up
watchdog as the lingering Pi user with:

```sh
sh deploy/pi/install-user-daily-watchdog.sh /srv/ar-local/AR-local
```

```sh
python3 pi_daily_sync.py --banks-only
```

Use `python3 pi_daily_sync.py --banks-only --force` for a one-off same-day
banking rerun after the daily marker exists. A marker is ignored when it records
zero rates or the on-disk `latest.json` manifest is empty. `--exports latest` skips run folders whose dashboard manifest has
`banks_counts.rates == 0`, so a same-day empty export cannot hide an older valid
run.

SSD migration later:

```sh
sudo systemctl stop ar-local-dashboard.service ar-local-daily.timer
sudo rsync -aHAX --numeric-ids /srv/ar-local/ /mnt/new-ssd/
sudo mount /dev/disk/by-uuid/<ssd-uuid> /srv/ar-local
sudo systemctl start ar-local-daily.timer
sudo systemctl start ar-local-dashboard.service
```

Add the SSD mount to `/etc/fstab` after confirming the UUID and filesystem.
Because the deployed unit paths point at `/srv/ar-local`, no service rewrite is
needed when the SSD replaces the microSD directory.

After the first successful rate export, the dashboard can run continuously on the
LAN:

```sh
sudo systemctl start ar-local-dashboard.service
sudo bash deploy/pi/install-pi-dashboard-proxy.sh /srv/ar-local/AR-local
npm run verify:pi
curl -fsS http://ar-local-pi5/api/latest
curl -fsS http://ar.local/api/latest
```

**Acceptance smoke** (Tailscale Pi nginx :80): **`http://ar-local-pi5/`** — or
`npm run verify:pi` / `npm run verify:local -- --base-url=http://ar-local-pi5/`.
Direct backend: **`http://ar-local-pi5:8808/`**. Local loopback only when running
**`cdr_dashboard_server.py`** on your dev machine.

The dashboard service serves the newest completed export with:

```sh
python3 cdr_dashboard_server.py --exports latest --runs /srv/ar-local/data/runs --host 0.0.0.0 --port 8808 --site-root /srv/ar-local/australianrates/site --preload
```

## One-Click Shortcuts

Double-click these when you know what you want:

```text
run_daily.cmd       fetch rate data, then build exports
open_dashboard.cmd  open the latest local dashboard
rebuild_exports.cmd rebuild exports from the latest run without fetching
```

The dashboard opens in your browser with the same public AustralianRates shell:
dark/light mode, Mortgage, Savings, and Term Deposits tabs; clear
banking section cards; selected-section lender logos; the familiar hero metrics;
the chart workspace; export links; and the same compact drill-down hierarchy
tree used by the AustralianRates report ribbon. If the usual port is busy, the
launcher automatically uses the next free localhost port.

## Outputs

Outputs are written to:

```text
runs\<date>\_exports\
```

Files:

- `banks-<date>.json`
- `banks-<date>.xlsx`
- `local-cdr.sqlite`
- `dashboard-cache\`

Generated JSON strips source links, URI/URL fields, and URLs embedded in text while
retaining rates, fees, constraints, eligibility, features, and clean banking detail JSON.

## Command Line

From this folder:

```powershell
python .\cdr_daily.py --workers 8
python .\cdr_daily.py --force --workers 8
python .\cdr_outputs.py .\runs\2026-05-06
python .\cdr_dashboard_server.py --exports .\runs\2026-05-06\_exports
```

Install the daily scheduled task (local clock time; for 20:00 UTC on Windows,
prefer menu option 5 in `start_here.py`). The script uses `python` when on PATH,
otherwise the Windows `py -3` launcher (same as `start_here.py`).

```powershell
.\install_daily_task.ps1 -At "20:00" -ExtraArgs "--workers 8"
```
