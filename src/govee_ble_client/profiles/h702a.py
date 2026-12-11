"""Protocol for the Govee H702A outdoor string lights."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from math import isfinite
from typing import TYPE_CHECKING, Self

from ..encryption import GoveeAesRc4V1
from ..exceptions import DeviceNotConnectedError, GoveeBLEError, UnsupportedDeviceError
from ..protocol import (
    FRAME_LENGTH,
    build_command_packet,
    build_query_packet,
    parse_notification,
)

if TYPE_CHECKING:
    from ..device import DiscoveredDevice, GattConnection


_LOGGER = logging.getLogger(__name__)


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
        if (
            isinstance(percent, bool)
            or not isinstance(percent, int)
            or not 1 <= percent <= 100
        ):
            raise ValueError("brightness must be an integer from 1 to 100 percent")
        return build_command_packet(0x04, bytes((percent,)))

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
class H702AState:
    """Latest observed H702A values. Missing fields have no observation."""

    power_state: bool | None = None
    brightness_percent: int | None = None
    rgb: tuple[int, int, int] | None = None
    color_temperature_kelvin: int | None = None
    bulb_count: int | None = None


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

    async def _exchange(
        self, request: bytes, matches: Callable[[bytes], bool], timeout: float
    ) -> bytes:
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

            reply = asyncio.get_running_loop().create_future()
            self._pending = (matches, reply)
            try:
                await transport.write(request)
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
                if not reply.done() and matches(frame):
                    reply.set_result(frame)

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
