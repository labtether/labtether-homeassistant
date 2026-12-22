# LabTether Home Assistant add-on

## Start

1. On the **Configuration** tab, set **External URL** to the address other
   machines use, for example `https://192.0.2.10:8443`, and set an
   **Owner password**.
2. Start the add-on.
3. Download the CA certificate from
   `https://<home-assistant-host>:8443/api/v1/ca.crt` and trust it on this
   computer. The browser shows a certificate warning until you do.
4. Open **Open Web UI** and sign in as `admin` with the owner password.

To add this add-on repository, go to **Settings > Apps > App store**
(**Settings > Add-ons > Add-on Store** before Home Assistant 2026.2) and add
`https://github.com/labtether/labtether-homeassistant#homeassistant-addon-repo`.
The branch suffix selects the published add-on repository layout.

## Web console

The web console is at `https://<home-assistant-host>:3000`. **Open Web UI**
opens the same address.

The console uses the Hub's own certificate, the same one served on port 8443.
That certificate names the add-on's own container addresses, plus the host in
**External URL**. Sign-in needs HTTPS, so keep **TLS mode** on `auto` unless you
put your own HTTPS proxy in front of port 3000. That proxy must send
`X-Forwarded-Proto` and the browser's `Host` (or `X-Forwarded-Host`).

The add-on includes the agent installers from the matching Hub release, so you
can add devices from the console. Agents on other machines check the Hub's
certificate against the address they connect to, so set **External URL** before
you add devices.

For the LabTether integration on the same Home Assistant, use the same address
as the hub URL and the CA file as the CA path.

## Configuration

- **External URL** (`external_url`): the address other machines use to reach the
  Hub: `https://`, a host and an optional port, no path. The Hub adds that host
  to its certificate and offers this address in **Add device**. With **TLS
  mode** on `auto`, the Hub also names `https://<that host>:3000` as its console
  address, which the LabTether integration's **Visit** link opens. Leave it
  empty and browsers and agents on other machines refuse the Hub's certificate,
  even after you trust its certificate authority.
- **Owner password** (`labtether_admin_password`): at first start the add-on
  creates the owner account with the user name `admin` and this password. Leave
  it empty to use the one-time owner setup screen with a **Setup token**.
- **TLS mode** (`tls_mode`): `auto` (default) or `disabled`.
  - `auto`: the Hub creates its own certificate authority and serves HTTPS on
    port 8443.
  - `disabled`: the Hub serves plain HTTP on port 8080 only, and the console
    plain HTTP on port 3000, for use behind your own HTTPS proxy. Port 8080 is
    not published by default; map it under **Network**. **Open Web UI** works
    only with `auto`.
- **Database URL** (`database_url`): connection string for your own PostgreSQL.
  Leave it empty to use the PostgreSQL 18 inside the add-on.
  An existing PostgreSQL 16 database is upgraded in place at the first start.
  Before you update, take an add-on backup and keep free space of at least 1.2
  times the database size plus 64 MiB. The temporary copy of the old database is
  removed once PostgreSQL 18 serves the `labtether` database.
- **Encryption key** (`encryption_key`): base64 key that decodes to 32 bytes. Can
  stay empty when **Create missing credentials** is on.
- **Owner API token** (`labtether_owner_token`): API token for the owner account.
  Can stay empty when **Create missing credentials** is on.
- **Setup token** (`labtether_setup_token`): one-time token for the owner setup
  screen.
- **Create missing credentials** (`auto_generate_credentials`): creates a missing
  owner API token, encryption key or setup token at start. Home Assistant shows
  none of them; add-on backups include them.

## Create the owner without an owner password

Set a strong **Setup token** on the **Configuration** tab and restart the
add-on, then enter that token on the setup screen. This works before or after
the first start, as long as no owner exists yet. Remove the option after owner
setup. A token works once; restarting the add-on does not bring it back.

A token the add-on created by itself can't be read: it is not in the log, and
Home Assistant does not show the add-on's `/data` folder.

If the token was used but the database has no owner account, for example after
you point **Database URL** at a new empty database, the add-on issues a new
setup token when it starts. Set your own as above to use it. With **Create
missing credentials** off, set a new **Setup token** instead.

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
on in Home Assistant and store backup files as carefully as passwords. With a
**Database URL** of your own, back up that database separately.

## Networking

Default exposed ports:

- `3000/tcp`: web console (HTTPS)
- `8443/tcp`: Hub API and agent connections (HTTPS)

The internal HTTP redirect listener on port `8080` is not published by default.

## Notes

This add-on runs the LabTether Hub and its web console. For LabTether devices,
sensors and power switches in Home Assistant, install the LabTether integration
from this repository's `custom_components/labtether` folder.
