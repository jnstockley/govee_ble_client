"""Caller-supplied scene catalog and effect frames for the H702A."""

from __future__ import annotations

from base64 import b64decode
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from enum import Enum

from ..exceptions import UnsupportedDeviceError
from ..protocol import build_command_packet, build_packet


@dataclass(frozen=True, slots=True)
class H702AScene:
    """One whole-string effect from the H702A's scene catalog."""

    name: str
    code: int
    command_version: int
    parameters: bytes
    scene_type: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("H702A scene name must be a nonempty string")
        if type(self.code) is not int or not 0 <= self.code <= 0xFFFF:
            raise ValueError("H702A scene code must be a 16-bit unsigned integer")
        if type(self.command_version) is not int or self.command_version < 0:
            raise ValueError(
                "H702A scene command version must be a nonnegative integer"
            )
        if not isinstance(self.parameters, bytes):
            raise TypeError("H702A scene parameters must be bytes")

    def with_speed(self, step: int) -> H702AScene:
        """Return Wave with app speed index 0, 1 (catalog default), or 2."""
        if type(step) is not int or not 0 <= step <= 2:
            raise ValueError("H702A scene speed step must be 0, 1, or 2")
        offsets = (50, 77, 104)
        speeds = ((242, 242, 244), (249, 249, 252), (252, 252, 255))
        page_markers = (b"\xff\xff\x16\x00", b"\xff\xff\x12\x00", b"\xff\xff\x16\x00")
        parameters = self.parameters
        if (
            (self.code, self.command_version, self.scene_type) != (14074, 0, 2)
            or len(parameters) != 109
            or any(
                parameters[offset - 4 : offset] != marker
                for offset, marker in zip(offsets, page_markers, strict=True)
            )
            or tuple(parameters[offset] for offset in offsets) not in speeds
        ):
            raise UnsupportedDeviceError("Scene speed is verified only for H702A Wave")
        updated = bytearray(parameters)
        for offset, value in zip(offsets, speeds[step], strict=True):
            updated[offset] = value
        return replace(self, parameters=bytes(updated))

    def frames(self) -> tuple[bytes, ...]:
        """Construct the single-command or parameter upload sequence."""
        activation = build_command_packet(
            0x05, b"\x04" + self.code.to_bytes(2, "little")
        )
        if self.command_version == 0 and not self.parameters:
            return (activation,)
        rgbic_v0 = self.scene_type == 2 and self.command_version == 0
        if not self.parameters or not (rgbic_v0 or self.command_version == 1):
            raise UnsupportedDeviceError("H702A scene format has not been verified")
        return (*_upload_frames(0x02, self.parameters), activation)


def parse_h702a_scenes(document: Mapping[str, object]) -> tuple[H702AScene, ...]:
    """Parse a caller-provided response from Govee's H702A scene endpoint."""
    data = document.get("data")
    if not isinstance(data, Mapping):
        raise TypeError("H702A catalog requires a data object")
    scenes = []
    for category in _objects(data, "categories"):
        for scene in _objects(category, "scenes"):
            name = scene.get("sceneName")
            for effect in _objects(scene, "lightEffects"):
                code = effect.get("sceneCode")
                version = effect.get("cmdVersion")
                encoded = effect.get("scenceParam")
                scene_type = effect.get("sceneType")
                if (
                    not isinstance(name, str)
                    or type(code) is not int
                    or type(version) is not int
                    or not isinstance(encoded, str)
                    or (scene_type is not None and type(scene_type) is not int)
                ):
                    raise ValueError("invalid H702A catalog scene entry")
                scenes.append(
                    H702AScene(
                        name,
                        code,
                        version,
                        b64decode(encoded, validate=True),
                        scene_type,
                    )
                )
    return tuple(scenes)


def _objects(
    container: Mapping[str, object], key: str
) -> Iterator[Mapping[str, object]]:
    values = container.get(key)
    if not isinstance(values, list):
        raise TypeError(f"H702A catalog requires an array for {key}")
    for value in values:
        if not isinstance(value, Mapping):
            raise TypeError(f"H702A catalog requires objects in {key}")
        yield value


def _upload_frames(kind: int, payload: bytes) -> tuple[bytes, ...]:
    first_capacity = 14
    continuation_capacity = 17
    count = (
        1
        + (len(payload) - first_capacity + continuation_capacity - 1)
        // continuation_capacity
    )
    if not 2 <= count <= 255:
        raise UnsupportedDeviceError("H702A effect payload size has not been verified")
    frames = [build_packet(0xA3, 0, bytes((1, count, kind)) + payload[:first_capacity])]
    for index, offset in enumerate(
        range(first_capacity, len(payload), continuation_capacity), start=1
    ):
        number = 0xFF if index == count - 1 else index
        frames.append(
            build_packet(0xA3, number, payload[offset : offset + continuation_capacity])
        )
    return tuple(frames)


@dataclass(frozen=True, slots=True)
class H702ADiyEffect:
    """An H702A DIY code and the caller's already-encoded effect parameters."""

    code: int
    parameters: bytes

    def frames(self) -> tuple[bytes, ...]:
        """Construct the observed H702A saved-DIY upload and activation."""
        if type(self.code) is not int or not 0 <= self.code <= 0xFFFF:
            raise ValueError("H702A DIY code must be a 16-bit unsigned integer")
        if not isinstance(self.parameters, bytes):
            raise TypeError("H702A DIY parameters must be bytes")
        activation = build_command_packet(
            0x05, b"\x0a" + self.code.to_bytes(2, "little") + b"\x04\x00"
        )
        return (*_upload_frames(0x04, self.parameters), activation)


class H702AMusicMode(str, Enum):
    """Two music presets with captured H702A parameter sets."""

    RHYTHM = "rhythm"
    SWAY = "sway"

    def frames(self, *, sensitivity: int = 99) -> tuple[bytes, ...]:
        """Encode the preset with the supplied sensitivity."""
        if type(sensitivity) is not int or not 1 <= sensitivity <= 100:
            raise ValueError("H702A music sensitivity must be from 1 to 100")
        if self is H702AMusicMode.RHYTHM:
            return (build_command_packet(0x05, bytes((0x13, 0x03, sensitivity))),)
        if sensitivity != 99:
            raise UnsupportedDeviceError(
                "Only sensitivity 99 is captured for H702A Sway"
            )
        color_cycle = bytes.fromhex(
            "9b 07 ff 00 00 ff 7f 00 ff ff 00 00 ff 00 00 00 ff 00 ff ff 8b 00 ff"
        )
        return (
            *_upload_frames(0x41, color_cycle),
            build_command_packet(0x05, bytes((0x13, 0x9B, sensitivity, 0, 1, 0xFF))),
        )
