"""H702A scene catalog and wire format validation."""

from base64 import b64encode

import pytest

from govee_ble_client.profiles.h702a_effects import H702AScene, parse_h702a_scenes


def catalog(code, version, parameters):
    effect = {"sceneCode": code, "cmdVersion": version, "scenceParam": parameters}
    return {
        "data": {
            "categories": [
                {"scenes": [{"sceneName": "Fixture", "lightEffects": [effect]}]}
            ]
        }
    }


def test_catalog_preserves_exact_effect_bytes():
    data = bytes(range(31))
    result = parse_h702a_scenes(catalog(14144, 1, b64encode(data).decode()))
    assert result == (H702AScene("Fixture", 14144, 1, data),)


@pytest.mark.parametrize(
    "values", [(22, 0, "not base64!"), (65536, 0, ""), (-1, 0, ""), (True, 0, "")]
)
def test_bad_catalog_entry_raises_value_error(values):
    with pytest.raises(ValueError):
        parse_h702a_scenes(catalog(*values))


def test_populated_version_zero_is_rejected_before_activation():
    from govee_ble_client.exceptions import UnsupportedDeviceError

    with pytest.raises(UnsupportedDeviceError):
        H702AScene("Unverified", 22, 0, bytes(32)).frames()


def test_wave_v0_rgbic_upload_uses_captured_header_and_activation():
    payload = bytes(range(109))
    frames = H702AScene("Wave test data", 14074, 0, payload, scene_type=2).frames()
    assert [frame[1] for frame in frames[:-1]] == [0, 1, 2, 3, 4, 5, 255]
    assert frames[0][:5] == bytes.fromhex("a300010702")
    assert (
        frames[0][5:19]
        + b"".join(frame[2:19] for frame in frames[1:6])
        + frames[6][2:12]
        == payload
    )
    assert frames[-1] == bytes.fromhex("330504fa360000000000000000000000000000fe")


def test_version_one_catalog_entry_keeps_existing_upload_behavior():
    scene = H702AScene("Legacy version one", 22, 1, bytes(31), scene_type=3)
    assert scene.frames()[0][:5] == bytes.fromhex("a300010202")


def test_custom_sway_sensitivity_requires_model_evidence():
    from govee_ble_client import H702AMusicMode
    from govee_ble_client.exceptions import UnsupportedDeviceError

    with pytest.raises(UnsupportedDeviceError):
        H702AMusicMode.SWAY.frames(sensitivity=23)


def test_wave_speed_changes_only_the_three_captured_timing_bytes():
    payload = bytearray(109)
    for index, value in zip((50, 77, 104), (249, 249, 252), strict=True):
        payload[index - 4 : index] = b"\xff\xff\x16\x00"
        payload[index] = value
    payload[75] = 0x12
    wave = H702AScene("Wave", 14074, 0, bytes(payload), scene_type=2)
    for step, timings in enumerate(((242, 242, 244), (249, 249, 252), (252, 252, 255))):
        changed = bytearray(payload)
        for index, value in zip((50, 77, 104), timings, strict=True):
            changed[index] = value
        assert wave.with_speed(step).parameters == bytes(changed)
        assert wave.with_speed(0).with_speed(step).parameters == bytes(changed)
    assert wave.parameters == bytes(payload)


def test_speed_rejects_unverified_scenes_and_invalid_steps():
    from govee_ble_client.exceptions import UnsupportedDeviceError

    rainbow = H702AScene("Rainbow", 22, 0, b"")
    with pytest.raises(UnsupportedDeviceError):
        rainbow.with_speed(0)
    with pytest.raises(UnsupportedDeviceError):
        H702AScene("Wave", 14074, 0, bytes(109), scene_type=2).with_speed(0)
    with pytest.raises(ValueError, match="speed step"):
        rainbow.with_speed(True)
