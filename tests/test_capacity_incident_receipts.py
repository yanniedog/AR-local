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
    row.update(issue_number=1285, delivered_revision=row["revision"], delivered_at=alerts.utc())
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
    row.update(delivered_revision=row["revision"], delivered_at=alerts.utc())
    store.write(state)
    assert monitor._maybe_notify({"status": "healthy"}, recovery, now + timedelta(hours=5))


def test_unconfirmed_delivery_does_not_grant_a_cooldown(monkeypatch, tmp_path):
    store = alerts.AlertStore(tmp_path)
    monkeypatch.setattr(alerts, "configured_store", lambda: store)
    monkeypatch.setattr(alerts, "deliver", lambda _: {"result": "DELIVERED", "outcomes": []})
    assert not monitor._github_capacity_alert({"status": "critical"}, healthy=False)


def test_old_receipt_cannot_acknowledge_a_due_reminder(tmp_path, monkeypatch):
    store = alerts.AlertStore(tmp_path)
    clock = [datetime(2026, 12, 15, 10, 7, tzinfo=timezone.utc)]
    monkeypatch.setattr(alerts, "utc", lambda: clock[0].isoformat())
    monkeypatch.setattr(alerts, "configured_store", lambda: store)
    monkeypatch.setattr(monitor, "email_configured", lambda: True)
    monkeypatch.setattr(monitor, "_attempt_email", lambda _: (False, "SMTPServerDisconnected"))
    monkeypatch.setattr(alerts, "deliver", lambda _: {
        "result": "QUEUED", "category": "GITHUB_TOKEN_MISSING_OR_INVALID",
    })
    store.observe("capacity-runway", "Pi storage runway warning", "CAPACITY_PRESSURE", healthy=False)
    saved = store.read()
    saved["incidents"]["capacity-runway"].update(
        revision=1, delivered_revision=1, issue_number=1285, delivered_at=alerts.utc(),
    )
    store.write(saved)
    clock[0] += timedelta(hours=36)
    failure = {"status": "warning"}
    assert not monitor._maybe_notify(failure, {}, clock[0])
    assert failure["email_delivery"] == "FAILED"
    assert failure["email_error_class"] == "SMTPServerDisconnected"
    assert failure["github_delivery_error"] == "GITHUB_TOKEN_MISSING_OR_INVALID"
    assert failure["github_delivery"] == "QUEUED" and "last_alert_at" not in failure
    assert failure["github_revision"] == {"required": 2, "delivered": 1}

    # The existing watchdog may acknowledge this exact revision independently.
    clock[0] += timedelta(minutes=5)
    saved = store.read()
    saved["incidents"]["capacity-runway"].update(delivered_revision=2, delivered_at=alerts.utc())
    store.write(saved)
    clock[0] += timedelta(hours=2)
    success = {"status": "warning"}
    assert monitor._maybe_notify(success, failure, clock[0])
    assert success["github_delivery"] == "DELIVERED"
    assert success["github_revision"] == {"required": 2, "delivered": 2, "issue": 1285}
    assert "github_delivery_error" not in success and success["email_delivery"] == "FAILED"
    assert success["notification"]["status"] == "SENT_GITHUB"


def test_delayed_acknowledgement_has_its_own_deadline(tmp_path, monkeypatch):
    store = alerts.AlertStore(tmp_path)
    start = datetime(2026, 12, 15, 10, 7, tzinfo=timezone.utc)
    clock = [start]
    monkeypatch.setattr(alerts, "configured_store", lambda: store)
    monkeypatch.setattr(alerts, "utc", lambda: clock[0].isoformat())
    email = []
    monkeypatch.setattr(monitor, "email_configured", lambda: True)
    monkeypatch.setattr(monitor, "_attempt_email", lambda _: (email.append(clock[0]) is None, None))

    def acknowledge(s):
        current = s.read()
        row = current["incidents"]["capacity-runway"]
        if row["revision"] != row["delivered_revision"]:
            row.update(delivered_revision=row["revision"], issue_number=1285,
                       delivered_at=(clock[0] + timedelta(seconds=6)).isoformat())
            s.write(current)
        return {"result": "DELIVERED"}

    monkeypatch.setattr(alerts, "deliver", acknowledge)
    state = {}
    for hours, revision in ((0, 1), (6, 1), (24, 1), (30, 2), (36, 2)):
        clock[0] = start + timedelta(hours=hours)
        report = {"status": "warning"}
        assert monitor._maybe_notify(report, state, clock[0])
        assert report["github_revision"] == {"required": revision, "delivered": revision, "issue": 1285}
        assert report["email_delivery"] == "SENT"
        assert report["github_delivered_at"] == (start + timedelta(hours=(revision-1)*30, seconds=6)).timestamp()
        state = report
    assert email == [start, start + timedelta(hours=24)]


def test_fallback_does_not_renew_an_unchanged_receipt(monkeypatch):
    now = datetime(2026, 12, 17, 10, 7, tzinfo=timezone.utc)
    received = now - timedelta(hours=23, minutes=59)

    def old_receipt(report, **kwargs):
        report["github_delivered_at"] = received.timestamp()
        return "DELIVERED"

    monkeypatch.setattr(monitor, "email_configured", lambda: False)
    monkeypatch.setattr(monitor, "_github_capacity_alert_status", old_receipt)
    report = {"status": "warning"}
    assert monitor._maybe_notify(report, {}, now)
    assert report["last_alert_at"] == received.timestamp()
    assert report["email_delivery"] == "NOT_CONFIGURED"


def test_retry_suppression_preserves_only_bounded_channel_details():
    now = datetime(2026, 12, 17, 10, 7, tzinfo=timezone.utc)
    saved = {"notification": {"capacity_status": "warning", "retry_after": now.timestamp()+60},
             "email_delivery": "FAILED", "email_error_class": "SMTPServerDisconnected",
             "github_delivery": "QUEUED", "github_delivery_error": "GITHUB_TOKEN_MISSING_OR_INVALID",
             "github_revision": {"required": 2, "delivered": 1, "issue": 1285, "body": "private"}}
    report = {"status": "warning"}
    assert not monitor._maybe_notify(report, saved, now)
    for key in ("email_delivery", "email_error_class", "github_delivery", "github_delivery_error"):
        assert report[key] == saved[key]
    assert report["github_revision"] == {"required": 2, "delivered": 1}
    assert "private" not in str(report)
