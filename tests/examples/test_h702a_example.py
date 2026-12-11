"""The H702A verifier exercises only explicitly enabled device operations."""

from types import SimpleNamespace

import pytest

from examples import verify_h702a_ble


@pytest.fixture
def fake_h702a(monkeypatch):
    state = SimpleNamespace(
        power_state=True,
        brightness_percent=100,
        bulb_count=15,
        stored_rgb=(255, 127, 0),
    )
    writes = []
    links = []

    class Link:
        async def __aenter__(self):
            links.append(self)
            return self

        async def __aexit__(self, *exc):
            pass

    class Client:
        def __init__(self, link):
            self.link = link

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def read_state(self):
            return SimpleNamespace(**vars(state))

        async def set_power(self, enabled):
            writes.append(("power", enabled))
            state.power_state = enabled

        async def set_brightness(self, percent):
            writes.append(("brightness", percent))
            state.brightness_percent = percent

    monkeypatch.setattr(verify_h702a_ble, "H702AClient", Client)
    return SimpleNamespace(connect=lambda **kwargs: Link()), state, writes, links


def test_default_verifier_only_reads(fake_h702a, run_async):
    device, _, writes, links = fake_h702a
    assert run_async(verify_h702a_ble.inspect(device)).bulb_count == 15
    assert writes == []
    assert len(links) == 1


def test_acceptance_checks_fresh_state_and_restores_settings(fake_h702a, run_async):
    device, state, writes, links = fake_h702a
    report = run_async(verify_h702a_ble.exercise_basics(device))
    assert report == {"power": True, "brightness": True, "restore": True}
    assert writes == [
        ("power", False),
        ("power", True),
        ("brightness", 10),
        ("brightness", 100),
        ("power", True),
    ]
    assert state.power_state is True
    assert state.brightness_percent == 100
    assert len(links) >= 5


def test_missing_power_readback_does_not_pass(fake_h702a, run_async, monkeypatch):
    device, _, _, _ = fake_h702a
    inspect = verify_h702a_ble.inspect
    calls = 0

    async def missing_second_read(target):
        nonlocal calls
        calls += 1
        state = await inspect(target)
        if calls == 2:
            state.power_state = None
        return state

    monkeypatch.setattr(verify_h702a_ble, "inspect", missing_second_read)
    report = run_async(verify_h702a_ble.exercise_basics(device))
    assert report["power"] is False
    assert report["restore"] is True


def test_effect_verifier_refuses_unrestorable_mode(fake_h702a, run_async):
    device, state, writes, _ = fake_h702a
    state.mode_code = 0x0A
    state.effect_code = 236
    with pytest.raises(RuntimeError, match="restore"):
        run_async(verify_h702a_ble.exercise_effects(device, (), ()))
    assert writes == []


def test_effect_verifier_restores_preexisting_diy(fake_h702a, run_async, monkeypatch):
    from dataclasses import replace

    from govee_ble_client import H702ABulbState, H702ADiyEffect, H702AScene

    device, state, writes, _ = fake_h702a
    state.mode_code, state.effect_code = 0x0A, 236
    state.rgb = None
    state.bulbs = (H702ABulbState((255, 127, 0), 100),) * 15
    state.color_temperature_kelvin = None

    async def write(_, action):
        class Client:
            async def set_rgb(self, red, green, blue):
                state.stored_rgb = state.rgb = (red, green, blue)
                state.bulbs = tuple(
                    replace(bulb, rgb=state.rgb) for bulb in state.bulbs
                )

            async def set_bulbs_rgb(self, indices, red, green, blue):
                state.bulbs = tuple(
                    replace(bulb, rgb=(red, green, blue)) if index in indices else bulb
                    for index, bulb in enumerate(state.bulbs)
                )

            async def set_bulbs_brightness(self, indices, percent):
                state.bulbs = tuple(
                    replace(bulb, brightness_percent=percent)
                    if index in indices
                    else bulb
                    for index, bulb in enumerate(state.bulbs)
                )

            async def set_color_temperature(self, kelvin):
                state.stored_rgb = state.rgb = {
                    3400: (255, 198, 130),
                    4000: (255, 213, 161),
                }[kelvin]

            async def set_music_mode(self, mode, *, sensitivity=99):
                state.mode_code = 0x13
                state.effect_code = {"rhythm": 3, "sway": 0x9B}[mode.value]

            async def apply_scene(self, scene):
                state.mode_code, state.effect_code = 0x04, scene.code

            async def apply_diy(self, effect):
                writes.append(effect.code)
                state.mode_code, state.effect_code = 0x0A, effect.code

            async def set_brightness(self, percent):
                state.brightness_percent = percent

        await action(Client())

    monkeypatch.setattr(verify_h702a_ble, "_write", write)
    diy = (H702ADiyEffect(236, bytes(31)), H702ADiyEffect(191, bytes(31)))
    report = run_async(
        verify_h702a_ble.exercise_effects(
            device, (H702AScene("Rainbow", 22, 0, b""),), diy
        )
    )
    assert len(report) == 12
    assert all(report.values())
    assert writes[-1] == 236


def test_effect_verifier_rejects_unrestorable_brightness(fake_h702a, run_async):
    from govee_ble_client import H702ADiyEffect

    device, state, writes, _ = fake_h702a
    state.mode_code, state.effect_code = 0x0A, 236
    state.brightness_percent = 0
    with pytest.raises(RuntimeError, match="restore"):
        run_async(
            verify_h702a_ble.exercise_effects(
                device, (), (H702ADiyEffect(236, bytes(31)),)
            )
        )
    assert writes == []


def test_inspect_retries_setup_timeout_once(fake_h702a, run_async):
    device, _, _, _ = fake_h702a
    connect = device.connect
    attempts = 0

    class UnavailableLink:
        async def __aenter__(self):
            raise TimeoutError("adapter did not connect")

        async def __aexit__(self, *exc):
            pass

    def reconnect(**kwargs):
        nonlocal attempts
        attempts += 1
        return UnavailableLink() if attempts == 1 else connect(**kwargs)

    device.connect = reconnect
    assert run_async(verify_h702a_ble.inspect(device)).bulb_count == 15
    assert attempts == 2


def test_verifier_never_repeats_write_after_timeout(fake_h702a, run_async):
    device, _, _, links = fake_h702a
    attempts = 0

    async def uncertain_write(_):
        nonlocal attempts
        attempts += 1
        raise TimeoutError("delivery uncertain")

    with pytest.raises(TimeoutError, match="delivery uncertain"):
        run_async(verify_h702a_ble._write(device, uncertain_write))
    assert attempts == 1
    assert len(links) == 1


def test_extended_readback_check_treats_power_memory_zero_as_a_value(
    fake_h702a, run_async, monkeypatch
):
    from examples.verify_h702a_ble import H702AClient
    from govee_ble_client import (
        H702ABulbState,
        H702ASleepSettings,
        H702ATimerSlot,
        H702AWakeSettings,
    )

    device, state, writes, _ = fake_h702a
    state.bulbs = (H702ABulbState((1, 2, 3), 100),) * 15
    state.timer_slots = (H702ATimerSlot(0, 0, 0, 128),) * 4

    async def read_memory(_):
        return 0

    monkeypatch.setattr(
        H702AClient, "read_power_memory_mode", read_memory, raising=False
    )

    async def read_slots(_):
        return state.timer_slots

    monkeypatch.setattr(H702AClient, "read_timer_slots", read_slots, raising=False)

    state.sleep_settings = H702ASleepSettings(1, 30, 15, 8, 0, (255, 50, 0), None)
    state.wake_settings = H702AWakeSettings(
        255, 100, 0, 0, 128, 10, 0, (255, 174, 84), None
    )

    async def read_sleep(_):
        return H702ASleepSettings(1, 30, 15, 7, 0, (255, 50, 0), None)

    async def read_wake(_):
        return state.wake_settings

    monkeypatch.setattr(H702AClient, "read_sleep_settings", read_sleep, raising=False)
    monkeypatch.setattr(H702AClient, "read_wake_settings", read_wake, raising=False)

    assert run_async(verify_h702a_ble.check_readbacks(device)) == {
        "bulb records": True,
        "timer slots": True,
        "power memory record": True,
        "sleep settings": True,
        "wake settings": True,
    }
    assert writes == []


@pytest.mark.parametrize("restore_succeeds", [True, False])
def test_settings_verifier_mutates_only_disabled_slot_and_restores_exact_values(
    fake_h702a, run_async, monkeypatch, restore_succeeds
):
    from examples.verify_h702a_ble import H702AClient
    from govee_ble_client import H702ATimerSlot

    device, _, writes, _ = fake_h702a
    slots = [H702ATimerSlot(0, 0, 0x81, 0x80), H702ATimerSlot(4, 12, 1, 0x80)]
    memory = 0

    async def read_slots(_):
        return tuple(slots)

    async def set_slot(_, index, slot):
        writes.append(("timer", index, slot))
        if restore_succeeds or slot.minute != 12:
            slots[index] = slot

    async def read_memory(_):
        return memory

    async def set_memory(_, value):
        nonlocal memory
        writes.append(("memory", value))
        memory = value

    monkeypatch.setattr(H702AClient, "read_timer_slots", read_slots, raising=False)
    monkeypatch.setattr(H702AClient, "set_timer_slot", set_slot, raising=False)
    monkeypatch.setattr(
        H702AClient, "read_power_memory_mode", read_memory, raising=False
    )
    monkeypatch.setattr(H702AClient, "set_power_memory_mode", set_memory, raising=False)

    if not restore_succeeds:
        with pytest.raises(RuntimeError, match="restoration"):
            run_async(verify_h702a_ble.exercise_settings(device))
        assert all(write[0] == "timer" for write in writes)
        return

    assert run_async(verify_h702a_ble.exercise_settings(device)) == {
        "timer slot": True,
        "timer restore": True,
        "power memory": True,
        "power memory restore": True,
    }
    assert writes == [
        ("timer", 1, H702ATimerSlot(4, 13, 1, 0x80)),
        ("timer", 1, H702ATimerSlot(4, 12, 1, 0x80)),
        ("memory", 1),
        ("memory", 0),
    ]


def test_rhythm_verifier_checks_both_sensitivities_and_restores_active_value(
    fake_h702a, run_async, monkeypatch
):
    from examples.verify_h702a_ble import H702AClient
    from govee_ble_client import H702AMusicMode

    device, state, writes, _ = fake_h702a
    state.mode_code, state.effect_code, state.music_sensitivity = 0x13, 3, 57

    async def set_mode(_, mode, *, sensitivity):
        assert mode is H702AMusicMode.RHYTHM
        writes.append(sensitivity)
        state.music_sensitivity = sensitivity

    monkeypatch.setattr(H702AClient, "set_music_mode", set_mode, raising=False)
    assert run_async(verify_h702a_ble.exercise_rhythm_sensitivity(device)) == {
        "Rhythm sensitivity 23": True,
        "Rhythm sensitivity 86": True,
        "Rhythm sensitivity restore": True,
    }
    assert writes == [23, 86, 57]


def test_rhythm_verification_never_replays_a_timed_out_baseline_write(
    fake_h702a, run_async, monkeypatch
):
    from examples.verify_h702a_ble import H702AClient

    device, state, writes, _ = fake_h702a
    state.mode_code, state.effect_code, state.music_sensitivity = 0x13, 3, 23

    async def timeout(_, mode, *, sensitivity):
        writes.append(sensitivity)
        raise TimeoutError("delivery uncertain")

    monkeypatch.setattr(H702AClient, "set_music_mode", timeout, raising=False)
    with pytest.raises(TimeoutError, match="delivery uncertain"):
        run_async(verify_h702a_ble.exercise_rhythm_sensitivity(device))
    assert writes == [86]


def test_rhythm_verifier_sends_no_restore_write_after_failed_readback(
    fake_h702a, run_async, monkeypatch
):
    from examples.verify_h702a_ble import H702AClient

    device, state, writes, _ = fake_h702a
    state.mode_code, state.effect_code, state.music_sensitivity = 0x13, 3, 23

    async def timeout(_, mode, *, sensitivity):
        writes.append(sensitivity)
        raise TimeoutError("delivery uncertain")

    start = verify_h702a_ble.inspect

    async def read(target):
        if writes:
            raise TimeoutError("restore read unavailable")
        return await start(target)

    monkeypatch.setattr(verify_h702a_ble, "inspect", read)
    monkeypatch.setattr(H702AClient, "set_music_mode", timeout, raising=False)
    with pytest.raises(TimeoutError, match="restore read unavailable"):
        run_async(verify_h702a_ble.exercise_rhythm_sensitivity(device))
    assert writes == [86]


@pytest.mark.parametrize("failed_read", (False, True))
def test_transition_restores_only_after_observing_target(
    fake_h702a, run_async, failed_read
):
    from govee_ble_client import H702ASleepSettings

    device, _, writes, _ = fake_h702a
    original = H702ASleepSettings(0, 30, 30, 30, 0, (0, 0, 0), None)
    target = H702ASleepSettings(0, 30, 15, 15, 0, (0, 0, 0), None)
    observed = original

    async def read(_):
        if failed_read:
            raise TimeoutError("fresh transition read failed")
        return observed

    async def write(_, value):
        nonlocal observed
        writes.append(value)
        observed = value

    check = verify_h702a_ble._exercise_disabled_transition(
        device, read, write, original, target
    )
    if failed_read:
        with pytest.raises(TimeoutError, match="fresh transition"):
            run_async(check)
        assert writes == [target]
    else:
        assert run_async(check)
        assert writes == [target, original]


def test_diy_listing_and_invalid_name_need_no_bluetooth(tmp_path, monkeypatch, capsys):
    import json
    import sys
    from base64 import b64encode

    path = tmp_path / "presets.json"
    path.write_text(
        json.dumps(
            [
                {
                    "group": "Default",
                    "name": "July 4th",
                    "code": 21,
                    "parameters": b64encode(bytes(31)).decode(),
                },
                {"code": 236, "parameters": b64encode(bytes(31)).decode()},
            ]
        )
    )

    def no_scanner():
        pytest.fail("Listing or an unknown name must not start Bluetooth")

    monkeypatch.setattr(verify_h702a_ble, "GoveeScanner", no_scanner)
    monkeypatch.setattr(sys, "argv", ["verify", "--diy-file", str(path), "--list-diy"])
    assert verify_h702a_ble.main() == 0
    assert capsys.readouterr().out.splitlines() == ["July 4th", "236"]

    monkeypatch.setattr(
        sys, "argv", ["verify", "--diy-file", str(path), "--apply-diy", "Missing"]
    )
    assert verify_h702a_ble.main() == 2
    assert "Choose a unique name" in capsys.readouterr().out


@pytest.mark.parametrize("active_code", (21, 236))
def test_named_diy_playback_checks_active_code(
    fake_h702a, tmp_path, monkeypatch, capsys, active_code
):
    import json
    import sys
    from base64 import b64encode
    from unittest.mock import AsyncMock

    device, state, _, _ = fake_h702a
    state.mode_code, state.effect_code = 0x0A, active_code
    path = tmp_path / "presets.json"
    path.write_text(
        json.dumps(
            [
                {
                    "name": "July 4th",
                    "code": 21,
                    "parameters": b64encode(bytes(31)).decode(),
                }
            ]
        )
    )
    apply_diy = AsyncMock()
    monkeypatch.setattr(
        verify_h702a_ble.H702AClient, "apply_diy", apply_diy, raising=False
    )
    monkeypatch.setattr(
        verify_h702a_ble,
        "GoveeScanner",
        lambda: SimpleNamespace(scan=AsyncMock(return_value=[device])),
    )
    monkeypatch.setattr(
        sys, "argv", ["verify", "--diy-file", str(path), "--apply-diy", "July 4th"]
    )
    assert verify_h702a_ble.main() == (0 if active_code == 21 else 1)
    apply_diy.assert_awaited_once()
    assert apply_diy.await_args.args[0].code == 21
    assert ("Active DIY" in capsys.readouterr().out) is (active_code == 21)


@pytest.mark.parametrize("explicit_id", (None, "argument-device"))
def test_cloud_diy_uses_device_id_from_environment_if_omitted(
    monkeypatch, capsys, explicit_id
):
    import sys
    from unittest.mock import AsyncMock

    monkeypatch.setenv("GOVEE_DEVICE_ID", "env-device")
    monkeypatch.setenv("GOVEE_API_KEY", "example-key")
    monkeypatch.delenv("GOVEE_ACCOUNT_TOKEN", raising=False)
    monkeypatch.delenv("GOVEE_CLIENT_ID", raising=False)
    fetch = AsyncMock(return_value=())
    monkeypatch.setattr(verify_h702a_ble, "fetch_h702a_diy_scenes", fetch)
    argv = ["verify", "--list-cloud-diy"]
    if explicit_id is not None:
        argv.append(explicit_id)
    monkeypatch.setattr(sys, "argv", argv)

    assert verify_h702a_ble.main() == 0
    fetch.assert_awaited_once_with(
        explicit_id or "env-device",
        api_key="example-key",
        account_token=None,
        client_id=None,
    )
    assert capsys.readouterr().out == ""
