"""Offline checks for the H702A protocol and encrypted session."""

from types import SimpleNamespace

import pytest

from govee_ble_client.exceptions import UnsupportedDeviceError
from govee_ble_client.profiles.h702a import H702AProfile


@pytest.mark.parametrize(
    ("name", "matches"),
    [("GVh702a_1234", True), ("GVH7102_1234", False), (None, False)],
)
def test_matches_only_h702a(name, matches):
    assert H702AProfile().matches(SimpleNamespace(name=name)) is matches


def test_validates_gatt_layout(connection_factory):
    profile = H702AProfile()
    connection = connection_factory(profile)
    profile.validate_connection(connection)


@pytest.mark.parametrize("properties", [("read", "write"), ("notify", "write")])
def test_rejects_gatt_layout_without_observed_properties(
    connection_factory, properties
):
    profile = H702AProfile()
    connection = connection_factory(profile)
    for characteristic, prop in zip(connection.services[0].characteristics, properties):
        characteristic.properties = [prop]
    with pytest.raises(UnsupportedDeviceError):
        profile.validate_connection(connection)


@pytest.mark.parametrize(
    ("enabled", "frame"),
    [
        (False, "3301000000000000000000000000000000000032"),
        (True, "3301010000000000000000000000000000000033"),
    ],
)
def test_power_command_matches_capture(enabled, frame):
    assert H702AProfile.build_power_command(enabled) == bytes.fromhex(frame)


@pytest.mark.parametrize("enabled", [0, 1, None])
def test_power_command_requires_bool(enabled):
    with pytest.raises(TypeError):
        H702AProfile.build_power_command(enabled)


@pytest.mark.parametrize(
    ("percent", "frame"),
    [
        (10, "33040a000000000000000000000000000000003d"),
        (50, "3304320000000000000000000000000000000005"),
        (100, "3304640000000000000000000000000000000053"),
    ],
)
def test_brightness_command_matches_capture(percent, frame):
    assert H702AProfile.build_brightness_command(percent) == bytes.fromhex(frame)


@pytest.mark.parametrize("percent", [True, False, 0, 101, 1.5])
def test_brightness_requires_integer_percent_in_range(percent):
    with pytest.raises(ValueError):
        H702AProfile.build_brightness_command(percent)


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        ("aa010100000000000000000000000000000000aa", True),
        ("aa010000000000000000000000000000000000ab", False),
        ("3301000000000000000000000000000000000032", None),
        ("aa010200000000000000000000000000000000a9", None),
        ("aa010100000000000000000000000000000000ff", None),
        ("aa0101aa", None),
    ],
)
def test_power_state_only_comes_from_valid_power_reply(frame, expected):
    assert H702AProfile.parse_power_reply(bytes.fromhex(frame)) is expected


@pytest.fixture
def encrypted_session(monkeypatch, connection_factory):
    """Replace only the already-tested encrypted I/O boundary."""
    import asyncio

    from govee_ble_client.exceptions import DeviceNotConnectedError
    from govee_ble_client.profiles import h702a

    class Transport:
        def __init__(self, connection, **uuids):
            self.connection = connection
            self.established = False
            self.writes = asyncio.Queue()
            self.replies = asyncio.Queue()
            self.closed = False
            connection.transports.append(self)

        async def connect(self, *, timeout):
            if self.connection.handshake_error is not None:
                raise self.connection.handshake_error
            self.established = True
            self.unsubscribe = self.connection.add_disconnect_callback(self.link_lost)

        async def write(self, frame):
            self.writes.put_nowait(frame)
            await self.connection.on_write(self, frame)

        async def receive(self):
            reply = await self.replies.get()
            if isinstance(reply, Exception):
                raise reply
            return reply

        async def close(self):
            if self.established:
                self.unsubscribe()
            self.established = False
            self.closed = True

        def link_lost(self):
            self.replies.put_nowait(DeviceNotConnectedError("test link lost"))

    def factory():
        callbacks = set()
        connection = connection_factory(H702AProfile())
        connection.transports = []
        connection.handshake_error = None

        async def on_write(transport, frame):
            pass

        def subscribe(callback):
            callbacks.add(callback)
            return lambda: callbacks.discard(callback)

        def lose_link():
            connection.is_connected = False
            for callback in tuple(callbacks):
                callback()

        connection.on_write = on_write
        connection.add_disconnect_callback = subscribe
        connection.lose_link = lose_link
        return h702a.H702AClient(connection), connection

    monkeypatch.setattr(h702a, "GoveeAesRc4V1", Transport, raising=False)
    return factory


def test_session_routes_immediate_reply_and_ack_does_not_invent_brightness(
    encrypted_session, run_async
):
    from govee_ble_client import build_packet

    async def check():
        client, connection = encrypted_session()

        async def reply_during_write(transport, frame):
            transport.replies.put_nowait(build_packet(0xAA, 0x02))
            if frame[:2] == b"\xaa\x01":
                transport.replies.put_nowait(build_packet(0xAA, 0x01, b"\x01"))
            else:
                transport.replies.put_nowait(build_packet(0x33, 0x04))

        connection.on_write = reply_during_write
        async with client:
            assert await client.read_power() is True
            assert client.state.power_state is True
            await client.set_brightness(50)
            assert client.state.brightness_percent is None
        assert connection.transports[0].closed
        assert connection.is_connected

    run_async(check())


def test_serializes_commands_per_device_and_allows_independent_progress(
    encrypted_session, run_async
):
    import asyncio

    from govee_ble_client import build_packet

    async def check():
        first, first_connection = encrypted_session()
        other, other_connection = encrypted_session()
        async with first, other:
            transport = first_connection.transports[0]
            second_started = asyncio.Event()

            async def second_command():
                second_started.set()
                await first.set_brightness(10)

            one = asyncio.create_task(first.set_power(False))
            assert (await transport.writes.get())[:3] == b"\x33\x01\x00"
            two = asyncio.create_task(second_command())
            await second_started.wait()
            assert transport.writes.empty()
            independent = asyncio.create_task(other.read_power())
            other_transport = other_connection.transports[0]
            assert (await other_transport.writes.get())[:2] == b"\xaa\x01"
            other_transport.replies.put_nowait(build_packet(0xAA, 0x01, b"\x01"))
            assert await independent is True
            transport.replies.put_nowait(build_packet(0x33, 0x01))
            await one
            assert (await transport.writes.get())[:3] == b"\x33\x04\x0a"
            transport.replies.put_nowait(build_packet(0x33, 0x04))
            await two

    run_async(check())


def test_timed_out_write_requires_new_link_and_ignores_delayed_reply(
    encrypted_session, run_async
):
    import asyncio

    from govee_ble_client import build_packet
    from govee_ble_client.exceptions import DeviceNotConnectedError

    async def check():
        client, connection = encrypted_session()
        await client.connect()
        old = connection.transports[0]
        old.replies.put_nowait(build_packet(0xAA, 0x01, b"\x01"))
        with pytest.raises(TimeoutError):
            await client.set_power(False, timeout=0.002)
        assert old.closed
        old.replies.put_nowait(build_packet(0x33, 0x01))
        with pytest.raises(DeviceNotConnectedError):
            await client.connect()
        connection.lose_link()
        connection.is_connected = True
        async with client:
            assert client.state.power_state is None
            retry = asyncio.create_task(client.set_power(True))
            fresh = connection.transports[-1]
            assert (await fresh.writes.get())[:3] == b"\x33\x01\x01"
            assert not retry.done()
            fresh.replies.put_nowait(build_packet(0x33, 0x01))
            await retry

    run_async(check())


def test_link_loss_wakes_waiter_and_cancellation_retires_write(
    encrypted_session, run_async
):
    import asyncio

    from govee_ble_client.exceptions import DeviceNotConnectedError

    async def check():
        client, connection = encrypted_session()
        await client.connect()
        transport = connection.transports[-1]
        waiting = asyncio.create_task(client.read_power())
        await transport.writes.get()
        connection.lose_link()
        with pytest.raises(DeviceNotConnectedError):
            await waiting
        await client.close()
        connection.is_connected = True
        await client.connect()

        async def block_write(transport, frame):
            await asyncio.Event().wait()

        connection.on_write = block_write
        transport = connection.transports[-1]
        writing = asyncio.create_task(client.set_brightness(50))
        await transport.writes.get()
        writing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await writing
        assert transport.closed
        await client.close()
        await client.close()
        assert connection.is_connected
        connection.lose_link()

    run_async(check())


def test_handshake_failure_closes_transport(encrypted_session, run_async):
    async def check():
        client, connection = encrypted_session()
        connection.handshake_error = TimeoutError("missing test handshake reply")
        with pytest.raises(TimeoutError):
            await client.connect()
        assert connection.transports[-1].closed
        assert connection.is_connected

    run_async(check())


@pytest.mark.parametrize(
    ("rgb", "expected"),
    [
        ((255, 0, 0), "33051501ff00000000000000ff7f00000000005d"),
        ((255, 127, 0), "33051501ff7f000000000000ff7f000000000022"),
    ],
)
def test_rgb_uses_live_bulb_count(encrypted_session, run_async, rgb, expected):
    from govee_ble_client import build_packet

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, request):
            if request[:2] == b"\xaa\x40":
                transport.replies.put_nowait(build_packet(0xAA, 0x40, b"\x00\x0f\x0f"))
            elif request[:2] == b"\x33\x05":
                transport.replies.put_nowait(build_packet(0x33, 0x05))

        connection.on_write = reply
        async with light:
            await light.set_rgb(*rgb)
            transport = connection.transports[0]
            assert (await transport.writes.get())[:2] == b"\xaa\x40"
            assert await transport.writes.get() == bytes.fromhex(expected)
            assert light.state.bulb_count == 15
            assert light.state.rgb is None

    run_async(check())


@pytest.mark.parametrize("count", [0, 57])
def test_rgb_rejects_unrepresentable_bulb_count(encrypted_session, run_async, count):
    from govee_ble_client import build_packet
    from govee_ble_client.exceptions import UnsupportedDeviceError

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, request):
            if request[:2] == b"\xaa\x40":
                transport.replies.put_nowait(
                    build_packet(0xAA, 0x40, bytes((0, count, count)))
                )

        connection.on_write = reply
        async with light:
            with pytest.raises(UnsupportedDeviceError):
                await light.set_rgb(255, 0, 0)
            transport = connection.transports[0]
            assert (await transport.writes.get())[:2] == b"\xaa\x40"
            assert transport.writes.empty()

    run_async(check())


@pytest.mark.parametrize(
    "broken_tail", [None, "newer-power", "missing", "out-of-order"]
)
def test_read_state_applies_only_an_ordered_complete_burst(
    encrypted_session, run_async, broken_tail
):
    from govee_ble_client import build_packet

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, request):
            if request[:2] == b"\xaa\x40":
                transport.replies.put_nowait(build_packet(0xAA, 0x40, b"\x00\x0f\x0f"))
            elif request[:2] == b"\xac\x03":
                transport.replies.put_nowait(build_packet(0xAA, 0x01, b"\x01"))
                transport.replies.put_nowait(
                    build_packet(
                        0xAC, 0, bytes.fromhex("0200030300010100040132990401020304")
                    )
                )
                if broken_tail != "missing":
                    index = 0xFF if broken_tail in (None, "newer-power") else 2
                    transport.replies.put_nowait(
                        build_packet(0xAC, index, b"\x98\x01\x00")
                    )
                    if broken_tail == "newer-power":
                        transport.replies.put_nowait(build_packet(0xAA, 0x01, b"\x01"))

        connection.on_write = reply
        async with light:
            if broken_tail in (None, "newer-power"):
                state = await light.read_state()
                assert state.power_state is (broken_tail == "newer-power")
                assert state.brightness_percent == 50
                assert state.bulb_count == 15
            else:
                with pytest.raises((ValueError, TimeoutError)):
                    await light.read_state(timeout=0.01)
                assert light.state.power_state is True
                assert light.state.brightness_percent is None

    run_async(check())


def test_rainbow_activates_without_upload(encrypted_session, run_async):
    from govee_ble_client import build_packet
    from govee_ble_client.profiles.h702a_effects import H702AScene

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, frame):
            transport.replies.put_nowait(build_packet(0x33, 0x05))

        connection.on_write = reply
        async with light:
            await light.apply_scene(H702AScene("Rainbow", 22, 0, b""))
            transport = connection.transports[0]
            assert await transport.writes.get() == bytes.fromhex(
                "3305041600000000000000000000000000000024"
            )
            assert transport.writes.empty()

    run_async(check())


def test_joyful_format_uploads_then_accepts_both_replies(encrypted_session, run_async):
    from govee_ble_client import build_packet
    from govee_ble_client.profiles.h702a_effects import H702AScene

    async def check():
        light, connection = encrypted_session()
        payload = bytes(range(133))

        async def reply(transport, frame):
            if frame[0] == 0x33:
                transport.replies.put_nowait(build_packet(0x33, 0x05))
                transport.replies.put_nowait(build_packet(0xA3, 0x02))

        connection.on_write = reply
        async with light:
            await light.apply_scene(H702AScene("Joyful fixture", 14144, 1, payload))
            transport = connection.transports[0]
            frames = [transport.writes.get_nowait() for _ in range(9)]
            assert [frame[1] for frame in frames[:-1]] == [0, 1, 2, 3, 4, 5, 6, 255]
            assert frames[0][:5] == bytes.fromhex("a300010802")
            assert (
                frames[0][5:19] + b"".join(frame[2:19] for frame in frames[1:8])
                == payload
            )
            assert frames[-1] == bytes.fromhex(
                "3305044037000000000000000000000000000045"
            )
            assert transport.writes.empty()

    run_async(check())


def test_scene_upload_failure_prevents_activation(encrypted_session, run_async):
    from govee_ble_client.profiles.h702a_effects import H702AScene

    async def check():
        light, connection = encrypted_session()

        async def fail_second_upload_frame(transport, frame):
            if frame[:2] == b"\xa3\x01":
                raise OSError("synthetic write failure")

        connection.on_write = fail_second_upload_frame
        async with light:
            with pytest.raises(OSError):
                await light.apply_scene(H702AScene("Effect fixture", 1, 1, bytes(133)))
            transport = connection.transports[0]
            assert [(await transport.writes.get())[:2] for _ in range(2)] == [
                b"\xa3\x00",
                b"\xa3\x01",
            ]
            assert transport.writes.empty()
            assert transport.closed
        connection.lose_link()

    run_async(check())


@pytest.mark.parametrize(
    (
        "mode",
        "expected_mode",
        "expected_effect",
        "expected_rgb",
        "expected_sensitivity",
    ),
    [
        (bytes.fromhex("15010000"), 0x15, None, (255, 127, 0), None),
        (bytes.fromhex("1501000d48"), 0x15, None, (255, 127, 0), None),
        (bytes.fromhex("0aec00"), 0x0A, 0x00EC, None, None),
        (bytes.fromhex("044037"), 0x04, 14144, None, None),
        (bytes.fromhex("139b63"), 0x13, 0x9B, None, None),
        (bytes.fromhex("1303170000ff0000"), 0x13, 3, None, 23),
        (bytes.fromhex("1303560000ff0000"), 0x13, 3, None, 86),
    ],
)
def test_readback_distinguishes_active_mode_from_saved_rgb(
    encrypted_session,
    run_async,
    mode,
    expected_mode,
    expected_effect,
    expected_rgb,
    expected_sensitivity,
):
    from govee_ble_client import build_packet

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, request):
            if request[:2] == b"\xaa\x40":
                transport.replies.put_nowait(build_packet(0xAA, 0x40, b"\x00\x02\x02"))
                return
            assert request[:5] == b"\xac\x03\x02\x41\xa5"
            groups = bytes.fromhex("a5090164ff7f0064ff7f00")
            device_info = (
                bytes.fromhex("071110") + bytes(8) + bytes.fromhex("0102110201000000")
            )
            body = bytes((0x05, len(mode))) + mode + groups + device_info
            last = len(body) - 29
            transport.replies.put_nowait(
                build_packet(0xAC, 0, bytes((3, 0, last, 3, 0)) + body[:12])
            )
            transport.replies.put_nowait(build_packet(0xAC, 1, body[12:29]))
            transport.replies.put_nowait(build_packet(0xAC, 0xFF, body[29:]))

        connection.on_write = reply
        async with light:
            state = await light.read_state()
            assert (state.mode_code, state.effect_code, state.rgb) == (
                expected_mode,
                expected_effect,
                expected_rgb,
            )
            assert state.music_sensitivity == expected_sensitivity
            assert state.firmware_version == "01.02.17"
            assert state.color_temperature_kelvin is None

    run_async(check())


def test_saved_diy_preserves_caller_data_and_captured_activation_shape(
    encrypted_session, run_async
):
    from govee_ble_client import build_packet
    from govee_ble_client.profiles.h702a_effects import H702ADiyEffect

    async def check():
        light, connection = encrypted_session()
        data = bytes(range(31))

        async def reply(transport, frame):
            if frame[0] == 0x33:
                transport.replies.put_nowait(build_packet(0xA3, 0x04))
                transport.replies.put_nowait(build_packet(0x33, 0x05))

        connection.on_write = reply
        async with light:
            await light.apply_diy(H702ADiyEffect(236, data))
            transport = connection.transports[0]
            first, last, activate = [transport.writes.get_nowait() for _ in range(3)]
            assert first[:5] == b"\xa3\x00\x01\x02\x04"
            assert last[:2] == b"\xa3\xff"
            assert first[5:19] + last[2:19] == data
            assert activate == bytes.fromhex("33050aec000400000000000000000000000000d4")

    run_async(check())


@pytest.mark.parametrize(
    ("kelvin", "expected"),
    [
        (3400, "330515010000000d48ffc682ff7f00000000005c"),
        (4000, "330515010000000fa0ffd5a1ff7f000000000086"),
    ],
)
def test_kelvin_writes_use_device_mask_and_matching_tint(
    encrypted_session, run_async, kelvin, expected
):
    from govee_ble_client import build_packet

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, frame):
            if frame[:2] == b"\xaa\x40":
                transport.replies.put_nowait(build_packet(0xAA, 0x40, b"\x00\x0f\x0f"))
            elif frame[:2] == b"\x33\x05":
                transport.replies.put_nowait(build_packet(0x33, 0x05))

        connection.on_write = reply
        async with light:
            await light.set_color_temperature(kelvin)
            writes = connection.transports[0].writes
            assert (await writes.get())[:2] == b"\xaa\x40"
            assert await writes.get() == bytes.fromhex(expected)
            assert light.state.color_temperature_kelvin is None

    run_async(check())


@pytest.mark.parametrize(
    ("mode", "activation", "upload"),
    [
        ("rhythm", "3305130363000000000000000000000000000045", None),
        ("sway", "3305139b630001ff000000000000000000000023", "a300010241"),
    ],
)
def test_captured_music_presets(encrypted_session, run_async, mode, activation, upload):
    from govee_ble_client import build_packet
    from govee_ble_client.profiles.h702a_effects import H702AMusicMode

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, frame):
            if frame[0] == 0x33:
                transport.replies.put_nowait(build_packet(0x33, 0x05))
                if upload:
                    transport.replies.put_nowait(build_packet(0xA3, 0x41, b"\x9b"))

        connection.on_write = reply
        async with light:
            await light.set_music_mode(H702AMusicMode(mode))
            writes = connection.transports[0].writes
            if upload:
                first, last = writes.get_nowait(), writes.get_nowait()
                assert first.hex() == "a3000102419b07ff0000ff7f00ffff0000ff00fd"
                assert last.hex() == "a3ff0000ff00ffff8b00ff0000000000000000d7"
            assert writes.get_nowait() == bytes.fromhex(activation)
            assert writes.empty()

    run_async(check())


def test_early_activation_ack_cannot_complete_scene(encrypted_session, run_async):
    import asyncio

    from govee_ble_client import H702AScene, build_packet

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, frame):
            if frame[:2] == b"\xa3\x00":
                transport.replies.put_nowait(build_packet(0x33, 0x05))
                await asyncio.sleep(0)
            elif frame[:2] == b"\xa3\xff":
                transport.replies.put_nowait(build_packet(0xA3, 0x02))

        connection.on_write = reply
        async with light:
            with pytest.raises(TimeoutError):
                await light.apply_scene(
                    H702AScene("Fixture", 7, 1, bytes(31)), timeout=0.02
                )
        connection.lose_link()

    run_async(check())


@pytest.mark.parametrize("second_group", [True, False])
def test_bulb_readback_preserves_mixed_colors_and_brightness(second_group):
    from govee_ble_client import build_packet
    from govee_ble_client.profiles.h702a import H702AState, _StatusBurst

    # Firmware supplies four records per group and may pad the last group.
    body = bytes.fromhex("05030aec00 a5110164ff0000320000ff0000ff0011000000")
    if second_group:
        body += bytes.fromhex("a5110264010203000000000000000000000000")
    num_frames = 1 + (len(body) - 12 + 16) // 17
    final_size = len(body) - 12 - (num_frames - 2) * 17
    frames = [
        build_packet(0xAC, 0, bytes((num_frames, 0, final_size, 3, 0)) + body[:12])
    ]
    for index, offset in enumerate(range(12, len(body), 17), start=1):
        frames.append(
            build_packet(
                0xAC,
                0xFF if index == num_frames - 1 else index,
                body[offset : offset + 17],
            )
        )

    status = _StatusBurst()
    assert [status.feed(frame) for frame in frames] == [False] * (num_frames - 1) + [
        True
    ]
    state = status.update(H702AState(bulb_count=5))
    assert state.mode_code == 0x0A
    assert state.rgb is None
    assert state.stored_rgb is None
    if second_group:
        assert [(bulb.rgb, bulb.brightness_percent) for bulb in state.bulbs] == [
            ((255, 0, 0), 100),
            ((0, 0, 255), 50),
            ((0, 255, 0), 0),
            ((0, 0, 0), 17),
            ((1, 2, 3), 100),
        ]
    else:
        assert state.bulbs is None


def test_reads_captured_timer_slot_records_without_assuming_flag_meaning():
    from govee_ble_client import build_packet
    from govee_ble_client.profiles.h702a import H702AState, _StatusBurst

    data = bytes.fromhex("2311ff00000080000000800000008000000080")
    burst = _StatusBurst()
    assert not burst.feed(build_packet(0xAC, 0, b"\x02\x00\x07\x03\x00" + data[:12]))
    assert burst.feed(build_packet(0xAC, 0xFF, data[12:]))
    assert [
        (slot.hour, slot.minute, slot.flags, slot.repeat_mask)
        for slot in burst.update(H702AState()).timer_slots
    ] == [
        (0, 0, 0, 0x80),
        (0, 0, 0, 0x80),
        (0, 0, 0, 0x80),
        (0, 0, 0, 0x80),
    ]


def test_power_memory_matches_settings_record_subtype(encrypted_session, run_async):
    from govee_ble_client import build_packet

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, request):
            assert request == bytes.fromhex("aa410000000000000000000000000000000000eb")
            transport.replies.put_nowait(build_packet(0xAA, 0x41, b"\x01\x03"))
            transport.replies.put_nowait(build_packet(0xAA, 0x41, b"\x02\x00"))

        connection.on_write = reply
        async with light:
            assert await light.read_power_memory_mode() == 0

    run_async(check())


def test_bulb_write_matches_captured_noncontiguous_mask(encrypted_session, run_async):
    from govee_ble_client import build_packet

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, request):
            if request[:2] == b"\xaa\x40":
                transport.replies.put_nowait(build_packet(0xAA, 0x40, b"\x00\x0f\x0f"))
            elif request[:2] == b"\x33\x05":
                transport.replies.put_nowait(build_packet(0x33, 0x05))

        connection.on_write = reply
        async with light:
            await light.set_bulbs_rgb((1, 14), 255, 127, 0)
            writes = connection.transports[0].writes
            assert (await writes.get())[:2] == b"\xaa\x40"
            assert await writes.get() == bytes.fromhex(
                "33051501ff7f00000000000002400000000000e0"
            )
            with pytest.raises(ValueError):
                await light.set_bulbs_rgb((15,), 255, 0, 0)
            assert writes.empty()

    run_async(check())


@pytest.mark.parametrize("indices", [(), (-1,), (True,)])
def test_rejects_invalid_bulb_selection_before_io(
    encrypted_session, run_async, indices
):
    async def check():
        light, connection = encrypted_session()
        async with light:
            with pytest.raises(ValueError):
                await light.set_bulbs_rgb(indices, 255, 0, 0)
            assert connection.transports[0].writes.empty()

    run_async(check())


def test_timer_and_power_memory_writes_use_captured_settings_frames(
    encrypted_session, run_async
):
    from govee_ble_client import H702ATimerSlot, build_packet

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, request):
            if request[:3] == b"\xaa\x23\xff":
                transport.replies.put_nowait(
                    build_packet(
                        0xAA, 0x23, bytes.fromhex("ff01171180000000800000008000000080")
                    )
                )
            elif request[0] == 0x33:
                transport.replies.put_nowait(build_packet(0x33, request[1]))

        connection.on_write = reply
        async with light:
            slots = await light.read_timer_slots()
            assert slots[0] == H702ATimerSlot(23, 17, 1, 0x80)
            assert slots[0].enabled is False
            await light.set_timer_slot(0, H702ATimerSlot(23, 17, 0x81, 0x80))
            await light.set_timer_slot(0, slots[0])
            await light.set_power_memory_mode(1)
            await light.set_power_memory_mode(0)
            writes = connection.transports[0].writes
            assert [(await writes.get()).hex() for _ in range(5)] == [
                "aa23ff0000000000000000000000000000000076",
                "3323008117118000000000000000000000000017",
                "3323000117118000000000000000000000000097",
                "3341020100000000000000000000000000000071",
                "3341020000000000000000000000000000000070",
            ]

    run_async(check())


@pytest.mark.parametrize(
    ("sensitivity", "expected"),
    [
        (23, "3305130317000000000000000000000000000031"),
        (86, "3305130356000000000000000000000000000070"),
    ],
)
def test_rhythm_sensitivity_matches_two_captured_values(
    encrypted_session, run_async, sensitivity, expected
):
    from govee_ble_client import H702AMusicMode, build_packet

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, _):
            transport.replies.put_nowait(build_packet(0x33, 0x05))

        connection.on_write = reply
        async with light:
            await light.set_music_mode(H702AMusicMode.RHYTHM, sensitivity=sensitivity)
            assert (await connection.transports[0].writes.get()).hex() == expected

    run_async(check())


def test_sleep_and_wake_queries_decode_app_observed_fields(
    encrypted_session, run_async
):
    async def check():
        light, connection = encrypted_session()
        replies = {
            0x11: "aa11001e0f0f00ff320000000000000000000068",
            0x12: "aa12ff640000800a00ffae5400000000000000ac",
        }

        async def reply(transport, request):
            assert request[:2] == bytes((0xAA, request[1]))
            transport.replies.put_nowait(bytes.fromhex(replies[request[1]]))

        connection.on_write = reply
        async with light:
            sleep = await light.read_sleep_settings()
            assert (
                sleep.enable_code,
                sleep.start_brightness_percent,
                sleep.duration_minutes,
                sleep.remaining_minutes,
            ) == (0, 30, 15, 15)
            assert sleep.default_light_code == 0
            assert sleep.rgb == (255, 50, 0)
            wake = await light.read_wake_settings()
            assert (
                wake.enable_code,
                wake.end_brightness_percent,
                wake.hour,
                wake.minute,
                wake.repeat_mask,
                wake.duration_minutes,
            ) == (255, 100, 0, 0, 128, 10)
            assert wake.default_light_code == 0
            assert wake.rgb == (255, 174, 84)
            assert (
                light.state.sleep_settings == sleep
                and light.state.wake_settings == wake
            )

    run_async(check())


def test_selected_bulb_brightness_uses_the_hardware_verified_masked_frame(
    encrypted_session, run_async
):
    from govee_ble_client import build_packet

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, request):
            if request[:2] == b"\xaa\x40":
                transport.replies.put_nowait(build_packet(0xAA, 0x40, b"\x00\x0f\x0f"))
            elif request[:2] == b"\x33\x05":
                transport.replies.put_nowait(build_packet(0x33, 0x05))

        connection.on_write = reply
        async with light:
            await light.set_bulbs_brightness((0,), 42)
            writes = connection.transports[0].writes
            assert (await writes.get())[:2] == b"\xaa\x40"
            assert (
                await writes.get()
            ).hex() == "330515022a01000000000000000000000000000a"
            for indices, level in (((), 42), ((15,), 42), ((0,), 0), ((0,), True)):
                with pytest.raises(ValueError):
                    await light.set_bulbs_brightness(indices, level)
            assert writes.empty()

    run_async(check())


def test_added_state_fields_do_not_shift_existing_positional_arguments():
    from govee_ble_client import H702AState

    state = H702AState(True, 100, None, None, None, 15, 4, 22, "01.02.17", (), ())
    assert state.firmware_version == "01.02.17"
    assert state.bulbs == ()
    assert state.timer_slots == ()
    assert state.music_sensitivity is None


def test_incomplete_sleep_temperature_does_not_publish_a_kelvin_value():
    from govee_ble_client.profiles.h702a import _decode_sleep

    settings = _decode_sleep(bytes.fromhex("001e0f0f000000000d"))
    assert settings.color_temperature_kelvin is None


def test_transition_writes_match_captured_start_and_stop_frames(
    encrypted_session, run_async
):
    from govee_ble_client import build_packet

    async def check():
        light, connection = encrypted_session()

        async def reply(transport, request):
            transport.replies.put_nowait(build_packet(0x33, request[1]))

        connection.on_write = reply
        async with light:
            for enabled in (True, False):
                await light.set_sleep(
                    enabled=enabled, start_brightness_percent=30, duration_minutes=30
                )
                await light.set_wake(
                    enabled=enabled,
                    end_brightness_percent=100,
                    hour=7,
                    minute=0,
                    repeat_mask=0x80,
                    duration_minutes=10,
                )
            writes = connection.transports[0].writes
            assert [(await writes.get()).hex() for _ in range(4)] == [
                "3311011e1e1e000000000000000000000000003d",
                "331201640700800a0000000000000000000000c9",
                "3311001e1e1e000000000000000000000000003c",
                "331200640700800a0000000000000000000000c8",
            ]
            assert light.state.sleep_settings is None
            assert light.state.wake_settings is None

    run_async(check())


def test_invalid_transition_settings_are_rejected_before_io(
    encrypted_session, run_async
):
    async def check():
        light, connection = encrypted_session()
        async with light:
            with pytest.raises(ValueError, match="enabled"):
                await light.set_sleep(
                    enabled=1, start_brightness_percent=30, duration_minutes=30
                )
            with pytest.raises(ValueError, match="transition"):
                await light.set_sleep(
                    enabled=True, start_brightness_percent=101, duration_minutes=30
                )
            with pytest.raises(ValueError, match="transition"):
                await light.set_wake(
                    enabled=False,
                    end_brightness_percent=100,
                    hour=24,
                    minute=0,
                    repeat_mask=0x80,
                    duration_minutes=10,
                )
            assert connection.transports[0].writes.empty()

    run_async(check())


def test_phone_mic_color_sends_an_unacknowledged_short_frame(
    encrypted_session, run_async
):
    async def check():
        light, connection = encrypted_session()

        async def reply(transport, _):
            assert light.state.rgb is None

        connection.on_write = reply
        async with light:
            transport = connection.transports[0]
            transport.write_short = transport.write
            await light.send_phone_mic_color(1, 2, 3)
            assert await transport.writes.get() == bytes.fromhex("a5028301020330")
            assert light.state.rgb is None
            with pytest.raises(ValueError, match="RGB"):
                await light.send_phone_mic_color(-1, 2, 3)
            assert transport.writes.empty()

    run_async(check())
