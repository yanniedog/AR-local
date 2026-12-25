"""Static safety contract for the GitHub-side ingest freshness watchdog."""

from pathlib import Path
import re
import shlex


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



def _named_steps(text):
    """Parse this workflow's block-style steps and literal run fields.

    Deliberately fail closed on changed indentation or folded/inline run syntax;
    do not accidentally accept a mention in a comment or outside the named step.
    """
    lines = text.splitlines()
    steps_at = lines.index("    steps:")
    steps = []
    for line in lines[steps_at + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if len(line) - len(line.lstrip()) < 6:
            break
        if re.fullmatch(r"      - (?:name|uses): .+", line):
            steps.append({"header": line[8:], "lines": []})
        else:
            assert steps and line.startswith("        "), line
            steps[-1]["lines"].append(line)
    return steps


def _literal_run(step):
    lines = step["lines"]
    assert lines.count("        run: |") == 1
    start = lines.index("        run: |") + 1
    block = []
    for line in lines[start:]:
        if not line.startswith("          "):
            break
        block.append(line[10:])
    return block


def test_v2_evidence_cannot_delay_original_artifact_and_is_separately_scoped() -> None:
    text = _workflow_text()
    steps = _named_steps(text)
    headers = [step["header"] for step in steps]
    v1 = headers.index("name: Retain publication check evidence")
    v2 = headers.index("name: Check v2 release names independently")
    v2_artifact = headers.index("name: Retain separate v2 release-name evidence")
    assert v1 < v2 < v2_artifact
    assert "          path: check.json" in steps[v1]["lines"]
    check = steps[v2]
    assert "        if: always()" in check["lines"]
    assert "        timeout-minutes: 3" in check["lines"]
    commands = [line.strip() for line in _literal_run(check)
                if line.strip() and not line.lstrip().startswith("#")]
    assert commands[0] == "set -euo pipefail"
    assert len(commands) == 7
    assert commands[1].startswith("printf ") and commands[1].endswith(" > v2-check.json")
    assert '\"status\":\"UNKNOWN\",\"verification_scope\":\"release_names_only\"' in commands[1]
    assert commands[2] == 'if [ "$CHECKER_AVAILABLE" = "true" ]; then'
    assert shlex.split(commands[3]) == ["python", "scripts/pi_v2_release_metadata_check.py",
                                        "--output", "v2-check.json"]
    assert commands[4] == "else"
    assert commands[5].startswith('echo "::warning::')
    assert commands[6] == "fi"
    artifact = steps[v2_artifact]["lines"]
    assert "        if: always()" in artifact
    assert "        uses: actions/upload-artifact@v4" in artifact
    assert "          path: v2-check.json" in artifact
    assert "          if-no-files-found: error" in artifact
    assert any(line.startswith("          name: pi-v2-check-") for line in artifact)
    assert "scripts/pi_ingest_cloud_incident.py" not in "\n".join(check["lines"])
