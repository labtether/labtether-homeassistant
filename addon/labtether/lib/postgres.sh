#!/usr/bin/env bash
# Local PostgreSQL bootstrap and in-place PG 16 -> PG 18 upgrade helpers.

readonly PG_OLD_MAJOR="16"
readonly PG_TARGET_MAJOR="18"
readonly PG_OLD_BIN="/usr/libexec/postgresql16"
readonly PG_TARGET_BIN="/usr/libexec/postgresql18"
readonly PG_DATA_DIR="/data/postgres"
readonly PG_UPGRADE_STAGE_DIR="/data/postgres-upgrade-18"
readonly PG_BACKUP_DIR="/data/postgres-pre-18-backup"
readonly PG_UPGRADE_WORK_DIR="/run/postgresql/pg-upgrade-work"

PG_UPGRADED_FROM_16="false"

assert_safe_pg_dir() {
  local path="$1"

  if [[ -L "${path}" ]] || { [[ -e "${path}" ]] && [[ ! -d "${path}" ]]; }; then
    fail "refusing unsafe postgres directory ${path}"
  fi
}

pg_controldata_field() {
  local bindir="$1"
  local datadir="$2"
  local label="$3"

  su-exec postgres "${bindir}/pg_controldata" "${datadir}" 2>/dev/null \
    | awk -F: -v key="${label}" '$1 == key { sub(/^[^:]*:[[:space:]]*/, ""); print; exit }'
}

read_pg_major() {
  local version_file="$1"
  local value

  if [[ -L "${version_file}" ]] || [[ ! -f "${version_file}" ]]; then
    fail "refusing unsafe postgres version file ${version_file}"
  fi
  value="$(tr -d ' \r\n' < "${version_file}")"
  printf '%s' "${value}"
}

check_upgrade_disk_headroom() {
  local pgdata="$1"
  local old_kb avail_kb needed_kb old_mb avail_mb needed_mb

  old_kb="$(du -sk "${pgdata}" | awk '{print $1}')"
  avail_kb="$(df -Pk /data | awk 'NR==2 {print $4}')"
  if [[ ! "${old_kb}" =~ ^[0-9]+$ || ! "${avail_kb}" =~ ^[0-9]+$ ]]; then
    fail "could not determine disk space on /data before PostgreSQL upgrade"
  fi
  needed_kb="$(( (old_kb * 12) / 10 + 65536 ))"
  if (( avail_kb < needed_kb )); then
    old_mb="$(( (old_kb + 1023) / 1024 ))"
    avail_mb="$(( avail_kb / 1024 ))"
    needed_mb="$(( (needed_kb + 1023) / 1024 ))"
    fail "not enough free space on /data for PostgreSQL 16 to 18 upgrade (data ${old_mb} MiB, need ${needed_mb} MiB free, have ${avail_mb} MiB)"
  fi
}

ensure_pg16_clean_shutdown() {
  local pgdata="$1"
  local state

  state="$(pg_controldata_field "${PG_OLD_BIN}" "${pgdata}" "Database cluster state")"
  if [[ "${state}" == "shut down" ]]; then
    return
  fi

  log "local postgres 16 state is '${state:-unknown}'; running crash recovery before upgrade"
  if [[ -f "${pgdata}/postmaster.pid" && ! -L "${pgdata}/postmaster.pid" ]] \
    && ! pidof postgres >/dev/null 2>&1; then
    rm -f -- "${pgdata}/postmaster.pid"
  fi

  if ! su-exec postgres "${PG_OLD_BIN}/pg_ctl" \
    -D "${pgdata}" \
    -l /tmp/labtether-addon-pg16-recover.log \
    -o "-h '' -k ${POSTGRES_RUNTIME_DIR} -p 5432" \
    -w start >/dev/null 2>&1; then
    tail -n 40 /tmp/labtether-addon-pg16-recover.log >&2 || true
    fail "could not recover local postgres 16 before upgrade"
  fi
  if ! su-exec postgres "${PG_OLD_BIN}/pg_ctl" -D "${pgdata}" -m fast -w stop >/dev/null 2>&1; then
    tail -n 40 /tmp/labtether-addon-pg16-recover.log >&2 || true
    fail "could not cleanly stop local postgres 16 before upgrade"
  fi

  state="$(pg_controldata_field "${PG_OLD_BIN}" "${pgdata}" "Database cluster state")"
  if [[ "${state}" != "shut down" ]]; then
    fail "local postgres 16 is still '${state:-unknown}' after recovery; aborting upgrade"
  fi
}

print_pg_upgrade_diagnostics() {
  local work_dir="$1"
  local log_file

  if [[ -f /tmp/labtether-addon-pg-upgrade.log ]]; then
    tail -n 60 /tmp/labtether-addon-pg-upgrade.log >&2 || true
  fi
  for log_file in "${work_dir}"/pg_upgrade_output.d/*/log/*.log; do
    if [[ -f "${log_file}" ]]; then
      echo "[labtether-addon] --- ${log_file} ---" >&2
      tail -n 40 "${log_file}" >&2 || true
    fi
  done
}

verify_stage_pg18_cluster() {
  local stage_dir="$1"
  local version_ok

  if ! su-exec postgres "${PG_TARGET_BIN}/pg_ctl" \
    -D "${stage_dir}" \
    -l /tmp/labtether-addon-pg18-verify.log \
    -o "-h '' -k ${POSTGRES_RUNTIME_DIR} -p 5432" \
    -w start >/dev/null 2>&1; then
    tail -n 40 /tmp/labtether-addon-pg18-verify.log >&2 || true
    return 1
  fi
  version_ok="$(su-exec postgres "${PG_TARGET_BIN}/psql" \
    --no-psqlrc --no-password --tuples-only --no-align \
    -h "${POSTGRES_RUNTIME_DIR}" -p 5432 -U labtether -d postgres \
    --command="SELECT current_setting('server_version_num')::int >= 180000" 2>/dev/null || true)"
  su-exec postgres "${PG_TARGET_BIN}/pg_ctl" -D "${stage_dir}" -m fast -w stop >/dev/null 2>&1 || true
  [[ "${version_ok}" == "t" ]]
}

upgrade_local_postgres_16_to_18() {
  local pgdata="$1"
  local checksum_ver checksum_flag lc_collate lc_ctype
  local locale_args=()

  assert_safe_pg_dir "${PG_UPGRADE_STAGE_DIR}"
  assert_safe_pg_dir "${PG_BACKUP_DIR}"
  assert_safe_pg_dir "${PG_UPGRADE_WORK_DIR}"

  if [[ -e "${PG_BACKUP_DIR}" ]]; then
    fail "existing backup directory ${PG_BACKUP_DIR} found while ${pgdata} is still PostgreSQL ${PG_OLD_MAJOR}; inspect before retrying"
  fi

  check_upgrade_disk_headroom "${pgdata}"
  ensure_pg16_clean_shutdown "${pgdata}"

  checksum_ver="$(pg_controldata_field "${PG_OLD_BIN}" "${pgdata}" "Data page checksum version")"
  if [[ "${checksum_ver}" == "0" ]]; then
    checksum_flag="--no-data-checksums"
  else
    checksum_flag="--data-checksums"
  fi
  lc_collate="$(pg_controldata_field "${PG_OLD_BIN}" "${pgdata}" "LC_COLLATE")"
  lc_ctype="$(pg_controldata_field "${PG_OLD_BIN}" "${pgdata}" "LC_CTYPE")"
  if [[ -n "${lc_collate}" ]]; then
    locale_args+=("--lc-collate=${lc_collate}")
  fi
  if [[ -n "${lc_ctype}" ]]; then
    locale_args+=("--lc-ctype=${lc_ctype}")
  fi

  rm -rf -- "${PG_UPGRADE_STAGE_DIR}" "${PG_UPGRADE_WORK_DIR}"
  mkdir -p "${PG_UPGRADE_STAGE_DIR}" "${PG_UPGRADE_WORK_DIR}"
  chown postgres:postgres "${PG_UPGRADE_STAGE_DIR}" "${PG_UPGRADE_WORK_DIR}"
  chmod 0700 "${PG_UPGRADE_STAGE_DIR}" "${PG_UPGRADE_WORK_DIR}"

  log "initializing staged PostgreSQL ${PG_TARGET_MAJOR} cluster (${checksum_flag})"
  if ! su-exec postgres "${PG_TARGET_BIN}/initdb" \
    -D "${PG_UPGRADE_STAGE_DIR}" \
    -U labtether \
    --auth=trust \
    "${checksum_flag}" \
    "${locale_args[@]}" >/tmp/labtether-addon-pg18-initdb.log 2>&1; then
    tail -n 40 /tmp/labtether-addon-pg18-initdb.log >&2 || true
    rm -rf -- "${PG_UPGRADE_STAGE_DIR}" "${PG_UPGRADE_WORK_DIR}"
    fail "could not initialize staged PostgreSQL ${PG_TARGET_MAJOR} cluster"
  fi

  log "upgrading local postgres from ${PG_OLD_MAJOR} to ${PG_TARGET_MAJOR}"
  if ! (
    cd "${PG_UPGRADE_WORK_DIR}"
    su-exec postgres "${PG_TARGET_BIN}/pg_upgrade" \
      --old-bindir="${PG_OLD_BIN}" \
      --new-bindir="${PG_TARGET_BIN}" \
      --old-datadir="${pgdata}" \
      --new-datadir="${PG_UPGRADE_STAGE_DIR}" \
      --username=labtether \
      --socketdir="${POSTGRES_RUNTIME_DIR}" \
      --old-options="-c listen_addresses=''" \
      --new-options="-c listen_addresses=''"
  ) >/tmp/labtether-addon-pg-upgrade.log 2>&1; then
    print_pg_upgrade_diagnostics "${PG_UPGRADE_WORK_DIR}"
    rm -rf -- "${PG_UPGRADE_STAGE_DIR}" "${PG_UPGRADE_WORK_DIR}"
    fail "PostgreSQL ${PG_OLD_MAJOR} to ${PG_TARGET_MAJOR} pg_upgrade failed; original cluster left untouched at ${pgdata}"
  fi

  {
    echo "listen_addresses = '127.0.0.1'"
    echo "port = 5432"
  } >> "${PG_UPGRADE_STAGE_DIR}/postgresql.conf"

  if ! verify_stage_pg18_cluster "${PG_UPGRADE_STAGE_DIR}"; then
    rm -rf -- "${PG_UPGRADE_STAGE_DIR}" "${PG_UPGRADE_WORK_DIR}"
    fail "staged PostgreSQL ${PG_TARGET_MAJOR} cluster failed pre-swap check; original cluster left untouched at ${pgdata}"
  fi

  mv "${pgdata}" "${PG_BACKUP_DIR}"
  if ! mv "${PG_UPGRADE_STAGE_DIR}" "${pgdata}"; then
    mv "${PG_BACKUP_DIR}" "${pgdata}" || true
    rm -rf -- "${PG_UPGRADE_WORK_DIR}"
    fail "failed to activate upgraded PostgreSQL ${PG_TARGET_MAJOR} directory; restored original cluster"
  fi

  rm -rf -- "${PG_UPGRADE_WORK_DIR}"
  PG_UPGRADED_FROM_16="true"
}

recover_interrupted_pg_swap() {
  local pgdata="$1"

  if [[ -e "${pgdata}" ]] || [[ ! -f "${PG_UPGRADE_STAGE_DIR}/PG_VERSION" ]] \
    || [[ ! -f "${PG_BACKUP_DIR}/PG_VERSION" ]]; then
    return
  fi
  if [[ "$(read_pg_major "${PG_UPGRADE_STAGE_DIR}/PG_VERSION")" == "${PG_TARGET_MAJOR}" ]] \
    && [[ "$(read_pg_major "${PG_BACKUP_DIR}/PG_VERSION")" == "${PG_OLD_MAJOR}" ]]; then
    log "completing interrupted PostgreSQL ${PG_OLD_MAJOR} to ${PG_TARGET_MAJOR} directory swap"
    mv "${PG_UPGRADE_STAGE_DIR}" "${pgdata}"
    PG_UPGRADED_FROM_16="true"
  fi
}

start_local_postgres() {
  local pgdata="${PG_DATA_DIR}"
  local pg_version version_ok

  assert_safe_pg_dir "${pgdata}"
  assert_safe_pg_dir "${PG_UPGRADE_STAGE_DIR}"
  assert_safe_pg_dir "${PG_BACKUP_DIR}"
  assert_safe_pg_dir "${POSTGRES_RUNTIME_DIR}"

  recover_interrupted_pg_swap "${pgdata}"

  mkdir -p "${pgdata}"
  chown -RhP postgres:postgres "${pgdata}"
  chmod 0700 "${pgdata}"

  mkdir -p "${POSTGRES_RUNTIME_DIR}"
  chown postgres:postgres "${POSTGRES_RUNTIME_DIR}"
  chmod 0750 "${POSTGRES_RUNTIME_DIR}"

  if [[ ! -e "${pgdata}/PG_VERSION" ]]; then
    log "initializing local postgres ${PG_TARGET_MAJOR} data directory"
    su-exec postgres "${PG_TARGET_BIN}/initdb" -D "${pgdata}" -U labtether --auth=trust >/dev/null
    {
      echo "listen_addresses = '127.0.0.1'"
      echo "port = 5432"
    } >> "${pgdata}/postgresql.conf"
  else
    pg_version="$(read_pg_major "${pgdata}/PG_VERSION")"
    case "${pg_version}" in
      "${PG_OLD_MAJOR}")
        upgrade_local_postgres_16_to_18 "${pgdata}"
        ;;
      "${PG_TARGET_MAJOR}")
        if [[ -e "${PG_UPGRADE_STAGE_DIR}" ]]; then
          rm -rf -- "${PG_UPGRADE_STAGE_DIR}"
        fi
        ;;
      *)
        fail "unsupported local postgres major version '${pg_version}' in ${pgdata}; expected ${PG_OLD_MAJOR} or ${PG_TARGET_MAJOR}"
        ;;
    esac
  fi

  log "starting local postgres ${PG_TARGET_MAJOR}"
  su-exec postgres "${PG_TARGET_BIN}/postgres" -D "${pgdata}" -h 127.0.0.1 -p 5432 >/tmp/labtether-addon-postgres.log 2>&1 &
  # Consumed by cleanup() in run.sh when the bootstrap exits.
  # shellcheck disable=SC2034
  PG_PID=$!

  local tries=0
  until "${PG_TARGET_BIN}/pg_isready" -h 127.0.0.1 -p 5432 -U labtether >/dev/null 2>&1; do
    tries=$((tries + 1))
    if (( tries > 160 )); then
      fail "local postgres did not become ready"
    fi
    sleep 0.25
  done

  su-exec postgres "${PG_TARGET_BIN}/createdb" -h 127.0.0.1 -p 5432 -U labtether labtether >/dev/null 2>&1 || true
  version_ok="$(su-exec postgres "${PG_TARGET_BIN}/psql" \
    --no-psqlrc --no-password --tuples-only --no-align \
    -h 127.0.0.1 -p 5432 -U labtether -d labtether \
    --command="SELECT current_setting('server_version_num')::int >= 180000" 2>/dev/null || true)"
  if [[ "${version_ok}" != "t" ]]; then
    fail "local postgres did not report server version >= ${PG_TARGET_MAJOR}"
  fi

  if [[ "${PG_UPGRADED_FROM_16}" == "true" ]]; then
    su-exec postgres "${PG_TARGET_BIN}/vacuumdb" \
      -h 127.0.0.1 -p 5432 -U labtether \
      --all --analyze-in-stages --missing-stats-only >/dev/null 2>&1 || true
  fi
  if [[ -d "${PG_BACKUP_DIR}" && ! -L "${PG_BACKUP_DIR}" ]]; then
    rm -rf -- "${PG_BACKUP_DIR}"
    log "PostgreSQL ${PG_OLD_MAJOR} to ${PG_TARGET_MAJOR} upgrade complete; removed temporary backup ${PG_BACKUP_DIR}"
  fi
}
