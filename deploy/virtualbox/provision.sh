#!/bin/bash
# Run as WSL root after base.sh, from the same build directory.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
disk=$(realpath appliance.raw)
root=$(realpath root)
truncate -s 20G "$disk"
sgdisk -e "$disk"
loop=$(losetup --find --show --partscan "$disk")
cleanup() { umount -R "$root" || true; losetup -d "$loop"; }
trap cleanup EXIT
growpart "$loop" 1 || test "$?" = 1
e2fsck -pf "${loop}p1" || test "$?" = 1
resize2fs "${loop}p1"
mount "${loop}p1" "$root"
mount "${loop}p16" "$root/boot"
mount "${loop}p15" "$root/boot/efi"
mount -t proc proc "$root/proc"
mount --rbind /dev "$root/dev"
mount --make-rslave "$root/dev"
mount --rbind /sys "$root/sys"
mount --make-rslave "$root/sys"
mount -t tmpfs tmpfs "$root/run"
mkdir -p "$root/run/systemd/resolve"
cp -L /etc/resolv.conf "$root/run/systemd/resolve/stub-resolv.conf"
printf '#!/bin/sh\nexit 101\n' > "$root/usr/sbin/policy-rc.d"
chmod 755 "$root/usr/sbin/policy-rc.d"
sed -i 's|http://|https://|g' "$root/etc/apt/sources.list.d/ubuntu.sources"
chroot "$root" apt-get update -qq
rm -f "$root/etc/default/grub.d/40-force-partuuid.cfg"
chroot "$root" env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends docker.io docker-compose-v2 python3-boto3 openssl ca-certificates initramfs-tools
kernel=$(basename "$root"/lib/modules/*)
echo ahci >> "$root/etc/initramfs-tools/modules"
chroot "$root" update-initramfs -u -k "$kernel"
test -s "$root/boot/initrd.img-$kernel"
chroot "$root" update-grub
chroot "$root" apt-get clean
rm "$root/usr/sbin/policy-rc.d"
app="$root/opt/cxop"
mkdir -p "$app"
cd "$repo"
git -c safe.directory="$repo" archive HEAD compose.emulator.yaml config/emulator emulator tools schemas | tar -x -C "$app"
cp "$OLDPWD/portal.deb" "$root/run/portal.deb"
chroot "$root" dpkg --install /run/portal.deb
docker build -t cxop-emulator-python:local -f Dockerfile .
for image in haproxy:3.2-alpine victoriametrics/victoria-metrics:v1.157.0 victoriametrics/vmbackup:v1.157.0 grafana/loki:3.5.7 grafana/grafana:13.3.2; do
    docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
done
docker save cxop-emulator-python:local haproxy:3.2-alpine victoriametrics/victoria-metrics:v1.157.0 victoriametrics/vmbackup:v1.157.0 grafana/loki:3.5.7 grafana/grafana:13.3.2 > "$app/images.tar"
chroot "$root" bash -s < deploy/virtualbox/preload.sh
rm "$app/images.tar"
touch "$root/etc/cloud/cloud-init.disabled"
cat > "$root/etc/netplan/90-cxop.yaml" <<'EOF'
network:
  version: 2
  ethernets:
    uplink:
      match: {name: "enp0s3"}
      dhcp4: true
EOF
chmod 600 "$root/etc/netplan/90-cxop.yaml"
install -m 644 deploy/virtualbox/guest/cxop-portal.service "$root/etc/systemd/system/"
systemctl --root="$root" enable docker cxop-portal
truncate -s 0 "$root/etc/machine-id"
sync
fstrim "$root"

