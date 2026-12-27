"""Use actual checked-in workflows and opt-in genuine GitHub reads."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
import unittest

import ar_local_pi_update_plan as plan

ROOT = Path(__file__).resolve().parents[1]


class PiUpdatePlanContractTests(unittest.TestCase):
    def test_protected_workflow_contract(self):
        text = (ROOT / ".github/workflows/pi-deploy-on-main.yml").read_text(encoding="utf-8")
        for name, field in plan.NAMES.items():
            self.assertIn(f"vars.{name}", text)
            self.assertIn(f"inputs.{field}", text)
        self.assertIn("environment: pi-production", text)
        self.assertIn('default: "true"', text)
        self.assertIn('default: "NOT_APPROVED"', text)
        self.assertIn("pi_canary_acceptance.py", text)
        self.assertIn("DEPLOY_VERIFIED_CANARY", text)
        group = {path.name for path in (ROOT / ".github/workflows").glob("*.yml")
                 if re.search(r"^\s*group:\s*pi-production-deploy\s*$",
                              path.read_text(encoding="utf-8"), re.M)}
        self.assertEqual(set(plan.WORKFLOWS), group)

    def test_source_has_only_read_only_subprocess_operations(self):
        tree = ast.parse(Path(plan.__file__).read_text(encoding="utf-8"))
        calls = [node for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                 and isinstance(node.func.value, ast.Name)
                 and node.func.value.id == "subprocess" and node.func.attr == "run"]
        self.assertEqual(len(calls), 2)
        for call in calls:
            flags = {kw.arg: kw.value for kw in call.keywords}
            self.assertIs(flags["shell"].value, False)
            self.assertIs(flags["check"].value, True)
            self.assertGreater(flags["timeout"].value, 0)
        argv = next(node for node in ast.walk(tree)
                    if isinstance(node, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "argv" for t in node.targets))
        self.assertEqual([item.value for item in argv.value.elts[1:6]],
                         ["api", "--hostname", "github.com", "--method", "GET"])

    @unittest.skipUnless(os.environ.get("AR_LOCAL_TEST_LIVE_GITHUB") == "1",
                         "live owner-authorized read-only GitHub check")
    def test_actual_operator_state(self):
        result = plan.prepare()
        self.assertNotEqual(result["state"], "UNKNOWN")
        self.assertFalse(result["deployment_ready"])
        self.assertFalse(result["dispatched"])
        self.assertFalse(result["pi_observed"])
        self.assertFalse(result["root_plan_verified"])
        if result["state"] == "INPUTS_PREPARED":
            cmd = result["dry_run_command"]
            self.assertIn("dry_run=true", cmd)
            self.assertNotIn("dry_run=false", cmd)
            self.assertIn(f"target_commit={result['main']}", cmd)
        else:
            self.assertNotIn("dry_run_command", result)

    @unittest.skipUnless(os.environ.get("AR_LOCAL_TEST_LIVE_GITHUB") == "1",
                         "live owner-authorized read-only GitHub check")
    def test_real_inventory_complete_documents(self):
        # Actual observed GitHub inventory, filtered to IDs and counts; test
        # the same documents encoded in multiline JSON, without invented rows.
        self.assertEqual(plan.owner_login(), plan.REPO.split("/", 1)[0])
        raw = plan.api(
            f"{plan.API}/actions/variables?per_page=100",
            jq="{total:.total_count,observed:(.variables|length),ids:[.variables[].name]}",
            paginate=True,
        )
        pages = plan.complete_pages(raw)
        pretty = "\n".join(json.dumps(page, indent=2) for page in pages).encode()
        self.assertEqual(plan.complete_pages(pretty), pages)
        self.assertIsInstance(plan.active_snapshot(), list)

    @unittest.skipUnless(os.environ.get("AR_LOCAL_TEST_LIVE_GITHUB") == "1",
                         "live owner-authorized read-only GitHub check")
    def test_real_existing_tag(self):
        # Historical real tag; this does not constitute a canary acceptance.
        ref = json.loads(plan.api(f"{plan.API}/git/ref/tags/0.1"))
        self.assertEqual(ref["ref"], "refs/tags/0.1")
        self.assertEqual(plan.peel_tag(ref["object"]), ref["object"]["sha"])


if __name__ == "__main__":
    unittest.main()
