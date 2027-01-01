"""Opt-in selected-initial-observation offer source; narrow PERSTD proof only."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
import stat
from pathlib import Path, PurePosixPath
import re
import time
from urllib.parse import urlsplit, quote
from zoneinfo import ZoneInfo

from ar_local_pi_runtime import default_ram_root
from cdr_atomic import canonical_json_bytes
from cdr_domain.identity import provider_uid
from cdr_journal_evidence import _provider_directories
from cdr_observation_selection import load_pointer_observation
from cdr_raw_attempt_journal import RawAttemptJournal
from pi_cdr_quality_digest import _ancestors, _identity, _linked, read_digest

CUTOFF = "2027-01-03"
PROVIDER = "Arab Bank Australia Limited"
PID = "PERSTD"
NAME = "Fixed Term Deposit - Personal"
KEY = f"{PROVIDER}|{PID}|TERM_DEPOSITS|{NAME}"
SOURCE_SUFFIX = ("banks", "TD", PROVIDER, NAME, "PERSTD__6d9656e69e76", "product-detail.json")
MAX_BODY = 32 * 1024**2
MAX_METADATA = 64 * 1024**2
MAX_ENTRIES = 100000
TZ = ZoneInfo("Australia/Hobart")
_AUTHORITY = object()


class _OfferUnavailable(Exception):
    """A valid selected observation cannot prove this optional offer."""


def _optional(ok, reason):
    if not ok:
        raise _OfferUnavailable(reason)


def _need(ok, reason):
    if not ok:
        raise ValueError("selected offer source: " + reason)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(value):
    return _sha(canonical_json_bytes(value))


def _hex(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _need(key not in result, "duplicate JSON field")
        result[key] = value
    return result


def _decode(raw):
    value = json.loads(raw, object_pairs_hook=_unique)
    _need(isinstance(value, dict), "invalid object")
    return value


def _relative(value):
    _need(isinstance(value, str) and value and "\\" not in value and ":" not in value
          and all(part not in ("", ".", "..") for part in value.split("/")), "unsafe artifact path")
    part = PurePosixPath(value)
    _need(not part.is_absolute() and part.as_posix() == value, "noncanonical artifact path")
    return value


def _instant(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    _need(stamp.tzinfo is not None, "event timestamp has no timezone")
    return stamp


def _today():
    return datetime.now(TZ).date().isoformat()


def _budget(deadline, maximum=MAX_METADATA, *, optional=False):
    consumed = 0
    entries_seen = 0
    def check(*, size=0, reserve_bytes=0, entries=0):
        nonlocal consumed, entries_seen
        require = _optional if optional else _need
        require(time.monotonic() < deadline, "bounded verification deadline exceeded")
        require(consumed + max(size, reserve_bytes) <= maximum and
              entries_seen + entries <= MAX_ENTRIES * 4, "bounded verification read budget exceeded")
        consumed += size
        entries_seen += entries
    return check


class _InitialCaptureWindow:
    """Internal, single ordinary capture witness, not a CLI option."""
    def __init__(self, authority, state, day, pointer, pointer_digest):
        _need(authority is _AUTHORITY, "untrusted capture window")
        self.authority, self.state, self.day = authority, state, day
        self.prior_generation = pointer["generation_id"]
        self.prior_pointer_sha256 = pointer_digest.sha256
        self.started = datetime.now(timezone.utc)
        self.completed = None

    def complete(self):
        if self.completed is not None:
            return False
        self.completed = datetime.now(timezone.utc)
        return self.started <= self.completed and self.completed.astimezone(TZ).date().isoformat() == self.day


def prepare_initial_capture_offer(state, day):
    """Called before the actual ordinary daily child under the existing lock.

    If any evidence of a pre-existing same-day observation exists, do not
    enable the new route. Existing publishing/ordinary ingestion is untouched.
    """
    if day < CUTOFF or day != _today():
        return None
    state = Path(state).absolute()
    data = state.parent
    try:
        if state.resolve(strict=True) != state:
            return None
        deny = (state / f"{day}.done.json", state / "export-contracts-v2" / day,
                state / "ledger-v2/events" / day, data / "runs" / day / "_exports",
                data / "runs" / day / "banks", data / "runs-archive/.daily-raw-stage/runs" / day,
                default_ram_root() / "runs" / day, default_ram_root() / "exports" / day / "_exports")
        if any(path.exists() or path.is_symlink() for path in deny):
            return None
        prior_path = state / "observation-pointers-v2/latest-observation.json"
        if not prior_path.is_file() or prior_path.is_symlink():
            return None
        budget = _budget(time.monotonic() + 120)
        digest, raw = read_digest(prior_path, root=state, capture=True, max_bytes=65536, budget=budget)
        pointer = _decode(raw)
        if not isinstance(pointer.get("observation_date"), str) or pointer["observation_date"] >= day:
            return None
        prior = load_pointer_observation(state, pointer, budget=budget)
        digest.recheck(prior_path, state)
        if (prior["contract"]["generation_id"] != pointer.get("generation_id") or
                any(path.exists() or path.is_symlink() for path in deny)):
            return None
        return _InitialCaptureWindow(_AUTHORITY, state, day, pointer, digest)
    except (OSError, ValueError, KeyError, TypeError, TimeoutError):
        return None  # no proof, no new route, never a replacement for existing capture


def prepare_stock_daily_offer(state, day, args, manual):
    """Only the existing automatic ordinary initial child may carry a window."""
    if (manual or args.date or args.force or getattr(args, "resume_same_day", False)
            or getattr(args, "quality_recapture", False) or args.final_gap_generation):
        return None
    return prepare_initial_capture_offer(state, day)


def require_offer_source(context):
    _need(type(context) is _SelectedOfferSource and context.authority is _AUTHORITY,
          "untrusted selected offer context")
    return context


def admitted_selected_offer_source(state, exports, day, contract, *, capture_window=None, audited_binding=None):
    """Only trusted daily/canary callers after stock full source admission."""
    _need((capture_window is None) != (audited_binding is None), "exactly one admitted caller proof required")
    if day < CUTOFF or day != _today():
        return None
    state, exports = Path(state).absolute(), Path(exports).absolute()
    # This is deliberately not applicable to a selected historical/revision path.
    if exports != state.parent / "runs" / day / "_exports":
        return None
    _need(state.resolve(strict=True) == state and exports.resolve(strict=True) == exports,
          "selected root not canonical")
    path = state / "observation-pointers-v2/latest-observation.json"
    budget = _budget(time.monotonic() + 120)
    pointer_digest, pointer_bytes = read_digest(path, root=state, capture=True, max_bytes=65536, budget=budget)
    selected = load_pointer_observation(state, _decode(pointer_bytes), budget=budget)
    pointer_digest.recheck(path, state)
    _need(selected["contract"] == contract and selected["export_root"] == exports and
          contract["observation_date"] == day, "selected contract/source mismatch")
    event = selected["event"]
    if event.get("parent_generation_id") is not None or event.get("event_type") != "observation_finalized":
        return None
    _need(event["contract_digest"] == contract["contract_digest"], "ledger binding")
    finalized = _instant(event["finalized_at"])
    _need(finalized.astimezone(TZ).date().isoformat() == day, "finalization date differs")
    if capture_window is not None:
        if (type(capture_window) is not _InitialCaptureWindow or capture_window.authority is not _AUTHORITY or
                capture_window.state != state or capture_window.day != day or capture_window.completed is None or
                capture_window.prior_generation == contract["generation_id"] or
                capture_window.prior_pointer_sha256 == pointer_digest.sha256 or
                not capture_window.started <= finalized <= capture_window.completed):
            return None
    else:
        _need(isinstance(audited_binding, dict) and audited_binding.get("contract_bound") is True and
              _hex(audited_binding.get("artifact_set_sha256")) and
              type(audited_binding.get("files")) is int and audited_binding["files"] >= len(contract["artifacts"]) and
              type(audited_binding.get("bytes")) is int and audited_binding["bytes"] >= sum(row["bytes"] for row in contract["artifacts"]),
              "canary lacks verified full source binding")
    return _SelectedOfferSource(_AUTHORITY, state, exports, day, selected, pointer_digest,
                                capture_window=capture_window, finalized=finalized)


class _SelectedOfferSource:
    """One bounded metadata index; no journal writes, raw-stage opening or bank requests."""

    def __init__(self, authority, state, exports, day, selected, pointer_digest, *, capture_window, finalized):
        _need(authority is _AUTHORITY, "untrusted selected offer context")
        self.authority, self.capture_window, self.finalized = authority, capture_window, finalized
        self.state, self.exports, self.day = state, exports, day
        self.selected = selected
        self.pointer_digest = pointer_digest
        self.pointer_path = state / "observation-pointers-v2/latest-observation.json"
        self.inventory = {}
        for row in selected["contract"]["artifacts"]:
            name = _relative(row["path"])
            _need(name not in self.inventory and type(row["bytes"]) is int and row["bytes"] >= 0
                  and _hex(row["sha256"]), "invalid contract artifact")
            self.inventory[name] = row
        self.proofs = {}
        self.metadata_bytes = 0
        self.index_deadline = None
        self.indexed = False
        self.matches = []
        self.journal_base = None
        self.expected_files = None

    def _check(self, deadline):
        _need(deadline is not None and time.monotonic() < deadline, "bounded metadata/identity deadline exceeded")

    def recheck(self, exports=None, contract=None, day=None):
        # Rechecks have their own bounded scope; the full outer stock history,
        # packaging and canary runtime remain separately supervised.
        deadline = time.monotonic() + 120
        budget = _budget(deadline)
        self._check(deadline)
        _need((exports is None or Path(exports).absolute() == self.exports) and
              (contract is None or contract == self.selected["contract"]) and
              (day is None or day == self.day) and _today() == self.day,
              "offer context belongs to another observation")
        self.pointer_digest.recheck(self.pointer_path, self.state)
        current = load_pointer_observation(self.state, self.selected["pointer"], budget=budget)
        _need(current == self.selected, "selected contract or ledger changed")
        self.pointer_digest.recheck(self.pointer_path, self.state)
        if self.expected_files is not None:
            self._verify_journal_files(deadline)
        for name, proof in self.proofs.items():
            self._check(deadline)
            proof.recheck(self.exports / name, self.exports)
        self._check(deadline)

    def _read(self, name, maximum, *, metadata=True):
        deadline = self.index_deadline if metadata else time.monotonic() + 120
        check = _optional if metadata else _need
        check(deadline is not None and time.monotonic() < deadline, "bounded artifact deadline exceeded")
        name = _relative(name)
        item = self.inventory.get(name)
        _need(item is not None, "artifact absent from contract")
        check(item["bytes"] <= maximum, "artifact beyond optional size bound")
        if metadata:
            self.metadata_bytes += item["bytes"]
            _optional(self.metadata_bytes <= MAX_METADATA, "metadata read budget exceeded")
        proof, raw = read_digest(self.exports / name, root=self.exports, capture=True, max_bytes=item["bytes"],
                                 budget=_budget(deadline, optional=metadata))
        _need(proof.size == item["bytes"] and proof.sha256 == item["sha256"], "contract artifact differs")
        previous = self.proofs.setdefault(name, proof)
        _need(previous == proof, "artifact identity changed")
        check(time.monotonic() < deadline, "bounded artifact deadline exceeded")
        return raw

    def _json(self, name, maximum):
        raw = self._read(name, maximum)
        parsed = _decode(raw)
        _need(canonical_json_bytes(parsed) == raw, "noncanonical journal metadata")
        return parsed

    def _verify_journal_files(self, deadline, *, base=None, expected=None, optional=False):
        """Exact physical file inventory, without following links or reading bodies."""
        root = self.exports / (self.journal_base if base is None else base)
        expected = self.expected_files if expected is None else expected
        budget_check = _optional if optional else _need
        ancestors = _ancestors(root, self.exports)
        _need(hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW") and
              os.scandir in os.supports_fd and os.open in os.supports_dir_fd,
              "platform cannot verify journal inventory safely")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        count = 0
        actual = set()

        def walk(fd, prefix="", depth=0):
            nonlocal count
            before = _identity(os.fstat(fd))
            _need(depth <= 16 and stat.S_ISDIR(before[2]), "unsafe journal directory")
            with os.scandir(fd) as entries:
                for entry in entries:
                    budget_check(time.monotonic() < deadline, "journal inventory deadline exceeded")
                    count += 1
                    budget_check(count <= MAX_ENTRIES * 2, "journal directory budget exceeded")
                    info = entry.stat(follow_symlinks=False)
                    name = _relative(prefix + entry.name)
                    _need(not _linked(info), "linked journal artifact")
                    if stat.S_ISDIR(info.st_mode):
                        child = os.open(entry.name, flags, dir_fd=fd)
                        try:
                            _need(_identity(os.fstat(child)) == _identity(info), "journal directory changed")
                            walk(child, name + "/", depth + 1)
                            _need(_identity(entry.stat(follow_symlinks=False)) == _identity(info), "journal directory replaced")
                        finally:
                            os.close(child)
                    else:
                        _need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsafe journal artifact")
                        actual.add(name)
            _need(_identity(os.fstat(fd)) == before, "journal directory changed during inventory")

        before = root.lstat()
        _need(not _linked(before) and stat.S_ISDIR(before.st_mode), "unsafe journal root")
        fd = os.open(root, flags)
        try:
            _need(_identity(os.fstat(fd)) == _identity(before), "journal root changed")
            walk(fd)
        finally:
            os.close(fd)
        _need(_identity(root.lstat()) == _identity(before) and _ancestors(root, self.exports) == ancestors,
              "journal root replaced")
        _need(actual == expected, "journal physical inventory differs")

    def _promotion_inventory(self):
        status = _decode(self._read("ingest-status.json", 8 * 1024**2))
        _need(status == self.selected["status"], "selected ingest status changed")
        if "raw_attempt_journal" not in status:
            _need(not any(name.startswith("attempt-evidence/raw-attempt-journals-v1/") for name in self.inventory),
                  "promoted journal lacks status pointer")
            raise _OfferUnavailable("optional journal absent")
        pointer = status["raw_attempt_journal"]
        session = pointer["session_id"]
        base = _relative(pointer["path"])
        _need(base == "attempt-evidence/raw-attempt-journals-v1/" + session and
              pointer["verified"] is True and pointer["path_resolution"] == "relative_to_finalized_export_root" and
              pointer["retention"] == "hash_bound_finalized_artifact", "unpromoted attempt journal")
        manifest_name = base + "/promotion-manifest.json"
        _need(pointer["promotion_manifest_path"] == manifest_name, "promotion manifest locator")
        manifest_raw = self._read(manifest_name, 16 * 1024**2)
        manifest = _decode(manifest_raw)
        records = [dict(path=name[len(base)+1:], bytes=row["bytes"], sha256=row["sha256"])
                   for name, row in sorted(self.inventory.items()) if name.startswith(base+"/") and name != manifest_name]
        _need(bool(records), "empty promotion inventory")
        _optional(len(records) <= MAX_ENTRIES and sum(row["bytes"] for row in records) <= 1024**3,
                  "promotion inventory budget")
        expected = dict(schema_version=1, artifact_path=base, source_journal_path="_raw-attempt-journals-v1/"+session,
                        source_tree_sha256=_digest({"files": records}), source_file_count=len(records),
                        source_bytes=sum(row["bytes"] for row in records), journal=manifest["journal"], source_files=records)
        _need(manifest_raw == canonical_json_bytes(expected) and _sha(manifest_raw) == pointer["promotion_manifest_sha256"]
              and all(type(pointer.get(k)) is type(expected[k]) and pointer[k] == expected[k]
                      for k in ("source_tree_sha256", "source_file_count", "source_bytes")),
              "promotion manifest identity differs")
        expected_files = {row["path"] for row in records} | {"promotion-manifest.json"}
        self._verify_journal_files(self.index_deadline, base=base, expected=expected_files, optional=True)
        self.journal_base, self.expected_files = base, expected_files
        return pointer, manifest, base, session

    def _provider_identity(self):
        directories = _provider_directories(self.selected["contract"]["provider_states"])
        provider_rows = [row for row in self.selected["contract"]["provider_states"]
                         if directories[row["provider_uid"]] == PROVIDER]
        _optional(len(provider_rows) == 1, "unproved provider directory")
        provider = provider_rows[0]
        endpoint = urlsplit(provider["endpoint_url"])
        _optional(endpoint.scheme == "https" and endpoint.hostname and not endpoint.username and not endpoint.password
                  and not endpoint.query and not endpoint.fragment, "unsupported provider endpoint")
        self.url = endpoint.geturl().rstrip("/") + "/" + quote(PID, safe="")
        # The current stock contract carries legacy provider identity, not the
        # pricing namespace. Only explicit bound register IDs may form official
        # identity; never infer holder IDs from a brand/interim or capture hash.
        holder = provider.get("data_holder_id") or provider.get("dataHolderId")
        brand = provider.get("data_holder_brand_id") or provider.get("dataHolderBrandId")
        self.provider_identity = provider_uid(register_holder_id=holder, register_brand_id=brand,
                                              authority=endpoint.hostname, display_name=PROVIDER)[0]

    def _verify_chain(self, pointer, manifest, base, session):
        current = self._json(base+"/current.json", 65536)
        names = sorted(name for name in self.inventory if name.startswith(base+"/events/"))
        keys = {name for name in self.inventory if name.startswith(base+"/keys/")}
        _need(current["schema_version"] == 1 and current["session_id"] == session and
              type(current["sequence"]) is int and 0 < current["sequence"] and
              len(names) == len(keys) == current["sequence"], "journal sequence inventory")
        _optional(current["sequence"] <= MAX_ENTRIES, "optional journal sequence budget")
        journal = RawAttemptJournal((self.exports/base).parent, session)  # constructor/read-only helpers only
        previous = None
        observed = None
        completed_head = None
        matches = []
        for sequence, name in enumerate(names, 1):
            event = self._json(name, 65536)
            key_hash, identity_digest = event["attempt_key_hash"], event["attempt_identity_digest"]
            _need(event["schema_version"] == 1 and event["session_id"] == session and
                  event["sequence"] == sequence and event["previous_event_digest"] == previous and
                  _hex(key_hash) and _hex(identity_digest) and name == f"{base}/events/{sequence:08d}-{key_hash[:16]}.json",
                  "journal event continuity")
            identity = {k:event[k] for k in ("request", "response", "redirects", "context", "body_path")}
            _need(identity_digest == _digest(identity) and event["event_digest"] == journal._event_digest(event),
                  "journal event identity differs")
            key_name = f"{base}/keys/{key_hash}.json"
            _need(key_name in keys and self._json(key_name, 65536) == journal._pointer_for(event, name.rsplit("/",1)[1]),
                  "journal immutable event key differs")
            keys.remove(key_name)
            request, response, context = event["request"], event["response"], event["context"]
            digest, size = response["body_sha256"], response["body_bytes"]
            body = f"{base}/bodies/{digest}.body"
            _need(_hex(digest) and type(size) is int and event["body_path"] == f"bodies/{digest}.body" and
                  body in self.inventory and self.inventory[body]["bytes"] == size and
                  self.inventory[body]["sha256"] == digest, "journal body descriptor differs")
            started, completed = _instant(request["started_at"]), _instant(response["completed_at"])
            _need(completed >= started, "event timestamps reversed")
            observed = max(observed, completed) if observed else completed
            completed_head, previous = response["completed_at"], event["event_digest"]
            if (context.get("provider"), context.get("product_id"), context.get("phase")) == (PROVIDER, PID, "product_detail") and response.get("outcome") == "success":
                if (request["method"] == "GET" and request["url"] == self.url and response["status"] == 200 and
                        all(stamp.astimezone(TZ).date().isoformat() == self.day for stamp in (started, completed)) and
                        0 < size <= MAX_BODY and completed <= self.finalized and
                        (self.capture_window is None or self.capture_window.started <= started)):
                    matches.append((name, key_name, body, digest, size))
        summary = dict(schema_version=1, session_id=session, attempts=len(names), head_digest=previous, verified=True)
        if "observed_at" in pointer or "observed_at" in manifest["journal"]:
            summary["observed_at"] = observed.isoformat().replace("+00:00","Z")
        _need(not keys and current["head_digest"] == previous and current["updated_at"] == completed_head and
              summary == manifest["journal"] and all(type(pointer.get(k)) is type(v) and pointer[k] == v for k,v in summary.items()),
              "journal terminal proof differs")
        return matches

    def _build_index(self):
        if self.indexed:
            return
        self.recheck()
        self.index_deadline = time.monotonic() + 600
        pointer, manifest, base, session = self._promotion_inventory()
        self._provider_identity()
        self.matches = self._verify_chain(pointer, manifest, base, session)
        _optional(time.monotonic() < self.index_deadline, "optional journal index deadline exceeded")
        self.indexed = True
        self.index_deadline = None
        self.recheck()

    def retained_body(self, product):
        # The first prospective admission is exactly the proved PERSTD product;
        # do not broaden to unreviewed products or unrelated paths.
        if product.get("product_key") != KEY:
            return None
        _need((product.get("provider"),product.get("product_id"),product.get("dataset"),product.get("product_name"))
              == (PROVIDER,PID,"TD",NAME), "exported product identity differs")
        source_file = product.get("source_file")
        expected = self.state.parent / "runs-archive/.daily-raw-stage/runs" / self.day
        # Metadata binding only. Never open the raw-stage or exported absolute path.
        locators = {str(expected.joinpath(*SOURCE_SUFFIX)), str(self.exports.parent.joinpath(*SOURCE_SUFFIX))}
        ram = default_ram_root()
        marker = self.selected["marker"]
        if marker.get("ram_staged") is True and marker.get("ram_root") == str(ram):
            locators.add(str((ram / "runs" / self.day).joinpath(*SOURCE_SUFFIX)))
        if not isinstance(source_file, str) or source_file not in locators:
            return None  # unsupported layout does not block ordinary selected rates
        capture = _decode(product["public_pricing_source_json"])
        _need(capture.get("schemaVersion") == 1 and capture.get("pointer") == "/data" and
              _hex(capture.get("sourceSha256")), "invalid original capture")
        try:
            self._build_index()
        except _OfferUnavailable:
            self.recheck()  # mandatory selected-source and already acquired proofs
            return None
        if capture.get("sourceUrl") != self.url or capture.get("providerId") != self.provider_identity:
            return None  # unproved official identity or nonmatching source URL
        matches = [match for match in self.matches if match[3] == capture["sourceSha256"]]
        if len(matches) != 1:
            return None  # no unique exact captured body occurrence
        name, key_name, body, digest, size = matches[0]
        self.proofs[name].recheck(self.exports/name, self.exports)
        self.proofs[key_name].recheck(self.exports/key_name, self.exports)
        raw = self._read(body, MAX_BODY, metadata=False)
        record = _decode(raw).get("data")
        _need(isinstance(record,dict) and (record.get("productId"),record.get("productCategory"),record.get("name"))
              == (PID,"TERM_DEPOSITS",NAME), "raw product identity differs")
        # Existing verified_record checks exact capture projection and original
        # bytes, then existing _project emits authentic raw rate pointers.
        return raw



def build_selected_details(products, exports, context):
    """Prospective PERSTD-only offer completion; leave stock detail fees intact.

    The unchanged, historically pinned projection remains the sole builder of
    ordinary details. Only an unavailable retained-offer status for the one
    admitted product is eligible for this authenticated source completion.
    """
    from app_payload_common import compact
    from app_payload_details import _rate_conditions, build_details
    from app_payload_offer_evidence import MAX_EVIDENCE_BYTES, _verified_offer, packed_offer_evidence
    from app_payload_offer_source import retained_bytes
    from app_payload_offer_terms import offer_terms

    context = require_offer_source(context)
    details = build_details(products, exports=exports)
    entry = details.get(KEY)
    if not entry or entry.get("offerEvidenceStatus") != "retained_source_unavailable":
        return details
    matching = [product for product in products if product.get("product_key") == KEY]
    _need(len(matching) == 1, "duplicate or absent retained offer detail product")
    product = matching[0]
    if exports is None or exports.name != "_exports" or not product.get("source_file"):
        return details
    # The stock path read already checked path identity/shape. Do not silently
    # substitute a journal result if that persistent source has since appeared.
    _need(retained_bytes(exports, product) is None, "retained offer source changed after detail projection")
    raw = context.retained_body(product)
    if raw is None:
        return details
    envelope, record = _verified_offer(product, _rate_conditions(product), raw)
    fields = {}
    if envelope:
        remaining = MAX_EVIDENCE_BYTES - len(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode())
        fields = {"offerEvidence": packed_offer_evidence(envelope),
                  "offerTerms": offer_terms(record, product["dataset"], envelope, remaining)}
    entry.pop("offerEvidenceStatus")
    entry.update(compact(fields))
    return details
