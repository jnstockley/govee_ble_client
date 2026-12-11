# Protocol Evidence and Hardware Tools

This reference records development captures and checks for the supplied devices.
It preserves historical observations; it does not establish support across all
firmware. For application setup and lifecycle handling, start with the
[application guide](APP_INTEGRATION.md). See [device status](PROJECT_STATUS.md)
for the current verification limits. Hardware tools below are manual and can
hold or change physical devices as described.

## H702A outdoor string lights

The H702A uses the Govee service ending in `1910`, notifications on `2b10`,
writes without response on `2b11`, and the V1 encrypted transport. The
capture shows `AA 40` for bulb count and a multi-frame `AC 03` status response.
The supplied string reported 15 bulbs. Its whole-string color mask starts
with `ff 7f`; the implementation builds the mask from the current link's count.
The tested device also returned the color groups for `AC 03 02 41 a5`.

The public H702A catalog returned 119 entries. Rainbow matched a single
activation write. Joyful's catalog matches the captured activation code and
all 133 uploaded parameter bytes. A second app capture matches all 109
uploaded parameter bytes for Wave, a version 0 RGBIC entry. Saved DIY effects use caller-supplied
parameters and a different activation subtype. The built-in Christmas scene
and the saved Christmas DIY effect have different codes.

On BLE firmware 01.02.17, automated live acceptance passed for power and
brightness with original values restored. Fresh connections also reported the
two tested solid RGB values, the expected tints for 3400 K and 4000 K,
Rainbow, Joyful, Rhythm and Sway selection, and two saved DIY presets.
White temperature returned the RGB tint without a separate observed Kelvin
value. The music test checks selected mode by BLE readback. Response to sound
still needs an in-person check.

The verifier is read-only by default. Supply `--exercise` to temporarily
change power and brightness on a single selected H702A. To repeat the color
and effect cases, use `--effects --catalog H702A.json --diy-file local-effects.json`.
The catalog file is the raw JSON from the
[Govee H702A entry](https://app2.govee.com/appsku/v1/light-effect-libraries?sku=H702A).
The local DIY file is a JSON array with an integer `code` and a Base64
`parameters` string per item. Add a `name` to select a preset by name.
With `--diy-file presets.diy.local.json`, use `--list-diy` to list local names or
`--apply-diy 'Name'` to play one and check the controller's active DIY code.
Keep personal effects and raw captures local.
The verifier requires the starting scene to be Rainbow, Joyful, or Wave,
or the starting DIY effect to be in the supplied file, so it can reapply it at the
end. It also restores and verifies the
uniform saved RGB values and original brightness. The optional catalog cases
exercise Rainbow, Joyful, and Wave. Use `--settings` to exercise and restore
one disabled timer and the power-memory setting.
Use `--transitions` to change and restore the duration and minute with Sleep
and Wake disabled. Use `--wave-speed --catalog H702A.json --diy-file local-effects.json`
with a supplied DIY active to check all three Wave uploads and restore the
original DIY while leaving the saved bulb records alone. Use `--phone-mic`
to send a two-color sequence and verify that the original saved settings
still match. Light output during the sequence requires observation. A transient setup failure gets one retry before
any test command is sent. The settings-page capture ends with `AA 41`
and a response containing `02`; an isolated settings change is still needed
to map the raw codes to their app labels.

### Govee Home feature coverage

| App feature | H702A library status and next evidence |
| --- | --- |
| Power, brightness, whole-string RGB and white temperature | Live-verified. Firmware reported the RGB tint for white-temperature writes. |
| Per-bulb color and brightness | The second capture shows single-bulb mask `01 00` and noncontiguous mask `02 40` in the RGB command. A live `33 05 15 02` masked brightness write changed the selected bulb only. A5 readback confirmed saved color and brightness, with neighbors preserved. |
| Built-in scenes | Rainbow and Joyful passed live. The second capture matches all 109 catalog bytes of Wave, the version 0 RGBIC case. Its upload uses the same A3 channel as Joyful, and the device reported Wave after a fresh connection. The third capture matches all three catalog speed steps. The edits affect offsets 50, 77, and 104 of Wave's 109-byte payload. Hardware acknowledged all three uploads and reported Wave after reconnecting. The reply does not expose the speed index, so visual speed remains unmeasured. |
| Music | Rhythm and Sway selection passed live. The second capture records Rhythm sensitivity writes with values 23 and 86 using the same parameter position. During live testing, the status mode record returned both values after reconnecting. The third capture shows 171 Phone Mic writes at roughly 20 Hz after the user switched sources. Each was seven bytes using fresh RC4 with the session key. All decrypt to `A5 02 83 R G B checksum`, with an additive 8-bit checksum. The app sends RGB values from its audio processing. No separate source selection write or acknowledgement was observed. A live two-color check completed 40 writes and confirmed the saved settings were intact on reconnect. Other music effects and the app's audio-to-color algorithm still need evidence. |
| DIY and snapshots | Saved-effect playback passed for two imported effects. Every captured DIY selection includes an A3 parameter upload, followed by activation. During live read-only testing with a DIY active, the app's observed `AA A3` query returned an all-zero payload twice, matching eight replies in the app captures. Startup status reports the active DIY code. A query that enumerates personal presets or retrieves their names and parameters from the controller remains unverified. In the fourth capture, the app displayed all four entries in the Default group with Internet access off before any preset was selected. No BLE inventory response preceded the July 4th and Christmas uploads. The fifth capture contains byte-exact uploads for all four existing presets. |
| Timers | `AA 23 FF` reads four slots. Captured slot 0 writes use `33 23 00 81 17 11 80` and `33 23 00 01 17 11 80` for the same 23:17 record. Bit `0x80` changes with enable. Action and repeat bits are preserved. A disabled slot changed and restored successfully on hardware. Direct Sleep and Wake reads (`AA 11` and `AA 12`) matched startup status. The third trace shows Sleep start/stop with enable codes 1/0 and duplicate duration bytes, and Wake enable/disable with codes 1/0. Direct BLE tests changed and restored disabled Sleep duration and Wake minute. The captured write format clears the stored custom transition color. |
| Settings | The settings-page query `AA 41` returned selector `02` and mode `00`. The second trace contains `33 41 02 01` and `33 41 02 00` plus acknowledgements. Both captured codes passed a live write and reconnect readback. Their app labels still need confirmation. |
| DreamView, provisioning, Matter, app automations | Govee advertises features beyond single-device lighting control. Identify which actions require a phone, other devices, a network, or an account before designing library support. Preserve local BLE for basic control. |

In all five captures, none of the H702A-to-phone replies included the four
known preset names, the Default group name, or the captured animation
payloads. All 13 `AA A3` replies had zero-filled payloads. The reassembled
`AC 03` startup status reports one active mode and its effect code when
applicable. The `AB` startup reads have the same reply layout across the
captures, and the direct ATT read is for the device name (`2A00`).
In the fifth capture, each of the four selections starts with a phone-to-light
`A3` upload before activation. The light returns upload and activation
acknowledgements. This establishes the direction of the captured preset data.
Whether another controller query can enumerate presets remains unknown.

The sixth capture compares reconnecting with and without Internet access
after a preset was created on another phone. The user reported that
`Testing` appeared only after Wi-Fi was enabled. Both encrypted BLE sessions
reported the same active DIY code (27). All five `AA A3` replies were
zero-filled, and neither session included a preset list or a DIY upload.
The active code alone does not identify `Testing`. The Bluetooth trace
does not show the Wi-Fi request. The app library is consistent with an
account sync, followed by local BLE playback when a preset is selected.
The `govee-ble-local` source identifies `AA A3` as the gradual-transition
flag query.

Govee documents scenes, DIY creation, scheduling, and DreamView for the
H702A family. Its manual also documents phone pairing and Matter setup.
The app review shows the timer and two microphone sources. The protocol
reference describes an account-derived Part layout for this model family
and is a starting point for interpreting the raw records. Govee documents a
cloud endpoint to list saved DIY effects for supported models and directs
users to the app for authoring. Availability on this H702A and the online
save path are unverified.

- [Govee H702A product page](https://us.govee.com/products/govee-outdoor-s14-bulb-string-lights-2)
- [Govee H702A manual](https://govee-oss-public.oss-us-east-1.aliyuncs.com/prod/permanent-directory/skuDescriptionFile/H702A.pdf)
- [Govee documented DIY scene query](https://developer.govee.com/reference/get-light-scene)
- [Govee instructions for authoring scenes](https://developer.govee.com/reference/control-you-devices)
- [Independent H6199 Phone Mic frame analysis](https://github.com/teh-hippo/ha-govee-led-ble/commit/3a50864)
- [Review with Govee Home screenshots](https://techbit.pt/en/govee-smart-outdoor-s14-bulb-string-lights-2-review/)
- [govee-ble-local protocol reference](https://pypi.org/project/govee-ble-local/)
- [govee-ble-local model notes](https://data.safetycli.com/packages/pypi/govee-ble-local/changelog?page=1)
- [H617A scene timing implementation](https://github.com/algrym/govee-ble-h617a#scene-speed-control)

Run `PYTHONPATH=src python examples/verify_h702a_ble.py --check-readbacks` to
check the records over BLE without changing a setting. With Rhythm already
active, `--rhythm` checks sensitivities 23 and 86 through fresh connections
and restores the previously reported value.

## H7126 air purifier

The H7126 manual describes Bluetooth as part of Govee Home app pairing and
Wi-Fi setup. Although public integrations do not list it as a BLE control
device, direct hardware interaction and app traces have verified power,
Sleep/Low/High, Custom-mode configuration, and panel-display commands.

The first H7126 probe found the Govee custom service
`00010203-0405-0607-0809-0a0b0c0d1910`, with the `2b10` notify characteristic
and `2b11` write-without-response characteristic. Both characteristics
advertised `read`, but the purifier returned `Read Not Permitted`; subscribing
to `2b10` without sending a request produced no notifications. These UUIDs
also appear in other Govee products, but that alone does not establish the
H7126 command format or whether its operational controls are available over
BLE. Do not infer purifier fan or mode payloads from lighting controls.

The supplied PacketLogger trace contains writes to `2b11` and replies on the
connection, but no ATT read request for purifier state. Its repeated `AA 01`
queries receive power-on responses; the payload does not change across the
captured mode/display operations. Separate H7126 notifications supplied by the
user use prefix `ee 05 01` to report Sleep (`01`), Low (`02`), or High (`03`),
and `ee 05 02` to report Custom.
Display and filter-life readback were established in later H7126 captures.

A later app-startup trace shows an `AA 19` query and a response whose zero-based frame offset 7 (payload offset 5)
is the filter-life percentage. The captured response had `00` at 0%; the
filter-reset trace had `64` (100%) at the same offset. The profile exposes
`request_filter_life()` and decodes that byte. The reset button sends
`33 17 01`, receives the observed `33 17 00` acknowledgement, and is followed
by an `AA 19` readback of 100%.

The initial mode query is two-stage. `AA 05 00` returns `AA 05 00 01` for the
gear-mode category or `AA 05 00 02` for Custom. For Sleep/Low/High, follow it
with `AA 05 01`; its final byte maps 1/2/3 to Sleep/Low/High. In Custom,
`AA 05 02` returns three mode/duration entries. The latest trace confirms the
selected schedule: Sleep for 10 minutes, Low for 1 hour 10 minutes, then High
with the app's “Continuous” duration. Finite durations encode total minutes as
two repeated big-endian 16-bit words: 10 minutes is `00 0A 00 0A`, and 70
minutes is `00 46 00 46`. `FF FF FF FF` encodes Continuous. The purifier echoes
`3A 05 02` schedule writes; the profile parses and can set all three entries.

After an opt-in `0xAA 0x01` query, one H7126 returned
`aa010000000000060000000000000000000000ad`. Its XOR checksum is valid. The
first response payload byte is `0x00`, which the common Govee response format
defines as power off; the remaining payload byte `0x06` is not decoded. This
matched the user's confirmation that the purifier was off. The common-format
`0x33 0x01 0x01` frame turned it on. A later capture verified `0x33 0x01 0x00`
(power off, checksum `32`); the purifier echoed the frame and the next `AA 01`
reply reported off.

The H7126 profile exposes `turn_on()`, `turn_off()`, `request_power_state()`,
`set_sleep_mode()`, `set_low_mode()`, `set_high_mode()`, `set_custom_mode()`,
`set_custom_schedule()`, and `set_panel_display()`. It also exposes
`request_filter_life()`, `reset_filter_life()`, `request_mode_hint()`, `request_gear_mode()`,
`request_custom_mode_settings()`, and `request_panel_display_state()`.

### Requested H7126 features

| Feature | Current evidence | BLE profile status |
| --- | --- | --- |
| Sleep, Low, High, Custom modes | `AA 05 00/01` reads the current mode; 1/2/3 map to Sleep/Low/High. `AA 05 02` reads three Custom mode/duration entries. The latest capture confirms Sleep/10 minutes, Low/70 minutes, and High/Continuous. `3A 05 02` updates are echoed by the device. | Mode and three-segment Custom schedule read/write implemented |
| Panel indicator LEDs on/off | Confirmed by the user: “Display” means the H7126 panel indicator LEDs. The trace shows `33 16 00 ff ff ff ff` followed by zero padding and checksum `25`, and `33 16 01 ff ff ff ff` followed by zero padding and checksum `24`. Notifications `ee 16 00` and `ee 16 01` report off and on; the startup `AA 16` query returned a recognizable state. | Commands, notifications, and device-verified query implemented |
| Power | `AA 01` reports state; `33 01 01` turns on and `33 01 00` turns off. Both commands are observed, and status replies confirm the result. | Read/write implemented |
| Filter life percentage and reset | `AA 19` response zero-based frame offset 7 (payload offset 5) is 0 at 0% and `64` (100%) after reset. The reset-button capture shows write `33 17 01`, acknowledgement `33 17 00`, then 100% readback. | `request_filter_life()` and `reset_filter_life()` implemented |

References: [H7126 manual](https://govee-oss-public.oss-us-east-1.aliyuncs.com/prod/permanent-directory/skuDescriptionFile/H7126.pdf), [H7126 mode/API report](https://github.com/wez/govee2mqtt/issues/369), [purifier display support](https://github.com/homebridge-plugins/homebridge-govee/wiki/Supported-Devices), [similar Govee BLE lights query codes](https://github.com/Jaano/govee_lights/blob/master/GOVEE_BLE.md). The two-stage `AA 05` mode query is now observed in an H7126 PacketLogger trace.

### Capturing additional BLE frames on iPhone

If you use an iPhone for Govee Home, Apple provides a Bluetooth logging profile
and PacketLogger. Install the Bluetooth logging profile on the iPhone, install
PacketLogger from Apple's Additional Tools for Xcode on the Mac, connect the
iPhone by USB, then choose **File → New iOS Trace** in PacketLogger. Capture
one normal app action at a time after the purifier is already configured:

1. Change mode through Sleep, Low, High, and Custom, recording the selected mode each time. The captured Low → High frame is `3a 05 01 03` with checksum `3d`.
2. Toggle Display. The captured `00` and `01` values are exposed as off and on.
3. Open the filter-life view or refresh it in the app.

In the trace, find ATT writes to characteristic `2b11` and notifications from
`2b10`. Share only those value bytes and which action produced each one. If
filter life changes only via app/cloud traffic and causes no BLE read or
notification, that is evidence it cannot be implemented through this BLE
profile. Do not share the full capture; it can contain unrelated device data.

## H5179 thermo-hygrometer

The H5179 profile uses the captured `INTELLI_ROCKS_HW` GATT service and its
`...2011` command/notification characteristic. It sends `AA 0A` for current
temperature and humidity and `AA 08` for battery percentage. The captured
measurement response stores temperature and humidity as little-endian
hundredths; temperature is represented in Celsius. `H5179Notification`
provides `temperature_c`, `temperature_f`, `humidity_percent`, and
`battery_percent`.

The profile uses the H5179-specific `AA 0A` and `AA 08` commands observed in
the supplied trace rather than substituting the `AA 01` combined-measurement
query documented for related thermometer models.

The current-measurement response contains no device timestamp. The watcher
reports when it received the latest BLE measurement, using the host's local
clock. Related Govee thermometer protocol notes describe a separate historical
data transfer with records marked by relative minute offsets. That could
support estimated sample times, but the historical transfer was not present in
the supplied H5179 trace and has not been verified against this device.

To monitor an H5179 directly over BLE:

```sh
PYTHONPATH=src python examples/watch_h5179_ble.py
```

The watcher queries temperature/humidity every five seconds and battery every
minute. It prints both Celsius and Fahrenheit conversions.

The related [GoveeBTTempLogger protocol notes](https://github.com/wcbonner/GoveeBTTempLogger#2026-05-21-encryption-details)
document the H5179 family’s command characteristic and battery query. The
[H5075 protocol notes](https://github.com/Heckie75/govee-h5075-thermo-hygrometer/blob/main/API.md)
show the measurement and battery response layouts for the related thermometer
protocol family.

## H7102 tower fan

The H7102 profile uses the Govee service `...1910`, notification
characteristic `...2b10`, and command characteristic `...2b11`. It establishes
the captured AES/RC4 V1 session and exposes power, mode, speed, display, and
Custom settings readback. The selector-2 reply contains a 16-byte block with a
leading marker and three speed/duration entries. The speed byte's `0x10` bit
encodes per-segment oscillation: the capture showed `0x15` for speed 5 with
oscillation on and `0x05` for speed 5 with it off. Durations use duplicated
big-endian minute values and `FF FF FF FF` for Continuous.
The observed work-mode codes are Normal `1`, Sleep `5`, Nature `6`, and Custom
`2`; speed readback has matched app values 5 through 8.
The display query has returned both on and off in user captures.

`H7102Client` provides encrypted state queries and the captured power,
work-mode, speed, panel-display, and oscillation commands. Custom schedules
can be read as speeds, durations, and per-segment oscillation, and written
with `set_custom_schedule()`.
Global oscillation is queried with `AA 1F 01`. The following response byte is
`00` for off and `01` for on. All 12 samples across two physical off/on cycles
matched in powered-on Normal mode at speed 5, with no disconnects. Other
speeds, modes, and powered-off behavior still need confirmation.
Use `request_oscillation_state()` and `receive()` to
update `fan.state.oscillation_state`. The regular state snapshot also queries it.
Speed writes use the captured
`33 05 01 <speed>` layout, confirmed in the capture at speed 8; values 1–4
still need verification. Mode writes for Sleep and Nature were captured;
Normal uses its observed state code. Custom mode requires a settings block.

For the current global oscillation query findings and a controlled off/on
comparison tool, see [H7102 oscillation investigation](H7102_OSCILLATION.md).

The raw watcher remains available for inspecting decrypted frames:

```sh
PYTHONPATH=src python examples/watch_h7102_raw_ble.py
```

To step through readback and command checks with per-step confirmation against
Govee Home, run the verifier below. It powers the fan on before testing its
mode and speed controls, then offers to restore the state it read at startup.
Global oscillation writes now receive a query/readback check as well as the
operator's physical or app comparison.

```sh
PYTHONPATH=src python examples/verify_h7102_ble.py
```

The verifier logs plaintext application frames before encryption. It does not
print session keys or encrypted GATT payloads.

The frame encryption uses the `cryptography` package's AES and legacy ARC4
primitives. This compatibility protocol uses a publicly recovered app key and
an XOR checksum, which is not cryptographic authentication. A separate
AES-GCM V2 scheme is not implemented here. See the
[govee-ble-local protocol reference](https://github.com/Brady-Woods/govee-ble-local/blob/master/spec/docs/GOVEE_BLE_GATT_PROTOCOL.md)
and the negative
[H61F6 investigation](https://github.com/egold555/Govee-Reverse-Engineering/blob/master/Products/H61F6.md).

To watch the latest power notification and app mode/display commands in an
iPhone PacketLogger capture while Govee Home remains connected, run:

```sh
python examples/watch_h7126_trace.py govee.pklg
```

The script prints once per second. Power, mode, and display come from purifier
notifications when present. Filter life remains unavailable unless a BLE
value is captured. The
trace file must be updated on disk during capture for the display to be live;
otherwise stop/save the trace and the script will report the captured values.

For a direct BLE connection that polls the verified power query once per
second, run:

```sh
PYTHONPATH=src python examples/watch_h7126_ble.py
```

This holds a BLE connection, so disconnect Govee Home first. It also attempts
the two direct GATT reads once on startup; the H7126 has previously rejected
both. The script prints power from `AA 01`, mode from `EE 05` or the observed
`AA 05 00/01` queries, and the saved Custom schedule from an `AA 05 02` query
regardless of the currently active mode,
display from `EE 16` or the device-verified `AA 16` reply, and filter life from zero-based frame offset 7 (payload offset 5)
of `AA 19` replies (confirmed at 0% and 100%).
Other notification bytes are printed without interpretation.

For an interactive hardware-verification pass of the H7126 profile, run:

```sh
PYTHONPATH=src python examples/verify_h7126_ble.py
```

It prints every BLE write and notification, checks device acknowledgements and
decoded state readbacks, and asks you to compare each result with Govee Home or
the cloud API. It does not call the cloud API or ask for API credentials. Each
state-changing test requires confirmation before sending. The filter-reset
step specifically warns that it resets the counter to 100%, then queries and
checks the readback. It reconnects if
the purifier drops its BLE connection during a comparison pause. If every test
runs, the purifier finishes on in Custom mode with the test schedule and panel
display off.

To inspect the purifier and optionally try the status/power probes, place it
near the BLE adapter, close the Govee app so it is not holding a connection,
then run:

```sh
PYTHONPATH=src python examples/inspect_h7126.py
```

The probe prints advertisements and GATT service/characteristic UUIDs and
properties, reads characteristics explicitly marked readable, and briefly
subscribes to notifications. It then offers an optional common-format power
status query (`0xAA 0x01`). It returned a valid off-state response on this
H7126 and a valid on-state response after power-on. The probe never sends the
power-on command unless you explicitly accept its separate prompt, which
appears only after an `off` status notification. Before sharing output, remove device
identifiers/addresses and inspect raw values for unique tokens. Do not share
an unfiltered Bluetooth snoop capture or Wi-Fi setup traffic, which may
contain credentials.


### H7126 filter-life offset correction (2026-10-24)

Three consecutive live filter queries returned 100 at zero-based frame offset 7
(payload offset 5), matching Govee Home's 100%. Frame offset 6 was zero. The
previous parser incorrectly used offset 6 and displayed 0%. The parser and
trace watcher now use offset 7; a regression fixture preserves the observed
reply without device identifiers. No filter reset was sent during this check.
