"""Exact retained public release evidence; no invented or mocked source rows."""
from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
import unittest

from app_payload_contracts import validate_economic_outlook, validate_product_history
from app_payload_revisions_state import RevisionError, decode_document, digest
from app_payload_v2_archive import (
    _checked, _insight_bytes, _legacy_alias_pair, _validate_base_identity,
    _validate_revision_identity, read_manifest, validate_v2_base_binding,
)

ROOT = Path(os.environ.get("AR_LOCAL_RETAINED_TEST_ROOT", Path(__file__).resolve().parents[1]))
SEP10 = ROOT / "docs/evidence/git-dependency-20260910"
SEP11 = ROOT / "docs/evidence/backup-observation-20260911/publication"
SEP10_ASSETS = ROOT / "docs/evidence/recovery-clock-20260910/publication"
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


    def test_actual_dual_alias_identity_pair(self):
        # Actual V1 dated/rolling outputs witness the exact tag distinction.
        # The retained V2 itself predates copied tags; this tests identity only.
        dated = decode_document(raw(SEP10 / "app-payload-2026-09-10-manifest.json"))
        rolling = decode_document(raw(SEP10 / "app-payload-latest-manifest.json"))
        other = decode_document(raw(SEP11 / "manifest.json"))
        self.assertEqual(dated["repo"], rolling["repo"])
        for kind in ("core", "details"):
            self.assertEqual(dated["files"][kind]["sha256"], rolling["files"][kind]["sha256"])
        self.assertTrue(_legacy_alias_pair(rolling, dated))
        _validate_base_identity(rolling, dated)
        self.assertFalse(_legacy_alias_pair(dated, rolling))
        self.assertFalse(_legacy_alias_pair(other, dated))
        with self.assertRaisesRegex(RevisionError, "identity differs: tag"):
            _validate_base_identity(other, dated)

    def test_actual_immutable_v1_identity_and_unbound_legacy_selector(self):
        # Independently verify the real revision object's internal bundle/tag;
        # no retained positive modern V2 selector is claimed by this test.
        revision = decode_document(raw(SEP14))
        _validate_revision_identity(revision)
        _validate_base_identity(revision, revision)  # exact V1 provenance itself
        unbound = read_manifest(raw(SEP11 / "manifest-v2.json"))
        with self.assertRaisesRegex(RevisionError, "revision identity unproven"):
            _validate_base_identity(revision, unbound)

    def test_actual_alternate_assets_reject_wrong_descriptors(self):
        newer = read_manifest(raw(SEP11 / "manifest-v2.json"))
        older = read_manifest(raw(SEP10_ASSETS / "verified-manifest-v2.json"))
        self.assertEqual(digest(raw(SEP10_ASSETS / "verified-manifest-v2.json")),
                         digest(raw(SEP10 / "app-payload-latest-manifest-v2.json")))
        base = decode_document(raw(SEP11 / "manifest.json"))
        with self.assertRaisesRegex(RevisionError, "asset hash/size mismatch"):
            _checked(raw(SEP11 / "v1-core.json.gz"), base["files"]["details"])
        for kind in ("product_history", "economic_outlook"):
            with self.subTest(kind=kind):
                different = raw(SEP10_ASSETS / f"v2-{kind}.json.gz")
                self.assertEqual(_checked(different, older["files"][kind]), different)
                _insight_bytes(different, kind, older["files"][kind])
                with self.assertRaisesRegex(RevisionError, "asset hash/size mismatch"):
                    _checked(different, newer["files"][kind])
                with self.assertRaisesRegex(RevisionError, "uncompressed size mismatch"):
                    _insight_bytes(different, kind, newer["files"][kind])

    def test_actual_other_contracts_are_rejected(self):
        history = json.loads(gzip.decompress(raw(SEP11 / "v2-product_history.json.gz")))
        economics = json.loads(gzip.decompress(raw(SEP11 / "v2-economic_outlook.json.gz")))
        with self.assertRaisesRegex(ValueError, "product_history must be a schema_version 2"):
            validate_product_history(economics)
        with self.assertRaisesRegex(ValueError, "economic_outlook must be a schema_version 1"):
            validate_economic_outlook(history)
        with self.assertRaisesRegex(ValueError, "manifest-v2 must be a schema_version 2"):
            read_manifest(raw(SEP11 / "manifest.json"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
