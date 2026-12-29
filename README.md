# Tomons Wallbox for Home Assistant

[![hassfest](https://github.com/mKenfenheuer/ha-tomons-wallbox/actions/workflows/hassfest.yml/badge.svg)](https://github.com/mKenfenheuer/ha-tomons-wallbox/actions/workflows/hassfest.yml)
[![HACS](https://github.com/mKenfenheuer/ha-tomons-wallbox/actions/workflows/hacs.yml/badge.svg)](https://github.com/mKenfenheuer/ha-tomons-wallbox/actions/workflows/hacs.yml)
[![Tests](https://github.com/mKenfenheuer/ha-tomons-wallbox/actions/workflows/test.yml/badge.svg)](https://github.com/mKenfenheuer/ha-tomons-wallbox/actions/workflows/test.yml)

Home Assistant integration for the Tomons EV Charger (made by Shenzhen Inateck,
the app is called "tomons"). It reads live values and controls the wallbox
over the manufacturer's MQTT broker.

This is an unofficial project. It is not affiliated with or endorsed by Tomons
or Inateck.

## What you get

| Entity | Type | Notes |
| --- | --- | --- |
| Status | Sensor | unplugged, plugged, waiting, charging, paused, complete, fault, charge error |
| Charging power | Sensor | W |
| Charging current | Sensor | A |
| Voltage | Sensor | V, as reported by the wallbox |
| Session energy | Sensor | kWh of the current session |
| Session duration | Sensor | |
| Temperature | Sensor | diagnostic |
| Vehicle | Binary sensor | plugged in or not |
| Current limit | Number | range as reported by the wallbox, e.g. 6–16 A |
| Charging | Switch | start and pause |
| Total energy, Energy today, Energy this month | Sensor | kWh, from the statistics of the wallbox |
| Charge mode | Select | immediate, time window, energy limit, delayed |
| Energy limit | Number | kWh per session, used by the mode *energy limit* |
| Charge delay | Number | minutes, used by the mode *delayed* |
| Charging window start / end | Time | used by the mode *time window* |
| Charge lock | Switch | on: charging needs a release |
| Ground fault, phase loss and contactor stuck warning | Switch | the protective warnings of the app |
| Overvoltage, undervoltage and overcurrent threshold | Sensor | diagnostic, read only |
| Fault | Binary sensor | diagnostic, on while the wallbox reports an alarm |
| Wi-Fi network, IP address | Sensor | diagnostic |
| Field … (raw) | Sensor | diagnostic, disabled by default: every other value the wallbox reports, undecoded |

Values arrive as push messages from the wallbox. The integration also polls
live values every 30 seconds and settings and statistics every 5 minutes.
Firmware, hardware version and product code appear on the device page.

## Status

Tested with one Tomons EV Charger, product code `500010-C0200110`, firmware
1.6.2.

- Reading all values: verified on the wallbox.
- Setting the current limit: verified on the wallbox (command acknowledged and
  read back).
- Charge mode, energy limit, delay, charging window, charge lock and the three
  warning switches: verified on the wallbox (acknowledged and read back). The
  app only offers full hours for the charging window; the wallbox also stores
  minutes, whether it honours them is untested.
- The wallbox reports no state of charge of the vehicle.
- Start and pause: implemented as the protocol defines it, **not yet verified
  on real hardware**. The switch only sends a command when the reported state
  allows it. Please open an issue with your result.

Other Tomons or Inateck models may work, but are untested.

## Installation

### HACS

1. HACS → ⋮ → *Custom repositories*.
2. Add `https://github.com/mKenfenheuer/ha-tomons-wallbox`, type *Integration*.
3. Install *Tomons Wallbox* and restart Home Assistant.

### Manual

Copy `custom_components/tomons_wallbox` into the `custom_components` folder of
your Home Assistant configuration and restart.

## Setup

1. Pair the wallbox with the Tomons app first and connect it to your Wi-Fi.
2. *Settings → Devices & services → Add integration → Tomons Wallbox*.
3. Enter the email and password of your Tomons account.

The login runs once. The integration fetches the MQTT credentials of your
account and the eight network keys of your wallbox, stores those in the config
entry and discards the password and the session token.

### After pairing the wallbox again

Pairing in the app creates a new device ID and new keys. The integration
notices bad credentials or unreadable messages and asks you to log in again
(*Reconfigure*/*Re-authenticate* on the integration). You can also just add the
integration again; an existing wallbox is updated, not duplicated.

## How it works

The wallbox opens an MQTT connection to `mqtt.licheng-tech.com` and talks in
short binary frames. Each frame is AES-128-CBC encrypted with a key derived
from a per-device base key and a per-frame nonce, and protected by a CRC16 over
the plaintext. The base keys are specific to your wallbox and your pairing. The
manufacturer's API returns them to the account owner, which is what the setup
step uses.

Home Assistant connects to the same broker with your account's MQTT
credentials, sends requests to `device/<id>/receive` and listens on
`device/<id>/send`.

## Security and privacy

- The Tomons password is sent to the manufacturer's API over HTTPS once per
  login and is never stored.
- Stored in the config entry: MQTT user and password of your account, the
  device ID, the MAC address and the eight network keys. Anyone who can read
  your Home Assistant configuration can control the wallbox. Protect backups
  accordingly.
- The manufacturer's broker only offers unencrypted MQTT on port 1883. The
  MQTT credentials therefore travel in clear text between Home Assistant and
  the broker, exactly as they do for the wallbox itself. The frame contents
  stay encrypted with keys that are never sent over MQTT. Checked on
  2026-12-29: ports 8883 and 8084 are closed, port 443 serves the broker's web
  dashboard only, and port 1883 does not answer a TLS handshake.
- If you run a broker of your own, the options offer TLS with certificate
  verification.
- Incoming frames are accepted only with valid padding and CRC. Measurements
  outside plausible limits are ignored. The current limit is checked against
  the range the wallbox reports and a hard limit of 6–32 A before sending.
- Diagnostics redact credentials, keys, device ID and MAC address.

## Options

*Configure* on the integration lets you change the MQTT host and port. This is
only useful if your network redirects the wallbox to a broker of your own. The
default is the manufacturer's broker.

## Limitations

- Cloud dependent: without the manufacturer's broker there is no connection.
  Bluetooth is not used.
- Total energy across sessions is not reported; use the session energy sensor
  with a utility meter helper if you need totals.
- Charging schedules, RFID cards and other app features are not exposed.

## Troubleshooting

- **Entities unavailable**: the wallbox has not sent a valid message for two
  minutes. Check that it is online in the Tomons app.
- **Asked to log in again**: the wallbox was paired again, or the account
  password changed.
- **Bug reports**: attach the diagnostics download. Never post passwords, keys
  or raw MQTT captures.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-test.txt
pytest
```

## Credits

Protocol knowledge builds on the public work in
[zoid1988/ha-inateck-wallbox](https://github.com/zoid1988/ha-inateck-wallbox)
and [Limo123123/ha-tomons-charger](https://github.com/Limo123123/ha-tomons-charger).

## License

MIT, see [LICENSE](LICENSE). Tomons is a trademark of its owner and is used
only to identify the supported product.
