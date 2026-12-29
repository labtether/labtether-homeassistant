#!/usr/bin/env bash
set -Eeuo pipefail

readonly OPTIONS_FILE="/data/options.json"
readonly STATE_DIR="/data/labtether-addon"
readonly ROOT_STATE_DIR="/data/labtether-addon-root"
readonly LEGACY_STATE_ENV_FILE="${STATE_DIR}/runtime.env"
readonly STATE_JSON_FILE="${ROOT_STATE_DIR}/runtime.json"
readonly GENERATED_FILE="${ROOT_STATE_DIR}/generated-credentials.txt"
readonly HUB_USER="labtether"
readonly HUB_GROUP="labtether"
readonly HUB_CERTS_DIR="/data/certs"
readonly HUB_AGENT_RELEASE_DIR="/data/agent-release"
readonly HUB_BACKUPS_DIR="/data/backups"
readonly HUB_RUNTIME_DIR="/run/labtether"
readonly HUB_CA_SHARE_DIR="/ca"
readonly HUB_HOME_DIR="/home/labtether"
readonly POSTGRES_RUNTIME_DIR="/run/postgresql"
readonly LOCAL_DATABASE_URL="postgres://labtether@127.0.0.1:5432/labtether?sslmode=disable"

# Preserve process-level configuration before loading legacy runtime state.
readonly PROCESS_ADMIN_PASSWORD="${LABTETHER_ADMIN_PASSWORD:-}"
readonly PROCESS_DATABASE_URL="${DATABASE_URL:-}"

log() {
  echo "[labtether-addon] $*"
}

fail() {
  log "ERROR: $*"
  exit 1
}

# shellcheck source=addon/labtether/lib/runtime-state.sh
source /usr/local/lib/labtether-addon/runtime-state.sh
# shellcheck source=addon/labtether/lib/postgres.sh
source /usr/local/lib/labtether-addon/postgres.sh
# shellcheck source=addon/labtether/lib/migrate-v2.sh
source /usr/local/lib/labtether-addon/migrate-v2.sh

if [[ "$(id -u)" != "0" ]]; then
  fail "the add-on bootstrap must start as root so it can prepare mounted volumes"
fi
if ! id "${HUB_USER}" >/dev/null 2>&1 || [[ "$(id -u "${HUB_USER}")" == "0" ]]; then
  fail "dedicated unprivileged account ${HUB_USER} is missing or unsafe"
fi

if [[ -L "/data" ]] || [[ ! -d "/data" ]]; then
  fail "/data must be a real directory"
fi
for state_dir in "${STATE_DIR}" "${ROOT_STATE_DIR}"; do
  if [[ -L "${state_dir}" ]] || { [[ -e "${state_dir}" ]] && [[ ! -d "${state_dir}" ]]; }; then
    fail "refusing unsafe state directory ${state_dir}"
  fi
done
chown root:root /data
chmod 0711 /data

prepare_owned_tree() {
  local path="$1"
  local mode="$2"

  if [[ -L "${path}" ]] || { [[ -e "${path}" ]] && [[ ! -d "${path}" ]]; }; then
    fail "refusing unsafe runtime directory ${path}"
  fi
  mkdir -p "${path}"
  # -P prevents traversal through symlinked directories in persisted data and
  # -h changes a symlink inode rather than anything it may reference.
  chown -RhP "${HUB_USER}:${HUB_GROUP}" "${path}"
  chmod "${mode}" "${path}"
}

prepare_root_tree() {
  local path="$1"
  local mode="$2"

  if [[ -L "${path}" ]] || { [[ -e "${path}" ]] && [[ ! -d "${path}" ]]; }; then
    fail "refusing unsafe root state directory ${path}"
  fi
  mkdir -p "${path}"
  chown -RhP root:root "${path}"
  chmod "${mode}" "${path}"
}

prepare_state_secrets() {
  local path

  prepare_owned_tree "${STATE_DIR}" 0700
  prepare_root_tree "${ROOT_STATE_DIR}" 0700
  if [[ -L "${LEGACY_STATE_ENV_FILE}" ]]; then
    fail "refusing symlinked state file ${LEGACY_STATE_ENV_FILE}"
  fi
  if [[ -e "${LEGACY_STATE_ENV_FILE}" ]]; then
    if [[ ! -f "${LEGACY_STATE_ENV_FILE}" ]]; then
      fail "state path ${LEGACY_STATE_ENV_FILE} must be a regular file"
    fi
    chown "${HUB_USER}:${HUB_GROUP}" "${LEGACY_STATE_ENV_FILE}"
    chmod 600 "${LEGACY_STATE_ENV_FILE}"
  fi
  for path in "${STATE_JSON_FILE}" "${GENERATED_FILE}"; do
    if [[ -L "${path}" ]]; then
      fail "refusing symlinked state file ${path}"
    fi
    if [[ -e "${path}" ]]; then
      if [[ ! -f "${path}" ]]; then
        fail "state path ${path} must be a regular file"
      fi
      chown root:root "${path}"
      chmod 600 "${path}"
    fi
  done
}

cleanup_obsolete_v2_setup_files() {
  local path
  for path in \
    "${STATE_DIR}/setup-token" \
    "${STATE_DIR}/setup-token-option.sha256" \
    "${STATE_DIR}/setup-token-issued.sha256" \
    "${ROOT_STATE_DIR}/setup-token-option.sha256" \
    "${ROOT_STATE_DIR}/setup-token-issued.sha256"; do
    if [[ -f "${path}" && ! -L "${path}" ]]; then
      rm -f -- "${path}"
    fi
  done
}

prepare_hub_runtime() {
  # Keep the volume root owned by root and non-listable. The hub receives only
  # the narrowly scoped subdirectories it must mutate; postgres keeps its own
  # independently owned data tree.
  prepare_state_secrets
  prepare_owned_tree "${HUB_CERTS_DIR}" 0700
  prepare_owned_tree "${HUB_AGENT_RELEASE_DIR}" 0700
  prepare_owned_tree "${HUB_BACKUPS_DIR}" 0700
  prepare_owned_tree "${HUB_RUNTIME_DIR}" 0700
  prepare_owned_tree "${HUB_CA_SHARE_DIR}" 0750
  prepare_owned_tree "${HUB_HOME_DIR}" 0700
  prepare_owned_tree "${HUB_RUNTIME_DIR}/tmp" 0700
}

stage_external_tls_files() {
  local source_cert="${LABTETHER_TLS_CERT:-}"
  local source_key="${LABTETHER_TLS_KEY:-}"
  local staged_cert="${HUB_RUNTIME_DIR}/external-tls/server.crt"
  local staged_key="${HUB_RUNTIME_DIR}/external-tls/server.key"

  if [[ -z "${source_cert}" && -z "${source_key}" ]]; then
    return
  fi
  if [[ -z "${source_cert}" || -z "${source_key}" ]]; then
    fail "LABTETHER_TLS_CERT and LABTETHER_TLS_KEY must be configured together"
  fi
  if [[ -L "${source_cert}" || -L "${source_key}" ]] \
    || [[ ! -f "${source_cert}" || ! -f "${source_key}" ]]; then
    fail "external TLS certificate and key must be regular, non-symlinked files"
  fi

  prepare_owned_tree "${HUB_RUNTIME_DIR}/external-tls" 0700
  install -m 0640 -o "${HUB_USER}" -g "${HUB_GROUP}" "${source_cert}" "${staged_cert}"
  install -m 0600 -o "${HUB_USER}" -g "${HUB_GROUP}" "${source_key}" "${staged_key}"
  export LABTETHER_TLS_CERT="${staged_cert}"
  export LABTETHER_TLS_KEY="${staged_key}"
}

read_option_string() {
  local key="$1"
  jq -r --arg key "${key}" '.[$key] // ""' "${OPTIONS_FILE}"
}

read_option_bool() {
  local key="$1"
  local fallback="$2"
  if [[ ! -f "${OPTIONS_FILE}" ]]; then
    echo "${fallback}"
    return
  fi
  jq -r --arg key "${key}" --arg fallback "${fallback}" '
    if has($key) then
      if .[$key] == true then "true" else "false" end
    else
      $fallback
    end
  ' "${OPTIONS_FILE}"
}

generate_hex_token() {
  od -An -tx1 -N32 /dev/urandom | tr -d ' \n'
}

generate_base64_key() {
  head -c 32 /dev/urandom | base64 | tr -d '\n'
}

require_options_file() {
  if [[ -L "${OPTIONS_FILE}" ]] || [[ ! -f "${OPTIONS_FILE}" ]]; then
    fail "missing ${OPTIONS_FILE}; install via Home Assistant add-on options"
  fi
  chown root:root "${OPTIONS_FILE}"
  chmod 600 "${OPTIONS_FILE}"
}

require_or_generate() {
  local key="$1"
  local option_value="$2"
  local existing_value="$3"
  local auto_generate="$4"
  local generator="$5"
  local output_variable="$6"

  local value
  value="${option_value}"
  if [[ -z "${value}" ]]; then
    value="${existing_value}"
  fi

  if [[ -z "${value}" ]]; then
    if [[ "${auto_generate}" != "true" ]]; then
      fail "${key} is required when auto_generate_credentials=false"
    fi
    value="$(${generator})"
    GENERATED_KEYS+=("${key}")
  fi

  persist_state_value "${key}" "${value}"
  printf -v "${output_variable}" '%s' "${value}"
}

write_generated_summary() {
  local tmp

  if (( ${#GENERATED_KEYS[@]} == 0 )); then
    return
  fi
  if [[ -L "${GENERATED_FILE}" ]]; then
    fail "refusing symlinked generated-credentials file ${GENERATED_FILE}"
  fi
  umask 077
  tmp="$(mktemp "${ROOT_STATE_DIR}/.generated-credentials.XXXXXX")"
  {
    echo "Generated on: $(date -u +"%Y-%m-%dT%H:%M:%SZ")"
    echo ""
    for key in "${GENERATED_KEYS[@]}"; do
      echo "${key}=${!key}"
    done
    echo ""
    echo "Store these values securely."
  } > "${tmp}"
  chmod 600 "${tmp}"
  mv "${tmp}" "${GENERATED_FILE}"
  log "generated credentials saved to ${GENERATED_FILE}; logs never show secret values"
}

cleanup() {
  if [[ -n "${PG_PID:-}" ]] && kill -0 "${PG_PID}" >/dev/null 2>&1; then
    kill "${PG_PID}" >/dev/null 2>&1 || true
    wait "${PG_PID}" || true
  fi
}

trap cleanup EXIT

require_options_file
prepare_state_secrets
migrate_legacy_state
load_state_json
cleanup_obsolete_v2_setup_files

AUTO_GENERATE="$(read_option_bool "auto_generate_credentials" "true")"
OWNER_TOKEN_OPT="$(read_option_string "labtether_owner_token")"
ADMIN_PASSWORD_OPT="$(read_option_string "labtether_admin_password")"
ENCRYPTION_KEY_OPT="$(read_option_string "encryption_key")"
DATABASE_URL_OPT="$(read_option_string "database_url")"
if jq -e 'has("tls") and (.tls != null)' "${OPTIONS_FILE}" >/dev/null 2>&1; then
  if [[ "$(read_option_bool "tls" "true")" == "true" ]]; then
    TLS_MODE_OPT="auto"
  else
    TLS_MODE_OPT="disabled"
  fi
else
  TLS_MODE_OPT="$(read_option_string "tls_mode")"
fi
EXTERNAL_URL_OPT="$(read_option_string "external_url")"

GENERATED_KEYS=()

require_or_generate "LABTETHER_OWNER_TOKEN" "${OWNER_TOKEN_OPT}" "${LABTETHER_OWNER_TOKEN:-}" "${AUTO_GENERATE}" generate_hex_token LABTETHER_OWNER_TOKEN
require_or_generate "LABTETHER_ENCRYPTION_KEY" "${ENCRYPTION_KEY_OPT}" "${LABTETHER_ENCRYPTION_KEY:-}" "${AUTO_GENERATE}" generate_base64_key LABTETHER_ENCRYPTION_KEY

# An absent admin password leaves owner creation to the browser setup screen
# (authenticated with LABTETHER_OWNER_TOKEN).
LABTETHER_ADMIN_PASSWORD="${ADMIN_PASSWORD_OPT:-${PROCESS_ADMIN_PASSWORD}}"

# Ensure base64 key decodes to 32 bytes before touching Postgres or starting Hub.
if ! decoded_len=$(printf '%s' "${LABTETHER_ENCRYPTION_KEY}" | base64 -d 2>/dev/null | wc -c | tr -d ' '); then
  fail "LABTETHER_ENCRYPTION_KEY must be valid base64"
fi
if [[ "${decoded_len}" != "32" ]]; then
  fail "LABTETHER_ENCRYPTION_KEY must decode to 32 bytes"
fi

if [[ -n "${DATABASE_URL_OPT}" ]]; then
  DATABASE_URL="${DATABASE_URL_OPT}"
  DATABASE_MODE="external"
  persist_state_value "DATABASE_URL" "${DATABASE_URL}"
  persist_state_value "DATABASE_MODE" "${DATABASE_MODE}"
elif [[ -n "${PROCESS_DATABASE_URL}" ]]; then
  DATABASE_URL="${PROCESS_DATABASE_URL}"
  DATABASE_MODE="external"
  persist_state_value "DATABASE_URL" "${DATABASE_URL}"
  persist_state_value "DATABASE_MODE" "${DATABASE_MODE}"
else
  DATABASE_URL="${DATABASE_URL:-}"
fi

if [[ -z "${DATABASE_URL_OPT}" && -z "${PROCESS_DATABASE_URL}" ]] \
  && { [[ -z "${DATABASE_URL}" ]] || [[ "${DATABASE_MODE:-}" == "local" ]] \
    || [[ "${DATABASE_URL}" == "${LOCAL_DATABASE_URL}" ]]; }; then
  start_local_postgres
  DATABASE_URL="${LOCAL_DATABASE_URL}"
  DATABASE_MODE="local"
  persist_state_value "DATABASE_URL" "${DATABASE_URL}"
  persist_state_value "DATABASE_MODE" "${DATABASE_MODE}"
fi
if [[ -z "${DATABASE_URL}" ]]; then
  fail "database_url resolved to an empty value"
fi

if [[ -z "${TLS_MODE_OPT}" ]]; then
  TLS_MODE_OPT="auto"
fi

# Export runtime env expected by the v3 Rust Hub. Clear LABTETHER_LISTEN_ADDR so
# both HTTPS and plain HTTP bind port 8443, matching [PORT:8443] in webui.
unset LABTETHER_LISTEN_ADDR || true
export LABTETHER_HTTP_PORT=8443
export LABTETHER_HTTPS_PORT=8443
export LABTETHER_TLS_MODE="${TLS_MODE_OPT}"
export LABTETHER_TLS_STRICT_PQ=true

external_url_pattern='^https://[]A-Za-z0-9.:[-]+/?$'
if [[ -n "${EXTERNAL_URL_OPT}" ]]; then
  if [[ "${EXTERNAL_URL_OPT}" =~ ${external_url_pattern} ]]; then
    export LABTETHER_EXTERNAL_URL="${EXTERNAL_URL_OPT%/}"
  else
    log "external_url ignored: use https://host or https://host:port with no path"
  fi
fi

export LABTETHER_DATA_DIR=/data
export LABTETHER_CA_SHARE_DIR="${HUB_CA_SHARE_DIR}"
export LABTETHER_ENV=production
export LABTETHER_OWNER_TOKEN
export LABTETHER_API_TOKEN="${LABTETHER_OWNER_TOKEN}"
export LABTETHER_ENCRYPTION_KEY
export DATABASE_URL
if [[ -n "${LABTETHER_ADMIN_PASSWORD}" ]]; then
  export LABTETHER_ADMIN_PASSWORD
else
  unset LABTETHER_ADMIN_PASSWORD || true
fi

write_generated_summary
prepare_hub_runtime
stage_external_tls_files
migrate_v2_database_if_needed

export HOME="${HUB_HOME_DIR}"
export TMPDIR="${HUB_RUNTIME_DIR}/tmp"

hub_uid="$(id -u "${HUB_USER}")"
hub_gid="$(id -g "${HUB_GROUP}")"

log "starting LabTether hub as ${HUB_USER} (uid=${hub_uid}, tls_mode=${LABTETHER_TLS_MODE})"
cd /
exec setpriv --reuid="${hub_uid}" --regid="${hub_gid}" --clear-groups -- /usr/local/bin/labtether-hub-rs
