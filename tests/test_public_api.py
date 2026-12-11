"""Public exports and the library exception hierarchy."""


def test_public_exports_are_present_and_exceptions_share_base():
    import govee_ble_client
    from govee_ble_client import exceptions

    assert all(hasattr(govee_ble_client, name) for name in govee_ble_client.__all__)
    assert issubclass(exceptions.DeviceNotConnectedError, exceptions.GoveeBLEError)
    assert issubclass(exceptions.UnsupportedDeviceError, exceptions.GoveeBLEError)


def test_h702a_is_public():
    import govee_ble_client

    for name in ("H702AClient", "H702AProfile", "H702AState"):
        assert name in govee_ble_client.__all__
        assert getattr(govee_ble_client, name).__name__ == name
