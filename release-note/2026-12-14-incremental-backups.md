# Daily incremental backups on shared iSCSI (unreleased)

## New features

**One backup chain across failover.** Shared database operators can [attach a dedicated backup LUN](../Deploy.md#attach-one-shared-backup-lun) and install the owner unit and retry settings. Set the same backup filesystem UUID on both nodes. The first full starts a 30-day cycle. Daily incrementals retain changed files since the last success. Check the first full and incremental in the service journal.

**Verified rollover and recovery.** SHA-256 checks cover dependencies and file contents. A broken chain triggers a new full. Failed jobs retry after 15 minutes, subject to the service start limit. The old chain expires after the replacement is verified and published. Use [date-based recovery](../Backup.md#restore-a-shared-recovery-point) and confirm a historical sample from the selected incremental.

## Known issues

Rollover immediately removes the prior cycle's dates. Retain independent copies if older history is required. Database compaction and SQLite changes can produce large increments. Benchmark the backup window and allow space for two overlapping generations. Existing ZIPs remain available separately.
