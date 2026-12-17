"""Regression against the public manifest and index seen on 12 December 2026."""
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import publication_status as receipt
import scripts.pi_population_waiver_publish as runner
from app_payload_revisions_state import bundle_sha256, canonical, digest
from ar_local_ingest_schedule import expected_run_date_for_due, latest_daily_due_utc
from release_transport import encrypt_transport
from scripts.pi_population_waiver_publish import calendar_day, due_date, main, rolling_behind, scan_window
from tests.test_app_payload_revisions import MemoryStore, build_payload, publish
from tests.test_publication_status import DAY, KEY, REPO, publication

EVIDENCE = Path(__file__).parent / "evidence" / "publication-check-2026-12-12.json"


def test_recover_due_day_with_no_pending_marker_before_history():
    # Recorded from check_publication using the AR-app delivery origin, latest
    # manifest (generated 2026-12-10T14:54:21Z) and dates-index.json.
    result = json.loads(EVIDENCE.read_bytes())
    due = due_date(datetime.fromisoformat("2026-12-12T09:55:20.053275+00:00"))
    assert due.isoformat() == result["missing_dates"][-1] == "2026-12-12"
    assert rolling_behind(due.isoformat(), result)
    assert not rolling_behind(result["manifest_run_date"], result)
    assert scan_window("2026-10-29", due, "current") == (due, due)
    assert scan_window("2026-10-29", due, "history") == (date(2026, 10, 29), date(2026, 12, 11))
    assert scan_window("2026-10-29", due, None)[1] == due


def test_future_or_missing_evidence_cannot_trigger_rolling_repair():
    result = json.loads(EVIDENCE.read_bytes())
    with pytest.raises(ValueError):
        rolling_behind("2026-12-10", result)
    del result["dates_index_latest_date"]
    with pytest.raises(ValueError):
        rolling_behind("2026-12-12", result)


def test_same_deadline_as_ingest_watchdog_through_hobart_clock_changes():
    # Cover both sides of the grace period and both changes of UTC offset.
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for offset in range(365):
        due = latest_daily_due_utc(start + timedelta(days=offset))
        deadline = due + timedelta(minutes=90)
        day = date.fromisoformat(expected_run_date_for_due(due))
        assert due_date(deadline - timedelta(seconds=1)) == day - timedelta(days=1)
        assert due_date(deadline) == day

def test_impossible_pending_day_is_ignored_and_cli_refuses_it(tmp_path):
    assert calendar_day("2026-02-31") is None
    assert calendar_day({}) is None
    assert calendar_day("2026-12-12") == date(2026, 12, 12)
    for flag in ("--date", "--pending-since"):
        with pytest.raises(SystemExit) as rejected:
            main(["--repo", str(tmp_path), "--report", flag, "2026-02-31"])
        assert rejected.value.code == 2


@pytest.mark.parametrize("missing", ["core", "details"])
def test_older_uploaded_asset_cannot_satisfy_the_declared_name(missing):
    files = {key: {"name": key + "-selected", "bytes": 100} for key in ("core", "details")}
    assets = [{"name": entry["name"], "state": "uploaded", "size": 172} for entry in files.values()]
    assets.append({"name": "manifest.json", "state": "uploaded", "size": 1024})
    assert runner.uploaded_files(files, assets, 72)
    asset = next(a for a in assets if a["name"] == files[missing]["name"])
    asset["size"] = 171
    assert not runner.uploaded_files(files, assets, 72)
    asset.update(size=172, state="starter")
    assert not runner.uploaded_files(files, assets, 72)
    asset.update(name=missing + "-older", state="uploaded")
    assert not runner.uploaded_files(files, assets, 72)


def dated_copy(store, manifest):
    tag = "app-payload-" + DAY
    store.objects[store.url(tag, "manifest.json")] = encrypt_transport(manifest, KEY)
    for entry in json.loads(manifest)["files"].values():
        store.objects[store.url(tag, entry["name"])] = store.objects[entry["url"]]


@pytest.fixture
def app_delivery(publication, monkeypatch):
    store, manifest = publication
    value = receipt.publish(store, manifest)
    dated_copy(store, manifest)
    original = store._run

    def inventory(args, **kwargs):
        if args[0] != "api":
            return original(args, **kwargs)
        tag = "app-payload-" + DAY
        assert args[1] == f"repos/{REPO}/releases/tags/{tag}"
        assets = [{"name": url.split("/")[-1], "state": "uploaded", "size": len(raw)}
                  for url, raw in store.objects.items() if url.startswith(store.url(tag, ""))]
        return SimpleNamespace(stdout=json.dumps({"tag_name": tag, "assets": assets}))

    monkeypatch.setattr(store, "_run", inventory)
    selected = json.loads(manifest)
    requests, responses = [], {}
    for kind in ("core", "details"):
        entry = selected["files"][kind]
        path = f"/v1/release/app-payload-{DAY}-r000001/{entry['name']}"
        stream = BytesIO(store.read_url(entry["url"], require_encrypted=True))
        stream.getheader = ({"Content-Length": str(entry["bytes"])} if kind == "core" else {}).get
        stream.status = 200
        responses[path] = stream

    class Connection:
        def __init__(self, host, *, timeout):
            assert host == "ar-app-data.jkokavec.workers.dev" and 0 < timeout <= 25

        def request(self, method, path, *, headers):
            assert method == "GET" and headers == {"Accept-Encoding": "identity"}
            requests.append(path)

        def getresponse(self):
            return responses[requests[-1]]

        def close(self):
            pass

    monkeypatch.setattr(runner, "HTTPSConnection", Connection)
    monkeypatch.setattr(runner, "APP_REPO", REPO)
    monkeypatch.setenv("AR_LOCAL_REPO", REPO)
    monkeypatch.setenv("AR_LOCAL_APP_PAYLOAD_TAG", receipt.TAG)
    monkeypatch.setattr("app_payload.DEFAULT_REPO", REPO)
    monkeypatch.setattr("app_payload_common.DEFAULT_REPO", REPO)
    monkeypatch.setattr("app_payload_revisions_github.GitHubRevisionStore", lambda repo: store)
    return store, value, requests, responses


@pytest.mark.parametrize("document", ["manifest", "index", "selected"])
def test_authenticated_control_check_requires_each_public_document(app_delivery, document):
    store, value, requests, responses = app_delivery
    runner.verify_current(DAY, DAY)
    assert requests == list(responses)
    url = receipt.urls(store, value)[document]
    store.objects[url] = store.objects[url][:-1] + bytes([store.objects[url][-1] ^ 1])
    with pytest.raises(ValueError, match="differs from receipt"):
        runner.verify_current(DAY, DAY)
    assert store.writes == [receipt.NAME]


def scan_without_pending(phase="current"):
    daily = SimpleNamespace(read_payload_publication_pending=lambda _: {})
    retry = SimpleNamespace(publication_retry_candidates=lambda _: [])
    due = date.fromisoformat(DAY) + timedelta(days=int(phase == "history"))
    return runner.scan_dates(daily, retry, None, DAY, due, phase)


def test_confirmed_older_dated_revision_is_repairable_but_cannot_verify(app_delivery, tmp_path):
    store, _, requests, _ = app_delivery
    # Publish two valid editions from retained products, changing only details.
    root, archive = tmp_path / "correction", MemoryStore()
    build_payload(root / "payload", omit_last_product=True)
    old = publish(root, archive)
    build_payload(root / "next", generated_at="2026-05-19T05:00:00Z")
    current = publish(root, archive, root / "next")
    assert current.head["revision"] == 2
    for (tag, name), raw in archive.objects.items():
        store.objects[store.url(tag, name)] = encrypt_transport(raw, KEY)
    rolling = store.url(receipt.TAG, "manifest.json")
    store.objects[rolling] = encrypt_transport(canonical(current.manifest), KEY)
    receipt.publish(store, canonical(current.manifest))
    dated_copy(store, canonical(old.manifest))
    assert runner.dated_release_complete(DAY, readback=True)
    assert scan_without_pending() == [DAY]
    assert scan_without_pending("history") == [DAY]
    with pytest.raises(ValueError, match="incomplete due dated release"):
        runner.verify_current(DAY, DAY)
    assert not requests
    conflicting = json.loads(canonical(old.manifest))
    conflicting["payload_revision"]["generation_id"] = current.head["generation_id"]
    dated_copy(store, canonical(conflicting))
    with pytest.raises(ValueError, match="inconsistent identity"):
        scan_without_pending()
    dated_copy(store, canonical(current.manifest))
    assert scan_without_pending() == scan_without_pending("history") == []
    store.objects[rolling] = encrypt_transport(canonical(old.manifest), KEY)
    assert scan_without_pending() == [DAY]
    assert store.writes == [receipt.NAME, receipt.NAME]


@pytest.mark.parametrize("fault", ["newer", "same_revision_conflict", "plaintext", "index_lost", "rolling_lost"])
def test_ambiguous_controls_or_alias_never_request_republication(app_delivery, publication, fault):
    store, value, requests, _ = app_delivery
    urls = receipt.urls(store, value)
    dated = store.url("app-payload-" + DAY, "manifest.json")
    raw = publication[1]
    if fault == "newer":
        manifest = json.loads(raw)
        manifest["payload_revision"]["revision"] = 2
        manifest["tag"] = f"app-payload-{DAY}-r000002"
        store.objects[dated] = encrypt_transport(canonical(manifest), KEY)
    elif fault == "same_revision_conflict":
        store.objects[dated] = encrypt_transport(raw + b" ", KEY)
    elif fault == "plaintext":
        store.objects[dated] = raw
    else:
        del store.objects[urls["index" if fault == "index_lost" else "manifest"]]
    with pytest.raises(ValueError):
        scan_without_pending()
    with pytest.raises(ValueError):
        runner.verify_current(DAY, DAY)
    assert store.writes == [receipt.NAME] and not requests


def test_selected_incompatible_manifest_fails_before_app_delivery(app_delivery):
    # Retain valid encrypted controls and index hashes for the pre-fix format.
    store, value, requests, _ = app_delivery
    urls = receipt.urls(store, value)
    selected = json.loads(store.read_url(urls["selected"]))
    selected["core_budget"] = {"core_utilization": 0.7999, "utilization_target": 0.8}
    bundle = bundle_sha256(selected)
    index = json.loads(store.read_url(urls["index"]))
    head = index["revision_heads"][DAY]
    for identity in (head, selected["payload_revision"]):
        identity.update(bundle_sha256=bundle, generation_id="sha256-" + bundle)
    raw = canonical(selected)
    head["manifest_sha256"] = digest(raw)
    for key in ("manifest", "selected"):
        store.objects[urls[key]] = encrypt_transport(raw, KEY)
    store.objects[urls["index"]] = encrypt_transport(canonical(index), KEY)
    receipt.publish(store, raw)
    with pytest.raises(ValueError, match="numbers unsupported"):
        runner.verify_current(DAY, DAY)
    assert requests == []


def test_other_repository_cannot_supply_app_delivery_controls(app_delivery, monkeypatch):
    _, _, requests, _ = app_delivery
    monkeypatch.setattr("app_payload_common.DEFAULT_REPO", "other/repository")
    with pytest.raises(ValueError, match="repository differs"):
        runner.verify_current(DAY, DAY)
    assert requests == []


@pytest.mark.parametrize("kind", ["core", "details"])
@pytest.mark.parametrize("fault", ["redirect", "502", "short", "excess", "hash", "header", "encoding", "error"])
def test_delivery_failure_blocks_acceptance_without_requesting_republication(app_delivery, kind, fault, capsys):
    store, _, requests, responses = app_delivery
    path = next(path for path in responses if f"/{kind}-" in path)
    stream = responses[path]
    if fault == "redirect":
        stream.status = 302
        stream.getheader = {"Location": "https://untrusted.example/secret"}.get
    elif fault == "502":
        stream.status = 502
    elif fault == "header":
        stream.getheader = {"Content-Length": "999999999"}.get
    elif fault == "encoding":
        stream.getheader = {"Content-Encoding": "gzip"}.get
    elif fault == "error":
        def fail(size):
            raise OSError("secret response text")
        stream.read1 = fail
    elif fault == "short":
        stream.truncate(len(stream.getvalue()) - 1)
    elif fault == "excess":
        stream.seek(0, 2)
        stream.write(b"extra")
        stream.seek(0)
    else:
        stream.write(bytes([stream.getvalue()[0] ^ 1]))
        stream.seek(0)
    with pytest.raises(ValueError, match=f"app delivery {kind}") as failure:
        runner.verify_current(DAY, DAY)
    assert "secret" not in str(failure.value)
    assert "VERIFIED" not in capsys.readouterr().out
    controls = {"manifest_run_date": DAY, "dates_index_latest_date": DAY, "missing_dates": []}
    assert not runner.due_needs_recovery(DAY, controls)
    assert requests == list(responses)[:1 if kind == "core" else 2]
    assert store.writes == [receipt.NAME]


@pytest.mark.parametrize("field,value", [
    ("repo", "other/repository"), ("tag", "app-payload-latest"),
    ("name", "../manifest.json"), ("url", "https://github.com@untrusted.example/secret"),
    ("bytes", 12 * 1024 * 1024 + 1), ("sha256", "0" * 64),
])
def test_app_delivery_rejects_unbound_descriptors_before_network(app_delivery, publication, field, value):
    _, _, requests, _ = app_delivery
    manifest = json.loads(publication[1])
    target = manifest if field in ("repo", "tag") else manifest["files"]["details"]
    target[field] = value
    with pytest.raises(ValueError, match="app"):
        runner.verify_app_delivery(manifest, DAY, 1, runner.monotonic() + 10)
    assert requests == []


def test_app_delivery_deadline_bounds_slow_responses(app_delivery, monkeypatch):
    _, _, requests, responses = app_delivery
    monkeypatch.setattr(runner, "monotonic", lambda: 56 if requests else 0)
    with pytest.raises(ValueError, match="deadline"):
        runner.verify_current(DAY, DAY)
    assert requests == [next(iter(responses))]


def test_due_without_pointer_still_requires_both_encrypted_asset_readbacks(monkeypatch):
    resolved = []
    monkeypatch.setattr(runner, "dated_release_complete",
                        lambda day, *, readback, expected_head: resolved.append((day, readback)))
    assert runner.due_needs_recovery(DAY, {"manifest_run_date": DAY,
                                         "dates_index_latest_date": DAY, "missing_dates": []})
    assert resolved == [(DAY, True)]


def test_backfill_keeps_full_child_and_cleanup_inside_queue():
    workflow = Path(__file__).resolve().parents[1] / ".github/workflows/pi-payload-backfill.yml"
    text = workflow.read_text(encoding="utf-8")
    assert 'startswith("details-"+env.D+"-")' in text
    worker = (workflow.parents[2] / "deploy/pi/payload-backfill-worker.sh").read_text(encoding="utf-8")
    assert 'unit 3000 --publish' in worker
    assert 'SECONDS + $1 + 90 > BUDGET' in worker
    assert 'unit 180 --verify-current --pending-since "$FROM"' in worker
    assert 'scripts/pi_ingest_manifest_check.py --public-receipt' in text
