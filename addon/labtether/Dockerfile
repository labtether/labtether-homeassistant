# hadolint global ignore=DL3002
ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base:3.24@sha256:20d9028d56eaa3dd3013f6e0a7957b4911e4c71e14f85d1f609bba4fe429e84a
# `scratch` is an intentionally non-runnable sentinel. Release and local builds
# must provide a versioned, registry-resolved digest through
# --build-arg HUB_IMAGE=...@sha256:; the validator rejects this default.
ARG HUB_IMAGE=scratch

# Fail closed when a caller tries to substitute a mutable base or hub image.
# A tag may be retained for readability, but the registry digest is mandatory.
FROM --platform=$BUILDPLATFORM ${BUILD_FROM} AS reference-validator
ARG BUILD_FROM
ARG HUB_IMAGE
SHELL ["/bin/ash", "-eo", "pipefail", "-c"]
RUN printf '%s\n%s\n' "${BUILD_FROM}" "${HUB_IMAGE}" \
  | grep -Eq '^.+@sha256:[0-9a-f]{64}$' \
  && test "$(printf '%s\n%s\n' "${BUILD_FROM}" "${HUB_IMAGE}" \
    | grep -Ec '^.+@sha256:[0-9a-f]{64}$')" -eq 2 \
  && touch /immutable-inputs-verified

FROM ${HUB_IMAGE} AS hub

FROM ${BUILD_FROM}

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Bundle PostgreSQL 18 as the active server alongside PostgreSQL 16 so existing
# /data/postgres PG 16 clusters upgrade in-place via pg_upgrade (step 1 of the
# PG 16 -> 18 -> 19 path aligned with Alpine 3.24 and 3.25 overlap).
RUN apk add --no-cache \
  bash=5.3.9-r1 \
  ca-certificates=20261020-r0 \
  jq=1.8.2-r0 \
  libcrypto3=3.5.10-r0 \
  libssl3=3.5.10-r0 \
  postgresql16=16.16-r0 \
  postgresql16-client=16.16-r0 \
  postgresql18=18.7-r0 \
  postgresql18-client=18.7-r0 \
  su-exec=0.3-r0 \
  && test -x /usr/libexec/postgresql16/postgres \
  && test -x /usr/libexec/postgresql18/postgres \
  && test -x /usr/libexec/postgresql18/pg_upgrade \
  && addgroup -S -g 10001 labtether \
  && adduser -S -D -H -u 10001 -G labtether -h /home/labtether -s /sbin/nologin labtether \
  && install -d -m 0700 -o labtether -g labtether /home/labtether \
  && rm -f /usr/bin/tempio

COPY --from=hub /usr/local/bin/labtether-hub-rs /usr/local/bin/labtether-hub-rs
COPY addon/labtether/run.sh /run.sh
COPY addon/labtether/lib/ /usr/local/lib/labtether-addon/
COPY addon/labtether/rootfs/ /
COPY --from=reference-validator /immutable-inputs-verified /immutable-inputs-verified
RUN chmod +x /run.sh /usr/local/bin/labtether-hub-rs \
  && test -x /usr/local/bin/labtether-hub-rs \
  && rm -f /immutable-inputs-verified

# The entrypoint needs root only to prepare mounted volumes and start the local
# postgres sidecar. run.sh drops to UID/GID 10001 before it execs the hub.
# nosemgrep: dockerfile.security.last-user-is-root.last-user-is-root -- root is the HA supervisor only; run.sh executes the network-facing hub as UID/GID 10001.
USER root

# s6 clears Docker/Supervisor environment variables before launching CMD.
# Restore them so external TLS paths and runtime limits reach the bootstrap.
CMD ["/command/with-contenv", "/run.sh"]
