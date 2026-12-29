# LabTether Home Assistant add-on

This add-on runs the LabTether v3 Rust Hub inside Home Assistant.

## What it does

- Runs `/usr/local/bin/labtether-hub-rs` with the embedded GPUI web console on
  port `8443` (HTTPS when `tls` is `true`, plain HTTP when `tls` is `false`).
- Supports either:
  - external PostgreSQL via `database_url`, or
  - bundled local PostgreSQL 19 initialized in `/data/postgres` when
    `database_url` is empty (existing PostgreSQL 16 and 18 clusters upgrade in
    place via `pg_upgrade`; keep `1.2x` database size plus `64 MiB` free on
    `/data`).
- Moves an existing local LabTether 2.0 database into v3 via
  `labtether-hub-rs import-v2`, preserving the 2.0 copy in
  `labtether_v2_backup`.
- Keeps generated credentials under `/data/labtether-addon-root/`.

## Options

- `external_url` (optional; the `https://` address other machines use to reach the Hub)
- `labtether_admin_password` (optional; creates `admin` at first start; leave blank to use the browser setup screen)
- `tls` (`true` default for HTTPS with auto-generated CA; `false` for plain HTTP on port `8443` behind an HTTPS proxy)
- `database_url` (optional; leave empty for bundled PostgreSQL 19)
- `encryption_key` (optional when `auto_generate_credentials=true`; must decode to 32 bytes)
- `labtether_owner_token` (optional when `auto_generate_credentials=true`; used for first-run browser setup, CLI and HA integration)
- `auto_generate_credentials` (`true` recommended for first install)

## Generated credentials

When auto-generation is enabled and required values are missing, the add-on
writes generated values to:

- `/data/labtether-addon-root/generated-credentials.txt`

Treat this file as sensitive. The add-on never prints secret values in logs.
To sign in without reading `/data`, set `labtether_admin_password` (or set
`labtether_owner_token` for the browser setup screen) on the add-on's
**Configuration** tab.

## Runtime security

The start script runs as root only to set permissions on mounted volumes and
to start the optional local PostgreSQL 19 server. The Hub itself runs as the
`labtether` account (UID/GID `10001`) via `setpriv`. Root reads strict JSON
under `/data/labtether-addon-root`; older `runtime.env` state is migrated once
as UID `10001`. The Hub can write only its certificate, backup, agent-release,
CA-share and private runtime directories. `/data` stays root-owned (`0711`),
and `/data/postgres` stays owned by `postgres` (`0700`).

Container base and Hub image inputs must include an immutable `sha256` digest.
The release workflow resolves the versioned Hub image to its registry digest
and fails before building if it cannot obtain one.

## Notes

- The web console, Hub API and agent connections all use port `8443` over
  post-quantum TLS 1.3 (`X25519MLKEM768`). Port `3000` is removed.
- For LabTether devices, sensors and power switches in Home Assistant, install
  the LabTether integration from this repository's
  `custom_components/labtether` folder.

## Release automation

- Workflow: `.github/workflows/addon-release.yml`. It runs only from a
  `vX.Y.Z` tag. Only the newest release moves the `latest` image tags and the
  hosted repository branch.
- Produces:
  - GHCR images per architecture (`labtether-homeassistant-addon-amd64`, `labtether-homeassistant-addon-aarch64`),
  - repository layout artifacts (`dist/ha-addon-repository` + tarball),
  - hosted repository branch `homeassistant-addon-repo`.
