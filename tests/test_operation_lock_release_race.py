from pathlib import Path

import ar_local_operation_lock as lock


def test_scheduled_work_retries_a_lock_released_mid_check(monkeypatch, tmp_path: Path) -> None:
    path = tmp_path / "daily-ingest.lock"
    calls = []

    def fake_open(target: Path, role: str) -> int:
        calls.append(role)
        if len(calls) == 1:
            raise FileExistsError(target)  # the watchdog released before the read
        return 42

    monkeypatch.setattr(lock, "_open_exclusive", fake_open)
    assert lock._open_after_network_recovery(path, "daily-ingest") == 42
    assert calls == ["daily-ingest", "daily-ingest"]
