# bas-IP intercom for Home Assistant

[Описание на русском](README.ru.md)

Local control of bas-IP door panels and indoor monitors. No bas-IP cloud, no SIP server.

This is an unofficial project. It is not made or supported by bas-IP.

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=zwulf1k&repository=ha-basip&category=integration)

## Screenshots

Taken on a test Home Assistant with simulated devices and a drawn camera picture.

**Door panel**

<img src="docs/panel.png" alt="Door panel" width="700">

**Indoor monitor**

<img src="docs/monitor.png" alt="Indoor monitor" width="700">

## What works

| | Door panel | Indoor monitor |
|---|---|---|
| Tested on | AV-03D, firmware 3.12.1 and 3.14.2 | AT-07L, firmware 5.12.1. Firmware 6 is **not tested** |
| Camera | snapshots, live video, pictures of the last ring and the last granted access | |
| Events | doorbell ring, door and access log, last call, `basip_event` on the event bus | call state |
| Control | open the door (button or lock), sounds, volume, backlight, call times, language, reboot | do not disturb, silent mode, auto answer, standby screen, language, message, reboot |
| Setup | video password, keys and codes, lock and door sensor, SIP server, network, own sounds, pairing with a monitor | network |
| Calls | | rings when another intercom in Home Assistant rings |

Other models use the same documented API and may work, but nobody has checked them yet. Reports are welcome in Issues.

Checked on real devices: snapshots, live video, the ring event and calling the monitor. Opening the door from Home Assistant follows the bas-IP documentation but has not been tried on a real lock. There is no two-way audio. Pictures, the lock entity, keys, codes, lock settings, SIP, network, own sounds and pairing were tested only against simulated devices.

## Install

Needs Home Assistant 2026.3 or newer.

1. In HACS open the menu, choose *Custom repositories*, add `https://github.com/zwulf1k/ha-basip` with the type *Integration*.
2. Install *bas-IP intercom* and restart Home Assistant.
3. Open *Settings → Devices & services → Add integration → bas-IP* and enter the IP address of the device.

A panel asks for the username and password of its web page. A monitor needs no password for calls; add one later with *Reconfigure* to get its settings as entities.

Wrong passwords: a panel blocks an address after three of them. The integration never retries a rejected login by itself, it asks you for a new password.

### Video

The panel has a separate login for its video stream. If it differs from the web login you only get snapshots, and Home Assistant shows a hint in *Repairs*. Open the options of the panel to enter the video password or to set a new one.

### Firmware updates

Old and new firmware work with the same version of the integration. After an update of the device the integration reloads by itself and shows the new version.

Newer monitor firmware (6.0.0) moves the web page to HTTPS with a self-signed certificate. The integration follows that move on the same address only and does not verify the certificate. **Nobody has tried firmware 6 on a real monitor yet**, only a simulated device was used. If you have one, please report in Issues.

## Doorbell notification

[![Import blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fzwulf1k%2Fha-basip%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fbasip%2Fdoorbell_notification.yaml)

Sends a picture from the panel to your phone with an *Open* button. Needs the Home Assistant mobile app.

## Pictures, lock and events

- *Last ring* and *Last access* are image entities. To keep the pictures, turn on the option in *Video and lock*: they go to `media/basip`, the newest 200 per panel.
- The *Door lock* entity is disabled by default. The panel reports no lock state, so it shows *unlocked* for 5 seconds after opening. Anyone who can control it can open your door, so think before you expose it to a voice assistant.
- Rings and access events are also sent as `basip_event` with `type`, `entity_id` and `entry_id`.

## Panel settings

Open the options of the panel (the gear icon). The menu has video and lock, keys and codes, SIP server, network, own sounds and pairing with a monitor. Every change to keys, codes and the network asks for confirmation.

## Ring the monitor from another intercom

In the options of the monitor choose any `binary_sensor` that turns on when someone rings and, if you like, a `button` that opens that door. When the sensor turns on, the monitor rings. Pressing the unlock button on the monitor during the call presses your button in Home Assistant.

*Do not call when on* lists switches that stop the call, for example an auto-open mode. The *Test call* button rings the monitor and never opens a door.

## Development

```
pip install -r requirements_test.txt
python -m pytest -q
```

MIT license.
