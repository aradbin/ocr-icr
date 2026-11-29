#!/bin/bash
# PostgreSQL with TLS (ADR 0033): its key must belong to the server's user with mode 0600, so it
# is copied from the read-only secret (group-readable) to the tmpfs before the official entrypoint
# starts the server. Runs as the postgres user (compose.yaml), never as root.
set -euo pipefail
install -m 0600 /run/secrets/postgres.key /var/run/postgresql/server.key
install -m 0644 /run/secrets/postgres.crt /var/run/postgresql/server.crt
exec docker-entrypoint.sh postgres \
  -c ssl=on \
  -c ssl_cert_file=/var/run/postgresql/server.crt \
  -c ssl_key_file=/var/run/postgresql/server.key \
  -c ssl_min_protocol_version=TLSv1.2 \
  -c password_encryption=scram-sha-256 \
  -c hba_file=/etc/ocricr/pg_hba.conf
