"""Exact retained public release evidence; no invented or mocked source rows."""
from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
import unittest

from app_payload_contracts import validate_economic_outlook, validate_product_history
from app_payload_revisions_state import RevisionError, digest
from app_payload_v2_archive import (
    _checked, _insight_bytes, read_manifest, validate_v2_base_binding,
)

ROOT = Path(os.environ.get("AR_LOCAL_RETAINED_TEST_ROOT", Path(__file__).resolve().parents[1]))
SEP10 = ROOT / "docs/evidence/git-dependency-20260910"
SEP11 = ROOT / "docs/evidence/backup-observation-20260911/publication"
SEP14 = ROOT / "tests/fixtures/product-terms-provenance/public-2026-09-14-manifest.json"


def raw(path):
    return path.read_bytes()


class RetainedV2BaseBinding(unittest.TestCase):
    def test_real_legacy_dated_and_rolling_base_bindings(self):
        older = raw(SEP10 / "app-payload-latest-manifest-v2.json")
        newer = raw(SEP11 / "manifest-v2.json")
        self.assertEqual(digest(older), "15c6ec8872fde5ef261f53b31e5cd2b5f6dfe4320735699b9df4b90975967d5b")
        self.assertEqual(digest(newer), "126991260335508fda29d0f3ec752c2511a48a03ec2db3e3dc2cfcaf702437d6")
        for v2, path in (
            (older, SEP10 / "app-payload-2026-09-10-manifest.json"),
            (older, SEP10 / "app-payload-latest-manifest.json"),
            (newer, SEP11 / "manifest.json"),
        ):
            with self.subTest(path=path):
                manifest = read_manifest(v2)
                base = validate_v2_base_binding(raw(path), manifest)
                self.assertEqual(base["run_date"], manifest["run_date"])
                self.assertEqual(base["files"]["core"]["sha256"], manifest["base"]["core_sha"])
                self.assertEqual(base["files"]["details"]["sha256"], manifest["base"]["details_sha"])
                self.assertEqual(set(manifest["capabilities"]), {"product_history", "economic_outlook"})

    def test_real_stale_predecessor_pairs_refuse_different_dates(self):
        older = read_manifest(raw(SEP10 / "app-payload-latest-manifest-v2.json"))
        newer = read_manifest(raw(SEP11 / "manifest-v2.json"))
        for manifest, path in (
            (older, SEP11 / "manifest.json"),
            (newer, SEP10 / "app-payload-latest-manifest.json"),
            (newer, SEP10 / "app-payload-2026-09-10-manifest.json"),
            (older, SEP14),
            (newer, SEP14),
        ):
            with self.subTest(day=manifest["run_date"], path=path):
                with self.assertRaisesRegex(RevisionError, "base date differs"):
                    validate_v2_base_binding(raw(path), manifest)

    def test_actual_retained_history_and_economics_remain_independently_valid(self):
        manifest = read_manifest(raw(SEP11 / "manifest-v2.json"))
        base = validate_v2_base_binding(raw(SEP11 / "manifest.json"), manifest)
        for kind in ("core", "details"):
            with self.subTest(kind=kind):
                data = raw(SEP11 / f"v1-{kind}.json.gz")
                self.assertEqual(_checked(data, base["files"][kind]), data)
        for kind, validator in (("product_history", validate_product_history),
                                ("economic_outlook", validate_economic_outlook)):
            with self.subTest(kind=kind):
                data = raw(SEP11 / f"v2-{kind}.json.gz")
                entry = manifest["files"][kind]
                self.assertEqual(_checked(data, entry), data)
                _insight_bytes(data, kind, entry)
                value = json.loads(gzip.decompress(data))
                validator(value)
                if kind == "product_history":
                    self.assertEqual(value["run_date"], manifest["run_date"])
                    self.assertEqual(value["core_sha"], manifest["base"]["core_sha"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
