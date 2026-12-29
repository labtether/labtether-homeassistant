# LabTether Home Assistant add-on

## Start

1. On the **Configuration** tab, set **External URL** to the address other
   machines use, for example `https://192.0.2.10:8443`, and set an
   **Owner password**.
2. Start the add-on.
3. Download the CA certificate from
   `https://<home-assistant-host>:8443/api/v1/ca.crt` and trust it on this
   computer. The browser shows a certificate warning until you do.
4. Click **Open Web UI** (or open `https://<home-assistant-host>:8443`) and
   sign in as `admin` with the owner password.

To add this add-on repository, go to **Settings > Apps > App store**
(**Settings > Add-ons > Add-on Store** before Home Assistant 2026.2) and add
`https://github.com/labtether/labtether-homeassistant#homeassistant-addon-repo`.
The branch suffix selects the published add-on repository layout.

## Web console

The Hub serves the web console, API and agent connections on the same port:
`https://<home-assistant-host>:8443`. **Open Web UI** opens that address.
Port `3000` is no longer used.

The Hub requires TLS 1.3 with post-quantum key exchange (`X25519MLKEM768`), so
use Chrome or Edge 131+, Firefox 132+ or Safari 26+. Keep **TLS** turned on
unless you run your own HTTPS reverse proxy in front of port `8443` and set
**External URL** to the proxy's `https://` address.

Agents on other machines check the Hub's certificate against the address they
connect to, so set **External URL** before you add devices. For the LabTether
integration on the same Home Assistant, use the same address as the hub URL
and the CA file as the CA path.

## Configuration

- **External URL** (`external_url`): the address other machines use to reach the
  Hub: `https://`, a host and an optional port, no path. The Hub adds that host
  to its certificate and uses it in notification links and **Add device**.
  Leave it empty and browsers and agents on other machines refuse the Hub's
  certificate, even after you trust its certificate authority.
- **Owner password** (`labtether_admin_password`): at first start the add-on
  creates the owner account with the user name `admin` and this password. Leave
  it empty to create the owner account on the browser setup screen with the
  **Owner API token**.
- **TLS** (`tls`): on (`true`, default) or off (`false`).
  - On: the Hub creates its own certificate authority and serves the web
    console, API and agent connections over HTTPS on port `8443`. **Open Web
    UI** opens `https://`.
  - Off: the Hub serves plain HTTP on port `8443` for use behind your own HTTPS
    proxy. Set **External URL** to the proxy's `https://` address so browser
    sign-in cookies work. **Open Web UI** opens `http://`. If you upgraded from
    2.0 with `tls_mode` set to `disabled`, turn **TLS** off here.
- **Database URL** (`database_url`): connection string for your own PostgreSQL
  database. Leave it empty to use the bundled PostgreSQL 19 in `/data/postgres`.
  Existing PostgreSQL 16 and 18 data directories upgrade in place via
  `pg_upgrade` on first start. Keep free space on `/data` equal to at least
  `1.2x` the database size plus `64 MiB`, and take a Home Assistant add-on
  backup before upgrading. The temporary backup at `/data/postgres-pre-19-backup`
  is removed once PostgreSQL 19 starts and serves the `labtether` database.
- **Encryption key** (`encryption_key`): base64 key that decodes to 32 bytes.
  The Hub encrypts stored device credentials, webhook secrets and two-factor
  keys with it. Keep a copy.
- **Owner API token** (`labtether_owner_token`): Hub API token used by the
  first-run browser setup screen, CLI and Home Assistant integration. Leave it
  empty to have one created at start when **Create missing credentials** is on.
- **Create missing credentials** (`auto_generate_credentials`): creates a
  missing owner API token or encryption key at start. Home Assistant shows
  none of them; add-on backups include them.

## Create the owner without an owner password

Set a strong **Owner API token** on the **Configuration** tab, leave
**Owner password** empty, and start the add-on. Open **Open Web UI** and
enter that token on the first-run setup screen to choose the owner user name
and password.

An auto-generated token is never printed in logs, and Home Assistant does not
show `/data/labtether-addon-root/generated-credentials.txt`. Set either
**Owner password** or **Owner API token** on the **Configuration** tab before
signing in.

## Upgrading from LabTether 2.0

Take a Home Assistant add-on backup before upgrading. When using the bundled
local database, the add-on upgrades PostgreSQL 16 or 18 to PostgreSQL 19 and
moves an existing LabTether 2.0 database into v3 with `labtether-hub-rs
import-v2`, keeping an untouched copy in the local `labtether_v2_backup`
database. If `database_url` points at an external 2.0 database, the add-on
stops without changing it so you can run `import-v2` into an empty v3 database
first.

## Backups

Home Assistant stops the add-on while it takes a backup (`backup: cold`), so
the bundled PostgreSQL database is copied in a consistent state. The Hub is
offline for the length of the backup.

An add-on backup holds everything needed to restore the Hub:

- the database, including encrypted device credentials and recordings;
- the encryption key and owner token (`/data/labtether-addon-root/`);
- the Hub's certificate authority and private keys (`/data/certs`);
- Hub backups and cached signed agent releases.

Anyone with the backup file can read all of it. Keep backup encryption turned
on in Home Assistant and store backup files as carefully as passwords. With a
**Database URL** of your own, back up that database separately.

## Networking

Default exposed port:

- `8443/tcp`: web console, Hub API and agent connections (HTTPS when **TLS** is
  on, plain HTTP when **TLS** is off)

## Notes

This add-on runs the LabTether Hub and its embedded web console. For LabTether
devices, sensors and power switches in Home Assistant, install the LabTether
integration from this repository's `custom_components/labtether` folder.
