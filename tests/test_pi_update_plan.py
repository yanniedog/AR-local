"""Use the actual checked-in workflow and opt-in genuine GitHub reads."""
from __future__ import annotations

import ast
import os
from pathlib import Path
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
        self.assertIn("group: pi-production-deploy", text)
        self.assertIn('default: "true"', text)
        self.assertIn('default: "NOT_APPROVED"', text)
        self.assertIn("pi_canary_acceptance.py", text)
        self.assertIn("DEPLOY_VERIFIED_CANARY", text)
        quality = (ROOT / ".github/workflows/pi-quality-canary.yml").read_text(encoding="utf-8")
        self.assertIn("group: pi-production-deploy", quality)

    def test_source_has_only_read_only_gh_operations(self):
        tree = ast.parse(Path(plan.__file__).read_text(encoding="utf-8"))
        calls = [node for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                 and node.func.id == "gh"]
        self.assertEqual(len(calls), 2)
        prefixes = {tuple(ast.literal_eval(arg) for arg in call.args[:2]) for call in calls}
        self.assertEqual(prefixes, {("api", "--hostname"), ("variable", "list")})
        api = next(call for call in calls if ast.literal_eval(call.args[0]) == "api")
        self.assertIn("GET", [arg.value for arg in api.args if isinstance(arg, ast.Constant)])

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


if __name__ == "__main__":
    unittest.main()
