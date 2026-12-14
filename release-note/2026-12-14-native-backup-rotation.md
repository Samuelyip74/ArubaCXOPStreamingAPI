# Native VictoriaMetrics A/B rotation (unreleased)

## New features

**Verified slot rotation.** Shared database owners now use native `vmbackup` by default. Each successful incremental publishes a complete latest recovery point. Every 30 UTC days a verified independent full switches slots before old data expires. Damage to required backup dependencies triggers a replacement full.

**Latest image recovery.** Set `BACKUP_SHARED_MODE=native-ab` on both nodes, check the owner journal and `native/CURRENT`, then [restore and query the result](../Backup.md#restore-the-latest-native-backup). Existing date-addressable chains remain available through `--chain`. To continue writing them, set `BACKUP_SHARED_MODE=chain` before upgrading.

## Known issues

Native mode retains one recovery point. Sites needing earlier dates must retain independent history or continue chain mode. Allow space for both full images during rotation and any legacy data during migration. Daily verification reads the whole backup and can exceed the scheduling window on slower storage. Benchmark before rollout.
