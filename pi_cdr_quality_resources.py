"""Bounded Linux cgroup RSS supervision when a Pi lacks memory/PSI controllers.

This is sampled containment, not a replacement claim for kernel memory.max.
Only an isolated, undelegated systemd quality unit may invoke the supervisor.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from pi_cdr_quality_telemetry import MEMORY_FIELDS, VM_FIELDS, counter_context, reclaim_delta, utc_now, zone_snapshot

GIB = 1024**3
SCHEMA = "ar-local-quality-resources-v2"
PRESSURE_SCHEMA = "ar-local-quality-resources-v6"
UNIT = re.compile(r"(?:ar-local-quality-(?:canary|resource-test)-[a-z0-9]+|ar-local-terms-worker|ar-local-live-capture-[0-9a-f]{12}|ar-local-product-evidence-[0-9a-f]{32})\.service")


# Quality canary: the workload's own swap is recorded as a non-negative peak, not
# a stop (owner decision 2026-11-07/08; runs 42317086211 and 42392238731).
# Other supervised workloads keep zero workload swap.


@dataclass(frozen=True)
class Limits:
    workload_bytes: int = 3 * GIB
    reserve_bytes: int = 2 * GIB
    margin_bytes: int = GIB // 2
    address_space_bytes: int = 3 * GIB
    sample_seconds: float = 0.1
    max_sample_gap_seconds: float = 2.0
    runtime_seconds: float = 5400.0
    cold_swap_in_bytes: int = 16 * 1024**2

    canary_minutes: int = 90

    def validate(self) -> None:
        if (not 0 < self.margin_bytes < self.workload_bytes <= 3 * GIB
                or self.reserve_bytes < 2 * GIB or not 0 < self.address_space_bytes <= 3 * GIB
                or not 0.01 <= self.sample_seconds <= 0.1 or not 0.2 <= self.max_sample_gap_seconds <= 2
                or self.canary_minutes not in (90, 150) or not 0 < self.runtime_seconds <= self.canary_minutes * 60
                or type(self.cold_swap_in_bytes) is not int or not 0 <= self.cold_swap_in_bytes <= 16 * 1024**2):
            raise ValueError("resource limits exceed the reviewed maximum or weaken the host reserve")


def numeric_fields(path: Path, *, text: str | None = None) -> dict[str, int]:
    result = {}
    for line in (path.read_text() if text is None else text).splitlines():
        fields = line.replace(":", "").split()
        if len(fields) >= 2 and fields[1].isdigit():
            result[fields[0]] = int(fields[1]) * (1024 if len(fields) > 2 and fields[2] == "kB" else 1)
    return result


def swap_counters(path: Path, *, text: str | None = None) -> dict[str, int]:
    values = {}
    for line in (path.read_text() if text is None else text).splitlines():
        row = line.split()
        if row and row[0] in {"pswpin", "pswpout"}:
            if len(row) != 2 or not row[1].isdigit() or row[0] in values:
                raise ValueError("malformed or duplicate host swap counter")
            values[row[0]] = int(row[1])
    if set(values) != {"pswpin", "pswpout"}:
        raise ValueError("host swap counters are unavailable")
    return values


def host_sample(proc: Path = Path("/proc"), *, page_size_bytes: int | None = None, pressure=False) -> dict:
    memory_text, vm_text = (proc / "meminfo").read_text(), (proc / "vmstat").read_text()
    memory = numeric_fields(proc / "meminfo", text=memory_text)
    vm = swap_counters(proc / "vmstat", text=vm_text)
    page_size = os.sysconf("SC_PAGE_SIZE") if page_size_bytes is None else page_size_bytes
    pressure_path = proc / "pressure/memory"
    psi = None
    if pressure_path.exists():
        rows = pressure_path.read_text().splitlines()
        psi = float(dict(item.split("=") for item in rows[0].split()[1:])["avg10"])
    result = {"available_bytes": memory["MemAvailable"], "swap_in_pages": vm["pswpin"],
            "swap_out_pages": vm["pswpout"], "page_size_bytes": page_size, "psi_avg10": psi,
            "diagnostics": {"memory_bytes": counter_context(memory_text, MEMORY_FIELDS, kib=True),
                            "vmstat": counter_context(vm_text, VM_FIELDS)}}
    if pressure:
        from pi_cdr_quality_pressure import sample_pressure
        result["pressure"] = sample_pressure(proc, memory_text, vm_text)
    return result


def swap_progress(sample: dict, baseline: dict, previous: dict | None = None) -> dict:
    page_size = baseline.get("page_size_bytes")
    if type(page_size) is not int or not 1024 <= page_size <= 1024**2 or page_size & (page_size - 1):
        raise ValueError("invalid host page size")
    prior = previous if previous is not None else baseline
    for row in (baseline, prior, sample):
        if type(row.get("page_size_bytes")) is not int or row["page_size_bytes"] != page_size:
            raise ValueError("host page size changed or is unavailable")
        if any(type(row.get(key)) is not int or row[key] < 0 for key in ("swap_in_pages", "swap_out_pages")):
            raise ValueError("invalid or unavailable host swap counter")
    if any(sample[key] < prior[key] or prior[key] < baseline[key] for key in ("swap_in_pages", "swap_out_pages")):
        raise ValueError("host swap counter reset")
    return {"swap_in_bytes": (sample["swap_in_pages"] - baseline["swap_in_pages"]) * page_size,
            "swap_out_bytes": (sample["swap_out_pages"] - baseline["swap_out_pages"]) * page_size}


def host_violation(sample: dict, baseline: dict, limits: Limits, *, admission=False, previous=None,
                   _pressure_verified=False, record_host_swap_out=False) -> str | None:
    progress = swap_progress(sample, baseline, previous)
    needed = limits.reserve_bytes + limits.margin_bytes + (limits.workload_bytes if admission else 0)
    if sample["available_bytes"] < needed:
        return "host_reserve_headroom"
    # Quality canary (record_host_swap_out=True): host-wide swap-out is recorded,
    # not a stop (owner decision 2026-11-07). Linux pages idle anonymous memory
    # out with ample MemAvailable; MemoryMax, reserve headroom
    # and PSI still stop. Other callers (Drive backup, terms acquisition) keep
    # the strict swap-out and 16 MiB swap-in stops.
    if progress["swap_out_bytes"] and not (_pressure_verified or record_host_swap_out):
        return "host_swap_out_activity"
    # Quality canary: swap-in is recorded, not a stop (owner decision 2026-11-07).
    # With ample MemAvailable it is other processes paging their own memory back
    # in, not canary pressure; the canary's own swap is recorded too, and
    # reserve headroom, PSI and the allocation stops still apply.
    if progress["swap_in_bytes"] > limits.cold_swap_in_bytes and not record_host_swap_out:
        return "host_cold_swap_in_budget"
    if sample["psi_avg10"] is not None and sample["psi_avg10"] >= 10:
        return "host_memory_pressure"
    return None


def preflight(limits: Limits = Limits(), *, admission=False, pressure_context=None,
              record_host_swap_out=False) -> dict:
    limits.validate()
    if sys.platform != "linux" or not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        raise RuntimeError("Linux pidfd supervision is required")
    first = host_sample() if pressure_context is None else host_sample(pressure=True)
    if pressure_context is not None:
        pressure_context.observe(first)
    time.sleep(0.2)
    second = host_sample() if pressure_context is None else host_sample(pressure=True)
    if pressure_context is not None:
        pressure_context.observe(second)
    reason = host_violation(second, first, limits, admission=admission,
                            _pressure_verified=pressure_context is not None,
                            record_host_swap_out=record_host_swap_out)
    if reason:
        raise RuntimeError(f"resource preflight blocked: {reason}")
    # Keep the first counters so admission readback counts toward the same
    # operation-wide budget; retain the newer sample to detect any later reset.
    return {**first, "admission_sample": second}


def own_cgroup(proc: Path = Path("/proc"), root: Path = Path("/sys/fs/cgroup")) -> Path:
    rows = (proc / "self/cgroup").read_text().splitlines()
    names = [line[3:] for line in rows if line.startswith("0::")]
    if len(names) != 1 or not names[0].startswith("/system.slice/") or not UNIT.fullmatch(Path(names[0]).name):
        raise RuntimeError("resource supervision requires a dedicated systemd quality service")
    path = root / names[0].lstrip("/")
    if path.resolve() != path or not path.is_dir() or os.access(path / "cgroup.procs", os.W_OK):
        raise RuntimeError("quality cgroup must exist and be undelegated/read-only")
    if any(p.is_dir() for p in path.iterdir()):
        raise RuntimeError("nested cgroups are not permitted in this isolated workload")
    quota, period = (path / "cpu.max").read_text().split()
    if quota == "max" or int(quota) / int(period) > 2 or int((path / "pids.max").read_text()) > 256:
        raise RuntimeError("CPU or process cgroup bound is missing")
    weight = path / "io.weight"
    if not weight.exists():
        weight = path / "io.bfq.weight"
    if weight.read_text().strip() != "default 10":
        raise RuntimeError("I/O scheduling weight must remain 10")
    return path


def members(cgroup: Path) -> set[int]:
    return {int(value) for value in (cgroup / "cgroup.procs").read_text().split()}


def pidfd_exited(descriptor: int, wait_ms: int = 0) -> bool:
    poller = select.poll()
    poller.register(descriptor, select.POLLIN)
    events = poller.poll(wait_ms)
    if any(flags & (select.POLLERR | select.POLLNVAL) for _, flags in events):
        raise RuntimeError("process exit handle is not readable")
    return any(flags & (select.POLLIN | select.POLLHUP) for _, flags in events)


class MemoryAccountingError(RuntimeError):
    def __init__(self, pid: int, proc: Path, error: Exception):
        details = {"pid": pid, "error": type(error).__name__, "errno": getattr(error, "errno", None),
                   "state": "UNAVAILABLE"}
        try:
            # Do not record comm/cmdline: only state and the kernel identity time.
            fields = (proc / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
            details.update(state=fields[0], start_ticks=int(fields[19]))
        except (OSError, ValueError, IndexError) as diagnostic_error:
            details["stat_error"] = type(diagnostic_error).__name__
        self.details = details
        super().__init__("live workload process has no readable memory accounting: " + json.dumps(details, sort_keys=True))


def _retry_live_smaps(pid: int, proc: Path, descriptor: int, error: Exception,
                      retry_budget: list[float]) -> dict[str, int] | None:
    """Retry smaps_rollup on a live pidfd; return None if the pidfd exits meanwhile."""
    attempts = 4 if isinstance(error, ProcessLookupError) else 1
    last_error: Exception = error
    for attempt in range(attempts):
        if attempt:
            if retry_budget[0] < 0.005:
                break
            time.sleep(0.005)
            retry_budget[0] -= 0.005
        try:
            values = numeric_fields(proc / str(pid) / "smaps_rollup")
            try:
                if pidfd_exited(descriptor, 0):
                    return None
            except RuntimeError as exit_error:
                raise MemoryAccountingError(pid, proc, exit_error) from exit_error
            return {"Rss": values["Rss"], "Swap": values["Swap"]}
        except (FileNotFoundError, ProcessLookupError) as retry_error:
            last_error = retry_error
            if attempt + 1 < attempts and retry_budget[0] >= 0.005:
                try:
                    if pidfd_exited(descriptor, 0):
                        return None
                except RuntimeError as exit_error:
                    raise MemoryAccountingError(pid, proc, exit_error) from exit_error
        except (OSError, KeyError, ValueError) as retry_error:
            raise MemoryAccountingError(pid, proc, retry_error) from retry_error
    raise MemoryAccountingError(pid, proc, last_error) from last_error


def process_memory(pid: int, cgroup: Path, proc: Path, *, exit_deadline: float | None = None,
                   retry_budget: list[float] | None = None) -> dict | None:
    # cgroup.procs and smaps are not one atomic snapshot. In particular, mm
    # teardown can precede final exit/removal. Only kernel pidfd readiness proves
    # that identity has exited; State:Z or a second membership read alone cannot.
    if exit_deadline is None:
        exit_deadline = time.monotonic() + 0.250
    if retry_budget is None:
        retry_budget = [0.015]
    for _ in range(2):
        descriptor = None
        try:
            descriptor = os.pidfd_open(pid, 0)
            values = numeric_fields(proc / str(pid) / "smaps_rollup")
            # Preserve every measured byte, even if the task exits immediately
            # afterward. Exit cannot erase observed RSS or workload swap.
            return {"Rss": values["Rss"], "Swap": values["Swap"]}
        except (FileNotFoundError, ProcessLookupError) as error:
            # Large address-space teardown can outlast a 5ms scheduling slice.
            # All identities in one sample share the same 250ms exit deadline.
            # After it expires, poll without waiting: omission still requires
            # kernel exit proof; unreadable accounting on a live handle fails.
            wait_ms = max(0, min(250, int((exit_deadline - time.monotonic()) * 1000)))
            try:
                exited = descriptor is not None and pidfd_exited(descriptor, wait_ms)
            except RuntimeError as exit_error:
                # An unreadable exit handle still fails, with PID/state diagnostics.
                raise MemoryAccountingError(pid, proc, exit_error) from exit_error
            if descriptor is not None and not exited:
                # A live pidfd with transient ProcessLookupError/FileNotFoundError
                # can occur while execve swaps mm_struct; re-read smaps_rollup
                # and revalidate pidfd so PID reuse routes to reopen.
                retried = _retry_live_smaps(pid, proc, descriptor, error, retry_budget)
                if retried is not None:
                    return retried
        except (OSError, KeyError, ValueError) as error:
            raise MemoryAccountingError(pid, proc, error) from error
        finally:
            if descriptor is not None:
                os.close(descriptor)
        if pid not in members(cgroup):
            return None
        # The old identity is proven gone, but this number still occurs. Reopen
        # a new stable handle and account any recycled PID rather than omit it.
    raise MemoryAccountingError(pid, proc, RuntimeError("PID identity changed repeatedly during accounting"))


def aggregate(cgroup: Path, *, proc: Path = Path("/proc")) -> dict:
    rss = swap = count = 0
    exit_deadline = time.monotonic() + 0.250
    retry_budget = [0.050]
    for pid in members(cgroup):
        values = process_memory(pid, cgroup, proc, exit_deadline=exit_deadline, retry_budget=retry_budget)
        if values is not None:
            rss += values["Rss"]
            swap += values["Swap"]
            count += 1
    return {"rss_bytes": rss, "swap_bytes": swap, "processes": count}


def signal_members(cgroup: Path, selected_signal: int) -> None:
    for pid in members(cgroup) - {os.getpid()}:
        descriptor = None
        try:
            descriptor = os.pidfd_open(pid, 0)
            # Membership is rechecked after opening a stable process handle;
            # pidfd signaling cannot target a recycled numeric PID.
            if pid in members(cgroup):
                signal.pidfd_send_signal(descriptor, selected_signal)
        except ProcessLookupError:
            pass
        finally:
            if descriptor is not None:
                os.close(descriptor)


def terminate(cgroup: Path, child: subprocess.Popen | None) -> bool:
    signal_members(cgroup, signal.SIGTERM)
    deadline = time.monotonic() + 3
    while members(cgroup) - {os.getpid()} and time.monotonic() < deadline:
        if child:
            child.poll()
        signal_members(cgroup, signal.SIGKILL)
        time.sleep(0.05)
    if child:
        child.wait(timeout=1)
    return not (members(cgroup) - {os.getpid()})


def restrict_address_space(limit: int) -> None:
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    bound = min(limit, hard) if hard != resource.RLIM_INFINITY else limit
    resource.setrlimit(resource.RLIMIT_AS, (bound, bound))


class PriorityYield(RuntimeError):
    """Only the supervisor's owned workload yields; production is never signaled."""


def check_priority(guard: Callable[[], str | None] | None, receipt: dict) -> None:
    if guard is None:
        return
    receipt['priority_checks'] = receipt.get('priority_checks', 0) + 1
    try:
        reason = guard()
    except Exception:
        reason = 'operational_priority_unavailable'
    if reason:
        receipt['priority_reason'] = reason
        raise PriorityYield('operational_priority_yield')


def monitor(child: subprocess.Popen, cgroup: Path, limits: Limits, baseline: dict, receipt: dict,
            priority_guard: Callable[[], str | None] | None = None, pressure_context=None,
            *, record_host_swap_out: bool = False) -> None:
    started = previous = time.monotonic()
    previous_host = baseline.get("admission_sample", baseline)
    while True:
        check_priority(priority_guard, receipt)
        sample = aggregate(cgroup)
        host = host_sample() if pressure_context is None else host_sample(pressure=True)
        now = time.monotonic()
        gap = now - previous
        receipt.update(samples=receipt["samples"] + 1,
            peak_rss_bytes=max(receipt["peak_rss_bytes"], sample["rss_bytes"]),
            minimum_available_bytes=min(receipt["minimum_available_bytes"], host["available_bytes"]),
            peak_processes=max(receipt["peak_processes"], sample["processes"]),
            maximum_sample_gap_seconds=max(receipt["maximum_sample_gap_seconds"], gap), last_host_sample=host)
        progress = swap_progress(host, baseline, previous_host)
        receipt.update(cold_swap_in_bytes=progress["swap_in_bytes"],
            peak_workload_swap_bytes=max(receipt["peak_workload_swap_bytes"], sample["swap_bytes"]))
        reason = None
        if pressure_context is not None:
            try:
                pressure_context.observe(host)
            except (ValueError, OSError, KeyError, TypeError) as error:
                reason = f"pressure_evidence: {type(error).__name__}: {error}"
        if reason is None:
            reason = host_violation(host, baseline, limits, previous=previous_host,
                                    _pressure_verified=pressure_context is not None,
                                    record_host_swap_out=record_host_swap_out)
        if sample["rss_bytes"] >= limits.workload_bytes - limits.margin_bytes:
            reason = "aggregate_rss_early_stop"
        elif sample["swap_bytes"] > 0 and not record_host_swap_out:
            reason = "workload_swapped"
        elif gap > limits.max_sample_gap_seconds:
            reason = "supervision_sample_gap"
        elif now - started >= limits.runtime_seconds:
            reason = "workload_timeout"
        if reason:
            # Preserve the triggering sample before cleanup changes host state.
            # These diagnostics never relax or replace the reason above.
            receipt["failure_sample"] = {"reason": reason, "at_utc": utc_now(),
                "elapsed_seconds": now - started, "sample_number": receipt["samples"],
                "previous_host": previous_host, "host": host, "workload": sample,
                "reclaim_since_admission": reclaim_delta(host, baseline),
                "reclaim_since_previous": reclaim_delta(host, previous_host)}
            raise RuntimeError(reason)
        status = child.poll()
        if status is not None:
            receipt["workload_exit_code"] = status
            if status or members(cgroup) - {os.getpid()}:
                raise RuntimeError("workload_failed_or_left_descendants")
            return
        previous = now
        previous_host = host
        time.sleep(limits.sample_seconds)


def supervise(command: list[str], output: Path, limits: Limits, *,
              priority_guard: Callable[[], str | None] | None = None,
              pressure_binding_sha256: str | None = None,
              record_host_swap_out: bool = False) -> dict:
    limits.validate()
    if not command or not output.is_absolute() or output.resolve() != output or output.exists():
        raise ValueError("command and a new canonical absolute resource receipt path required")
    receipt = {"schema": SCHEMA, "result": "BLOCKED", "mode": "sampled_cgroup_rss",
        "limits": asdict(limits), "command": command, "samples": 0, "peak_rss_bytes": 0, "peak_processes": 0,
        "peak_workload_swap_bytes": 0, "cold_swap_in_bytes": 0,
        "maximum_sample_gap_seconds": 0, "workload_exit_code": None, "workload_started": False, "group_clean": False}
    child = cgroup = None
    owned = False
    saved_signals = {}
    pressure_context = None
    try:
        cgroup = own_cgroup()
        if limits.canary_minutes == 150 and not re.fullmatch(r"ar-local-quality-canary-[a-z0-9]+\.service", cgroup.name):
            raise ValueError("extended runtime requires a quality canary unit")
        if members(cgroup) != {os.getpid()}:
            raise RuntimeError("new workload cgroup already contains another process")
        owned = True
        if pressure_binding_sha256 is not None:
            from pi_cdr_quality_pressure_runtime import PressureContext
            receipt["schema"] = PRESSURE_SCHEMA
            pressure_context = PressureContext(output.parent / "pressure", pressure_binding_sha256,
                                                unit=cgroup.name, operation=output.parent)
        receipt["admission_zones"] = zone_snapshot(stage="before_resource_preflight")
        baseline = (preflight(limits, admission=True, record_host_swap_out=record_host_swap_out)
                    if pressure_context is None else
                    preflight(limits, admission=True, pressure_context=pressure_context,
                              record_host_swap_out=record_host_swap_out))
        receipt.update(cgroup=str(cgroup), baseline=baseline,
            minimum_available_bytes=min(baseline["available_bytes"], baseline["admission_sample"]["available_bytes"]),
            page_size_bytes=baseline["page_size_bytes"],
            psi_available=baseline["psi_avg10"] is not None,
            kernel_memory_limit_bytes=int((cgroup / "memory.max").read_text()) if (cgroup / "memory.max").exists() else None)
        def interrupted(_signum, _frame):
            raise RuntimeError("supervisor_interrupted")
        for signum in (signal.SIGTERM, signal.SIGINT):
            saved_signals[signum] = signal.signal(signum, interrupted)
        check_priority(priority_guard, receipt)
        child = subprocess.Popen(command, shell=False, start_new_session=True,
            preexec_fn=lambda: restrict_address_space(limits.address_space_bytes))
        receipt['workload_started'] = True
        if pressure_context is not None:
            monitor(child, cgroup, limits, baseline, receipt, priority_guard, pressure_context,
                    record_host_swap_out=record_host_swap_out)
        elif priority_guard is None:
            monitor(child, cgroup, limits, baseline, receipt, record_host_swap_out=record_host_swap_out)
        else:
            monitor(child, cgroup, limits, baseline, receipt, priority_guard,
                    record_host_swap_out=record_host_swap_out)
        receipt["result"] = "PASS"
    except Exception as error:
        receipt.update(result="FAIL" if child else "BLOCKED", reason=f"{type(error).__name__}: {error}")
        from pi_cdr_quality_pressure import PressureCaptureError
        if isinstance(error, PressureCaptureError):
            receipt["failed_pressure_capture"] = error.capture
        if isinstance(error, MemoryAccountingError):
            receipt["accounting_error"] = error.details
        if isinstance(error, PriorityYield):
            receipt['operational_outcome'] = 'PRIORITY_YIELD'
    finally:
        for signum, handler in saved_signals.items():
            signal.signal(signum, signal.SIG_IGN)
        if cgroup is not None and owned:
            try:
                receipt["group_clean"] = terminate(cgroup, child)
            except Exception as error:
                receipt.update(group_clean=False, cleanup_error=type(error).__name__)
        if not receipt["group_clean"]:
            receipt["result"] = "FAIL" if child else "BLOCKED"
        if child is not None and receipt["result"] != "PASS":
            # Cleanup always precedes optional reads. This is explicitly a later
            # snapshot, never a claim about exact zone watermarks at failure.
            receipt["post_cleanup_zones"] = zone_snapshot(stage="after_workload_cleanup")
        receipt["early_stop_overshoot_bytes"] = max(0, receipt["peak_rss_bytes"] - (limits.workload_bytes - limits.margin_bytes))
        if pressure_context is not None:
            try:
                receipt["pressure_evidence"] = pressure_context.receipt()
            except Exception as error:
                receipt.update(result="FAIL" if child else "BLOCKED", pressure_receipt_error=type(error).__name__)
        for signum, handler in saved_signals.items():
            signal.signal(signum, handler)
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x") as stream:
            json.dump(receipt, stream, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    return receipt


def require_receipt(receipt: dict, *, expected_operation=None, expected_commit=None,
                    expected_profile=None, expected_canary_minutes=90, record_host_swap_out: bool = False) -> None:
    if expected_profile is not None:
        if expected_profile not in ("legacy", "allocation-v1"):
            raise ValueError("unsupported expected pressure profile")
        expected_schema = PRESSURE_SCHEMA if expected_profile == "allocation-v1" else SCHEMA
        if receipt.get("schema") != expected_schema:
            raise ValueError("resource schema differs from expected pressure profile")
    if "failed_pressure_capture" in receipt:
        raise ValueError("failed pressure capture cannot be accepted")
    limits = Limits(**receipt["limits"])
    if limits.canary_minutes != expected_canary_minutes:
        raise ValueError("resource receipt differs from selected canary duration")
    if expected_canary_minutes == 150 and not re.fullmatch(
            r"ar-local-quality-canary-[a-z0-9]+\.service", Path(receipt.get("cgroup", "")).name):
        raise ValueError("extended receipt requires a quality canary unit")
    limits.validate()
    progress = swap_progress(receipt["last_host_sample"], receipt["baseline"], receipt["baseline"].get("admission_sample"))
    pressure_verified = False
    if receipt.get("schema") == PRESSURE_SCHEMA:
        from pi_cdr_quality_pressure_runtime import require_pressure_evidence
        require_pressure_evidence(receipt)
        binding = receipt["pressure_evidence"]["service"]["binding"]
        if (expected_operation is None or not re.fullmatch("[0-9a-f]{40}", expected_commit or "")
                or binding["operation"] != str(expected_operation) or binding["source_commit"] != expected_commit):
            raise ValueError("pressure receipt requires exact external operation and candidate binding")
        pressure_verified = True
    elif "pressure_evidence" in receipt:
        raise ValueError("pressure receipt cannot be relabelled as legacy")
    if (receipt.get("schema") not in {SCHEMA, PRESSURE_SCHEMA} or receipt.get("result") != "PASS"
            or receipt.get("mode") != "sampled_cgroup_rss" or receipt.get("group_clean") is not True
            or receipt.get("workload_exit_code") != 0 or receipt.get("samples", 0) < 1
            or receipt.get("peak_rss_bytes", 3 * GIB) >= limits.workload_bytes - limits.margin_bytes
            or receipt.get("minimum_available_bytes", 0) < limits.reserve_bytes + limits.margin_bytes
            or receipt.get("maximum_sample_gap_seconds", 3) > limits.max_sample_gap_seconds
            or any(type(receipt.get(key)) is not int for key in ("page_size_bytes", "cold_swap_in_bytes", "peak_workload_swap_bytes"))
            or receipt.get("page_size_bytes") != receipt["baseline"]["page_size_bytes"]
            or receipt.get("cold_swap_in_bytes") != progress["swap_in_bytes"]
            or receipt.get("peak_workload_swap_bytes") < 0
            or (receipt.get("peak_workload_swap_bytes") and not record_host_swap_out)
            or host_violation(receipt["last_host_sample"], receipt["baseline"], limits,
                              _pressure_verified=pressure_verified,
                              record_host_swap_out=record_host_swap_out)):
        raise ValueError("complete successful bounded-resource receipt required")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--canary-minutes", type=int, choices=(90, 150), default=90)
    parser.add_argument("--runtime-seconds", type=float, default=5400)
    parser.add_argument("--workload-mib", type=int, default=3072)
    parser.add_argument("--margin-mib", type=int, default=512)
    parser.add_argument("--address-space-mib", type=int, default=3072)
    parser.add_argument("--pressure-binding-sha256")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    result = supervise(command, args.output, Limits(workload_bytes=args.workload_mib * 1024**2,
        margin_bytes=args.margin_mib * 1024**2, address_space_bytes=args.address_space_mib * 1024**2,
        runtime_seconds=args.runtime_seconds, canary_minutes=args.canary_minutes), pressure_binding_sha256=args.pressure_binding_sha256,
        # This CLI is the quality-canary supervisor (pi_cdr_quality_activate).
        record_host_swap_out=True)
    print(json.dumps({"result": result["result"], "resource_receipt": str(args.output)}), flush=True)
    return 0 if result["result"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
