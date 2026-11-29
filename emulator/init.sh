#!/bin/sh
set -eu
umask 077
mkdir -p /config/plugins/v3044
touch /config/capture.json
if [ ! -s /keys/server.pem ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj /CN=emulator \
    -addext 'subjectAltName=DNS:emulator,DNS:vm1,DNS:vm2' \
    -keyout /keys/server.key -out /keys/server.crt
  cat /keys/server.key /keys/server.crt > /keys/server.pem.tmp
  mv /keys/server.pem.tmp /keys/server.pem
fi
if [ ! -s /pki/client.pem ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj /CN=demo-collector \
    -keyout /pki/client.key -out /keys/client.crt
  cat /pki/client.key /keys/client.crt > /pki/client.pem.tmp
  mv /pki/client.pem.tmp /pki/client.pem
fi
if [ ! -s /config/syslog.crt ] || [ ! -s /config/syslog.key ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj /CN=collector \
    -addext 'subjectAltName=DNS:collector' -keyout /config/syslog.key -out /config/syslog.crt
fi
cp /config/syslog.crt /keys/syslog-ca.crt
cp /keys/server.crt /pki/ca.crt
cp /keys/server.crt /config/ca.crt
for filename in "$CXOP_CLIENT_ID_FILE" "$CXOP_CLIENT_SECRET_FILE"; do
  if [ ! -s "/config/$filename" ]; then openssl rand -hex 32 > "/config/$filename"; fi
done
bundle=/config/plugins/v3044
cp /demo/adapter.py /schema/proto/ap_v1alpha1.proto /schema/generated/ap_v1alpha1_pb2.py /schema/proto/clients.proto /schema/generated/clients_pb2.py /schema/proto/alerts.proto /schema/generated/alerts_pb2.py "$bundle/"
python /tools/schema_manifest.py "$bundle" --source "Local emulator with supplied alpha AP payload" --compiler "libprotoc 36.2" > "$bundle/manifest.json"
chown -R 10001:10001 /config /keys /pki /data
