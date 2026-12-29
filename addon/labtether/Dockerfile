# hadolint global ignore=DL3002
ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-debian:trixie@sha256:497e3f084a1f7746fee6058b5d9d1bed6b5b375aed187423302b4c08141ab599
# `scratch` is an intentionally non-runnable sentinel. Release and local builds
# must provide a versioned, registry-resolved digest through
# --build-arg HUB_IMAGE=...@sha256:; the validator rejects this default.
ARG HUB_IMAGE=scratch

# Fail closed when a caller tries to substitute a mutable base or hub image.
# A tag may be retained for readability, but the registry digest is mandatory.
FROM --platform=$BUILDPLATFORM ${BUILD_FROM} AS reference-validator
ARG BUILD_FROM
ARG HUB_IMAGE
SHELL ["/bin/bash", "-eo", "pipefail", "-c"]
RUN printf '%s\n%s\n' "${BUILD_FROM}" "${HUB_IMAGE}" \
  | grep -Eq '^.+@sha256:[0-9a-f]{64}$' \
  && test "$(printf '%s\n%s\n' "${BUILD_FROM}" "${HUB_IMAGE}" \
    | grep -Ec '^.+@sha256:[0-9a-f]{64}$')" -eq 2 \
  && touch /immutable-inputs-verified

FROM ${HUB_IMAGE} AS hub

FROM ${BUILD_FROM}

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Bundle PostgreSQL 19 as the active server alongside PostgreSQL 16 and 18 so
# existing /data/postgres clusters upgrade in place via pg_upgrade.
# PGDG signing key fingerprint: B97B 0AFC AA1A 47F0 44F2 44A0 7FCC 7D46 ACCC 4CF8
RUN export DEBIAN_FRONTEND=noninteractive \
  && apt-get update \
  && apt-get install -y --no-install-recommends \
    ca-certificates \
    gnupg \
  && curl -fsSL --proto '=https' --tlsv1.2 \
    https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    -o /tmp/pgdg.asc \
  && printf '%s  /tmp/pgdg.asc\n' \
    '0144068502a1eddd2a0280ede10ef607d1ec592ce819940991203941564e8e76' \
    | sha256sum --check - \
  && gpg --dearmor -o /usr/share/keyrings/pgdg.gpg /tmp/pgdg.asc \
  && rm -f /tmp/pgdg.asc \
  && printf 'deb [signed-by=/usr/share/keyrings/pgdg.gpg] https://apt.postgresql.org/pub/repos/apt trixie-pgdg main\n' \
    > /etc/apt/sources.list.d/pgdg.list \
  && mkdir -p /etc/postgresql-common/createcluster.d \
  && printf 'create_main_cluster = false\n' \
    > /etc/postgresql-common/createcluster.d/no-main.conf \
  && apt-get update \
  && apt-get install -y --no-install-recommends \
    postgresql-16=16.16-1.pgdg13+1 \
    postgresql-client-16=16.16-1.pgdg13+1 \
    postgresql-18=18.7-1.pgdg13+5 \
    postgresql-client-18=18.7-1.pgdg13+5 \
    postgresql-19=19.0-2.pgdg13+1 \
    postgresql-client-19=19.0-2.pgdg13+1 \
  && apt-get purge -y --auto-remove gnupg \
  && rm -rf /var/lib/apt/lists/* /tmp/pgdg.asc \
  && test -x /usr/lib/postgresql/16/bin/postgres \
  && test -x /usr/lib/postgresql/18/bin/postgres \
  && test -x /usr/lib/postgresql/19/bin/postgres \
  && test -x /usr/lib/postgresql/19/bin/pg_upgrade \
  && groupadd --system --gid 10001 labtether \
  && useradd --system --uid 10001 --gid 10001 --no-create-home \
    --home-dir /home/labtether --shell /sbin/nologin labtether \
  && install -d -m 0700 -o labtether -g labtether /home/labtether \
  && rm -f /usr/bin/tempio

# The v3 Rust Hub embeds the GPUI browser console and serves it alongside the
# API and agent connections on port 8443 (HTTPS when TLS is on, plain HTTP when off).
COPY --from=hub --chmod=0755 /usr/local/bin/labtether-hub-rs /usr/local/bin/labtether-hub-rs
COPY addon/labtether/run.sh /run.sh
COPY addon/labtether/lib/ /usr/local/lib/labtether-addon/
COPY addon/labtether/rootfs/ /
COPY --from=reference-validator /immutable-inputs-verified /immutable-inputs-verified
RUN chmod +x /run.sh \
  && test -x /usr/local/bin/labtether-hub-rs \
  && rm -f /immutable-inputs-verified

# The entrypoint needs root only to prepare mounted volumes and start the local
# postgres sidecar. run.sh drops to UID/GID 10001 before it execs the hub.
# nosemgrep: dockerfile.security.last-user-is-root.last-user-is-root -- root is the HA supervisor only; run.sh executes the network-facing hub as UID/GID 10001.
USER root

# s6 clears Docker/Supervisor environment variables before launching CMD.
# Restore them so external TLS paths and runtime limits reach the bootstrap.
CMD ["/command/with-contenv", "/run.sh"]
