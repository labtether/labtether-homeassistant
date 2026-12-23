# Development and releases

This is for contributors. To install the integration, see the [README](../README.md).

## Link into a Home Assistant config

```bash
ln -s /path/to/labtether-homeassistant/custom_components/labtether \
      /path/to/ha-config/custom_components/labtether
```

## Tests and QA

```bash
python -m pip install --require-hashes -r requirements-dev.txt
python -m pytest tests/ -v
./tests/addon_container_security_test.sh  # requires Docker
LABTETHER_LIVE_HA_QA=1 ./tests/ha_core_live_test.sh  # disposable HA Core lifecycle
./tests/ha_core_cross_product_instance.sh start     # disposable hub-connector target
```

The cross-product instance preserves its HTTP route and also creates an HTTPS
route for connector TLS testing. It writes its seven-day QA token to
`/tmp/labtether-ha-cross-qa-token` and its disposable CA certificate to
`/tmp/labtether-ha-cross-tls/ca.pem`, both with mode `0600`. Docker-hosted hubs
can use `https://host.docker.internal:18444`; untrusted TLS fails closed, while
the connector's explicit `skip_verify` option can be exercised for this isolated
self-signed target. Use `status`, `restart`, or `stop` to manage the whole
instance, or `tls-start`, `tls-restart`, and `tls-stop` to manage only the HTTPS
route. Never reuse its disposable credentials or TLS bypass outside QA.
Each TLS restart generates a fresh certificate chain, so CA-trusting clients
must reread the PEM from the same path afterward.

To verify the exact candidate hub connector path without printing either token,
create a disposable API key on the candidate Hub with the `connectors:write`
scope and save it in a file only you can read (mode `0600`):

```bash
LABTETHER_QA_HUB_URL=https://<hub-host>:<port> \
LABTETHER_QA_HUB_API_KEY_FILE=</path/to/hub-api-key> \
LABTETHER_QA_HUB_CA_FILE=</path/to/candidate-hub-ca.pem> \
  ./tests/verify_ha_cross_tls_connector.sh
```

Delete the key on the Hub when the check is done.

Omit `LABTETHER_QA_HUB_CA_FILE` only when the candidate Hub certificate is
already trusted by the system. The verifier never disables candidate Hub
certificate or hostname checks.

## Add-on runtime isolation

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

## Releasing

Tag a release only after the matching Hub release is published: the add-on
release workflow builds from `ghcr.io/labtether/labtether:<tag>`. The tag must
look like `v2.0.0` and match the `version` in
`custom_components/labtether/manifest.json` and `addon/labtether/config.json`;
the workflow stops before building anything otherwise.

## Older documents

The QA report of July 2026 was removed on 2026-12-24. Read it with
`git show e6cf82b:docs/qa/2026-07-15-home-assistant-full-qa.md`.
