#!/bin/bash
# First start only (docker-entrypoint-initdb.d): the database and its two login roles (ADR 0020).
# ocricr_migrator owns the schema and runs migrations; ocricr_service is the application's login,
# a member of ocricr_app (created by migration 0001) that can never bypass row-level security.
set -euo pipefail
migrator="$(tr -d '\n' < /run/secrets/db_migrator_password)"
app="$(tr -d '\n' < /run/secrets/db_app_password)"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v migrator="$migrator" -v app="$app" <<'SQL'
CREATE ROLE ocricr_migrator LOGIN PASSWORD :'migrator';
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ocricr_app') THEN
    CREATE ROLE ocricr_app NOLOGIN NOBYPASSRLS;
  END IF;
END $$;
CREATE ROLE ocricr_service LOGIN NOBYPASSRLS PASSWORD :'app' IN ROLE ocricr_app;
CREATE DATABASE ocricr OWNER ocricr_migrator ENCODING 'UTF8' TEMPLATE template0;
\connect ocricr
ALTER SCHEMA public OWNER TO ocricr_migrator;
REVOKE ALL ON DATABASE ocricr FROM PUBLIC;
GRANT CONNECT ON DATABASE ocricr TO ocricr_migrator, ocricr_service;
SQL
