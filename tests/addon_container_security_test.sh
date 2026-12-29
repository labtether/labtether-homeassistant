#!/usr/bin/env bash
set -Eeuo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly REPO_ROOT
# ADDON_TEST_HUB_IMAGE tests the add-on against a candidate Hub image before
# that Hub is released. It must be pinned by digest, like the default.
readonly HUB_IMAGE="${ADDON_TEST_HUB_IMAGE:-ghcr.io/labtether/labtether:rc-v3.0.0-rc.1@sha256:cd36b31270608ceb6252223d5089d84df3f0f47b541faff451d7d8e378a5a1fe}"
# ADDON_TEST_PREBUILT_IMAGE lets CI build with Buildx GHA caching before running checks.
readonly IMAGE_TAG="${ADDON_TEST_PREBUILT_IMAGE:-labtether-ha-addon-security-test:$$-${RANDOM}}"
readonly CONTAINER_NAME="labtether-ha-addon-security-$$-${RANDOM}"
readonly DATA_VOLUME="labtether-ha-addon-security-data-$$-${RANDOM}"
readonly OPTION_TEST_HOST="ltqa-option.invalid"
OWNER_TOKEN="$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')"
readonly OWNER_TOKEN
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
    build_from="ghcr.io/home-assistant/amd64-base-debian:trixie@sha256:497e3f084a1f7746fee6058b5d9d1bed6b5b375aed187423302b4c08141ab599"
    mutable_build_from="ghcr.io/home-assistant/amd64-base-debian:trixie"
    ;;
  arm64 | aarch64)
    build_from="ghcr.io/home-assistant/aarch64-base-debian:trixie@sha256:7f87ca8f0a655be1d7dfd64b0d24e3d9a79c9489c7191086c80456595d107c7c"
    mutable_build_from="ghcr.io/home-assistant/aarch64-base-debian:trixie"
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
  local failed=0 i rc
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

wait_for_hub_pid() {
  local label="$1"
  local pid=""
  for _ in $(seq 1 360); do
    pid="$(docker exec "${CONTAINER_NAME}" pidof labtether-hub-rs 2>/dev/null || true)"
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

wait_for_pq_https_ready() {
  local label="$1"
  for _ in $(seq 1 120); do
    if docker exec --user 10001:10001 "${CONTAINER_NAME}" \
      /usr/local/bin/labtether-hub-rs healthcheck \
      --url https://127.0.0.1:8443/healthz \
      --ca-cert /ca/ca.crt \
      --strict-pq \
      --timeout-secs 4 >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.25
  done
  echo "hub PQ HTTPS healthcheck did not become ready (${label})" >&2
  docker logs "${CONTAINER_NAME}" >&2
  exit 1
}

assert_modes_and_owners() {
  local paths=() expected=() actual_lines=() stat_output line i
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
  "external_url": "",
  "labtether_admin_password": "",
  "tls": true,
  "database_url": "",
  "encryption_key": "${ENCRYPTION_KEY}",
  "labtether_owner_token": "${OWNER_TOKEN}",
  "auto_generate_credentials": true
}
JSON

docker run --detach \
  --name "${CONTAINER_NAME}" \
  --volume "${DATA_VOLUME}:/data" \
  "${IMAGE_TAG}" >/dev/null

hub_pid="$(wait_for_hub_pid "first start")"
hub_uid="$(docker exec "${CONTAINER_NAME}" awk '/^Uid:/ { print $2; exit }' "/proc/${hub_pid}/status")"
if [[ "${hub_uid}" != "10001" ]]; then
  echo "hub process has unexpected uid ${hub_uid:-none}" >&2
  exit 1
fi

wait_for_pq_https_ready "first start"

# Verify v3 discovery, JSON identity, CA endpoint, and embedded browser console on port 8443.
docker exec --user 10001:10001 "${CONTAINER_NAME}" bash -se -o pipefail <<'SH'
curl --disable --silent --show-error --fail --max-time 5 --noproxy '*' \
  --cacert /ca/ca.crt https://127.0.0.1:8443/api/v1/discover \
  | jq --exit-status '.name == "LabTether Hub" and .protocol_version == 3 and .tls_enabled == true and .strict_pq == true' >/dev/null

curl --disable --silent --show-error --fail --max-time 5 --noproxy '*' \
  --cacert /ca/ca.crt --header 'Accept: application/json' https://127.0.0.1:8443/ \
  | jq --exit-status '.service == "labtether-hub" and .name == "LabTether Hub"' >/dev/null

curl --disable --silent --show-error --fail --max-time 5 --noproxy '*' \
  --cacert /ca/ca.crt https://127.0.0.1:8443/api/v1/ca.crt \
  | diff -u - /ca/ca.crt >/dev/null

headers_file="$(mktemp)"
body_file="$(mktemp)"
trap 'rm -f "${headers_file}" "${body_file}"' EXIT
status="$(curl --disable --silent --max-time 5 --noproxy '*' \
  --cacert /ca/ca.crt --header 'Accept: text/html' \
  --dump-header "${headers_file}" --output "${body_file}" --write-out '%{http_code}' \
  https://127.0.0.1:8443/)"
if [[ "${status}" != "200" ]]; then
  echo "browser console on port 8443 returned HTTP ${status}, expected 200" >&2
  cat "${body_file}" >&2
  exit 1
fi
grep -qi '^content-type: text/html' "${headers_file}"
grep -qi "frame-ancestors 'none'" "${headers_file}"
if grep -qi 'built without the pages for the browser' "${body_file}"; then
  echo "hub image was built without embedded browser console assets" >&2
  exit 1
fi
SH

# Verify browser first-run setup, cookie login, and origin protection on port 8443.
docker exec --interactive --user 10001:10001 \
  --env "OWNER_TOKEN=${OWNER_TOKEN}" \
  "${CONTAINER_NAME}" bash -se -o pipefail <<'SH'
curl --disable --silent --show-error --fail --max-time 5 --noproxy '*' \
  --cacert /ca/ca.crt https://127.0.0.1:8443/api/v2/auth/start \
  | jq --exit-status '.account_exists == false' >/dev/null

password="$(od -An -tx1 -N24 /dev/urandom | tr -d ' \n')"
setup_status="$(jq -n --arg password "${password}" \
  '{username: "ltqa-owner", password: $password, display_name: "QA Owner"}' \
  | curl --disable --silent --max-time 15 --noproxy '*' --cacert /ca/ca.crt \
    --output /dev/null --write-out '%{http_code}' \
    --header 'Content-Type: application/json' \
    --header 'x-labtether-browser: 1' \
    --header 'Origin: https://127.0.0.1:8443' \
    --header "Authorization: Bearer ${OWNER_TOKEN}" \
    --data @- https://127.0.0.1:8443/api/v2/auth/setup)"
if [[ "${setup_status}" != "201" ]]; then
  echo "browser first-run setup returned ${setup_status}, expected 201" >&2
  exit 1
fi

login_headers="$(mktemp)"
trap 'rm -f "${login_headers}"' EXIT
login_status="$(jq -n --arg password "${password}" \
  '{username: "ltqa-owner", password: $password}' \
  | curl --disable --silent --max-time 10 --noproxy '*' --cacert /ca/ca.crt \
    --dump-header "${login_headers}" --output /dev/null --write-out '%{http_code}' \
    --header 'Content-Type: application/json' \
    --header 'x-labtether-browser: 1' \
    --header 'Origin: https://127.0.0.1:8443' \
    --data @- https://127.0.0.1:8443/api/v2/auth/login)"
if [[ "${login_status}" != "200" ]]; then
  echo "browser login on port 8443 returned ${login_status}, expected 200" >&2
  exit 1
fi
grep -qi '^set-cookie:.*__Host-' "${login_headers}"
grep -qi '^set-cookie:.*HttpOnly' "${login_headers}"
grep -qi '^set-cookie:.*Secure' "${login_headers}"
grep -qi '^set-cookie:.*SameSite=Strict' "${login_headers}"

spoofed_status="$(curl --disable --silent --max-time 10 --noproxy '*' --cacert /ca/ca.crt \
  --output /dev/null --write-out '%{http_code}' \
  --header 'Content-Type: application/json' \
  --header 'x-labtether-browser: 1' \
  --header 'Origin: https://ltqa-other.invalid' \
  --header 'X-Forwarded-Host: ltqa-other.invalid' \
  --header 'X-Forwarded-Proto: https' \
  --data '{"username":"ltqa-no-such-user","password":"not-a-real-password"}' \
  https://127.0.0.1:8443/api/v2/auth/login)"
if [[ "${spoofed_status}" != "403" ]]; then
  echo "hub accepted a cross-origin browser sign-in (status ${spoofed_status})" >&2
  exit 1
fi
SH

assert_modes_and_owners \
  /data 711:0:0 \
  /data/options.json 600:0:0 \
  /data/labtether-addon 700:10001:10001 \
  /data/labtether-addon-root 700:0:0 \
  /data/labtether-addon-root/runtime.json 600:0:0 \
  /data/certs 700:10001:10001 \
  /data/agent-release 700:10001:10001 \
  /data/backups 700:10001:10001 \
  /run/labtether 700:10001:10001 \
  /ca 750:10001:10001 \
  /data/certs/ca.key 600:10001:10001 \
  /data/certs/server.key 600:10001:10001 \
  /ca/ca.crt 600:10001:10001

if docker exec "${CONTAINER_NAME}" test -e /usr/bin/tempio; then
  echo "unused tempio binary is still present" >&2
  exit 1
fi

docker exec --user 10001:10001 "${CONTAINER_NAME}" sh -c '
  set -eu
  touch \
    /data/certs/.write-test \
    /data/agent-release/.write-test \
    /data/backups/.write-test \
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
for secret in "${OWNER_TOKEN}" "${ENCRYPTION_KEY}"; do
  if grep -Fq "${secret}" <<<"${container_logs}"; then
    echo "a configured secret was exposed in container logs" >&2
    exit 1
  fi
done

# Recreate legacy Hub-writable runtime.env with a root-escalation probe and set
# external_url before restart.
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
docker exec "${CONTAINER_NAME}" sh -c '
  jq --arg url "https://$1:8443" ".external_url = \$url" /data/options.json > /data/options.next
  chmod 600 /data/options.next && mv /data/options.next /data/options.json
' sh "${OPTION_TEST_HOST}"

docker stop --time 20 "${CONTAINER_NAME}" >/dev/null
stop_log="$(docker logs "${CONTAINER_NAME}" 2>&1)"
if ! grep -q "stopping LabTether hub" <<<"${stop_log}" \
  || ! grep -q "stopping local postgres" <<<"${stop_log}"; then
  echo "add-on stop did not cleanly stop the Hub before Postgres" >&2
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
  echo "restarted hub process has unexpected uid ${restart_hub_uid:-none}" >&2
  exit 1
fi
wait_for_pq_https_ready "restart"

if docker exec "${CONTAINER_NAME}" test -e /data/root-env-pwned; then
  echo "legacy Hub-writable state executed with root privileges" >&2
  exit 1
fi
if docker exec "${CONTAINER_NAME}" test -e /data/labtether-addon/runtime.env; then
  echo "legacy runtime state was not removed after migration" >&2
  exit 1
fi
assert_modes_and_owners /data/labtether-addon-root/runtime.json 600:0:0
docker exec "${CONTAINER_NAME}" jq -e '
  .LABTETHER_OWNER_TOKEN != ""
  and .LABTETHER_ENCRYPTION_KEY != ""
  and .DATABASE_MODE == "local"
' /data/labtether-addon-root/runtime.json >/dev/null

if ! docker exec "${CONTAINER_NAME}" /usr/lib/postgresql/19/bin/pg_isready -h 127.0.0.1 -p 5432 -U labtether >/dev/null; then
  echo "bundled Postgres 19 did not restart with persisted local database state" >&2
  exit 1
fi
pg_major="$(docker exec "${CONTAINER_NAME}" sh -c 'tr -d " \r\n" < /data/postgres/PG_VERSION')"
if [[ "${pg_major}" != "19" ]]; then
  echo "expected fresh install PostgreSQL major 19, got ${pg_major:-empty}" >&2
  exit 1
fi
if [[ "$(docker exec "${CONTAINER_NAME}" /usr/lib/postgresql/19/bin/psql --no-psqlrc --no-password -tA -h 127.0.0.1 -U labtether -d labtether -c "SELECT current_setting('server_version_num')::int >= 190000")" != "t" ]]; then
  echo "bundled Postgres did not report server version >= 19" >&2
  exit 1
fi

# Verify external_url host was added to the Hub's auto-generated server certificate.
docker exec --interactive --user 10001:10001 "${CONTAINER_NAME}" \
  bash -se -o pipefail -- "${OPTION_TEST_HOST}" <<'SH'
curl --disable --silent --show-error --fail --max-time 5 --noproxy '*' --max-redirs 0 \
  --cacert /ca/ca.crt --resolve "$1:8443:127.0.0.1" "https://$1:8443/api/v1/discover" \
  | jq --exit-status '.name == "LabTether Hub" and .protocol_version == 3' >/dev/null
curl --disable --silent --show-error --fail --max-time 5 --noproxy '*' --max-redirs 0 \
  --cacert /ca/ca.crt --resolve "$1:8443:127.0.0.1" "https://$1:8443/api/v2/auth/start" \
  | jq --exit-status '.account_exists == true' >/dev/null
SH

# Verify tls=false serves plain HTTP on port 8443 (matching [PROTO:tls]://[HOST]:[PORT:8443]/).
docker exec "${CONTAINER_NAME}" sh -c '
  jq ".tls = false" /data/options.json > /data/options.next
  chmod 600 /data/options.next && mv /data/options.next /data/options.json
'
docker stop --time 20 "${CONTAINER_NAME}" >/dev/null
docker rm -f "${CONTAINER_NAME}" >/dev/null
docker run --detach \
  --name "${CONTAINER_NAME}" \
  --volume "${DATA_VOLUME}:/data" \
  "${IMAGE_TAG}" >/dev/null
http_hub_pid="$(wait_for_hub_pid "tls-disabled")"
http_hub_uid="$(docker exec "${CONTAINER_NAME}" awk '/^Uid:/ { print $2; exit }' "/proc/${http_hub_pid}/status")"
if [[ "${http_hub_uid}" != "10001" ]]; then
  echo "tls-disabled hub process has unexpected uid ${http_hub_uid:-none}" >&2
  exit 1
fi
http_ready=false
for _ in $(seq 1 120); do
  if docker exec --user 10001:10001 "${CONTAINER_NAME}" \
    curl --disable --silent --fail --max-time 4 --noproxy '*' \
    http://127.0.0.1:8443/healthz >/dev/null 2>&1; then
    http_ready=true
    break
  fi
  sleep 0.25
done
if [[ "${http_ready}" != "true" ]]; then
  echo "hub plain HTTP listener on port 8443 did not become ready with tls=false" >&2
  docker logs "${CONTAINER_NAME}" >&2
  exit 1
fi
docker exec --user 10001:10001 "${CONTAINER_NAME}" bash -se -o pipefail <<'SH'
curl --disable --silent --show-error --fail --max-time 5 --noproxy '*' \
  http://127.0.0.1:8443/api/v1/discover \
  | jq --exit-status '.name == "LabTether Hub" and .protocol_version == 3 and .tls_enabled == false' >/dev/null
status="$(curl --disable --silent --max-time 5 --noproxy '*' \
  --header 'Accept: text/html' --output /dev/null --write-out '%{http_code}' \
  http://127.0.0.1:8443/)"
if [[ "${status}" != "200" ]]; then
  echo "plain HTTP console on port 8443 returned HTTP ${status}, expected 200" >&2
  exit 1
fi
SH

echo "add-on container security test passed (hub uid=${hub_uid}, restart uid=${restart_hub_uid}, http uid=${http_hub_uid})"
