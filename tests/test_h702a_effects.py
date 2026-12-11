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
