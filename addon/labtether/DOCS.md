# LabTether Home Assistant add-on

Add `https://github.com/labtether/labtether-homeassistant#homeassistant-addon-repo`
under **Settings > Apps > App store** (**Settings > Add-ons > Add-on Store**
before Home Assistant 2026.2). The branch suffix selects the published add-on
repository layout.

## Connecting clients

This add-on runs the Rust LabTether Hub (`labtether-hub-rs`). Connect the
LabTether desktop app, mobile app, agents, and Home Assistant integration to
`https://<home-assistant-host>:8443`.

With `tls_mode: auto`, the Hub creates its own certificate authority and serves
post-quantum TLS 1.3 on port `8443`. Set `external_url` to the address clients
use, then trust the Hub's certificate authority (saved to `/ca/ca.crt` inside
the add-on). Agents and apps check the Hub's certificate against the address
they connect to, so set `external_url` before adding devices.

For the LabTether integration on the same Home Assistant, use the same
`external_url` as the hub URL and the CA file as the CA path.

## Configuration

- `labtether_owner_token`: owner API token (optional when `auto_generate_credentials=true`)
- `labtether_admin_password`: optional owner password. At first start the add-on creates the owner account with the user name `admin` and this password. Leave blank to use the one-time setup token flow instead.
- `labtether_setup_token`: optional one-time token for first-run owner setup. When blank, a fresh token is generated if `auto_generate_credentials=true`.
- `encryption_key`: base64 key that decodes to 32 bytes (optional when `auto_generate_credentials=true`)
- `database_url`: optional Postgres DSN. Leave blank to use bundled local PostgreSQL 18 in `/data/postgres`.
  Existing PostgreSQL 16 data directories upgrade automatically in place via `pg_upgrade` on first start.
  Keep free space on `/data` equal to at least `1.2x` the database size plus `64 MiB`, and take a Home Assistant add-on backup before upgrading.
  The temporary backup at `/data/postgres-pre-18-backup` is removed once PostgreSQL 18 starts and serves the `labtether` database.
- `tls_mode`: `auto` (default) or `disabled`.
  - `auto`: the Hub creates its own certificate authority and serves
    post-quantum HTTPS on port `8443`.
  - `disabled`: the Hub serves plain HTTP on port `8080`, for use behind your
    own HTTPS proxy. Port `8080` is not published by default; map it under
    **Network**.
- `tls_strict_pq`: `true` (default) or `false`. Requires hybrid
  `X25519MLKEM768` TLS 1.3 key exchange on port `8443`. Disable only if a client
  cannot negotiate post-quantum TLS 1.3.
- `external_url`: the address other machines use to reach the Hub, for
  example `https://192.0.2.10:8443` or `https://hub.example.test:8443`
  (`https://`, a host and an optional port, no path). The Hub adds that host to
  its certificate. Leave it blank and clients on other machines refuse the
  Hub's certificate, even after trusting its certificate authority.
- `auto_generate_credentials`: when enabled, missing required service credentials and first-run setup token are generated securely.

## Generated credentials

When credentials are generated automatically, they are written to:

- `/data/labtether-addon-root/generated-credentials.txt`

Treat this file as sensitive.

The first-run setup token is kept separately at
`/data/labtether-addon/setup-token` with mode `0600`. It is removed by the hub
after successful owner creation and is never persisted in root-consumed state. A
configured token is staged only once; restarting the add-on cannot resurrect a
previously consumed token.

If the token was used but the database has no owner account, for example after
you point `database_url` at a new empty database, the add-on issues a new setup
token when it starts. With `auto_generate_credentials` turned off, set a new
`labtether_setup_token` option instead.

Secret values are never printed in add-on logs, and Home Assistant does not
show the add-on's `/data` folder. To finish owner setup, set a strong
`labtether_setup_token` on the **Configuration** tab and restart the add-on,
then enter that token on the setup screen. This works before or after the
first start, as long as no owner exists yet. Remove the option after owner
setup.

## Backups

Home Assistant stops the add-on while it takes a backup (`backup: cold`), so
the bundled PostgreSQL database is copied in a consistent state. The Hub is
offline for the length of the backup.

An add-on backup holds everything needed to restore the Hub:

- the database, including the device credentials the Hub stores encrypted;
- the encryption key and owner token (`/data/labtether-addon-root/`);
- the Hub's certificate authority and private keys (`/data/certs`);
- session recordings and the agent download cache.

Anyone with the backup file can read all of it. Keep backup encryption turned
on in Home Assistant and store backup files as carefully as passwords. With an
external `database_url`, back up that database separately.

## Runtime isolation

The add-on start script runs as root only to set permissions on the mounted
volumes and to start the optional local Postgres. It then starts the LabTether
hub as the `labtether` account (UID/GID `10001`). The state that root reads is
strict JSON under `/data/labtether-addon-root`; only the one-time setup-token
directory is writable by the hub. The hub can also write its install,
certificate, agent-cache, recording, CA-share, and private runtime directories.
`/data/postgres` remains owned by the separate `postgres` account, and the
`/data` volume root remains root-owned and non-listable.

Legacy `runtime.env` state is migrated once by an unprivileged process and is
never executed as root. Secret files remain mode `0600`; private state,
certificate, recording, and runtime directories remain mode `0700`.

Symlinked persisted runtime roots are rejected. The add-on mounts only `/ssl`,
read-only, and does not mount the household Home Assistant configuration or
shared files.

## Networking

Default exposed ports:

- `8443/tcp`: Hub API and agent connections (post-quantum HTTPS)

The plain HTTP listener on port `8080` is not published by default and is used
only when `tls_mode` is `disabled`.

## Notes

This add-on runs the Rust LabTether Hub (`labtether-hub-rs`). For LabTether
devices, sensors and power switches in Home Assistant, install the LabTether
integration from this repository's `custom_components/labtether` folder.
