"""Exercise real retained publication paths without making fixture files."""
from pathlib import Path
import hashlib
import time

import pytest

from ar_local_restore_io import glob_paths
from cdr_sqlite_budget import audit_budget, current_deadline


PUBLICATION = (
    Path(__file__).resolve().parents[1]
    / "docs/evidence/backup-observation-20260911/publication"
)
JSON_FILES = {"dates-index.json", "manifest-v2.json", "manifest.json", "report.json"}


@pytest.mark.parametrize("child", ["events", "keys"])
def test_absent_directory_has_same_unbudgeted_and_budgeted_glob_result(child):
    assert PUBLICATION.is_dir()
    missing = PUBLICATION / child
    assert not missing.exists()
    assert current_deadline() is None
    assert glob_paths(missing, "*.json") == []
    with audit_budget(time.monotonic() + 30):
        assert glob_paths(missing, "*.json") == []
    assert current_deadline() is None
    assert not missing.exists()


def test_retained_publication_glob_parity_and_regular_file_error():
    unbudgeted = sorted(glob_paths(PUBLICATION, "*.json"))
    assert {p.name for p in unbudgeted} == JSON_FILES
    assert all(p.is_file() for p in unbudgeted)
    before = {p: hashlib.sha256(p.read_bytes()).digest() for p in unbudgeted}
    with audit_budget(time.monotonic() + 30):
        assert sorted(glob_paths(PUBLICATION, "*.json")) == unbudgeted
        with pytest.raises(NotADirectoryError):
            glob_paths(PUBLICATION / "manifest.json", "*.json")
    assert current_deadline() is None
    assert {p: hashlib.sha256(p.read_bytes()).digest() for p in unbudgeted} == before
