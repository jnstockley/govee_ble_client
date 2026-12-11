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
