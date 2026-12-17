"""Guard: deploy watchdog must reconcile a GitHub incident after verify."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "pi-deploy-watchdog.yml"


def test_deploy_watchdog_reconciles_incident_and_maps_exit_ssh():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "issues: write" in text
    assert "reconcile-incident:" in text
    assert "scripts/pi_deploy_cloud_incident.py" in text
    assert "EXIT_SSH (3)" in text
    assert "User ar-local-watchdog" in text
    assert "User ar-local-ci" not in text
    assert "docs/CI_PI_ACCESS.md" in text
    assert "group: pi-deploy-watchdog" in text
    assert "cancel-in-progress: false" in text
    assert "Record watchdog exit for incident reconcile" in text
    assert "pi_deploy_verify.py --deploy" not in text
    # Tailscale job must not share issues:write with third-party actions.
    verify_job = text.split("pi-watchdog:")[1].split("reconcile-incident:")[0]
    reconcile_job = text.split("reconcile-incident:")[1]
    assert "tailscale/github-action@064b10558093f38325e838ddea35486bdc6b1d5c" in verify_job
    assert "issues: write" not in verify_job.split("steps:", 1)[0]
    assert "issues: write" in reconcile_job.split("steps:", 1)[0]


def test_cutover_and_incident_identify_the_status_only_account():
    from scripts.pi_deploy_cloud_incident import classify

    scope = classify(3)["scope"]
    assert "User ar-local-watchdog" in scope
    assert "User ar-local-ci" not in scope
    guidance = (ROOT / "docs/CI_PI_ACCESS.md").read_text(encoding="utf-8")
    cutover = guidance.split("## Hosted SSH identities", 1)[0]
    assert "`User ar-local-ci`" in cutover
    assert "`User ar-local-watchdog`" in cutover
