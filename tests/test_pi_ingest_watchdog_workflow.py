"""Static safety contract for the GitHub-side ingest freshness watchdog."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "pi-ingest-watchdog.yml"


def _workflow_text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_schedule_runs_twice_hourly_without_a_runner_time_gate() -> None:
    text = _workflow_text()

    assert text.count("- cron:") == 1
    assert '- cron: "17,47 * * * *"' in text
    assert "workflow_dispatch:" in text
    assert "date +%H" not in text
    assert "steps.gate.outputs" not in text
    assert "group: pi-ingest-watchdog" in text
    assert "cancel-in-progress: false" in text
    assert "timeout-minutes: 10" in text


def test_watchdog_is_notification_only_and_cannot_touch_the_pi() -> None:
    text = _workflow_text()

    assert "contents: read" in text
    assert "issues: write" in text
    assert "scripts/pi_ingest_cloud_incident.py" in text
    assert "--expected-tz" not in text
    assert "ssh " not in text.casefold()
    assert "systemctl" not in text.casefold()
    assert "pi_deploy_verify.py" not in text


def test_failed_setup_and_checker_still_retain_unknown_evidence() -> None:
    text = _workflow_text()
    v1, separator, v2 = text.partition("      - name: Check v2 release names independently")
    assert separator
    assert v1.count("if: always()") == 2
    assert '"status":"UNKNOWN"' in v1
    assert '"reason":"CHECK_INFRASTRUCTURE_FAILED"' in v1
    assert "--checker-unavailable" in v1
    assert "actions/upload-artifact@v4" in v1
    assert "path: check.json" in v1
    assert "if-no-files-found: error" in v1
    assert "pi-ingest-check-" in v1
    assert "|| true" not in text


def test_v2_evidence_cannot_delay_original_artifact_and_is_separately_scoped() -> None:
    text = _workflow_text()
    v1, separator, v2 = text.partition("      - name: Check v2 release names independently")
    assert separator and "      - name: Retain publication check evidence" in v1
    assert "path: check.json" in v1
    assert v2.count("if: always()") == 2
    assert '"status":"UNKNOWN","verification_scope":"release_names_only"' in v2
    assert "scripts/pi_v2_release_metadata_check.py" in v2
    assert "timeout-minutes: 3" in v2
    assert "pi-v2-check-" in v2 and "path: v2-check.json" in v2
    assert "if-no-files-found: error" in v2
    assert "pi-ingest-check-" not in v2 and "path: check.json" not in v2
    assert "scripts/pi_ingest_cloud_incident.py" not in v2
