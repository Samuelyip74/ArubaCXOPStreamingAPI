"""Shared-volume contract for the production renderer, Pacemaker and backup job."""
from pathlib import Path
from uuid import UUID

ROOTS = {"database": Path("/srv/cxop-data"), "queue": Path("/srv/cxop-queue"),
         "state": Path("/srv/cxop-ha")}
QUEUE_BYTES = 10**12
OWNER = Path("/run/cxop-shared-database")
BACKUP = Path("/srv/cxop-backup")


def validate_volumes(volumes):
    if not isinstance(volumes, dict) or volumes.keys() != ROOTS.keys():
        raise ValueError("supply database, queue and state filesystem UUIDs")
    for value in volumes.values():
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError("use canonical lowercase filesystem UUIDs")
    if len(set(volumes.values())) != len(ROOTS):
        raise ValueError("each filesystem needs a different UUID")
    return volumes


def require_mounts(volumes, names):
    validate_volumes(volumes)
    for name in names:
        root = ROOTS[name]
        require_device(root, volumes[name])


def require_device(root, value):
    if not value or str(UUID(value)) != value:
        raise ValueError(f"Expected a filesystem UUID for {root}")
    device = Path("/dev/disk/by-uuid") / value
    if (root.is_symlink() or not root.is_mount() or not device.is_block_device()
            or root.stat().st_dev != device.stat().st_rdev):
        raise ValueError(f"Expected filesystem missing or wrong at {root}")


def queue_limits(scopes, weights):
    if weights is None:
        weights = dict.fromkeys(scopes, 1)
    if (not isinstance(weights, dict) or weights.keys() != set(scopes)
            or any(type(w) is not int or w <= 0 for w in weights.values())):
        raise ValueError("queue_weights must assign a positive integer to every production workspace")
    total = sum(weights.values())
    limits = {key: QUEUE_BYTES * weight // total for key, weight in weights.items()}
    if min(limits.values()) < 2**30:
        raise ValueError("allocate at least 1 GiB per workspace")
    return limits
