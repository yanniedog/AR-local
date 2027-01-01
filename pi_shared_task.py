"""Submit one supervised shared-host job on demand; never creates a timer."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import signal
import time
import re
import sys
import uuid

RUNTIME = Path('/usr/local/lib/shared-pi-queue/pi_shared_queue.py')

# Fixed owner-only qualification timing. No caller-adjustable total or grace.
OWNER_TOTAL_NS = 180_000_000_000
OWNER_START_NS = 14_000_000_000
OWNER_STOP_NS = 120_000_000_000
OWNER_SUCCESS_NS = 165_000_000_000
OWNER_CALL_NS = 10_500_000_000
# Reserve an extra dispatch margin before the +120s first stop boundary.
OWNER_PREPROOF_NS = OWNER_STOP_NS - 500_000_000


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument('--project', required=True)
    result.add_argument('--resource', action='append', default=[])
    result.add_argument('--mode', choices=('shared', 'exclusive'), default='exclusive')
    result.add_argument('--cpu-slots', type=int, default=1)
    result.add_argument('--max-runtime', type=int, default=1800)
    result.add_argument('--wait-timeout', type=int, default=14400)
    result.add_argument('--dry-run', action='store_true')
    result.add_argument('--owner-loader-canary', action='store_true', help='Use the fixed smaller Examlet owner-loader validation envelope')
    result.add_argument('command', nargs=argparse.REMAINDER)
    return result


def launch_spec(args, user: str, cwd: Path, unit: str, owner_origin_ns=None) -> list[str]:
    from pi_shared_queue_policy import admission, owner_canary_window
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    resources = args.resource or [args.project]
    job = {'id': unit, 'unit': unit, 'project': args.project, 'resources': resources,
           'mode': args.mode, 'cpu_slots': args.cpu_slots, 'sequence': 0,
           'ready_since': now.isoformat(), 'state': 'waiting',
           'max_duration_seconds': args.max_runtime}
    allowed, reason = admission(job, [job], now)
    # A valid job may be held by the time window, but malformed input may not
    # reach systemd even through diagnostic execution.
    if reason.startswith('invalid'):
        raise ValueError(reason)
    if args.project != 'ar-local' and args.cpu_slots != 1:
        raise ValueError('Other projects have a one-core maximum')
    if not 1 <= args.wait_timeout <= 86400:
        raise ValueError('Wait timeout must be between 1 and 86400 seconds')
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command or sum(len(part) for part in command) > 32768:
        raise ValueError('A bounded command is required after --')
    properties = {
        'User': user, 'WorkingDirectory': str(cwd), 'KillMode': 'control-group',
        'CPUQuota': f'{args.cpu_slots * 100}%',
        'CPUWeight': '500' if args.project == 'ar-local' else '25',
        'IOWeight': '500' if args.project == 'ar-local' else '20',
        'Nice': '0' if args.project == 'ar-local' else '10',
        'MemoryHigh': '1536M' if args.project == 'ar-local' else '768M',
        'MemoryMax': '2048M' if args.project == 'ar-local' else '1024M',
        'RuntimeMaxSec': str(args.max_runtime),
        'TimeoutStartSec': str(args.wait_timeout + 60), 'NotifyAccess': 'main',
        'TimeoutStopSec': '45s', 'TasksMax': '128',
        'SendSIGKILL': 'yes',
    }
    if args.owner_loader_canary:
        if (args.project != 'examlet' or set(resources) != {'host', 'ar-local', 'examlet'}
                or len(resources) != 3 or args.mode != 'exclusive' or args.cpu_slots != 1
                or args.max_runtime != 60 or args.wait_timeout != 1
                or type(owner_origin_ns) is not int
                or not 0 <= time.monotonic_ns() - owner_origin_ns <= OWNER_START_NS):
            raise ValueError('owner loader canary requires the exact bounded exclusive reservation')
        if not owner_canary_window(datetime.now(timezone.utc)):
            raise ValueError('owner loader canary overlaps Hobart ingest quiet interval')
        # Whole queue command and all its foreground descendants are covered by
        # these smaller resource ceilings, including the existing queue wrapper.
        # Reserve one ordinary CPU slot in admission, even though actual quota is 20%.
        properties.update(CPUQuota='20%', MemoryHigh='192M', MemoryMax='256M',
                          TasksMax='32')
    result = ['sudo', '-n', 'systemd-run', '--wait', '--pipe', '--collect',
              '--service-type=notify', '--expand-environment=no', '--unit=' + unit]
    result += ['--property=' + key + '=' + value for key, value in properties.items()]
    result += ['--setenv=PYTHONUNBUFFERED=1', '--setenv=HOME=' + str(Path.home()),
               '--', '/usr/bin/python3', str(RUNTIME), 'run', '--project', args.project,
               '--mode', args.mode, '--cpu-slots', str(args.cpu_slots),
               '--max-runtime', str(args.max_runtime), '--wait-timeout', str(args.wait_timeout)]
    for resource in resources:
        result += ['--resource', resource]
    if args.owner_loader_canary:
        result += ['--owner-loader-canary-origin-ns', str(owner_origin_ns)]
    return result + ['--'] + command


class LaunchCancellation:
    def __init__(self):
        self.signum = None

    def handle(self, signum, frame):
        if self.signum is None:
            self.signum = signum

    @property
    def exit_code(self):
        return 130 if self.signum == signal.SIGINT else 143


def unit_inactive(unit):
    from pi_shared_queue_store import Supervisor
    if not re.fullmatch(r'(?:ar-local-queue-task-|shared-pi-task-)[0-9a-f]{32}\.service', unit):
        raise ValueError('invalid submitted unit identity')
    supervisor = Supervisor()
    details = supervisor.show(unit)
    expected = '/system.slice/' + unit
    if (details.get('ActiveState') not in ('inactive', 'failed')
            or details.get('MainPID') != '0'
            or details.get('ControlGroup') not in ('', expected)):
        return False
    return supervisor.members(expected) == []


def control_unit(unit, operation):
    command = ['sudo', '-n', '/usr/bin/systemctl']
    if operation == 'stop':
        command += ['stop', '--no-block', unit]
    elif operation == 'kill':
        command += ['kill', '--kill-whom=all', '--signal=SIGKILL', unit]
    else:
        raise ValueError('unsupported submitted unit control')
    subprocess.run(command, text=True, capture_output=True, timeout=10, check=True)


def cancel_submission(unit, monitor, cancellation, timeout=90):
    """Stop the exact transient unit; the monitor alone does not own its job."""
    deadline, next_stop = time.monotonic() + timeout, 0.0
    while time.monotonic() < deadline:
        if time.monotonic() >= next_stop:
            try:
                control_unit(unit, 'stop')
            except (OSError, subprocess.SubprocessError):
                pass  # Creation may still be in flight; retry the same unit only.
            next_stop = time.monotonic() + 2
        try:
            if unit_inactive(unit) and monitor.poll() is not None:
                return cancellation.exit_code
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        time.sleep(.25)
    try:
        control_unit(unit, 'kill')
    except (OSError, subprocess.SubprocessError):
        pass
    # Give PID 1 and the wait monitor bounded time to report cgroup termination.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            if unit_inactive(unit) and monitor.poll() is not None:
                return cancellation.exit_code
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        time.sleep(.25)
    # This is only the local submission monitor, not the supervised job. Leave
    # queue/native ownership intact when whole-unit termination is uncertain.
    if monitor.poll() is None:
        try:
            monitor.kill()
        except OSError:
            pass
        try:
            monitor.wait(timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
    print('Shared task cancellation could not confirm whole-unit shutdown', file=sys.stderr)
    return 75


def owner_verified_inactive(unit, monitor, deadline_ns):
    # The existing systemctl observation has a 10s bound. Do not start it
    # unless the absolute budget still covers that call and its return.
    if monitor.poll() is None or deadline_ns - time.monotonic_ns() < OWNER_CALL_NS:
        return False
    try:
        return unit_inactive(unit) and time.monotonic_ns() <= deadline_ns
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def cancel_owner_submission(unit, monitor, cancellation, origin_ns):
    deadline_ns = origin_ns + OWNER_TOTAL_NS
    # Reserve one complete bounded control plus one final bounded proof. Move
    # escalation earlier so the proof reserve cannot postpone its due time.
    kill_at_ns = min(time.monotonic_ns() + 40_000_000_000, deadline_ns - 30_000_000_000)
    control_deadline_ns = deadline_ns - OWNER_CALL_NS
    next_control_ns = 0
    kill_attempted = False
    while deadline_ns - time.monotonic_ns() >= OWNER_CALL_NS:
        # Reserve the due kill opportunity as well as the final proof. A
        # preceding stop or proof may block for its complete nominal call bound.
        now_ns = time.monotonic_ns()
        if not kill_attempted and 0 < kill_at_ns - now_ns < OWNER_CALL_NS:
            time.sleep(min(.25, (kill_at_ns - now_ns) / 1e9))
            continue
        kill_due = now_ns >= kill_at_ns
        if ((now_ns >= next_control_ns or (kill_due and not kill_attempted))
                and control_deadline_ns - now_ns >= OWNER_CALL_NS):
            if kill_due:
                kill_attempted = True  # A scoped attempt, never termination proof.
            try:
                control_unit(unit, 'kill' if kill_due else 'stop')
            except (OSError, subprocess.SubprocessError):
                pass  # Same exact unit only; launch may have been in flight.
            next_control_ns = time.monotonic_ns() + 2_000_000_000
        now_ns = time.monotonic_ns()
        if (not kill_attempted and control_deadline_ns - now_ns >= OWNER_CALL_NS
                and kill_at_ns - now_ns < OWNER_CALL_NS):
            # Re-enter control selection; the stop may have consumed its margin.
            # A due kill bypasses the ordinary two-second retry spacing.
            continue
        if owner_verified_inactive(unit, monitor, deadline_ns):
            # Cleanup proof is useful even after +165s, but this route is
            # cancellation and can never yield a successful qualification.
            print('Owner loader cancelled: whole-unit shutdown confirmed (not qualification success)',
                  file=sys.stderr)
            return cancellation.exit_code if cancellation.signum is not None else 75
        time.sleep(min(.25, max(0, (deadline_ns - time.monotonic_ns()) / 1e9)))
    # A late-created wrapper independently denies foreground work. Killing the
    # local submit monitor is not a claim of unit termination or lease release.
    if monitor.poll() is None:
        try:
            monitor.kill()
        except OSError:
            pass
        remaining = (deadline_ns - time.monotonic_ns()) / 1e9
        if remaining > 0:
            try:
                monitor.wait(timeout=min(5, remaining))
            except (OSError, subprocess.SubprocessError):
                pass
    print('Owner loader absolute budget: whole-unit shutdown unconfirmed; HOLD', file=sys.stderr)
    return 75


def run_submission(command, unit, owner_origin_ns=None):
    cancellation = LaunchCancellation()
    previous = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    for signum in previous:
        signal.signal(signum, cancellation.handle)
    try:
        if cancellation.signum is not None:
            return cancellation.exit_code
        if owner_origin_ns is not None:
            from datetime import datetime, timezone
            from pi_shared_queue_policy import owner_canary_window
            if (not 0 <= time.monotonic_ns() - owner_origin_ns <= OWNER_START_NS
                    or not owner_canary_window(datetime.now(timezone.utc))):
                return 75
        # Isolate the monitor's terminal signals. Ctrl-C is handled here and
        # stops its service, including all command descendants, through PID 1.
        monitor = subprocess.Popen(command, start_new_session=True)
        while True:
            if owner_origin_ns is not None:
                if cancellation.signum is not None or time.monotonic_ns() >= owner_origin_ns + OWNER_STOP_NS:
                    return cancel_owner_submission(unit, monitor, cancellation, owner_origin_ns)
                result = monitor.poll()
                if result is not None:
                    # A 10s show plus nominal return/dispatch reserve must fit
                    # before first stop is due; never spend +120..+165 on a
                    # success pre-proof. Late/unconfirmed goes straight to stop.
                    preproof_ns = min(OWNER_PREPROOF_NS, OWNER_SUCCESS_NS)
                    if owner_verified_inactive(unit, monitor, owner_origin_ns + preproof_ns):
                        if cancellation.signum is not None:
                            return cancellation.exit_code
                        return result if result >= 0 else 128 - result
                    return cancel_owner_submission(unit, monitor, cancellation, owner_origin_ns)
            else:
                if cancellation.signum is not None:
                    return cancel_submission(unit, monitor, cancellation)
                result = monitor.poll()
                if result is not None:
                    return result if result >= 0 else 128 - result
            time.sleep(.1)
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def main(argv=None):
    args = parser().parse_args(argv)
    if sys.platform != 'linux' or os.geteuid() == 0:
        raise SystemExit('Submit as a normal Linux user; commands never run as root')
    owner_origin_ns = time.monotonic_ns() if args.owner_loader_canary else None
    import pwd
    user = pwd.getpwuid(os.geteuid()).pw_name
    prefix = 'ar-local-queue-task-' if args.project == 'ar-local' else 'shared-pi-task-'
    unit = prefix + uuid.uuid4().hex + '.service'
    try:
        command = (launch_spec(args, user, Path.cwd().resolve(), unit, owner_origin_ns)
                   if args.owner_loader_canary else launch_spec(args, user, Path.cwd().resolve(), unit))
    except ValueError as error:
        raise SystemExit(str(error)) from None
    if args.dry_run:
        print(json.dumps({'unit': unit, 'project': args.project,
                          'resources': args.resource or [args.project],
                          'cpu_slots': args.cpu_slots, 'max_runtime': args.max_runtime,
                          'wait_timeout': args.wait_timeout,
                          'command_sha256': hashlib.sha256(json.dumps(args.command).encode()).hexdigest(),
                          'scheduled_timer': False}))
        return 0
    if not RUNTIME.is_file():
        raise SystemExit('Shared queue runtime is not installed')
    return (run_submission(command, unit, owner_origin_ns)
            if args.owner_loader_canary else run_submission(command, unit))


if __name__ == '__main__':
    raise SystemExit(main())
