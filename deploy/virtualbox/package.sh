#!/bin/bash
# Run in the Linux build directory containing the compiled portal.js.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
read -r version build < <(python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print(r["version"],r["build"])' "$repo/deploy/virtualbox/guest/release.json")
printf -v number '%02d' "$build"
pkg=$(mktemp -d)
media=$(mktemp -d)
trap 'rm -rf -- "$pkg" "$media"' EXIT
app="$pkg/opt/cxop/portal"
mkdir -p "$app/docs" "$pkg/DEBIAN"
install -m 644 "$repo"/deploy/virtualbox/guest/{server.py,operations.py,workspaces.py,probe.py,index.html,theme.css,release.json} portal.js "$app/"
mkdir -p "$app/cxop"
install -m 644 "$repo"/cxop/{__init__.py,endpoints.py,workspace.py} "$app/cxop/"
image=$(docker build -q -f "$repo/admin-guide/Dockerfile" --target local-guide --build-arg GUIDE_BASE_URL=/administrator/ "$repo")
container=$(docker create "$image")
trap 'docker rm "$container" >/dev/null; rm -rf -- "$pkg" "$media"' EXIT
docker cp "$container:/usr/share/nginx/html" "$app/administrator"
install -m 644 "$repo"/{Deploy,Runtime,Backup}.md "$app/docs/"
notes=("$repo"/release-note/*-"$version"-build-"$number".md)
test "${#notes[@]}" -eq 1
install -m 644 "${notes[0]}" "$app/docs/Release.md"
cat > "$pkg/DEBIAN/control" <<EOF
Package: cxop-appliance-portal
Version: $version-$build
Architecture: all
Maintainer: CXOP Appliance Operations
Depends: python3 (>= 3.11), python3-yaml
Description: Administration portal for the CXOP VirtualBox appliance
EOF
cat > "$pkg/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -eu
if [ -d /run/systemd/system ]; then
    systemctl --no-block restart cxop-portal.service
fi
EOF
chmod 755 "$pkg/DEBIAN/postinst"
dpkg-deb --root-owner-group --build "$pkg" "$media/portal.deb"
cp "$media/portal.deb" portal.deb
genisoimage -quiet -R -J -V CXOP_UPDATE -o "CXOP-portal-$version-build-$number.iso" "$media"
sha256sum portal.deb "CXOP-portal-$version-build-$number.iso" > "CXOP-portal-$version-build-$number.sha256"
