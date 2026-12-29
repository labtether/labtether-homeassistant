<div align="center">

<img src=".github/logo.svg" alt="LabTether" width="120" />

# LabTether for Home Assistant

**Bring your homelab servers, VMs and containers into Home Assistant.**

</div>

This integration connects Home Assistant to your
[LabTether](https://github.com/labtether/labtether) hub. Every machine, VM and
container the hub knows about becomes a Home Assistant device with live
sensors. You can start and stop VMs from a dashboard, or let an automation do
it, for example shut down test VMs at night or flash a light when a LabTether
alert fires.

## What you get

- **A device for each machine, VM and container**, with online status and CPU,
  memory and disk sensors.
- **Live push on Hub 3.0.** Connects to the hub event stream so device status,
  active alerts and Home Assistant events update immediately, with automatic
  polling fallback for older hubs or read-only keys.
- **Power switches and saved action buttons** to start and shut down VMs,
  reboot or wake hosts, acknowledge alerts, or run saved actions from
  dashboards and automations.
- **Automation actions (`labtether.run_action`, `labtether.run_saved_action`,
  `labtether.acknowledge_alert`)** and live events (`labtether_alert`,
  `labtether_device_status`, `labtether_command_completed`). Mutating actions
  stay off until you turn them on.
- **New devices and saved actions appear on their own.** No reload needed.
- **More than one hub.** Each connection keeps its own entities, and upgrades
  keep the ones you have.
- **No loops.** It works alongside LabTether's own Home Assistant connector
  without mirroring itself.

You need Home Assistant 2024.12.0 or newer. It is tested with Home Assistant
Core 2026.10.2 and 2026.11.

## Install

### HACS (recommended)

1. In HACS, open the menu and choose **Custom repositories**.
2. Add `https://github.com/labtether/labtether-homeassistant` with type
   **Integration** (see the HACS
   [custom repository guide](https://hacs.xyz/docs/faq/custom_repositories/)).
3. Download **LabTether** and restart Home Assistant.

### Manual

Copy `custom_components/labtether` into your Home Assistant
`config/custom_components/` folder and restart Home Assistant.

## Set up

1. Go to **Settings > Devices & Services > Add Integration** and search for
   **LabTether**.
2. Enter your hub URL (for example `https://192.0.2.10:8443`) and an API key
   made for this Home Assistant, with only the access it needs: `assets:read`,
   `alerts:read` and `events:read` on Hub 3.0 (`metrics:read` on Hub 2.x), plus
   `assets:run`, `actions:read`, `actions:run` and `alerts:write`
   (`actions:exec` on Hub 2.x) if you use power switches, saved action buttons,
   or automation actions.
3. If your hub uses a private CA, copy its PEM file into the Home Assistant
   config folder first. Open **Certificate** and enter its path, for example
   `/config/labtether-ca.pem`. Certificate and hub-name checks stay on.
4. On **Choose what to import**, check the device and alert counts, then pick
   what to create: status sensors, CPU, memory and disk sensors, power
   switches, the `labtether.run_action` action, and how often to poll.

A few safety notes:

- LabTether needs HTTPS except on loopback addresses. **Allow API key over
  insecure HTTP** sends the key unencrypted.
- **Ignore TLS certificate errors** is for older setups. It cannot be combined
  with a CA path.

### Change it later

- **Configure** changes what is imported, `labtether.run_action` and the
  polling interval.
- If the API key stops working, Home Assistant asks you to sign in again
  instead of making you remove and re-add the hub.
- **Reconfigure** updates the hub URL, name, CA path or TLS settings in place.
  Leave the API key empty to keep the current one.
- If the CA file goes missing, **Settings > System > Repairs** asks for its new
  path.
- **Download diagnostics** on the integration's menu saves versions, settings
  and counts for a bug report, without the hub address, API key or device names.
- When a device is removed from LabTether for good, you can delete its stale
  device in Home Assistant.

## Entities

### Hub device

The hub device takes the **Name** you enter at setup, or **LabTether Hub**
when you leave it empty. Give each hub its own name when you add more than one.

| Entity | Type | Description |
|--------|------|-------------|
| Status | Binary sensor | Hub reachability (off when the last poll failed) |
| Devices | Sensor | Number of devices on the hub |
| Active alerts | Sensor | Number of firing alerts; its `devices` attribute names the devices |
| Saved actions | Button | One button per saved action on Hub 3.0 (when actions are enabled, administrators only) |

### One device per machine, VM or container

| Entity | Type | Description |
|--------|------|-------------|
| Status | Binary sensor | Online or offline; unknown while the hub can't tell |
| CPU usage | Sensor | CPU use in % (hosts, nodes, VMs and containers; unavailable while offline) |
| Memory usage | Sensor | Memory use in % (hosts, nodes, VMs and containers; unavailable while offline) |
| Disk usage | Sensor | Disk use in % (hosts, nodes, VMs and LXC containers; unavailable while offline) |
| Power | Switch | Start and shut down (VMs and containers only, administrators only) |

Power switches work for Proxmox VMs and LXC containers on Hub 3.0 (and also
TrueNAS VMs and Docker containers on Hub 2.x). Turning a Proxmox switch off
asks the guest to shut down; a guest that ignores the request keeps running.
Force stop stays a separate action in LabTether or through
`labtether.run_action`. Only Home Assistant administrators can use power
switches; automations can too.

A Docker host device has no usage sensors: the agent on that machine reports
them for its own host device. New setups get entity IDs from these names, for
example `sensor.labtether_hub_devices` and `sensor.nas01_cpu_usage`. After an
upgrade, your entities keep the IDs they already have.

## Live events and automation actions

### Live events from LabTether (Hub 3.0)

With an API key that includes `events:read`, the integration keeps a WebSocket
connection open to the hub and fires Home Assistant events immediately:

- `labtether_alert` (`entry_id`, `hub_name`, `asset_id`, `device_name`,
  `active`, `acknowledged`, `summary`)
- `labtether_device_status` (`entry_id`, `hub_name`, `asset_id`, `device_name`,
  `online`, plus `platform` and `capabilities` on connect)
- `labtether_command_completed` (`entry_id`, `hub_name`, `asset_id`,
  `device_name`, `request_id`, `status`, `exit_code`)

If the key lacks `events:read` (or the hub is 2.x), live push stays off and
periodic polling keeps working.

### Actions from Home Assistant automations

Turn on **Allow actions from automations** under **Configure** to enable
administrator-only actions and saved action buttons:

- `labtether.run_action`: runs an approved power action on a VM, container, or
  agent host (`vm.start` / `vm.shutdown` / `vm.stop`, `ct.start` /
  `ct.shutdown` / `ct.stop`, `reboot`, `shutdown`, `wake_on_lan`; plus TrueNAS
  VMs and Docker containers on Hub 2.x).
- `labtether.run_saved_action`: runs a saved action on Hub 3.0 by `action_id`
  (requires `actions:run`).
- `labtether.acknowledge_alert`: acknowledges an active device alert on Hub 3.0
  (requires `alerts:write`).

```yaml
action: labtether.run_saved_action
data:
  action_id: "nightly-prune"
```

`asset_id` is the device's LabTether ID, shown next to the model on its device
page. The editor writes `device_id` instead. `entry_id` is optional when that ID
is unique across your LabTether hubs. If two hubs have the same ID, the call is
rejected until you set `entry_id`.

## Running the LabTether hub

The experimental Home Assistant Supervisor add-on was retired on 2026-12-29.
Run LabTether Hub with Docker Compose or the standalone binary from
[labtether/labtether](https://github.com/labtether/labtether), then connect
Home Assistant with this HACS integration.

## Contributing

If you work with an AI coding agent, point it at [AGENTS.md](AGENTS.md) first.
Tests, QA and the release steps are in
[docs/development.md](docs/development.md).

## Help

- [LabTether docs](https://labtether.com/docs) and [GitHub Discussions](https://github.com/labtether/labtether/discussions)
- Security issues: report privately as described in [SECURITY.md](SECURITY.md)

## License

[Apache 2.0](LICENSE). Copyright 2026 LabTether.
