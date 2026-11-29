#!/bin/bash
# Run as root in Ubuntu WSL, in an empty Linux-filesystem build directory.
set -euo pipefail
base=https://cloud-images.ubuntu.com/minimal/releases/noble/release
img=ubuntu-24.04-minimal-cloudimg-amd64.img
mkdir -p base root
cd base
for f in SHA256SUMS SHA256SUMS.gpg "$img"; do
    curl -fSL --retry 3 -o "$f" "$base/$f"
done
gpgv --keyring /usr/share/keyrings/ubuntu-cloudimage-keyring.gpg SHA256SUMS.gpg SHA256SUMS
grep "amd64.img$" SHA256SUMS | sha256sum -c
qemu-img convert -O raw "$img" ../appliance.raw

