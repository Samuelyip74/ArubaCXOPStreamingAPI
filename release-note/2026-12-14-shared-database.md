# Shared VictoriaMetrics storage on iSCSI (unreleased)

## New features

**Single database failover.** Production Pacemaker operators can move one VictoriaMetrics database between two hosts. Follow [Shared database installation](../Deploy.md#shared-database-installation) to register separate application and database resources, check three filesystem UUIDs and provision owner-only filesystem backups. Verify exclusive placement, historical reads and new writes after a supervised move.

**Workspace queue allocation.** Collectors share a 1 TB aggregate budget on a separate 2 TB volume. Set workspace weights in the storage manifest, drain existing replica queues before conversion and test buffering during a database restart. The [runtime checks](../Runtime.md#shared-database-operations) cover backlog recovery and capacity alerts.

## Known issues

A complete shared storage outage can stop capture and historical queries. Monitor the SAN independently and retain a separate verified recovery copy. The 120 TB plan and 48-hour buffering target need workload testing. A database move cancels a running backup. Check completion and retry on the new owner.
