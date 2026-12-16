# Monthly OS recovery transfer

The December 2026 set passed its Drive transfer check with a changed state
directory reported by tar. Retain that set and its warning log. The monthly
set contains only seven dated run directories. Their presence gives no
guarantee that an ingest finished or that the files form an atomic snapshot.

## Candidate behaviour

* Tar must exit cleanly for all components. Only ignored live filesystem
  sockets on the root volume can produce warnings. A failed compressor,
  unexpected warning or incomplete directory inventory stops the job.
* State uses fast compression. Compare the extracted stream with the source
  using GNU tar. Compare the tree before and after capture, including new
  paths and inode changes that tar cannot see. If a change occurs during
  capture or comparison, attempt one fresh capture after repeating the
  window and activity checks. Keep rejection logs and bytes outside the
  upload directory. A second disagreement fails the transfer.
* The eight-file archive inventory stays compatible with the prior layout.
  Require a full [Drive byte comparison](https://rclone.org/commands/rclone_check/)
  and exact marker readback. Preserve existing sets. A retry needs the local
  readback flag and the same marker bytes as the remote. Missing proof or a
  partially staged date requires operator review.
* The checker recognises only version 2 transfer receipts, checks their
  timestamp and scope, and treats queued delivery as unsuccessful. An older
  marker cannot clear an unconfirmed capture incident. Investigate using the
  existing check unit and private logs. Avoid posting their contents.
* Budget for retained local staging, rejected captures and another full
  transfer before activation. Inventory them with other retained generations.
  Any retirement needs the operator's separate approval.

## Deployment boundary

This change does not install or start anything. Qualify both scripts together
under the shared queue and production locks, with the six-hour service
deadline and the cleanup reserve. The legacy activity check refuses every
active shared job or daily lock, including the caller. A separately reviewed
adapter must establish sole ownership before queued activation. Do not
disable these checks or start the installed timer to test this branch. Retain the installed recovery route and
previous copies. Exercise failure, repeated alert, delivery and recovery in
the approved environment before relying on the checker. No additional timer
is needed.

A successful monthly transfer cannot commission remote access. The
[full recovery procedure](../PI_SYSTEM_RECOVERY_IMAGE.md) still requires the
accepted raw catalogue and packs, OS and boot image, independent Linux restore,
boot checks and reviewed approval digests.

Run `python -m pytest tests/test_monthly_os_image.py tests/test_pi_github_alerts.py -q`
on Linux with GNU tar and zstd. The suite exercises only temporary directories.
