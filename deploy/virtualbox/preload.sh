#!/bin/bash
# Execute inside the mounted guest chroot during image creation.
set -euo pipefail
socket=/run/cxop-image-build.sock
containerd --address "$socket" --state /run/cxop-build-containerd >/run/containerd-build.log 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" || true' EXIT
for _ in $(seq 1 60); do
    test -S "$socket" && break
    sleep 1
done
ctr --address "$socket" --namespace moby images import --platform linux/amd64 /opt/cxop/images.tar
ctr --address "$socket" --namespace moby images list -q | grep -F 'grafana/grafana:13.3.2'

