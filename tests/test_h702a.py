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
