"""Protocol for the Govee H702A outdoor string lights."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..exceptions import UnsupportedDeviceError
from ..protocol import FRAME_LENGTH, build_command_packet, parse_notification

if TYPE_CHECKING:
    from ..device import DiscoveredDevice, GattConnection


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
