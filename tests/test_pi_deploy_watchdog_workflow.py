"""Guard: deploy watchdog must reconcile a GitHub incident after verify."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "pi-deploy-watchdog.yml"


def test_deploy_watchdog_reconciles_incident_and_maps_exit_ssh():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "issues: write" in text
    assert "scripts/pi_deploy_cloud_incident.py" in text
    assert "EXIT_SSH (3)" in text
    assert "docs/CI_PI_ACCESS.md" in text
    assert "group: pi-deploy-watchdog" in text
    assert "cancel-in-progress: false" in text
    assert "pi_deploy_verify.py --deploy" not in text
