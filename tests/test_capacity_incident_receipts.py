from datetime import datetime, timedelta, timezone

import pi_capacity_monitor as monitor
import pi_github_alerts as alerts


def test_capacity_reconciles_the_exact_revision_during_unrelated_failures(monkeypatch, tmp_path):
    store = alerts.AlertStore(tmp_path)
    monkeypatch.setattr(alerts, "configured_store", lambda: store)
    monkeypatch.setattr(alerts, "deliver", lambda _: {"result": "QUEUED", "outcomes": [
        {"incident": "other", "result": "QUEUED"}]})
    monkeypatch.setattr(monitor, "email_configured", lambda: False)
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    first = {"status": "warning"}
    assert not monitor._maybe_notify(first, {}, now)
    assert first["github_delivery"] == "QUEUED" and "last_alert_at" not in first
    state = store.read()
    row = state["incidents"]["capacity-runway"]
    row.update(issue_number=1285, delivered_revision=row["revision"])
    store.write(state)
    repeated = {"status": "warning"}
    assert monitor._maybe_notify(repeated, first, now + timedelta(hours=2))
    assert repeated["notification"]["status"] == "SENT_GITHUB"
    assert repeated["github_delivery"] == "DELIVERED"
    recovery = {"status": "healthy"}
    assert not monitor._maybe_notify(recovery, repeated, now + timedelta(hours=3))
    assert "last_alert_at" not in recovery
    assert recovery["github_delivery"] == "QUEUED"
    state = store.read()
    row = state["incidents"]["capacity-runway"]
    assert not row["active"] and row["revision"] > row["delivered_revision"]
    row.update(delivered_revision=row["revision"])
    store.write(state)
    assert monitor._maybe_notify({"status": "healthy"}, recovery, now + timedelta(hours=5))


def test_unconfirmed_delivery_does_not_grant_a_cooldown(monkeypatch, tmp_path):
    store = alerts.AlertStore(tmp_path)
    monkeypatch.setattr(alerts, "configured_store", lambda: store)
    monkeypatch.setattr(alerts, "deliver", lambda _: {"result": "DELIVERED", "outcomes": []})
    assert not monitor._github_capacity_alert({"status": "critical"}, healthy=False)
