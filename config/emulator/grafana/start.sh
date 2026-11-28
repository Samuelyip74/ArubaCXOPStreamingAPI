#!/bin/sh
set -eu

password_file=/var/lib/grafana/initial-admin-password
if [ ! -s "$password_file" ]; then
    (
        umask 077
        head -c 32 /dev/urandom > "$password_file.random"
        base64 "$password_file.random" > "$password_file.new"
        rm "$password_file.random"
        mv "$password_file.new" "$password_file"
    )
fi
export GF_SECURITY_ADMIN_PASSWORD__FILE="$password_file"
exec /run.sh "$@"
