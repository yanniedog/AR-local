# Monthly OS recovery transfer

Keep the December 2026 set and tar warnings. The state directory changed
during capture. Seven recent run directories do not establish full recovery.

## Acceptance

* Lock the staging directory before using the private Drive credential.
  Record RUNNING before capture. A check during active work defers the
  observation. An abandoned RUNNING record raises an incident.
* Require clean tar exits. Allow only ignored root filesystem sockets.
  Check state paths, inode metadata and tar contents against the live tree.
  Retry a change once after checking activity and time. Retain rejected bytes.
* Verify all eight expected OS and application paths, plus separate metadata.
  Require [Drive byte comparison](https://rclone.org/commands/rclone_check/)
  and marker readback. A retry requires the original local receipt and
  staging, matching checksums and a fresh download comparison. Hold partial
  and ambiguous sets for review.
* Test failure, repeat delivery, interruption and recovery. Use a version
  of the alert store supporting ordered observations and recovery timestamps.
  Keep local staging until separate inventory and removal approval.

## Activation

Source only. Preserve the installed service and human recovery route.
The existing activity check rejects the caller's own queue claim and daily
lock. Require a reviewed ownership adapter, production locks, staging
capacity, six-hour deadline and cleanup reserve before queued activation.
Keep the existing timer. No additional schedule.

[Full recovery](../PI_SYSTEM_RECOVERY_IMAGE.md) requires accepted raw packs
and catalogue, OS and boot images, independent Linux restore, boot checks
and reviewed digests before commissioning.

Run `python -m pytest tests/test_monthly_os_image.py tests/test_pi_github_alerts.py -q`
on Linux with GNU tar and zstd. Tests use temporary directories.
