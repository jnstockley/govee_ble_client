"""Protocol for the Govee H702A outdoor string lights."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from math import isfinite
from typing import TYPE_CHECKING, Self

from ..encryption import GoveeAesRc4V1
from ..exceptions import DeviceNotConnectedError, GoveeBLEError, UnsupportedDeviceError
from ..protocol import (
    FRAME_LENGTH,
    build_command_packet,
    build_packet,
    build_query_packet,
    parse_notification,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Sequence

    from ..device import DiscoveredDevice, GattConnection
    from .h702a_effects import H702ADiyEffect, H702AMusicMode, H702AScene


_LOGGER = logging.getLogger(__name__)

# Govee Home slider tints at 100 K intervals, starting at 2700 K.
# Values cross-checked with govee-ble-local 1.10.0 (Brady Woods, MIT).
_KELVIN_TINTS = bytes.fromhex("""
    ffae54
    ffb25b
    ffb662
    ffb969
    ffbd6f
    ffc076
    ffc37c
    ffc682
    ffc987
    ffcb8d
    ffce92
    ffd097
    ffd39c
    ffd5a1
    ffd7a6
    ffd9ab
    ffdbaf
    ffddb4
    ffdfb8
    ffe1bc
    ffe2c0
    ffe4c4
    ffe5c8
    ffe7cc
    ffe8d0
    ffead3
    ffebd7
    ffedda
    ffeede
    ffefe1
    fff0e4
    fff1e7
    fff3ea
    fff4ed
    fff5f0
    fff6f3
    fff7f7
    fff8f8
    fff9fb
""")


class H702AProfile:
    """GATT layout and firmware commands observed on the H702A."""

    model = "H702A"
    service_uuid = "00010203-0405-0607-0809-0a0b0c0d1910"
    notify_uuid = "00010203-0405-0607-0809-0a0b0c0d2b10"
    write_uuid = "00010203-0405-0607-0809-0a0b0c0d2b11"

    def matches(self, device: DiscoveredDevice) -> bool:
        """Match the SKU in the advertisement name as a discovery hint."""
        return self.model.casefold() in (device.name or "").casefold()

    def validate_connection(self, connection: GattConnection) -> None:
        """Require the captured layout and write-without-response support."""
        for service in connection.services:
            if service.uuid.casefold() != self.service_uuid:
                continue
            characteristics = {
                characteristic.uuid.casefold(): characteristic
                for characteristic in service.characteristics
            }
            notify = characteristics.get(self.notify_uuid)
            write = characteristics.get(self.write_uuid)
            if (
                notify is not None
                and "notify" in notify.properties
                and write is not None
                and "write-without-response" in write.properties
            ):
                return
        raise UnsupportedDeviceError(
            "connected device does not expose the expected H702A GATT layout"
        )

    @staticmethod
    def build_power_command(enabled: bool) -> bytes:
        """Encode a captured whole-string power command before encryption."""
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be a bool")
        return build_command_packet(0x01, bytes((enabled,)))

    @staticmethod
    def build_brightness_command(percent: int) -> bytes:
        """Encode whole-string brightness as an integer percentage."""
        return build_command_packet(0x04, H702AProfile._brightness_byte(percent))

    @staticmethod
    def _brightness_byte(percent: int) -> bytes:
        if (
            isinstance(percent, bool)
            or not isinstance(percent, int)
            or not 1 <= percent <= 100
        ):
            raise ValueError("brightness must be an integer from 1 to 100 percent")
        return bytes((percent,))

    @staticmethod
    def parse_power_reply(frame: bytes) -> bool | None:
        """Decode a checked power query reply, ignoring acknowledgements."""
        if len(frame) != FRAME_LENGTH or frame[:2] != b"\xaa\x01":
            return None
        try:
            return parse_notification(frame).power_state
        except ValueError:
            return None


@dataclass(frozen=True, slots=True)
class H702ABulbState:
    """One saved color record in the controller's bulb order."""

    rgb: tuple[int, int, int]
    brightness_percent: int | None


@dataclass(frozen=True, slots=True)
class H702ATimerSlot:
    """One timer record in slot order, with the raw flags and repeat mask."""

    hour: int
    minute: int
    flags: int
    repeat_mask: int

    @property
    def enabled(self) -> bool:
        """Return the timer enable bit shared by the captured slot writes."""
        return bool(self.flags & 0x80)


@dataclass(frozen=True, slots=True)
class H702ASleepSettings:
    """The device's sleep transition settings as reported over BLE."""

    enable_code: int
    start_brightness_percent: int
    duration_minutes: int
    remaining_minutes: int
    default_light_code: int
    rgb: tuple[int, int, int] | None
    color_temperature_kelvin: int | None


@dataclass(frozen=True, slots=True)
class H702AWakeSettings:
    """The device's wake transition settings as reported over BLE."""

    enable_code: int
    end_brightness_percent: int
    hour: int
    minute: int
    repeat_mask: int
    duration_minutes: int
    default_light_code: int
    rgb: tuple[int, int, int] | None
    color_temperature_kelvin: int | None


@dataclass(frozen=True, slots=True)
class H702AState:
    """Latest observed H702A values. Missing fields have no observation."""

    power_state: bool | None = None
    brightness_percent: int | None = None
    rgb: tuple[int, int, int] | None = None
    stored_rgb: tuple[int, int, int] | None = None
    color_temperature_kelvin: int | None = None
    bulb_count: int | None = None
    mode_code: int | None = None
    effect_code: int | None = None
    firmware_version: str | None = None
    bulbs: tuple[H702ABulbState, ...] | None = None
    timer_slots: tuple[H702ATimerSlot, ...] | None = None
    music_sensitivity: int | None = None
    sleep_settings: H702ASleepSettings | None = None
    wake_settings: H702AWakeSettings | None = None


class H702AClient:
    """Control an H702A over a caller-owned, connected GATT link.

    Select the H702A first. Its service UUIDs are shared with other models.
    After an uncertain write, reopen the GATT link before calling
    :meth:`connect` again. Commands are never replayed automatically.
    """

    def __init__(self, connection: GattConnection) -> None:
        self._connection = connection
        self._profile = H702AProfile()
        self._state = H702AState()
        self._lock = asyncio.Lock()
        self._transport: GoveeAesRc4V1 | None = None
        self._receiver: asyncio.Task[None] | None = None
        self._pending: tuple[Callable[[bytes], bool], asyncio.Future[bytes]] | None = (
            None
        )
        self._wait_for_link_loss: Callable[[], None] | None = None

    @property
    def state(self) -> H702AState:
        """Return an immutable snapshot of observed values for this session."""
        return self._state

    async def connect(self, *, timeout: float = 8.0) -> Self:
        """Validate GATT, negotiate encryption, and start the reply receiver."""
        self._validate_timeout(timeout)
        async with asyncio.timeout(timeout), self._lock:
            if (
                self._wait_for_link_loss is not None
                or not self._connection.is_connected
            ):
                raise DeviceNotConnectedError(
                    "H702A requires a fresh connected GATT link"
                )
            if (
                self._transport is not None
                and self._transport.established
                and (self._receiver is not None and not self._receiver.done())
            ):
                return self
            await self._close_locked()
            self._profile.validate_connection(self._connection)
            self._state = H702AState()
            transport = GoveeAesRc4V1(
                self._connection,
                notify_uuid=self._profile.notify_uuid,
                write_uuid=self._profile.write_uuid,
            )
            self._transport = transport
            try:
                await transport.connect(timeout=timeout)
            except BaseException:
                await self._close_preserving_error()
                raise
            self._receiver = asyncio.create_task(self._receive(transport))
        return self

    async def close(self) -> None:
        """Stop the receiver and notification subscription, leaving GATT open."""
        async with self._lock:
            await self._close_locked()

    async def __aenter__(self) -> Self:
        return await self.connect()

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if exc is None:
            await self.close()
        else:
            async with self._lock:
                await self._close_preserving_error()

    async def read_power(self, *, timeout: float = 5.0) -> bool:
        """Query power and wait for a valid state reply."""
        frame = await self._exchange(
            build_query_packet(0x01),
            lambda frame: self._profile.parse_power_reply(frame) is not None,
            timeout,
        )
        return frame[2] == 1

    async def read_power_memory_mode(self, *, timeout: float = 5.0) -> int:
        """Read the raw mode code from the settings page's power-memory record."""
        frame = await self._exchange(
            build_query_packet(0x41),
            lambda reply: reply.startswith(b"\xaa\x41\x02"),
            timeout,
        )
        return frame[3]

    async def set_power_memory_mode(self, mode: int, *, timeout: float = 5.0) -> None:
        """Write power-memory mode code 0 or 1 and wait for acknowledgement."""
        if type(mode) is not int or mode not in (0, 1):
            raise ValueError("H702A power-memory mode must be 0 or 1")
        await self._exchange(
            build_command_packet(0x41, bytes((0x02, mode))),
            lambda frame: frame.startswith(b"\x33\x41\x00"),
            timeout,
        )

    async def read_timer_slots(
        self, *, timeout: float = 5.0
    ) -> tuple[H702ATimerSlot, ...]:
        """Query the four numbered timer slots directly."""
        frame = await self._exchange(
            build_packet(0xAA, 0x23, b"\xff"),
            lambda reply: reply.startswith(b"\xaa\x23\xff"),
            timeout,
        )
        slots = _decode_timer_slots(frame[2:-1])
        self._state = replace(self._state, timer_slots=slots)
        return slots

    async def read_sleep_settings(self, *, timeout: float = 5.0) -> H702ASleepSettings:
        """Read the sleep transition record used by the app timer page."""
        frame = await self._exchange(
            build_query_packet(0x11),
            lambda reply: reply.startswith(b"\xaa\x11"),
            timeout,
        )
        value = _decode_sleep(frame[2:-1])
        self._state = replace(self._state, sleep_settings=value)
        return value

    async def read_wake_settings(self, *, timeout: float = 5.0) -> H702AWakeSettings:
        """Read the wake transition record used by the app timer page."""
        frame = await self._exchange(
            build_query_packet(0x12),
            lambda reply: reply.startswith(b"\xaa\x12"),
            timeout,
        )
        value = _decode_wake(frame[2:-1])
        self._state = replace(self._state, wake_settings=value)
        return value

    async def set_sleep(
        self,
        *,
        enabled: bool,
        start_brightness_percent: int,
        duration_minutes: int,
        timeout: float = 5.0,
    ) -> None:
        """Start or disable Sleep with the captured default-light fields."""
        await self._set_transition(
            0x11,
            enabled,
            (start_brightness_percent, duration_minutes, duration_minutes),
            ((1, 100), (1, 255), (1, 255)),
            timeout,
        )

    async def set_wake(
        self,
        *,
        enabled: bool,
        end_brightness_percent: int,
        hour: int,
        minute: int,
        repeat_mask: int,
        duration_minutes: int,
        timeout: float = 5.0,
    ) -> None:
        """Set the Wake schedule with raw repeat bits and default-light fields."""
        await self._set_transition(
            0x12,
            enabled,
            (end_brightness_percent, hour, minute, repeat_mask, duration_minutes),
            ((1, 100), (0, 23), (0, 59), (0, 255), (1, 255)),
            timeout,
        )

    async def _set_transition(
        self,
        opcode: int,
        enabled: bool,
        fields: tuple[int, ...],
        limits: tuple[tuple[int, int], ...],
        timeout: float,
    ) -> None:
        if type(enabled) is not bool:
            raise ValueError("H702A transition enabled must be a boolean")
        if any(
            type(value) is not int or not lower <= value <= upper
            for value, (lower, upper) in zip(fields, limits, strict=True)
        ):
            raise ValueError("invalid H702A transition fields")
        ack = bytes((0x33, opcode, 0))
        await self._exchange(
            build_command_packet(opcode, bytes((enabled, *fields))),
            lambda frame: frame.startswith(ack),
            timeout,
        )

    async def set_timer_slot(
        self, index: int, slot: H702ATimerSlot, *, timeout: float = 5.0
    ) -> None:
        """Write a zero-based timer slot. Preserve the raw action and repeat fields."""
        if type(index) is not int or not 0 <= index < 4:
            raise ValueError("H702A timer slot index must be 0 through 3")
        fields = (slot.flags, slot.hour, slot.minute, slot.repeat_mask)
        limits = (0xFF, 23, 59, 0xFF)
        if any(
            type(value) is not int or not 0 <= value <= limit
            for value, limit in zip(fields, limits, strict=True)
        ):
            raise ValueError("invalid H702A timer slot fields")
        await self._exchange(
            build_command_packet(0x23, bytes((index, *fields))),
            lambda frame: frame.startswith(b"\x33\x23\x00"),
            timeout,
        )

    async def set_power(self, enabled: bool, *, timeout: float = 5.0) -> None:
        """Set whole-string power and wait for the command acknowledgement."""
        await self._exchange(
            self._profile.build_power_command(enabled),
            lambda frame: frame.startswith(b"\x33\x01\x00"),
            timeout,
        )

    async def set_brightness(self, percent: int, *, timeout: float = 5.0) -> None:
        """Set whole-string brightness without treating the ACK as state."""
        await self._exchange(
            self._profile.build_brightness_command(percent),
            lambda frame: frame.startswith(b"\x33\x04\x00"),
            timeout,
        )

    async def read_state(self, *, timeout: float = 5.0) -> H702AState:
        """Read the bulb count and an ordered startup status response."""
        async with self._operation(timeout) as transport:
            await self._read_bulb_count(transport)
            burst = _StatusBurst()

            def complete(frame: bytes) -> bool:
                if not burst.feed(frame):
                    return False
                self._state = burst.update(self._state)
                return True

            await self._request(
                transport, build_packet(0xAC, 0x03, b"\x02\x41\xa5"), complete
            )
            return self._state

    async def set_rgb(
        self, red: int, green: int, blue: int, *, timeout: float = 5.0
    ) -> None:
        """Set whole-string RGB using the bulb mask for this link."""
        await self._set_bulb_values(
            b"\x15\x01" + self._rgb_color(red, green, blue) + bytes(5), timeout
        )

    async def set_bulbs_rgb(
        self,
        indices: Sequence[int],
        red: int,
        green: int,
        blue: int,
        *,
        timeout: float = 5.0,
    ) -> None:
        """Set the color of selected zero-based bulb positions in one write."""
        await self._set_bulb_values(
            b"\x15\x01" + self._rgb_color(red, green, blue) + bytes(5),
            timeout,
            self._selected_bulbs(indices),
        )

    async def set_bulbs_brightness(
        self, indices: Sequence[int], percent: int, *, timeout: float = 5.0
    ) -> None:
        """Set the brightness of selected zero-based bulbs to 1–100 percent."""
        await self._set_bulb_values(
            b"\x15\x02" + self._profile._brightness_byte(percent),
            timeout,
            self._selected_bulbs(indices),
        )

    @staticmethod
    def _selected_bulbs(indices: Sequence[int]) -> tuple[int, ...]:
        selected = tuple(indices)
        if not selected or any(
            type(index) is not int or index < 0 for index in selected
        ):
            raise ValueError("select at least one nonnegative H702A bulb index")
        return selected

    @staticmethod
    def _rgb_color(red: int, green: int, blue: int) -> bytes:
        channels = (red, green, blue)
        if any(
            isinstance(channel, bool)
            or not isinstance(channel, int)
            or not 0 <= channel <= 255
            for channel in channels
        ):
            raise ValueError("RGB channels must be integers from 0 to 255")
        return bytes(channels)

    async def set_color_temperature(self, kelvin: int, *, timeout: float = 5.0) -> None:
        """Set whole-string white at a Govee Home 100 K slider step."""
        if type(kelvin) is not int or not 2700 <= kelvin <= 6500 or kelvin % 100:
            raise ValueError(
                "H702A color temperature must be 2700–6500 K in 100 K steps"
            )
        start = (kelvin - 2700) // 100 * 3
        tint = _KELVIN_TINTS[start : start + 3]
        await self._set_bulb_values(
            b"\x15\x01" + bytes(3) + kelvin.to_bytes(2, "big") + tint, timeout
        )

    async def _set_bulb_values(
        self, payload: bytes, timeout: float, indices: tuple[int, ...] | None = None
    ) -> None:
        async with self._operation(timeout) as transport:
            count = self._state.bulb_count
            if count is None:
                count = await self._read_bulb_count(transport)
            if indices is None:
                mask = (1 << count) - 1
            else:
                if max(indices) >= count:
                    raise ValueError("selected H702A bulb index exceeds the live count")
                mask = sum(1 << index for index in set(indices))
            frame = build_command_packet(0x05, payload + mask.to_bytes(7, "little"))
            await self._request(
                transport, frame, lambda reply: reply.startswith(b"\x33\x05\x00")
            )

    async def apply_scene(self, scene: H702AScene, *, timeout: float = 5.0) -> None:
        """Upload and activate a caller-supplied H702A catalog scene."""
        frames = scene.frames()
        await self._apply_effect(frames, b"\xa3\x02\x00", timeout)

    async def apply_diy(self, effect: H702ADiyEffect, *, timeout: float = 5.0) -> None:
        """Activate a saved DIY effect supplied by the caller."""
        await self._apply_effect(effect.frames(), b"\xa3\x04\x00", timeout)

    async def send_phone_mic_color(
        self, red: int, green: int, blue: int, *, timeout: float = 5.0
    ) -> None:
        """Send one transient RGB update in the app's Phone Mic format.

        Supply RGB values computed by the caller and await each update before
        sending the next. The device sends no acknowledgement or RGB readback.
        """
        payload = b"\xa5\x02\x83" + self._rgb_color(red, green, blue)
        frame = payload + bytes((sum(payload) & 0xFF,))
        async with self._operation(timeout) as transport:
            await transport.write_short(frame)

    async def set_music_mode(
        self, mode: H702AMusicMode, *, sensitivity: int = 99, timeout: float = 5.0
    ) -> None:
        """Select Rhythm with adjustable sensitivity or the captured Sway preset."""
        await self._apply_effect(
            mode.frames(sensitivity=sensitivity), b"\xa3\x41\x9b", timeout
        )

    async def _apply_effect(
        self, frames: tuple[bytes, ...], upload_ack: bytes, timeout: float
    ) -> None:
        activation_ack = b"\x33\x05\x00"
        pending = {activation_ack}
        if len(frames) > 1:
            pending.add(upload_ack)
        eligible: set[bytes] = set()

        def before_write(frame: bytes) -> None:
            if frame[:2] == b"\xa3\xff":
                eligible.add(upload_ack)
            elif frame[:2] == b"\x33\x05":
                eligible.add(activation_ack)

        def matches(frame: bytes) -> bool:
            key = frame[:3]
            if key in eligible:
                pending.discard(key)
            return not pending

        async with self._operation(timeout) as transport:
            await self._request(
                transport,
                frames[0],
                matches,
                following=frames[1:],
                before_write=before_write,
            )

    async def _read_bulb_count(self, transport: GoveeAesRc4V1) -> int:
        frame = await self._request(
            transport,
            build_query_packet(0x40),
            lambda reply: reply.startswith(b"\xaa\x40"),
        )
        count = int.from_bytes(frame[2:4], "big")
        if not 1 <= count <= 56:
            self._state = replace(self._state, bulb_count=None)
            raise UnsupportedDeviceError("H702A bulb count does not fit its color mask")
        self._state = replace(self._state, bulb_count=count)
        return count

    async def _exchange(
        self, request: bytes, matches: Callable[[bytes], bool], timeout: float
    ) -> bytes:
        async with self._operation(timeout) as transport:
            return await self._request(transport, request, matches)

    @asynccontextmanager
    async def _operation(self, timeout: float) -> AsyncIterator[GoveeAesRc4V1]:
        self._validate_timeout(timeout)
        async with asyncio.timeout(timeout), self._lock:
            transport = self._transport
            if (
                transport is None
                or not transport.established
                or self._receiver is None
                or self._receiver.done()
            ):
                raise DeviceNotConnectedError("H702A encrypted session is closed")
            yield transport

    async def _request(
        self,
        transport: GoveeAesRc4V1,
        request: bytes,
        matches: Callable[[bytes], bool],
        *,
        following: tuple[bytes, ...] = (),
        before_write: Callable[[bytes], None] | None = None,
    ) -> bytes:
        reply = asyncio.get_running_loop().create_future()
        self._pending = (matches, reply)
        try:
            for frame in (request, *following):
                if before_write is not None:
                    before_write(frame)
                await transport.write(frame)
            return await reply
        except BaseException:
            self._await_fresh_link()
            await self._close_preserving_error()
            raise
        finally:
            self._pending = None
            if reply.done() and not reply.cancelled():
                reply.exception()
            else:
                reply.cancel()

    async def _receive(self, transport: GoveeAesRc4V1) -> None:
        while True:
            try:
                frame = await transport.receive()
            except ValueError:
                continue
            except (GoveeBLEError, RuntimeError) as error:
                if self._pending is not None:
                    _, reply = self._pending
                    if not reply.done():
                        reply.set_exception(error)
                return

            power = self._profile.parse_power_reply(frame)
            if power is not None:
                self._state = replace(self._state, power_state=power)
            if self._pending is not None:
                matches, reply = self._pending
                if not reply.done():
                    try:
                        if matches(frame):
                            reply.set_result(frame)
                    except ValueError as error:
                        reply.set_exception(error)

    def _await_fresh_link(self) -> None:
        if self._connection.is_connected and self._wait_for_link_loss is None:
            self._wait_for_link_loss = self._connection.add_disconnect_callback(
                self._on_link_loss
            )

    def _on_link_loss(self) -> None:
        if self._wait_for_link_loss is not None:
            self._wait_for_link_loss()
            self._wait_for_link_loss = None

    async def _close_locked(self) -> None:
        if self._receiver is not None:
            self._receiver.cancel()
            with suppress(asyncio.CancelledError):
                await self._receiver
            self._receiver = None
        if self._transport is not None:
            await self._transport.close()
            self._transport = None

    async def _close_preserving_error(self) -> None:
        try:
            await self._close_locked()
        except Exception as error:  # noqa: BLE001
            _LOGGER.debug("H702A session cleanup failed error=%s", type(error).__name__)

    @staticmethod
    def _validate_timeout(timeout: float) -> None:
        if not isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite positive seconds")


def _transition_color(
    value: bytes | bytearray,
) -> tuple[tuple[int, int, int] | None, int | None]:
    red, green, blue = value[:3]
    kelvin = int.from_bytes(value[3:5], "big")
    if (red, green, blue) == (0, 0, 0) and len(value) >= 5 and 2700 <= kelvin <= 6500:
        return None, kelvin
    return (red, green, blue), None


def _decode_sleep(value: bytes | bytearray) -> H702ASleepSettings:
    enabled, brightness, duration, remaining, default_light = value[:5]
    rgb, kelvin = _transition_color(value[5:])
    return H702ASleepSettings(
        enabled, brightness, duration, remaining, default_light, rgb, kelvin
    )


def _decode_wake(value: bytes | bytearray) -> H702AWakeSettings:
    enabled, brightness, hour, minute, repeat, duration, default_light = value[:7]
    rgb, kelvin = _transition_color(value[7:])
    return H702AWakeSettings(
        enabled, brightness, hour, minute, repeat, duration, default_light, rgb, kelvin
    )


def _decode_timer_slots(value: bytes | bytearray) -> tuple[H702ATimerSlot, ...]:
    return tuple(
        H702ATimerSlot(hour, minute, flags, repeat)
        for flags, hour, minute, repeat in zip(
            value[1::4], value[2::4], value[3::4], value[4::4], strict=True
        )
    )


class _StatusBurst:
    """Collect one AC 03 response without exposing a partial status stream."""

    def __init__(self) -> None:
        self._next_index = 0
        self._packet_count = 0
        self._last_length = 0
        self._body = bytearray()

    def feed(self, frame: bytes) -> bool:
        if frame[0] != 0xAC:
            return False
        index = frame[1]
        if self._next_index == 0:
            if index != 0 or frame[5:7] != b"\x03\x00":
                return False
            self._packet_count = int.from_bytes(frame[2:4], "little")
            self._last_length = frame[4]
            max_last_length = 12 if self._packet_count == 1 else 17
            if (
                not 1 <= self._packet_count <= 256
                or self._last_length > max_last_length
            ):
                raise ValueError("invalid H702A status header")
            length = self._last_length if self._packet_count == 1 else 12
            self._body.extend(frame[7 : 7 + length])
        else:
            last = self._next_index == self._packet_count - 1
            if index != self._next_index and not (last and index == 0xFF):
                raise ValueError("out-of-order H702A status fragment")
            length = self._last_length if last else 17
            self._body.extend(frame[2 : 2 + length])
        self._next_index += 1
        return self._next_index == self._packet_count

    def update(self, state: H702AState) -> H702AState:
        offset = 0
        power = state.power_state
        brightness = state.brightness_percent
        firmware = state.firmware_version
        mode = b""
        timer_slots = None
        sleep_settings = state.sleep_settings
        wake_settings = state.wake_settings
        sections: dict[int, tuple[H702ABulbState, ...]] = {}
        while offset < len(self._body):
            if offset + 2 > len(self._body):
                raise ValueError("truncated H702A status field header")
            tag, length = self._body[offset : offset + 2]
            offset += 2
            if offset + length > len(self._body):
                raise ValueError("truncated H702A status field")
            value = self._body[offset : offset + length]
            offset += length
            if tag == 0x01 and len(value) == 1 and value[0] in (0, 1):
                power = bool(value[0])
            elif tag == 0x04 and len(value) == 1 and value[0] <= 100:
                brightness = value[0]
            elif tag == 0x05:
                mode = bytes(value)
            elif tag == 0x07 and len(value) == 17 and value[0] == 0x10:
                firmware = ".".join(f"{part:02d}" for part in value[9:12])
            elif tag == 0x11 and len(value) >= 8:
                sleep_settings = _decode_sleep(value)
            elif tag == 0x12 and len(value) >= 10:
                wake_settings = _decode_wake(value)
            elif tag == 0x23 and len(value) == 17 and value[0] == 0xFF:
                timer_slots = _decode_timer_slots(value)
            elif tag == 0xA5 and len(value) > 1 and (len(value) - 1) % 4 == 0:
                records = []
                for index in range(1, len(value), 4):
                    level, red, green, blue = value[index : index + 4]
                    records.append(
                        H702ABulbState(
                            (red, green, blue), level if level <= 100 else None
                        )
                    )
                sections[value[0]] = tuple(records)

        mode_code = mode[0] if mode else None
        effect_code = None
        music_sensitivity = None
        bulbs = (
            self._ordered_bulbs(sections, state.bulb_count)
            if state.bulb_count is not None
            else None
        )
        colors = {record.rgb for record in bulbs} if bulbs else set()
        stored_rgb = colors.pop() if len(colors) == 1 else None
        if mode_code in (0x04, 0x0A) and len(mode) >= 3:
            effect_code = int.from_bytes(mode[1:3], "little")
        elif mode_code == 0x13 and len(mode) >= 2:
            effect_code = mode[1]
            if effect_code == 3 and len(mode) >= 3 and mode[2] <= 100:
                music_sensitivity = mode[2]
        return replace(
            state,
            power_state=power,
            brightness_percent=brightness,
            mode_code=mode_code,
            effect_code=effect_code,
            music_sensitivity=music_sensitivity,
            rgb=stored_rgb if mode_code == 0x15 else None,
            stored_rgb=stored_rgb,
            color_temperature_kelvin=None,
            firmware_version=firmware,
            bulbs=bulbs,
            timer_slots=timer_slots,
            sleep_settings=sleep_settings,
            wake_settings=wake_settings,
        )

    @staticmethod
    def _ordered_bulbs(
        sections: dict[int, tuple[H702ABulbState, ...]], count: int
    ) -> tuple[H702ABulbState, ...] | None:
        bulbs: list[H702ABulbState] = []
        for group in range(1, (count + 3) // 4 + 1):
            expected = min(4, count - len(bulbs))
            records = sections.get(group, ())
            if len(records) < expected:
                return None
            bulbs.extend(records[:expected])
        return tuple(bulbs)
