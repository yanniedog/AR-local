"""Durable, deduplicated Pi incident delivery. Never publish provider output."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
import urllib.error
import urllib.parse
import urllib.request

MAX_BYTES = 2 * 1024 * 1024
# Bump when body wording/layout changes, even if canonical titles do not.
BODY_PRESENTATION_VERSION = 1


def utc() -> str:
    return datetime.now(timezone.utc).isoformat()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class DeliveryError(RuntimeError):
    """Contains only a fixed local failure category, never a response body."""


class GitHub:
    def __init__(self, repository: str, token: str):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise DeliveryError("INVALID_GITHUB_REPOSITORY")
        if not token or "\n" in token or "\r" in token:
            raise DeliveryError("GITHUB_TOKEN_MISSING_OR_INVALID")
        self.repository, self.token = repository, token
        self.deadline = time.monotonic() + 60
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(self, method: str, suffix: str, value=None):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise DeliveryError("GITHUB_DELIVERY_DEADLINE")
        # A separate short-lived process bounds DNS, headers and trickled bodies,
        # not only a socket's individual reads. Credentials travel through stdin.
        payload = {"repository": self.repository, "token": self.token,
                   "method": method, "suffix": suffix, "value": value}
        environment = {k: v for k, v in os.environ.items() if k not in {"GH_TOKEN", "GITHUB_TOKEN"}}
        try:
            completed = subprocess.run(
                [sys.executable, "-I", "-B", str(Path(__file__).absolute()), "--http-worker"],
                input=json.dumps(payload).encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=min(10, remaining), env=environment,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if completed.returncode or len(completed.stdout) > MAX_BYTES * 2:
                raise DeliveryError("GITHUB_WORKER_FAILED")
            result = json.loads(completed.stdout)
            if result.get("error"):
                category = result["error"]
                if not re.fullmatch(r"GITHUB_[A-Z0-9_]{1,80}", category):
                    category = "GITHUB_WORKER_FAILED"
                raise DeliveryError(category)
            return result["value"]
        except subprocess.TimeoutExpired:
            raise DeliveryError("GITHUB_REQUEST_TIMEOUT") from None
        except (OSError, ValueError, KeyError):
            raise DeliveryError("GITHUB_WORKER_FAILED") from None

    def _request_once(self, method, suffix, value=None):
        headers = {"Authorization": "Bearer " + self.token,
                   "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "AR-local-Pi-alerts"}
        data = json.dumps(value).encode() if value is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            f"https://api.github.com/repos/{self.repository}/{suffix}",
            data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=10) as response:
                raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise DeliveryError("GITHUB_RESPONSE_TOO_LARGE")
            return json.loads(raw)
        except urllib.error.HTTPError as error:
            raise DeliveryError("GITHUB_HTTP_" + str(error.code)) from None
        except (OSError, ValueError, urllib.error.URLError):
            raise DeliveryError("GITHUB_UNAVAILABLE_OR_INVALID_RESPONSE") from None

    def find(self, marker: str, number=None):
        if number is not None:
            row = self.request("GET", f"issues/{int(number)}")
            if marker not in str(row.get("body", "")) or "pull_request" in row:
                raise DeliveryError("GITHUB_ISSUE_IDENTITY_CHANGED")
            return row
        # Enumerate issues directly: search indexing can lag an ambiguous POST.
        # Never create if pagination cannot conclusively exclude an existing issue.
        for page in range(1, 21):
            rows = self.request("GET", f"issues?state=all&per_page=100&page={page}")
            if not isinstance(rows, list):
                raise DeliveryError("GITHUB_INVALID_ISSUE_LIST")
            found = [r for r in rows if "pull_request" not in r and marker in str(r.get("body", ""))]
            if found:
                return found[0]
            if len(rows) < 100:
                return None
        raise DeliveryError("GITHUB_ISSUE_ENUMERATION_LIMIT")


@contextlib.contextmanager
def lock(path: Path, *, wait: bool = True):
    with path.open("a+b") as stream:
        if os.name == "posix":
            import fcntl
            flags = fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB)
            fcntl.flock(stream, flags)
        else:
            import msvcrt
            if stream.tell() == 0:
                stream.write(b"0"); stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            if os.name == "posix":
                fcntl.flock(stream, fcntl.LOCK_UN)
            else:
                stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def _reminder_due(row: dict, seconds: int | None) -> bool:
    """An active incident can have at most one outstanding reminder."""
    if seconds is None or row["revision"] != row["delivered_revision"]:
        return False
    try:
        delivered = datetime.fromisoformat(row["delivered_at"])
        return (datetime.fromisoformat(utc()) - delivered).total_seconds() >= seconds
    except (KeyError, TypeError, ValueError, OverflowError):
        # Old or malformed receipts cannot prove a recent delivery. Refresh
        # the same issue once and wait for acknowledgement of that revision.
        return True


class AlertStore:
    def __init__(self, root: Path, repository="yanniedog/AR-local"):
        if not root.is_absolute() or root.resolve() != root or root.is_symlink():
            raise ValueError("unsafe alert spool")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root, self.repository = root, repository
        self.path = root / "incidents.json"

    def read(self):
        if not self.path.exists():
            return {"schema": 1, "incidents": {}}
        if self.path.is_symlink() or self.path.stat().st_size > MAX_BYTES:
            raise ValueError("unsafe alert state")
        value = json.loads(self.path.read_text(encoding="utf-8"))
        if value.get("schema") != 1 or not isinstance(value.get("incidents"), dict):
            raise ValueError("invalid alert state")
        return value

    def write(self, value):
        raw = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
        if len(raw) > MAX_BYTES:
            raise ValueError("alert state size limit")
        fd, temporary = tempfile.mkstemp(prefix=".alerts-", dir=self.root)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw); stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            if os.name == "posix":
                directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                try: os.fsync(directory)
                finally: os.close(directory)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def observe(self, key: str, title: str, category: str, *, healthy: bool,
                recovery_started_at: datetime | None = None, record_failure: bool = False,
                observation_at: datetime | None = None, reminder_seconds: int | None = None):
        if reminder_seconds is not None and (type(reminder_seconds) is not int or reminder_seconds <= 0):
            raise ValueError("expected a positive reminder interval")
        if not re.fullmatch(r"[a-z0-9:-]{1,100}", key):
            raise ValueError("invalid incident key")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,80}", category):
            raise ValueError("invalid incident category")
        if len(title) > 160 or any(c in title for c in "\r\n"):
            raise ValueError("invalid incident title")
        if observation_at is not None and observation_at.tzinfo is None:
            raise ValueError("observation_at must be timezone-aware")
        with lock(self.root / "state.lock"):
            state = self.read(); rows = state["incidents"]; row = rows.get(key)
            obs_iso = None
            if observation_at is not None:
                obs_iso = observation_at.astimezone(timezone.utc).isoformat()
                # Reject an older sample under the lock so a late stale miss
                # cannot reopen after a newer healthy observation committed.
                try:
                    prior = datetime.fromisoformat(row["last_observation_at"])
                    if prior.tzinfo is not None and observation_at <= prior:
                        return
                except (KeyError, TypeError, ValueError):
                    pass
            if row is None and healthy:
                if observation_at is None:
                    return
                # Healthy watermark: fence later stale misses without GitHub delivery.
                digest = hashlib.sha256((self.repository + ":" + key).encode()).hexdigest()
                rows[key] = {
                    "marker": f"<!-- ar-local-pi-incident:{digest} -->",
                    "first_seen": utc(), "revision": 0, "delivered_revision": 0,
                    "active": False, "title": title, "category": category,
                    "changed_at": utc(), "recovered_at": utc(),
                    "last_observation_at": obs_iso,
                }
                self.write(state)
                return
            if row is not None and healthy and recovery_started_at is not None:
                # Compare while holding the state lock: an older successful
                # invocation cannot clear a failure recorded after it started.
                try:
                    failed = datetime.fromisoformat(row["last_failure_at"])
                    if (failed.tzinfo is None or recovery_started_at.tzinfo is None
                            or recovery_started_at <= failed):
                        return
                except (KeyError, TypeError, ValueError):
                    return
            if row is None:
                digest = hashlib.sha256((self.repository + ":" + key).encode()).hexdigest()
                row = rows[key] = {"marker": f"<!-- ar-local-pi-incident:{digest} -->",
                                  "first_seen": utc(), "revision": 0, "delivered_revision": 0}
            changed = row.get("active") != (not healthy) or (not healthy and row.get("category") != category)
            if not changed:
                presentation_changed = row.get("revision", 0) > 0 and row.get("title") != title
                remind = not healthy and _reminder_due(row, reminder_seconds)
                if presentation_changed or remind:
                    # Publish once, preserving the incident and its last transition.
                    row.update(title=title, revision=row["revision"] + 1,
                               body_presentation_version=BODY_PRESENTATION_VERSION)
                if not healthy and (record_failure or remind):
                    # Recording an observation alone never queues a delivery.
                    row["last_failure_at"] = utc()
                    if obs_iso is not None:
                        row["last_observation_at"] = obs_iso
                if presentation_changed or remind or (not healthy and record_failure):
                    self.write(state)
                # Healthy re-observe: keep existing last_observation_at fence; no rewrite.
                return
            row.update(title=title, active=not healthy, changed_at=utc(), revision=row["revision"] + 1,
                       body_presentation_version=BODY_PRESENTATION_VERSION)
            if healthy:
                row["recovered_at"] = utc()
            else:
                row.update(category=category, last_failure_at=utc())
            if obs_iso is not None:
                row["last_observation_at"] = obs_iso
            # Commit before trying GitHub, including recovery before first delivery.
            self.write(state)

    def refresh_presentations(self, titles: dict[str, str]) -> None:
        """Queue wording updates for explicit existing incidents, never health observations."""
        for key, title in titles.items():
            if (not re.fullmatch(r"[a-z0-9:-]{1,100}", key) or len(title) > 160
                    or any(c in title for c in "\r\n")):
                raise ValueError("invalid incident presentation")
        with lock(self.root / "state.lock"):
            state = self.read()
            changed = False
            for key, title in titles.items():
                row = state["incidents"].get(key)
                if row is None or type(row.get("revision")) is not int or row["revision"] <= 0:
                    continue  # Do not create incidents or publish healthy watermarks.
                if (row.get("title") == title
                        and row.get("body_presentation_version") == BODY_PRESENTATION_VERSION):
                    continue
                if (row["revision"] == row.get("delivered_revision")
                        or row.get("presentation_only_revision") == row["revision"]):
                    # Do not turn a wording refresh into a remote state change.
                    # An already pending health transition keeps normal delivery.
                    row["presentation_only_revision"] = row["revision"] + 1
                row.update(title=title, body_presentation_version=BODY_PRESENTATION_VERSION,
                           revision=row["revision"] + 1)
                changed = True
            if changed:
                self.write(state)

    @staticmethod
    def body(row):
        scope = {
            "INGEST_PARTIAL": "Capture finalized with incomplete provider coverage; this is not a missed ingest.",
            "INGEST_SERVICE_FAILED": "An ingest service failure event was recorded. This does not identify which capture, export or publication stage failed, or establish whether capture finalized.",
            "INGEST_MISSING": "No verifiable finalized capture was found for the expected date. This does not establish whether capture never started or remained unfinalized; publication is checked separately.",
            "INGEST_INVALID": "Finalized-capture metadata could not be validated. Capture completeness is unverified; this does not prove capture never ran or identify a publication failure.",
            "INGEST_MONITOR_FAILED": "The ingest monitor check failed. The capture outcome is unverified; this does not prove capture was missed or failed.",
            "INGEST_UNVERIFIED_METADATA_LIMIT": "Capture metadata exceeded the check's bounded verification budget. Capture completeness is unverified, not established as missing or failed.",
            "INGEST_RUNTIME_EXCEEDED": "An observed ingest/check service exceeded the runtime threshold. This does not establish a finalized capture or publication outcome.",
            "INGEST_WATCHDOG_FAILED": "A watchdog/check service failure was recorded. Its underlying capture and publication results are unverified by this event; it does not by itself prove the ingest failed or never ran.",
            "SCHEDULED_INGEST_NOT_STARTED": "The scheduled-start detector could not establish a start for this due date; capture completeness and publication are checked separately.",
            "CATALOGUE_DROP_SLO": "Catalogue product counts or unexplained drops vs T-1 breached the ingest SLO. A current publication edition does not clear this; known withdrawn IDs from the withdrawn-ID ledger are excluded.",
            "CAPACITY_PRESSURE": "Pi free space or estimated runway crossed the capacity monitor warning/critical thresholds. Daily ingest remains enabled; retained CDR evidence must not be deleted.",
            "DEPLOY_WATCHDOG_SSH": "Hosted deploy watchdog could not authenticate as ar-local-ci. Commission docs/CI_PI_ACCESS.md; do not treat as checkout drift alone.",
            "DEPLOY_WATCHDOG_VERIFY": "Hosted deploy watchdog verify failed for a reason other than restricted SSH transport.",
        }.get(row["category"], "")
        return "\n".join([
            row["marker"], "", "Automatically reported by the AR-local Pi.", "",
            "State: " + ("**Needs attention**" if row["active"] else "**Recovered**"),
            "Category: `" + row["category"] + "`",
            *(["Evidence scope: " + scope] if scope else []),
            "First observed (UTC): " + row["first_seen"],
            "Latest failure (UTC): " + row["last_failure_at"],
            "Last transition (UTC): " + row["changed_at"],
            "Last recovery (UTC): " + row.get("recovered_at", "not observed"), "",
            "This issue tracks one condition; continued failures update the same issue.",
            "Provider responses, journal output and credentials are deliberately excluded.",
            "Drive access checks do not certify a completed backup or restore.",
        ])

    def flush(self, client: GitHub):
        try:
            with lock(self.root / "delivery.lock", wait=False):
                return self._flush(client)
        except BlockingIOError:
            return {"result": "DELIVERY_ALREADY_RUNNING", "pending": True}

    def _flush(self, client):
        with lock(self.root / "state.lock"):
            pending = [(key, dict(row)) for key, row in self.read()["incidents"].items()
                       if row["revision"] != row["delivered_revision"]]
        delivered, outcomes = [], []
        for key, row in pending:
            try:
                number = self._publish(client, row)
            except DeliveryError as error:
                category = str(error)
                if not re.fullmatch(r"GITHUB_[A-Z0-9_]{1,80}", category):
                    category = "GITHUB_WORKER_FAILED"
                outcomes.append({"incident": key, "result": "QUEUED", "category": category})
                # Keep this transition pending. Other incidents use the same
                # client/deadline; an error never grants a fresh network budget.
                continue
            with lock(self.root / "state.lock"):
                state = self.read(); current = state["incidents"][key]
                current.update(issue_number=number, delivered_revision=row["revision"], delivered_at=utc())
                self.write(state)
            delivered.append(number)
            outcomes.append({"incident": key, "result": "DELIVERED", "issue": number})
        failures = [row for row in outcomes if row["result"] == "QUEUED"]
        result = {"result": "QUEUED" if failures else "DELIVERED", "issues": delivered, "outcomes": outcomes}
        if failures:
            result["category"] = failures[0]["category"]
        return result

    def _publish(self, client, row):
        issue = client.find(row["marker"], row.get("issue_number"))
        value = {"title": row["title"], "body": self.body(row)}
        presentation_only = row.get("presentation_only_revision") == row["revision"]
        if presentation_only and issue is None:
            raise DeliveryError("GITHUB_PRESENTATION_TARGET_MISSING")
        created = issue is None
        if issue is None:
            issue = client.request("POST", "issues", value)
        number = issue.get("number")
        if not isinstance(number, int) or number <= 0:
            raise DeliveryError("GITHUB_INVALID_CREATED_ISSUE")
        if not created or not row["active"]:
            client.request("PATCH", f"issues/{number}",
                           value if presentation_only else
                           {**value, "state": "open" if row["active"] else "closed"})
        return number


def configured_store() -> AlertStore:
    return AlertStore(Path(os.environ.get("AR_LOCAL_ALERT_SPOOL", "/var/lib/ar-local-alerts")),
                      os.environ.get("AR_LOCAL_ALERT_REPOSITORY", "yanniedog/AR-local"))


def deliver(store: AlertStore):
    try:
        client = GitHub(store.repository, os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN", ""))
        return store.flush(client)
    except (DeliveryError, OSError, ValueError) as error:
        category = str(error) if isinstance(error, DeliveryError) else "LOCAL_DELIVERY_STATE_ERROR"
        return {"result": "QUEUED", "category": category}


if __name__ == "__main__":
    try:
        if sys.argv[1:] != ["--http-worker"]:
            raise DeliveryError("GITHUB_WORKER_ARGUMENTS")
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise DeliveryError("GITHUB_WORKER_INPUT_LIMIT")
        args = json.loads(raw)
        client = GitHub(args["repository"], args["token"])
        output = {"value": client._request_once(args["method"], args["suffix"], args.get("value"))}
    except DeliveryError as error:
        output = {"error": str(error)}
    except Exception:
        output = {"error": "GITHUB_WORKER_FAILED"}
    print(json.dumps(output), flush=True)
