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
- **Power switches** to start and shut down VMs and containers.
- **Hub sensors** for reachability, device count and active alerts, ready to
  use in automations.
- **The `labtether.run_action` action** for start and stop from your own
  automations. It is off until you turn it on.
- **New devices appear on their own.** No reload needed.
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
   made for this Home Assistant, with only the access it needs: `assets:read`
   and `alerts:read` (plus `metrics:read` on Hub 2.x), and `assets:run`
   (`actions:exec` on Hub 2.x) if you use power switches or
   `labtether.run_action`.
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

## The `labtether.run_action` action

Runs an approved start or stop action from an automation you control. It is off
by default and does not expose any other connector actions or parameters.

In the automation editor, pick the device and the action. In YAML, use
`vm.start` / `vm.shutdown` / `vm.stop` for Proxmox VMs and
`ct.start` / `ct.shutdown` / `ct.stop` for Proxmox LXC containers. On Hub 2.x,
TrueNAS VMs (`vm.start` / `vm.stop`) and Docker containers
(`container.start` / `container.stop`) are also supported. For Proxmox,
`vm.shutdown` / `ct.shutdown` ask the guest to shut down, while `vm.stop` /
`ct.stop` force it off.

```yaml
action: labtether.run_action
data:
  asset_id: "pve-vm-100"
  action: "vm.start"
```

`asset_id` is the device's LabTether ID, shown next to the model on its device
page. The editor writes `device_id` instead. `entry_id` is optional when that ID
is unique across your LabTether hubs. If two hubs have the same ID, the call is
rejected until you set `entry_id`.

## Run the hub inside Home Assistant (experimental)

This repository also has a Home Assistant add-on that runs the LabTether hub
itself. For a homelab you rely on, Docker Compose is still the recommended way
to run the hub.

In **Settings > Apps > App store** (**Settings > Add-ons > Add-on Store**
before Home Assistant 2026.2), add
`https://github.com/labtether/labtether-homeassistant#homeassistant-addon-repo`.
The configuration and database options are in
[`addon/labtether/DOCS.md`](addon/labtether/DOCS.md). The add-on runs the hub
and its embedded web console on port `8443`. Install the integration above if
you also want LabTether entities.

## Contributing

If you work with an AI coding agent, point it at [AGENTS.md](AGENTS.md) first.
Tests, QA and the release steps are in
[docs/development.md](docs/development.md).

## Help

- [LabTether docs](https://labtether.com/docs) and [GitHub Discussions](https://github.com/labtether/labtether/discussions)
- Security issues: report privately as described in [SECURITY.md](SECURITY.md)

## License

[Apache 2.0](LICENSE). Copyright 2026 LabTether.
