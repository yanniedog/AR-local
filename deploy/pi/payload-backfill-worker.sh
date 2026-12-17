#!/bin/bash
# Root-owned fixed queue worker. Invoked as the service user, never as root.
set -efuo pipefail
guard=/usr/local/libexec/ar-local-payload/command
[ "$EUID" != 0 ] && [ "$(id -un)" = pi ] || exit 1
MODE="$1"; POLICY="$2"; SINCE="$3"; RUNNER="$4"; RUN="$5"; FROM="$6"; BUDGET="$7"; shift 7
REPO=/srv/ar-local/AR-local
U="$(systemctl show -p User --value ar-local-daily.service)"
G="$(systemctl show -p Group --value ar-local-daily.service)"
[ "$U" = pi ] && { [ -z "$G" ] || [ "$G" = pi ]; } || { echo "daily service user mismatch"; exit 1; }
props=(-p "User=$U" -p "WorkingDirectory=$REPO" -p Type=exec -p KillMode=control-group
       -p SendSIGKILL=yes -p Restart=no -p TimeoutStopSec=45 -p CPUQuota=200%)
[ -n "$G" ] && props+=(-p "Group=$G")
# Mirror the daily service environment (values contain no spaces).
for kv in $(systemctl show -p Environment --value ar-local-daily.service); do props+=(-p "Environment=$kv"); done
for f in /etc/ar-local/app-payload.env /etc/ar-local/drive-backup.env /etc/ar-local/day-archive.env; do
  props+=(-p "EnvironmentFile=-$f")
done
# Couple every child unit to this queue job: BindsTo stops it when the
# queue's own unit stops (budget expiry or cancellation), and the trap
# stops and verifies it before the claim is released.
QUNIT="$(sed -n 's#^0::.*/\([^/]*\.service\)$#\1#p' /proc/self/cgroup)"
[[ "$QUNIT" =~ ^ar-local-queue-task-[a-f0-9]{32}\.service$ ]] || { echo "queue unit unknown; refusing"; exit 1; }
props+=(-p "BindsTo=$QUNIT" -p "After=$QUNIT" -p MemoryHigh=1536M -p MemoryMax=2048M -p TasksMax=128)
seq=0; CHILD=""
stop_child() {
  [ -n "$CHILD" ] || return 0
  local state listed
  sudo -n systemctl stop "$CHILD" 2>/dev/null || true
  for _ in $(seq 1 30); do
    if state="$(systemctl show -p ActiveState --value "$CHILD" 2>/dev/null)"; then
      case "$state" in inactive|failed) CHILD=""; return 0 ;; esac
    else
      state=""
    fi
    # --collect can unload the child before show returns. Only a successful
    # all-state lookup of the exact unit can confirm an empty result.
    if [ -z "$state" ] &&
       listed="$(systemctl list-units --all --plain --no-legend --no-pager "$CHILD" 2>/dev/null)" &&
       [ -z "$listed" ]; then
      CHILD=""; return 0
    fi
    sleep 2
  done
  echo "child $CHILD did not stop"; return 1
}
trap 'stop_child; exit 143' TERM INT HUP
unit() {
  # A withdrawn approval or a changed production source invalidates
  # subsequent phases, including after a long-running ledger scan.
  "$guard" --check "$APPROVED_COMMIT" "$APPROVED_REQUEST" || exit 1
  # Keep a full invocation plus stop grace inside the queue claim.
  # Never burn a source reservation on a worker about to be killed.
  if (( SECONDS + $1 + 90 > BUDGET )); then
    echo "Insufficient remaining queue time for $2" >&2
    return 3
  fi
  seq=$((seq + 1)); CHILD="ar-local-payload-waiver-$RUN-$seq.service"
  sudo -n systemd-run --expand-environment=no --quiet --wait --pipe --collect \
    --unit="$CHILD" "${props[@]}" -p RuntimeMaxSec="$1" \
    /usr/bin/python3 -I -B -X pycache_prefix=/dev/null "$RUNNER" --repo "$REPO" --policy "$POLICY" "${@:2}" &
  local pid=$! rc=0
  wait "$pid" || rc=$?
  CHILD=""
  return "$rc"
}
# Report and per-date publication use the same capture selection, so a
# date the report recovered from the ledger is publishable too.
sel=(--ledger-fallback); for d in "$@"; do sel+=(--date "$d"); done
[ "$SINCE" = "-" ] || sel+=(--pending-since "$SINCE")
if [ "$MODE" = "inventory" ]; then unit 900 --inventory "${sel[@]}"; exit $?; fi
rc=0
passes=(explicit)
if [ "$SINCE" != "-" ] && [ "$MODE" = publish ]; then
  passes=(current history)
fi
for phase in "${passes[@]}"; do
  extra=()
  if [ "$phase" != explicit ]; then extra=(--daily-pass "$phase"); fi
  echo "Publication report: $phase"
  OUT="$(mktemp)"
  rrc=0
  unit 900 --report "${sel[@]}" "${extra[@]}" >"$OUT" 2>&1 || rrc=$?
  report="$(cat "$OUT")"; rm -f "$OUT"
  echo "$report"
  if [ "$MODE" != "publish" ] || [ "$rrc" -eq 3 ]; then exit "$rrc"; fi
  if [ "$rrc" -gt 1 ]; then exit "$rrc"; fi
  if [ "$rrc" -ne 0 ]; then rc="$rrc"; fi
  # Only a complete report may authorise a publish. Exit 1 can also
  # signal an exception. Require the report's explicit completion line.
  if ! grep -Fxq 'REPORT_COMPLETE' <<<"$report"; then
    echo "Incomplete $phase report, no publication from this pass"
    rc=1
    continue
  fi
  plan="$("$guard" --plan "$APPROVED_COMMIT" "$APPROVED_REQUEST" <<<"$report")"
  while read -r d decision digest; do
    [ -n "$d" ] || continue
    allow=(); [ "$decision" = "waivable" ] && allow=(--allow-digest "$d=$digest")
    unit 3000 --publish --ledger-fallback --date "$d" --expected-digest "$digest" "${allow[@]}" || {
      rc=$?; echo "publication for $d failed (rc=$rc)"
    }
  done <<<"$plan"
done
# The Pi can decrypt and reconcile the three public control documents.
# The hosted job separately verifies their ciphertext without the key.
unit 180 --verify-current --pending-since "$FROM" || rc=$?
exit "$rc"
