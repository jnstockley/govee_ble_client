# H702A BLE light support

## Goal

Support the H702A Outdoor S14 Bulb String Lights 2 through the same local BLE
connection used by Govee Home. Match the app's device controls as evidence
becomes available, starting with the H702A the user can test. Use that model
to establish a path for other Govee lights.

## Approaches

- **Native profile with upstream protocol references (selected).** Build on
  this repository's discovery, GATT connection, and V1 encryption. Compare
  behavior with the H702A capture and the published `govee-ble-local` profile.
  This fits the library's connection injection and write semantics. It
  requires implementing and maintaining H702A-specific behavior here.
- **Adapter around `govee-ble-local`.** Its model catalog could accelerate
  basic control across more lights. The H702A still needs live verification
  and effect support. An adapter would also need to reconcile ownership of
  the BLE connection, subscriptions, and retries with this library.

## Protocol and API

Add an H702A profile and a session client using the pattern in
`profiles/h7102.py`. The caller supplies a connected `GattConnection` and
owns the link. The session validates the GATT layout and owns the encrypted
notification subscription. A single internal receiver routes replies to
pending operations and updates state from unsolicited reports. Callers
observe state without consuming the underlying notification stream.
Applications that provide discovery and connection setup, including Home
Assistant, can use their existing connection strategy.

Keep model-specific command encoding and reply decoding in the profile.
Expose typed, observable state and report unverified or missing fields as
unknown. Power replies can update power independently. An acknowledgement
can report command completion, while a state reply or notification is needed
to report a device value as observed. Verify the startup status sequence and
bulb count before constructing whole-string color masks. Treat the 15 bulbs
in this sample as a device observation. Determine supported brightness and
Kelvin ranges from evidence.

Serialize each transaction on its device, including an effect upload and its
activation. Bound response waits and any multi-frame assembly. Stop before
activation if sending the upload frames fails. In the trace the app sends
activation before the upload reply for Joyful, Sway, and both DIY effects.
Verify reply handling and wire order on hardware. Discard stale replies
after reconnect and never automatically replay an uncertain write. Keep
independent devices concurrent. A canceled operation must leave the session
usable or close it cleanly.

## Delivery milestones

| Milestone | Evidence and acceptance |
| --- | --- |
| Whole-string control | Verify power, brightness, RGB, and color temperature on the H702A. Match captured command frames and compare readback on a fresh connection. Capture a second known Kelvin setting and verify the status fields before exposing confirmed readback. |
| Built-in effects | Reproduce Rainbow and Joyful using the matching catalog entries. Find a captured example of the other populated catalog format before enabling it. Test upload acknowledgements, activation ordering, and interruption before the last upload frame is sent. |
| Music and saved DIY | Reproduce Rhythm, Sway, Christmas, and Hawkeyes on hardware. Determine which parameters and saved-effect data come from the device, a public catalog, or the account. Verify additional parameters independently. |
| Remaining app controls | Inventory the H702A settings, bulb/part controls, and DIY editing in the app. Capture one operation at a time and add each supported control after verification. Confirm whether account features require an optional catalog or import workflow. |
| Other lights | Verify H702B and H702C when hardware evidence is available. Extract shared protocol code when a second verified model needs it. Track support per model, operation, and tested firmware. |

Keep direct light control local and account-free, with basic commands
available when catalog data is absent. Allow callers to supply H702A
catalog data for local effect activation. Evaluate personal DIY import or
an optional provider after verifying what account data is necessary.
Keep the Home Assistant integration out of the library's runtime dependencies.

## Available evidence

The local H702A PacketLogger trace contains the V1 handshake and 151 subsequent
application frames decoded with the session key and validated by checksum.
GATT discovery identifies the Govee service ending in `1910`, notification
characteristic `2b10`, and write characteristic `2b11`. The startup exchange
includes a bulb-count reply consistent with 15 bulbs and a multi-frame status
response. Power, the three brightness values, two static RGB colors, one
temperature setting, and the listed effects all have corresponding BLE
writes. The trace contains a settings-page request whose fields still need
interpretation.

The upstream H702A row provides app-traced whole-device controls and status
handling. Its changelog identifies the count read and multi-frame status
sequence. Its H702A entry has no bundled scene catalog and is unverified on
the maintainer's hardware. This repository's capture establishes app traffic.
An independent library-driven run is needed to demonstrate control and
readback on the user's unit.

Govee's public H702A scene endpoint returned 119 built-in effects across nine
categories without account credentials. Rainbow's catalog code matches its
single BLE command. Joyful's catalog code and all 133 decoded parameter
bytes match the captured BLE activation and eight-frame upload. The catalog
contains four entries without an upload payload, 76 with parameters under
command version 1, and 39 with parameters under version 0. The capture checks
Rainbow and Joyful. It leaves the populated version 0 format and other
entries to verify. The catalog's built-in Christmas entry uses a different
code from the captured DIY preset of the same name.

- [Govee H702A manual](https://govee-oss-public.oss-us-east-1.aliyuncs.com/prod/permanent-directory/skuDescriptionFile/H702A.pdf)
- [Govee H702A scene endpoint](https://app2.govee.com/appsku/v1/light-effect-libraries?sku=H702A)
- [govee-ble-local package documentation](https://pypi.org/project/govee-ble-local/)
- [govee-ble-local changelog](https://data.safetycli.com/packages/pypi/govee-ble-local/changelog?page=1)
- [Govee Lights catalog retrieval](https://github.com/Jaano/govee_lights#scene-effects)

## Verification

Use redacted protocol fixtures and fake peripherals for exact bytes, partial
readback, malformed frames, timeouts, cancellation, and reconnects. Keep the
original trace and session material local. Run the offline suite with branch
coverage and Ruff. Provide a manual H702A example with an explicit opt-in to
writes. Record hardware and firmware evidence per operation before listing it
as verified.
