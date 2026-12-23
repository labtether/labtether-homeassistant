#!/usr/bin/env bash
# Detects a LabTether 2.0 PostgreSQL schema and moves local add-on databases to
# v3 via `labtether-hub-rs import-v2`, preserving an untouched 2.0 copy.

readonly V2_BACKUP_DB="labtether_v2_backup"

database_is_v2_schema() {
  local dsn="$1"
  local answer

  answer="$(PGCONNECT_TIMEOUT=10 "${PG_TARGET_BIN}/psql" \
    --no-psqlrc --no-password --tuples-only --no-align \
    --dbname="${dsn}" \
    --command="SELECT (to_regclass('_sqlx_migrations') IS NULL) AND (
      SELECT count(*) = 3 FROM information_schema.columns
      WHERE table_schema = current_schema()
        AND table_name = 'schema_migrations'
        AND column_name IN ('version', 'name', 'checksum')
    )" 2>/dev/null)" || return 1
  [[ "${answer}" == "t" ]]
}

migrate_v2_database_if_needed() {
  local hub_uid hub_gid backup_exists v2_dsn

  if ! database_is_v2_schema "${DATABASE_URL}"; then
    return
  fi

  if [[ "${DATABASE_MODE:-}" != "local" ]]; then
    fail "database_url points to a LabTether 2.0 database; create an empty v3 database and migrate it with 'labtether-hub-rs import-v2' before updating database_url"
  fi

  backup_exists="$(run_as_postgres "${PG_TARGET_BIN}/psql" \
    --no-psqlrc --no-password --tuples-only --no-align \
    -h 127.0.0.1 -p 5432 -U labtether -d postgres \
    --command="SELECT EXISTS (SELECT 1 FROM pg_database WHERE datname = '${V2_BACKUP_DB}')" 2>/dev/null || true)"
  if [[ "${backup_exists}" == "t" ]]; then
    fail "local database ${V2_BACKUP_DB} already exists while labtether still holds a 2.0 schema; inspect before retrying"
  fi

  log "detected a LabTether 2.0 local database; moving it to v3 with import-v2"
  run_as_postgres "${PG_TARGET_BIN}/psql" \
    --no-psqlrc --no-password -v ON_ERROR_STOP=1 \
    -h 127.0.0.1 -p 5432 -U labtether -d postgres \
    --command="ALTER DATABASE labtether RENAME TO ${V2_BACKUP_DB};" >/dev/null
  if ! run_as_postgres "${PG_TARGET_BIN}/createdb" -h 127.0.0.1 -p 5432 -U labtether labtether >/dev/null; then
    run_as_postgres "${PG_TARGET_BIN}/psql" --no-psqlrc --no-password \
      -h 127.0.0.1 -p 5432 -U labtether -d postgres \
      --command="ALTER DATABASE ${V2_BACKUP_DB} RENAME TO labtether;" >/dev/null 2>&1 || true
    fail "could not create empty v3 database before import-v2; restored original 2.0 database"
  fi

  v2_dsn="postgres://labtether@127.0.0.1:5432/${V2_BACKUP_DB}?sslmode=disable"
  hub_uid="$(id -u "${HUB_USER}")"
  hub_gid="$(id -g "${HUB_GROUP}")"

  if ! env \
    "LABTETHER_V2_DATABASE_URL=${v2_dsn}" \
    "LABTETHER_V2_ENCRYPTION_KEY=${LABTETHER_ENCRYPTION_KEY}" \
    setpriv --reuid="${hub_uid}" --regid="${hub_gid}" --clear-groups -- \
      /usr/local/bin/labtether-hub-rs import-v2; then
    run_as_postgres "${PG_TARGET_BIN}/dropdb" --if-exists -h 127.0.0.1 -p 5432 -U labtether labtether >/dev/null 2>&1 || true
    run_as_postgres "${PG_TARGET_BIN}/psql" --no-psqlrc --no-password \
      -h 127.0.0.1 -p 5432 -U labtether -d postgres \
      --command="ALTER DATABASE ${V2_BACKUP_DB} RENAME TO labtether;" >/dev/null 2>&1 || true
    fail "LabTether 2.0 to v3 database import failed; restored original 2.0 database untouched"
  fi

  log "moved local LabTether 2.0 database to v3; untouched 2.0 copy kept in local database ${V2_BACKUP_DB}"
}
