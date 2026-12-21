#!/usr/bin/env bash
set -Eeuo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly REPO_ROOT
# ADDON_TEST_HUB_IMAGE tests the add-on against a candidate Hub image before
# that Hub is released. It must be pinned by digest, like the default.
readonly HUB_IMAGE="${ADDON_TEST_HUB_IMAGE:-ghcr.io/labtether/labtether:v1.7.1@sha256:1768b00578f0e6a35d453cd6eab38ac6578d13c02605e0901a8c277b8edd81b2}"
# ADDON_TEST_PREBUILT_IMAGE lets CI build with Buildx GHA caching before running checks.
readonly IMAGE_TAG="${ADDON_TEST_PREBUILT_IMAGE:-labtether-ha-addon-security-test:$$-${RANDOM}}"
readonly CONTAINER_NAME="labtether-ha-addon-security-$$-${RANDOM}"
readonly DATA_VOLUME="labtether-ha-addon-security-data-$$-${RANDOM}"
readonly ENV_TEST_ORIGIN="https://ltqa-env.invalid:8443"
readonly OPTION_TEST_HOST="ltqa-option.invalid"
OWNER_TOKEN="$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')"
readonly OWNER_TOKEN
SETUP_TOKEN="$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')"
readonly SETUP_TOKEN
ENCRYPTION_KEY="$(head -c 32 /dev/urandom | base64 | tr -d '\n')"
readonly ENCRYPTION_KEY
VALIDATOR_LOG_DIR="$(mktemp -d "${TMPDIR:-/tmp}/labtether-validator-logs.XXXXXX")"
readonly VALIDATOR_LOG_DIR

cleanup() {
  docker rm -f "${CONTAINER_NAME}" >/dev/null 2>&1 || true
  docker volume rm "${DATA_VOLUME}" >/dev/null 2>&1 || true
  rm -rf -- "${VALIDATOR_LOG_DIR}"
  if [[ -z "${ADDON_TEST_PREBUILT_IMAGE:-}" ]]; then
    docker image rm -f "${IMAGE_TAG}" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

docker_arch="$(docker info --format '{{.Architecture}}')"
case "${docker_arch}" in
  amd64 | x86_64)
    build_from="ghcr.io/home-assistant/amd64-base:3.24@sha256:20d9028d56eaa3dd3013f6e0a7957b4911e4c71e14f85d1f609bba4fe429e84a"
    mutable_build_from="ghcr.io/home-assistant/amd64-base:3.24"
    ;;
  arm64 | aarch64)
    build_from="ghcr.io/home-assistant/aarch64-base:3.24@sha256:aacbf5d8c17fe5682b0d0bc5a523cd14cbd5481bd9124eb312d8aa2e9d796840"
    mutable_build_from="ghcr.io/home-assistant/aarch64-base:3.24"
    ;;
  *)
    echo "unsupported Docker architecture: ${docker_arch}" >&2
    exit 1
    ;;
esac

validator_pids=()
validator_logs=()
validator_labels=()

start_negative_validator_check() {
  local label="$1"
  local log_file="$2"
  local base_ref="$3"
  local hub_ref="${4:-}"
  local args=(
    --quiet
    --target reference-validator
    --build-arg "BUILD_FROM=${base_ref}"
    --file "${REPO_ROOT}/addon/labtether/Dockerfile"
  )
  if [[ -n "${hub_ref}" ]]; then
    args+=(--build-arg "HUB_IMAGE=${hub_ref}")
  fi
  docker build "${args[@]}" "${REPO_ROOT}" >"${log_file}" 2>&1 &
  validator_pids+=("$!")
  validator_logs+=("${log_file}")
  validator_labels+=("${label}")
}

wait_negative_validator_checks() {
  local failed=0
  local i rc
  for i in "${!validator_pids[@]}"; do
    rc=0
    if wait "${validator_pids[$i]}"; then
      echo "${validator_labels[$i]} was unexpectedly accepted" >&2
      cat "${validator_logs[$i]}" >&2 || true
      failed=1
      continue
    else
      rc=$?
    fi
    if ! grep -Eq 'immutable-inputs-verified|reference-validator|did not complete successfully: exit code: [1-9]|returned a non-zero code: [1-9]' "${validator_logs[$i]}"; then
      echo "${validator_labels[$i]} failed (exit ${rc}) without validator rejection:" >&2
      cat "${validator_logs[$i]}" >&2 || true
      failed=1
    fi
  done
  if [[ "${failed}" -ne 0 ]]; then
    exit 1
  fi
}

# Print the hub PID once the add-on has started it, or stop the test.
wait_for_hub_pid() {
  local label="$1"
  local pid=""
  for _ in $(seq 1 360); do
    pid="$(docker exec "${CONTAINER_NAME}" pidof labtether 2>/dev/null || true)"
    if [[ -n "${pid}" ]]; then
      printf '%s\n' "${pid}"
      return 0
    fi
    if [[ "$(docker inspect --format '{{.State.Running}}' "${CONTAINER_NAME}")" != "true" ]]; then
      echo "add-on container stopped before the hub started (${label})" >&2
      docker logs "${CONTAINER_NAME}" >&2
      exit 1
    fi
    sleep 0.25
  done
  echo "hub process did not start (${label})" >&2
  docker logs "${CONTAINER_NAME}" >&2
  exit 1
}

# The owner setup screen is part of the web console. It must answer over HTTPS
# on its published port and reach the Hub through its own certificate check.
wait_for_console() {
  for _ in $(seq 1 240); do
    if docker exec "${CONTAINER_NAME}" sh -c "curl --disable --insecure --silent --fail --max-time 5 \
      --noproxy '*' https://127.0.0.1:3000/api/auth/bootstrap/status | jq -e 'type == \"object\"'" \
      >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.25
  done
  echo "web console did not answer over HTTPS on port 3000" >&2
  docker logs "${CONTAINER_NAME}" >&2
  exit 1
}

# Finish first-run setup through the console, as the owner would, and print
# the HTTP status. The hub creates the first user and removes the token itself.
console_first_run_setup() {
  docker exec --interactive --user 10001:10001 "${CONTAINER_NAME}" \
    bash -se -o pipefail <<'SH'
password="$(od -An -tx1 -N24 /dev/urandom | tr -d ' \n')"
jq -n --rawfile token /data/labtether-addon/setup-token --arg password "${password}" \
  '{username: "ltqa-owner", password: $password, setup_token: $token}' \
  | curl --disable --insecure --silent --max-time 15 --noproxy '*' \
    --output /dev/null --write-out '%{http_code}' \
    --header 'Content-Type: application/json' \
    --header 'Origin: https://127.0.0.1:3000' \
    --data @- https://127.0.0.1:3000/api/auth/bootstrap
SH
}

start_negative_validator_check "mutable BUILD_FROM reference" "${VALIDATOR_LOG_DIR}/mutable-base.log" "${mutable_build_from}" "${HUB_IMAGE}"
start_negative_validator_check "mutable HUB_IMAGE reference" "${VALIDATOR_LOG_DIR}/mutable-hub.log" "${build_from}" "ghcr.io/labtether/labtether:latest"
start_negative_validator_check "missing required HUB_IMAGE reference" "${VALIDATOR_LOG_DIR}/missing-hub.log" "${build_from}"
wait_negative_validator_checks

if [[ -z "${ADDON_TEST_PREBUILT_IMAGE:-}" ]]; then
  docker build \
    --build-arg "BUILD_FROM=${build_from}" \
    --build-arg "HUB_IMAGE=${HUB_IMAGE}" \
    --file "${REPO_ROOT}/addon/labtether/Dockerfile" \
    --tag "${IMAGE_TAG}" \
    "${REPO_ROOT}"
fi

docker volume create "${DATA_VOLUME}" >/dev/null
docker run --rm --interactive --entrypoint /bin/sh --volume "${DATA_VOLUME}:/data" "${IMAGE_TAG}" -c '
  set -eu
  umask 077
  cat > /data/options.json
' <<JSON
{
  "labtether_owner_token": "${OWNER_TOKEN}",
  "labtether_admin_password": "",
  "labtether_setup_token": "${SETUP_TOKEN}",
  "encryption_key": "${ENCRYPTION_KEY}",
  "database_url": "",
  "tls_mode": "auto",
  "auto_generate_credentials": true
}
JSON

docker run --detach \
  --name "${CONTAINER_NAME}" \
  --env GOMAXPROCS=2 \
  --env "LABTETHER_EXTERNAL_URL=${ENV_TEST_ORIGIN}" \
  --volume "${DATA_VOLUME}:/data" \
  "${IMAGE_TAG}" >/dev/null

hub_pid="$(wait_for_hub_pid "first start")"

hub_uid="$(docker exec "${CONTAINER_NAME}" awk '/^Uid:/ { print $2; exit }' "/proc/${hub_pid}/status")"
if [[ -z "${hub_uid}" || "${hub_uid}" == "0" ]]; then
  echo "hub process retained root privileges" >&2
  exit 1
fi
if [[ "${hub_uid}" != "10001" ]]; then
  echo "hub process has unexpected uid ${hub_uid}" >&2
  exit 1
fi

# Seeing the hub process is not enough to prove startup has finished: the hub
# creates its automatic TLS key material after the process becomes visible.
# Wait for the HTTPS health endpoint before inspecting those generated files so
# this gate validates their final ownership instead of racing first boot.
https_ready="false"
for _ in $(seq 1 120); do
  if docker exec --user 10001:10001 "${CONTAINER_NAME}" \
    wget --no-check-certificate --quiet --output-document=- \
    https://127.0.0.1:8443/healthz 2>/dev/null | grep -q '"status":"ok"'; then
    https_ready="true"
    break
  fi
  sleep 0.25
done
if [[ "${https_ready}" != "true" ]]; then
  echo "hub HTTPS health endpoint did not become ready" >&2
  exit 1
fi

# Check preserved configuration through the public discovery response.
# Stay on loopback; never resolve or follow the advertised external URL.
if ! docker exec --interactive --user 10001:10001 "${CONTAINER_NAME}" \
  bash -se -o pipefail -- "${ENV_TEST_ORIGIN}" <<'SH'
curl --disable --insecure --silent --show-error --fail --max-time 5 \
  --noproxy '*' --max-redirs 0 https://127.0.0.1:8443/api/v1/discover \
  | jq --exit-status --arg expected "$1" '.hub_url == $expected' >/dev/null
SH
then
  echo "hub did not advertise its configured external URL" >&2
  exit 1
fi

wait_for_console

# A sign-in from the console's own HTTPS origin must reach the Hub (401 for an
# unknown user), and a client must not be able to pick its origin by sending
# its own forwarding headers.
console_login_status() {
  docker exec "${CONTAINER_NAME}" curl --disable --insecure --silent --max-time 10 \
    --noproxy '*' --output /dev/null --write-out '%{http_code}' \
    --header 'Content-Type: application/json' "$@" \
    --data '{"username":"ltqa-no-such-user","password":"not-a-real-password"}' \
    https://127.0.0.1:3000/api/auth/login
}
same_origin_status="$(console_login_status --header 'Origin: https://127.0.0.1:3000')"
if [[ "${same_origin_status}" != "401" ]]; then
  echo "console sign-in from its HTTPS origin returned ${same_origin_status}, expected 401" >&2
  exit 1
fi
spoofed_status="$(console_login_status \
  --header 'Origin: https://ltqa-other.invalid' \
  --header 'X-Forwarded-Host: ltqa-other.invalid' \
  --header 'X-Forwarded-Proto: https')"
if [[ "${spoofed_status}" != "403" ]]; then
  echo "console accepted a client-chosen origin (status ${spoofed_status})" >&2
  exit 1
fi

console_uid="$(docker exec "${CONTAINER_NAME}" sh -c \
  'for pid in $(pidof node); do awk "/^Uid:/ { print \$2; exit }" "/proc/${pid}/status"; done' | sort -u)"
if [[ "${console_uid}" != "10001" ]]; then
  echo "web console processes have unexpected uid ${console_uid:-none}" >&2
  exit 1
fi
if ! docker exec "${CONTAINER_NAME}" test -d /opt/labtether/agents; then
  echo "bundled agent installers are missing" >&2
  exit 1
fi

assert_modes_and_owners() {
  local paths=()
  local expected=()
  local actual_lines=()
  local stat_output line i
  while [[ $# -gt 0 ]]; do
    paths+=("$1")
    expected+=("$2")
    shift 2
  done
  stat_output="$(docker exec "${CONTAINER_NAME}" stat -c '%a:%u:%g' "${paths[@]}")"
  while IFS= read -r line; do
    actual_lines+=("${line}")
  done <<< "${stat_output}"
  if [[ "${#actual_lines[@]}" -ne "${#paths[@]}" ]]; then
    echo "stat returned ${#actual_lines[@]} entries, expected ${#paths[@]}" >&2
    exit 1
  fi
  for i in "${!paths[@]}"; do
    if [[ "${actual_lines[$i]}" != "${expected[$i]}" ]]; then
      echo "${paths[$i]} permissions are ${actual_lines[$i]}, expected ${expected[$i]}" >&2
      exit 1
    fi
  done
}

assert_modes_and_owners \
  /data 711:0:0 \
  /data/options.json 600:0:0 \
  /data/labtether-addon 700:10001:10001 \
  /data/labtether-addon/setup-token 600:10001:10001 \
  /data/labtether-addon-root 700:0:0 \
  /data/labtether-addon-root/runtime.json 600:0:0 \
  /data/labtether-addon-root/setup-token-option.sha256 600:0:0 \
  /data/labtether-addon-root/setup-token-issued.sha256 600:0:0 \
  /data/install 700:10001:10001 \
  /data/certs 700:10001:10001 \
  /data/agents 750:10001:10001 \
  /data/recordings 700:10001:10001 \
  /run/labtether 700:10001:10001 \
  /ca 750:10001:10001 \
  /data/certs/ca.key 600:10001:10001 \
  /data/certs/server.key 600:10001:10001 \
  /ca/ca.crt 600:10001:10001

if docker exec "${CONTAINER_NAME}" test -e /usr/bin/tempio; then
  echo "unused vulnerable tempio binary is still present" >&2
  exit 1
fi

docker exec --user 10001:10001 "${CONTAINER_NAME}" sh -c '
  set -eu
  touch \
    /data/install/.write-test \
    /data/certs/.write-test \
    /data/agents/.write-test \
    /data/recordings/.write-test \
    /run/labtether/.write-test \
    /ca/.write-test
  if touch /data/.unexpected-root-write 2>/dev/null; then
    echo "hub user can write to the data volume root" >&2
    exit 1
  fi
  if touch /data/postgres/.unexpected-hub-write 2>/dev/null; then
    echo "hub user can write to the postgres data directory" >&2
    exit 1
  fi
  if touch /data/labtether-addon-root/.unexpected-hub-write 2>/dev/null; then
    echo "hub user can write to root bootstrap state" >&2
    exit 1
  fi
'

container_logs="$(docker logs "${CONTAINER_NAME}" 2>&1)"
for secret in "${OWNER_TOKEN}" "${SETUP_TOKEN}" "${ENCRYPTION_KEY}"; do
  if grep -Fq "${secret}" <<<"${container_logs}"; then
    echo "a configured secret was exposed in container logs" >&2
    exit 1
  fi
done

# Removing the token by hand is not the same as a finished setup: with no user
# and no token the hub refuses to start. After the restart below, the issued
# marker must prevent the option or auto-generation path from recreating a
# setup token while an owner exists, and the bundled Postgres must restart.
setup_status="$(console_first_run_setup)"
if [[ "${setup_status}" != "200" ]]; then
  echo "first-run setup through the console returned ${setup_status}, expected 200" >&2
  exit 1
fi
if docker exec "${CONTAINER_NAME}" test -e /data/labtether-addon/setup-token; then
  echo "hub did not remove the setup token after first-run setup" >&2
  exit 1
fi
# Recreate the exact marker layout from the previous release. The migration
# must preserve the consumed-token decision without trusting arbitrary data.
docker exec "${CONTAINER_NAME}" sh -c '
  mv /data/labtether-addon-root/setup-token-option.sha256 /data/labtether-addon/setup-token-option.sha256
  mv /data/labtether-addon-root/setup-token-issued.sha256 /data/labtether-addon/setup-token-issued.sha256
  chown 10001:10001 /data/labtether-addon/setup-token-*.sha256
'
# Recreate the old Hub-writable state shape before restart. Its shell payload
# must not gain root even though valid legacy values still migrate.
docker exec "${CONTAINER_NAME}" rm /data/labtether-addon-root/runtime.json
docker exec \
  --user 10001:10001 \
  --env "OWNER_TOKEN=${OWNER_TOKEN}" \
  --env "ENCRYPTION_KEY=${ENCRYPTION_KEY}" \
  "${CONTAINER_NAME}" sh -c '
    set -eu
    {
      printf "LABTETHER_OWNER_TOKEN=%s\n" "${OWNER_TOKEN}"
      printf "LABTETHER_ENCRYPTION_KEY=%s\n" "${ENCRYPTION_KEY}"
      printf "%s\n" "DATABASE_URL=postgres://labtether@127.0.0.1:5432/labtether?sslmode=disable"
      printf "%s\n" "DATABASE_MODE=local"
      printf "%s\n" "touch /data/root-env-pwned 2>/dev/null || true"
    } > /data/labtether-addon/runtime.env
  '
# A Supervisor user sets the Hub's address with the external_url option. The
# restarted Hub must offer it and name its host in the certificate, or agents
# and browsers on other machines refuse the Hub at that address.
docker exec "${CONTAINER_NAME}" sh -c '
  jq --arg url "https://$1:8443" ".external_url = \$url" /data/options.json > /data/options.next
  chmod 600 /data/options.next && mv /data/options.next /data/options.json
' sh "${OPTION_TEST_HOST}"
# A normal stop (what the Supervisor does) must stop the Hub before its
# bundled Postgres, so the Hub can release its runtime lease.
docker stop --time 20 "${CONTAINER_NAME}" >/dev/null
stop_log="$(docker logs "${CONTAINER_NAME}" 2>&1)"
if grep -q "live runtime lease release failed" <<<"${stop_log}" \
  || ! grep -q "stopping LabTether hub" <<<"${stop_log}"; then
  echo "add-on stop did not stop the Hub before Postgres" >&2
  tail -n 30 <<<"${stop_log}" >&2
  exit 1
fi
docker rm -f "${CONTAINER_NAME}" >/dev/null
docker run --detach \
  --name "${CONTAINER_NAME}" \
  --volume "${DATA_VOLUME}:/data" \
  "${IMAGE_TAG}" >/dev/null

restart_hub_pid="$(wait_for_hub_pid "restart")"

restart_hub_uid="$(docker exec "${CONTAINER_NAME}" awk '/^Uid:/ { print $2; exit }' "/proc/${restart_hub_pid}/status")"
if [[ "${restart_hub_uid}" != "10001" ]]; then
  echo "restarted hub process has unexpected uid ${restart_hub_uid}" >&2
  exit 1
fi
if docker exec "${CONTAINER_NAME}" test -e /data/labtether-addon/setup-token; then
  echo "consumed setup token was recreated on restart" >&2
  exit 1
fi
if docker exec "${CONTAINER_NAME}" test -e /data/root-env-pwned; then
  echo "legacy Hub-writable state executed with root privileges" >&2
  exit 1
fi
if docker exec "${CONTAINER_NAME}" test -e /data/labtether-addon/runtime.env; then
  echo "legacy runtime state was not removed after migration" >&2
  exit 1
fi
if docker exec "${CONTAINER_NAME}" sh -c 'test -e /data/labtether-addon/setup-token-option.sha256 || test -e /data/labtether-addon/setup-token-issued.sha256'; then
  echo "legacy setup-token markers were not removed after migration" >&2
  exit 1
fi
assert_modes_and_owners \
  /data/labtether-addon-root/runtime.json 600:0:0 \
  /data/labtether-addon-root/setup-token-option.sha256 600:0:0 \
  /data/labtether-addon-root/setup-token-issued.sha256 600:0:0
docker exec "${CONTAINER_NAME}" jq -e '
  .LABTETHER_OWNER_TOKEN != ""
  and .LABTETHER_ENCRYPTION_KEY != ""
  and .DATABASE_MODE == "local"
' /data/labtether-addon-root/runtime.json >/dev/null
if ! docker exec "${CONTAINER_NAME}" pg_isready -h 127.0.0.1 -p 5432 -U labtether >/dev/null; then
  echo "bundled Postgres did not restart with persisted local database state" >&2
  exit 1
fi
pg_major="$(docker exec "${CONTAINER_NAME}" sh -c 'tr -d " \r\n" < /data/postgres/PG_VERSION')"
if [[ "${pg_major}" != "18" ]]; then
  echo "expected fresh install PostgreSQL major 18, got ${pg_major:-empty}" >&2
  exit 1
fi
if [[ "$(docker exec "${CONTAINER_NAME}" psql --no-psqlrc --no-password -tA -h 127.0.0.1 -U labtether -d labtether -c "SELECT current_setting('server_version_num')::int >= 180000")" != "t" ]]; then
  echo "bundled Postgres did not report server version >= 18" >&2
  exit 1
fi
external_url_ok="false"
for _ in $(seq 1 120); do
  if docker exec --interactive --user 10001:10001 "${CONTAINER_NAME}" \
    bash -se -o pipefail -- "${OPTION_TEST_HOST}" <<'SH'
curl --disable --silent --fail --max-time 5 --noproxy '*' --max-redirs 0 \
  --cacert /ca/ca.crt --resolve "$1:8443:127.0.0.1" "https://$1:8443/api/v1/discover" \
  | jq --exit-status --arg expected "https://$1:8443" '.hub_url == $expected' >/dev/null
SH
  then
    external_url_ok="true"
    break
  fi
  sleep 0.25
done
if [[ "${external_url_ok}" != "true" ]]; then
  echo "hub did not offer the external_url option or name it in its certificate" >&2
  exit 1
fi
# The Hub's root names the console at the external host, so Home Assistant's
# Visit link and other clients open the HTTPS console, not plain http.
if ! docker exec --interactive --user 10001:10001 "${CONTAINER_NAME}" \
  bash -se -o pipefail -- "${OPTION_TEST_HOST}" <<'SH'
curl --disable --silent --fail --max-time 5 --noproxy '*' --max-redirs 0 \
  --cacert /ca/ca.crt --resolve "$1:8443:127.0.0.1" "https://$1:8443/" \
  | jq --exit-status --arg expected "https://$1:3000" '.console_url == $expected' >/dev/null
SH
then
  echo "hub root did not name the HTTPS console at the external_url host" >&2
  exit 1
fi

# A used setup token with no owner in the database, as with a new empty
# database_url, must not stop the Hub from starting: the add-on issues a new
# token and owner setup works again.
docker exec "${CONTAINER_NAME}" psql --no-psqlrc --quiet -h 127.0.0.1 -U labtether \
  -d labtether -c 'TRUNCATE users CASCADE' >/dev/null
docker rm -f "${CONTAINER_NAME}" >/dev/null
docker run --detach \
  --name "${CONTAINER_NAME}" \
  --volume "${DATA_VOLUME}:/data" \
  "${IMAGE_TAG}" >/dev/null
wait_for_hub_pid "restart with no owner" >/dev/null
assert_modes_and_owners /data/labtether-addon/setup-token 600:10001:10001
wait_for_console
setup_status="$(console_first_run_setup)"
if [[ "${setup_status}" != "200" ]]; then
  echo "owner setup after an emptied database returned ${setup_status}, expected 200" >&2
  exit 1
fi

echo "add-on container security test passed (hub uid=${hub_uid}, restart uid=${restart_hub_uid})"
