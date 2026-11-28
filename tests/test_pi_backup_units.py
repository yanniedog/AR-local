"""Static safety contract for opt-in Pi backup systemd wiring."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy/pi"


def read(name: str) -> str:
    return (DEPLOY / name).read_text(encoding="utf-8")


def test_backup_services_require_the_external_mount_and_configuration() -> None:
    for name in ("ar-local-backup.service", "ar-local-restore-drill.service"):
        unit = read(name)
        assert "RequiresMountsFor=/mnt/ar-local-backup" in unit
        assert "ConditionPathExists=/etc/ar-local/backup.env" in unit
        assert "User={{AR_LOCAL_USER}}" in unit
        assert "Documentation=file://{{AR_LOCAL_REPO}}/docs/PI_INGEST_PAYLOAD_RECOVERY_RUNBOOK.md" in unit
        assert "app-payload.env" not in unit


def test_installation_is_explicit_and_preflight_precedes_enable() -> None:
    installer = read("install-backup-foundation.sh")
    preflight = installer.index("pi_backup_foundation.py\" preflight")
    enable = installer.index("systemctl enable --now")
    assert preflight < enable
    assert "sudo -u \"$run_user\" test -r \"$config\"" in installer
    assert "ar-local-backup.timer ar-local-restore-drill.timer" in installer
    assert "configured_identity" in installer
    assert "service_identity" in installer
    assert "approved exact origin/main SHA required" in installer
    assert 'status --porcelain --untracked-files=all' in installer
    assert 'rev-parse origin/main' in installer
    assert "/usr/local/lib/ar-local-backup" in installer
    assert "ar_local_operation_lock.py" in installer
    assert "ar_local_boot_proof.py" in installer
    assert "ar_local_backup_scope.py" in installer
    assert "ar_local_restore_verification.py" in installer
    assert "ar_local_checkout.py" in installer
    assert "ar_local_deployment_chain.py" in installer
    assert "ar_local_rollback_record.py" in installer
    assert "pi-backup-boot-proof-v1.schema.json" in installer
    assert "pi-deployment-acceptance-v1.schema.json" in installer
    assert "pi-preservation-snapshot-v1.schema.json" in installer
    assert "pi-restore-acceptance-v1.schema.json" in installer
    assert "pi-rollback-acceptance-v1.schema.json" in installer
    assert "pi_ingest_terminal.py" in installer
    assert "backup-gate.sha256" in installer
    assert 'install -d -o "$run_user" -g "$run_group" -m 0700 /srv/ar-local/restore-drills' in installer
    runtime_apply = read("apply-pi-runtime-units.sh")
    assert "ar-local-backup.timer" not in runtime_apply
    assert "ar-local-restore-drill.timer" not in runtime_apply


def test_installer_uses_approved_commit_snapshot_for_installed_bytes() -> None:
    installer = read("install-backup-foundation.sh")
    assert 'git -C "$repo" archive --format=tar "$candidate"' in installer
    assert 'tar -xf "$tmp/source.tar" -C "$source_tree"' in installer
    assert 'install_file 0644 root root "$source_tree/$name" "$trusted/$name"' in installer
    assert 'cd "$source_tree"' in installer
    assert 'sha256sum --quiet -c /etc/ar-local/backup-gate.sha256' in installer
    assert "append_installed_wrapper_hash" in installer
    assert "/usr/local/bin/ar-local-backup-gate" in installer
    assert "require_regular_file" in installer
    assert "disable_backup_timers" in installer


def test_configuration_has_controlled_plan_identity_and_no_force_bypass() -> None:
    example = read("backup.env.example")
    assert "AR_BACKUP_PLAN_GIT_COMMIT=8efefe10890a295ef87f97b46d3cb981193cfddc" in example
    assert "AR_BACKUP_PLAN_SHA256=8834990f8c3cfbe86d4006b0d4fca3c564c760362a0928bf2a688f6dacd83a3d" in example
    assert "AR_BACKUP_PLAN_RAW_SHA256=ae710a8106f9f503c3794200c7e910e7b60eb558b7546b0d58d6a6d1f183825c" in example
    implementation = (ROOT / "pi_backup_foundation.py").read_text(encoding="utf-8")
    policy = (ROOT / "ar_local_backup_policy.py").read_text(encoding="utf-8")
    assert "allow-unmounted" not in implementation.lower()
    assert "allow-unmounted" not in policy.lower()
    deployment_schema = (ROOT / "contracts/pi-deployment-acceptance-v1.schema.json").read_text(
        encoding="utf-8"
    )
    assert '"previous_record_sha256"' in deployment_schema
    assert '"candidate_code_sha"' in deployment_schema


def test_timers_run_outside_the_ingest_window() -> None:
    assert "04:00:00 Australia/Hobart" in read("ar-local-backup.timer")
    assert "*-*-* 08:00:00 Australia/Hobart" in read("ar-local-restore-drill.timer")
    assert "Persistent=true" in read("ar-local-backup.timer")
    assert "Persistent=true" in read("ar-local-restore-drill.timer")
    guard = read("ar-local-backup-run.sh")
    assert "00:30-03:30 ingest window" in guard
    assert "systemctl is-active --quiet ar-local-daily.service" in guard
    assert '"$data/state/$today.done.json"' in guard
    assert "pi_ingest_terminal.py" in guard
    assert "finalized or failed terminally" in guard
    assert "preserving terminal failed-ingest evidence" in guard
    for service in ("ar-local-backup.service", "ar-local-restore-drill.service"):
        assert "After=local-fs.target ar-local-daily.service ar-local-ingest-now.service" in read(
            service
        )


def test_trusted_gate_is_hash_verified_and_used_by_services() -> None:
    gate = read("ar-local-backup-gate.sh")
    assert 'sha256sum -c "$manifest"' in gate
    assert 'PYTHONPATH="$trusted"' in gate
    assert "/usr/local/lib/ar-local-backup" in gate
    assert "/usr/local/bin/ar-local-backup-run" in read("ar-local-backup.service")
    assert "/usr/local/bin/ar-local-backup-run" in read("ar-local-restore-drill.service")
    restore = read("ar-local-restore-latest.sh")
    assert "BackupPolicy.from_env_file" in restore
    assert "sed -n" not in restore


def test_actual_notification_secret_location_is_inventory_only() -> None:
    implementation = (ROOT / "pi_backup_foundation.py").read_text(encoding="utf-8")
    assert 'Path("/etc/ar-local/notify.env")' in implementation
    assert "ingest-notify.env" not in implementation


def test_installer_rolls_back_every_file_replacement_on_failure_or_signal() -> None:
    installer = read("install-backup-foundation.sh")
    assert "snapshot_destination" in installer
    assert "rollback_install" in installer
    assert "trap cleanup_install EXIT" in installer
    assert "trap 'exit 130' INT" in installer
    assert "trap 'exit 143' TERM" in installer
    assert "install_committed=1" in installer
    assert "sudo cp -a --" in installer
    assert "sudo rm -f --" in installer
    assert "backup_timer_enabled_before" in installer
    assert "restore_timer_active_before" in installer
    assert "keep_timers_inhibited=1" in installer
    assert 'install_lock_dir="/run/lock/ar-local-backup-foundation"' in installer
    assert 'install_lock="$install_lock_dir/installer.lock"' in installer
    assert 'lock_dir_identity="$(sudo stat -c' in installer
    assert '"0:0:755"' in installer
    assert 'sudo test -L "$install_lock"' in installer
    assert "flock -n 9" in installer
    assert "quiesce_backup_units" in installer
    assert "stop_unit_if_present" in installer
    assert 'systemctl show --property=LoadState --value "$unit"' in installer
    assert '[ "$load_state" = not-found ] && return 0' in installer
    assert 'enabled-runtime)' in installer
    assert 'systemctl enable --runtime "$unit"' in installer
    assert "trap '' HUP INT TERM" in installer
    assert 'if ! sudo cp -a -- "$rollback_root/$key" "$destination"; then' in installer
    assert 'if [ "$rollback_failed" -eq 0 ] && [ "$keep_timers_inhibited" -eq 0 ]; then' in installer
    assert "Failed to restore prior timer state; leaving both timers inhibited" in installer
    assert "Rollback incomplete; recovery snapshots retained at" in installer
    rollback = installer[installer.index("rollback_install()"):installer.index("cleanup_install()")]
    assert rollback.index("quiesce_backup_units") < rollback.index("while IFS='|' read")
    assert rollback.index("disable_existing_backup_timers") < rollback.index("while IFS='|' read")
    assert "Failed to quiesce backup and restore units before rollback" in rollback
    assert "ar-local-backup.service" in installer
    assert "ar-local-restore-drill.service" in installer
    cleanup = installer[installer.index("cleanup_install()"):installer.index("trap cleanup_install EXIT")]
    assert 'if [ "$preserve_recovery" -eq 0 ]; then' in cleanup
    assert 'rm -rf -- "$tmp"' in cleanup
    direct_replacements = [
        line for line in installer.splitlines()
        if "sudo install" in line
        and " -d " not in line
        and any(marker in line for marker in (
            "/etc/systemd/system/", "$trusted/", "/usr/local/bin/",
            "/etc/ar-local/backup-gate.sha256",
        ))
    ]
    assert direct_replacements == []
    assert "sudo install -o root -g root -m 0644" not in installer
    assert 'sudo install -m 0755 "$source_tree/deploy/pi/ar-local-' not in installer
