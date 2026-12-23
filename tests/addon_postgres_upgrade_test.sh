#!/usr/bin/env bash
set -Eeuo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly REPO_ROOT
readonly HUB_IMAGE="${ADDON_TEST_HUB_IMAGE:-ghcr.io/labtether/labtether:rc-v3.0.0-rc.1@sha256:cd36b31270608ceb6252223d5089d84df3f0f47b541faff451d7d8e378a5a1fe}"
readonly IMAGE_TAG="${ADDON_TEST_PREBUILT_IMAGE:-labtether-ha-addon-pg-upgrade-test:$$-${RANDOM}}"
readonly SUFFIX="$$-${RANDOM}"
OWNER_TOKEN="$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')"
readonly OWNER_TOKEN
ENCRYPTION_KEY="$(head -c 32 /dev/urandom | base64 | tr -d '\n')"
readonly ENCRYPTION_KEY

CONTAINERS=()
VOLUMES=()

cleanup() {
  local name
  for name in "${CONTAINERS[@]}"; do
    docker rm -f "${name}" >/dev/null 2>&1 || true
  done
  for name in "${VOLUMES[@]}"; do
    docker volume rm "${name}" >/dev/null 2>&1 || true
  done
  if [[ -z "${ADDON_TEST_PREBUILT_IMAGE:-}" ]]; then
    docker image rm -f "${IMAGE_TAG}" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

if [[ -z "${ADDON_TEST_PREBUILT_IMAGE:-}" ]]; then
  docker_arch="$(docker info --format '{{.Architecture}}')"
  case "${docker_arch}" in
    amd64 | x86_64)
      build_from="ghcr.io/home-assistant/amd64-base-debian:trixie@sha256:497e3f084a1f7746fee6058b5d9d1bed6b5b375aed187423302b4c08141ab599"
      ;;
    arm64 | aarch64)
      build_from="ghcr.io/home-assistant/aarch64-base-debian:trixie@sha256:7f87ca8f0a655be1d7dfd64b0d24e3d9a79c9489c7191086c80456595d107c7c"
      ;;
    *)
      echo "unsupported Docker architecture: ${docker_arch}" >&2
      exit 1
      ;;
  esac
  docker build \
    --build-arg "BUILD_FROM=${build_from}" \
    --build-arg "HUB_IMAGE=${HUB_IMAGE}" \
    --file "${REPO_ROOT}/addon/labtether/Dockerfile" \
    --tag "${IMAGE_TAG}" \
    "${REPO_ROOT}"
fi

write_options_json() {
  local volume="$1"
  docker run --rm --interactive --entrypoint /bin/sh --volume "${volume}:/data" "${IMAGE_TAG}" -c '
    set -eu
    umask 077
    cat > /data/options.json
  ' <<JSON
{
  "external_url": "",
  "labtether_admin_password": "",
  "tls_mode": "auto",
  "database_url": "",
  "encryption_key": "${ENCRYPTION_KEY}",
  "labtether_owner_token": "${OWNER_TOKEN}",
  "auto_generate_credentials": true
}
JSON
}

seed_pg_volume() {
  local volume="$1"
  local major="$2"
  local sentinel="$3"
  local stop_mode="$4"
  docker run --rm --interactive --entrypoint /bin/bash --volume "${volume}:/data" "${IMAGE_TAG}" \
    -se -o pipefail -- "${major}" "${sentinel}" "${stop_mode}" <<'SH'
major="$1"
sentinel="$2"
stop_mode="$3"
pgbin="/usr/lib/postgresql/${major}/bin"
pg_uid="$(id -u postgres)"
pg_gid="$(id -g postgres)"
run_pg() { setpriv --reuid="${pg_uid}" --regid="${pg_gid}" --clear-groups -- "$@"; }

mkdir -p /data/postgres /run/postgresql
chown -R postgres:postgres /data/postgres /run/postgresql
chmod 0700 /data/postgres
chmod 0750 /run/postgresql
run_pg "${pgbin}/initdb" -D /data/postgres -U labtether --auth=trust >/dev/null
{
  echo "listen_addresses = '127.0.0.1'"
  echo "port = 5432"
} >> /data/postgres/postgresql.conf
run_pg "${pgbin}/pg_ctl" -D /data/postgres -l "/tmp/pg${major}-seed.log" \
  -o "-h '' -k /run/postgresql -p 5432" -w start >/dev/null
run_pg "${pgbin}/createdb" -h /run/postgresql -p 5432 -U labtether labtether
run_pg "${pgbin}/psql" --no-psqlrc -v ON_ERROR_STOP=1 -h /run/postgresql -p 5432 -U labtether -d labtether \
  -c "CREATE TABLE pg_upgrade_sentinel (id INT PRIMARY KEY, note TEXT NOT NULL);" \
  -c "INSERT INTO pg_upgrade_sentinel (id, note) VALUES (1, '${sentinel}');" >/dev/null
if [[ "${stop_mode}" == "crash" ]]; then
  run_pg "${pgbin}/psql" --no-psqlrc -h /run/postgresql -p 5432 -U labtether -d labtether -c "CHECKPOINT;" >/dev/null
  pg_pid="$(head -n 1 /data/postgres/postmaster.pid)"
  kill -9 "${pg_pid}"
  sleep 0.5
  state="$(run_pg "${pgbin}/pg_controldata" /data/postgres | awk -F: '$1 == "Database cluster state" { sub(/^[^:]*:[[:space:]]*/, ""); print; exit }')"
  if [[ "${state}" == "shut down" ]]; then
    echo "expected unclean PG ${major} state after SIGKILL, got '${state}'" >&2
    exit 1
  fi
else
  run_pg "${pgbin}/pg_ctl" -D /data/postgres -m fast -w stop >/dev/null
fi
SH
  seeded_ver="$(docker run --rm --entrypoint /bin/sh --volume "${volume}:/data" "${IMAGE_TAG}" -c 'tr -d " \r\n" < /data/postgres/PG_VERSION')"
  if [[ "${seeded_ver}" != "${major}" ]]; then
    echo "expected seeded PostgreSQL major ${major}, got '${seeded_ver:-empty}'" >&2
    exit 1
  fi
  write_options_json "${volume}"
}

wait_for_hub_ready() {
  local container="$1"
  local label="$2"
  local pid=""
  for _ in $(seq 1 360); do
    pid="$(docker exec "${container}" pidof labtether-hub-rs 2>/dev/null || true)"
    if [[ -n "${pid}" ]]; then
      break
    fi
    if [[ "$(docker inspect --format '{{.State.Running}}' "${container}")" != "true" ]]; then
      echo "container stopped before hub started (${label})" >&2
      docker logs "${container}" >&2
      exit 1
    fi
    sleep 0.25
  done
  if [[ -z "${pid}" ]]; then
    echo "hub did not start (${label})" >&2
    docker logs "${container}" >&2
    exit 1
  fi
  local uid
  uid="$(docker exec "${container}" awk '/^Uid:/ { print $2; exit }' "/proc/${pid}/status")"
  if [[ "${uid}" != "10001" ]]; then
    echo "expected hub uid 10001 (${label}), got ${uid:-none}" >&2
    exit 1
  fi
  for _ in $(seq 1 120); do
    if docker exec --user 10001:10001 "${container}" \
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
  docker logs "${container}" >&2
  exit 1
}

assert_upgraded_pg19() {
  local container="$1"
  local expected_sentinel="$2"
  local pg_major version_ok actual_sentinel perms
  pg_major="$(docker exec "${container}" sh -c 'tr -d " \r\n" < /data/postgres/PG_VERSION')"
  if [[ "${pg_major}" != "19" ]]; then
    echo "expected upgraded PG_VERSION 19, got ${pg_major:-empty}" >&2
    exit 1
  fi
  version_ok="$(docker exec "${container}" /usr/lib/postgresql/19/bin/psql --no-psqlrc --no-password -tA -h 127.0.0.1 -U labtether -d labtether -c "SELECT current_setting('server_version_num')::int >= 190000")"
  if [[ "${version_ok}" != "t" ]]; then
    echo "expected PostgreSQL server_version_num >= 190000" >&2
    exit 1
  fi
  actual_sentinel="$(docker exec "${container}" /usr/lib/postgresql/19/bin/psql --no-psqlrc --no-password -tA -h 127.0.0.1 -U labtether -d labtether -c "SELECT note FROM pg_upgrade_sentinel WHERE id = 1")"
  if [[ "${actual_sentinel}" != "${expected_sentinel}" ]]; then
    echo "sentinel mismatch: expected '${expected_sentinel}', got '${actual_sentinel}'" >&2
    exit 1
  fi
  if docker exec "${container}" sh -c 'test -e /data/postgres-pre-19-backup || test -e /data/postgres-upgrade-19'; then
    echo "temporary upgrade directories were not removed after PG 19 started" >&2
    exit 1
  fi
  perms="$(docker exec "${container}" stat -c '%a:%U:%G' /data/postgres)"
  if [[ "${perms}" != "700:postgres:postgres" ]]; then
    echo "unexpected /data/postgres perms: ${perms}" >&2
    exit 1
  fi
  if docker exec --user 10001:10001 "${container}" touch /data/postgres/.should-fail 2>/dev/null; then
    echo "hub user 10001 unexpectedly wrote inside /data/postgres" >&2
    exit 1
  fi
}

# Test 1: Clean PG 16 -> PG 19 upgrade and restart directly on PG 19
vol1="labtether-ha-pg16-clean-${SUFFIX}"
c1="labtether-ha-pg16-clean-${SUFFIX}"
VOLUMES+=("${vol1}")
CONTAINERS+=("${c1}")
docker volume create "${vol1}" >/dev/null
seed_pg_volume "${vol1}" "16" "preserved-from-pg16" "clean"
docker run --detach --name "${c1}" --volume "${vol1}:/data" "${IMAGE_TAG}" >/dev/null
wait_for_hub_ready "${c1}" "clean pg16->19 upgrade"
assert_upgraded_pg19 "${c1}" "preserved-from-pg16"
docker stop --time 20 "${c1}" >/dev/null
docker rm -f "${c1}" >/dev/null
docker run --detach --name "${c1}" --volume "${vol1}:/data" "${IMAGE_TAG}" >/dev/null
wait_for_hub_ready "${c1}" "restart on upgraded pg19 (from 16)"
assert_upgraded_pg19 "${c1}" "preserved-from-pg16"
restart_logs="$(docker logs "${c1}" 2>&1)"
if grep -q "upgrading local postgres from 16 to 19" <<<"${restart_logs}"; then
  echo "pg_upgrade unexpectedly re-ran on an already upgraded PG 19 volume" >&2
  exit 1
fi
docker rm -f "${c1}" >/dev/null

# Test 2: Unclean PG 16 crash recovery -> PG 19 upgrade
vol2="labtether-ha-pg16-crash-${SUFFIX}"
c2="labtether-ha-pg16-crash-${SUFFIX}"
VOLUMES+=("${vol2}")
CONTAINERS+=("${c2}")
docker volume create "${vol2}" >/dev/null
seed_pg_volume "${vol2}" "16" "recovered-after-crash" "crash"
docker run --detach --name "${c2}" --volume "${vol2}:/data" "${IMAGE_TAG}" >/dev/null
wait_for_hub_ready "${c2}" "crash-recovery pg16->19 upgrade"
assert_upgraded_pg19 "${c2}" "recovered-after-crash"
crash_logs="$(docker logs "${c2}" 2>&1)"
if ! grep -q "running crash recovery before upgrade" <<<"${crash_logs}"; then
  echo "expected crash recovery log line before upgrading unclean PG 16 cluster" >&2
  exit 1
fi
docker rm -f "${c2}" >/dev/null

# Test 3: Clean PG 18 -> PG 19 upgrade and restart directly on PG 19
vol3="labtether-ha-pg18-clean-${SUFFIX}"
c3="labtether-ha-pg18-clean-${SUFFIX}"
VOLUMES+=("${vol3}")
CONTAINERS+=("${c3}")
docker volume create "${vol3}" >/dev/null
seed_pg_volume "${vol3}" "18" "preserved-from-pg18" "clean"
docker run --detach --name "${c3}" --volume "${vol3}:/data" "${IMAGE_TAG}" >/dev/null
wait_for_hub_ready "${c3}" "clean pg18->19 upgrade"
assert_upgraded_pg19 "${c3}" "preserved-from-pg18"
docker rm -f "${c3}" >/dev/null

# Test 4: Unsupported PG_VERSION fails closed without altering data
vol4="labtether-ha-pg15-fail-${SUFFIX}"
c4="labtether-ha-pg15-fail-${SUFFIX}"
VOLUMES+=("${vol4}")
CONTAINERS+=("${c4}")
docker volume create "${vol4}" >/dev/null
docker run --rm --entrypoint /bin/sh --volume "${vol4}:/data" "${IMAGE_TAG}" -c '
  set -eu
  mkdir -p /data/postgres
  printf "15\n" > /data/postgres/PG_VERSION
  chown -R postgres:postgres /data/postgres
  chmod 0700 /data/postgres
  chmod 0600 /data/postgres/PG_VERSION
'
write_options_json "${vol4}"
docker run --detach --name "${c4}" --volume "${vol4}:/data" "${IMAGE_TAG}" >/dev/null
exited="false"
for _ in $(seq 1 120); do
  if [[ "$(docker inspect --format '{{.State.Running}}' "${c4}")" != "true" ]]; then
    exited="true"
    break
  fi
  sleep 0.25
done
if [[ "${exited}" != "true" ]]; then
  echo "unsupported PG_VERSION container did not stop" >&2
  exit 1
fi
exit_code="$(docker inspect --format '{{.State.ExitCode}}' "${c4}")"
if [[ "${exit_code}" == "0" ]]; then
  echo "unsupported PG_VERSION unexpectedly exited 0" >&2
  exit 1
fi
unsupported_logs="$(docker logs "${c4}" 2>&1)"
if ! grep -q "unsupported local postgres major version" <<<"${unsupported_logs}"; then
  echo "expected unsupported major version error in container logs" >&2
  docker logs "${c4}" >&2
  exit 1
fi
preserved_ver="$(docker run --rm --entrypoint /bin/sh --volume "${vol4}:/data" "${IMAGE_TAG}" -c 'tr -d " \r\n" < /data/postgres/PG_VERSION')"
if [[ "${preserved_ver}" != "15" ]]; then
  echo "unsupported PG_VERSION was modified: got ${preserved_ver}" >&2
  exit 1
fi

echo "add-on postgres 16/18->19 upgrade tests passed"
