#!/bin/sh
set -eu
case "$BACKUP_ROOT" in
  s3://*|gs://*|azblob://*) ;;
  *) echo 'Configure an external object storage destination' >&2; exit 2 ;;
esac
docker compose run --rm -T backup "-dst=${BACKUP_ROOT%/}/$(date -u +%F)"
touch "$DATA/status/backup.success"
