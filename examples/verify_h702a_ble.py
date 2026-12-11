"""Inspect an H702A or opt in to running its live BLE acceptance cases."""

from __future__ import annotations

import argparse
import asyncio
import json
from base64 import b64decode
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from os import getenv
from pathlib import Path
from typing import TypeVar

from govee_ble_client import (
    DeviceFilter,
    DiscoveredDevice,
    GoveeScanner,
    H702AClient,
    H702ADiyEffect,
    H702ADiySyncError,
    H702AMusicMode,
    H702AProfile,
    H702AScene,
    H702ASleepSettings,
    H702AState,
    H702ATimerSlot,
    H702AWakeSettings,
    fetch_h702a_diy_scenes,
    parse_h702a_scenes,
)
from govee_ble_client.exceptions import DeviceNotConnectedError

_PROFILE = H702AProfile()


@asynccontextmanager
async def _light(device: DiscoveredDevice) -> AsyncIterator[H702AClient]:
    """Retry one connection or handshake failure, before running any control."""
    for attempt in range(2):
        async with AsyncExitStack() as stack:
            try:
                link = await stack.enter_async_context(
                    device.connect(services=(_PROFILE.service_uuid,))
                )
                light = await stack.enter_async_context(H702AClient(link))
            except (TimeoutError, DeviceNotConnectedError):
                if attempt == 1:
                    raise
            else:
                yield light
                return
        await asyncio.sleep(0.2)


async def inspect(device: DiscoveredDevice) -> H702AState:
    """Read observed state on a fresh GATT connection."""
    async with _light(device) as light:
        return await light.read_state()


async def check_readbacks(device: DiscoveredDevice) -> dict[str, bool]:
    """Check reported bulb, timer, and power-memory records without changing settings."""
    async with _light(device) as light:
        state = await light.read_state()
        slots = await light.read_timer_slots()
        await light.read_power_memory_mode()
        sleep = await light.read_sleep_settings()
        wake = await light.read_wake_settings()
    initial_sleep = state.sleep_settings
    return {
        "bulb records": state.bulbs is not None
        and len(state.bulbs) == state.bulb_count
        and all(bulb.brightness_percent is not None for bulb in state.bulbs),
        "timer slots": len(slots) == 4,
        "power memory record": True,
        "sleep settings": initial_sleep is not None
        and replace(sleep, remaining_minutes=initial_sleep.remaining_minutes)
        == initial_sleep,
        "wake settings": wake == state.wake_settings,
    }


async def _write(
    device: DiscoveredDevice, operation: Callable[[H702AClient], Awaitable[None]]
) -> None:
    async with _light(device) as light:
        await operation(light)


async def exercise_basics(device: DiscoveredDevice) -> dict[str, bool]:
    """Verify opposite power and changed brightness, then restore both values."""
    original = await inspect(device)
    power = original.power_state
    brightness = original.brightness_percent
    if power is None or brightness is None or not 1 <= brightness <= 100:
        raise RuntimeError("Known restorable power and brightness are required")

    target_power = not power
    target_brightness = 50 if brightness == 10 else 10
    brightness_attempted = False
    try:
        await _write(device, lambda light: light.set_power(target_power))
        power_passed = (await inspect(device)).power_state is target_power
        if power:
            await _write(device, lambda light: light.set_power(True))
        brightness_attempted = True
        await _write(device, lambda light: light.set_brightness(target_brightness))
        brightness_passed = (
            await inspect(device)
        ).brightness_percent == target_brightness
    finally:
        try:
            if brightness_attempted:
                await _write(device, lambda light: light.set_brightness(brightness))
        finally:
            await _write(device, lambda light: light.set_power(power))

    restored = await inspect(device)
    return {
        "power": power_passed,
        "brightness": brightness_passed,
        "restore": restored.power_state is power
        and restored.brightness_percent == brightness,
    }


async def _settings(device: DiscoveredDevice) -> tuple[tuple[H702ATimerSlot, ...], int]:
    async with _light(device) as light:
        return await light.read_timer_slots(), await light.read_power_memory_mode()


async def exercise_settings(device: DiscoveredDevice) -> dict[str, bool]:
    """Change one disabled timer and the power-memory code, then restore both."""
    slots, memory = await _settings(device)
    disabled = next(
        (
            (index, slot)
            for index, slot in enumerate(slots)
            if not slot.enabled and 0 <= slot.hour <= 23 and 0 <= slot.minute <= 59
        ),
        None,
    )
    if disabled is None or memory not in (0, 1):
        raise RuntimeError(
            "Settings test requires a restorable disabled timer and power-memory code"
        )
    index, original = disabled
    changed = replace(original, minute=(original.minute + 1) % 60)
    try:
        await _write(device, lambda light: light.set_timer_slot(index, changed))
        observed_slots, _ = await _settings(device)
        timer_ok = observed_slots == slots[:index] + (changed,) + slots[index + 1 :]
    finally:
        await _write(device, lambda light: light.set_timer_slot(index, original))
        restored_slots, _ = await _settings(device)
        if restored_slots != slots:
            raise RuntimeError(
                "Could not verify restoration of the original H702A timer slots"
            )

    try:
        await _write(device, lambda light: light.set_power_memory_mode(1 - memory))
        _, observed_memory = await _settings(device)
    finally:
        await _write(device, lambda light: light.set_power_memory_mode(memory))
        _, restored_memory = await _settings(device)
        if restored_memory != memory:
            raise RuntimeError(
                "Could not verify restoration of the original H702A power memory"
            )
    return {
        "timer slot": timer_ok,
        "timer restore": True,
        "power memory": observed_memory == 1 - memory,
        "power memory restore": True,
    }


_Transition = TypeVar("_Transition", H702ASleepSettings, H702AWakeSettings)


async def _exercise_disabled_transition(
    device: DiscoveredDevice,
    read: Callable[[H702AClient], Awaitable[_Transition]],
    write: Callable[[H702AClient, _Transition], Awaitable[None]],
    original: _Transition,
    target: _Transition,
) -> bool:
    async def read_fresh() -> _Transition:
        async with _light(device) as light:
            return await read(light)

    try:
        await _write(device, lambda light: write(light, target))
    finally:
        observed = await read_fresh()
        if observed != original:
            if observed != target:
                raise RuntimeError("Transition changed unexpectedly during the test")
            await _write(device, lambda light: write(light, original))
            if await read_fresh() != original:
                raise RuntimeError("Could not verify restoration of the transition")
    return observed == target


async def exercise_transitions(device: DiscoveredDevice) -> dict[str, bool]:
    """Test Sleep duration and Wake minute with both transitions disabled."""
    async with _light(device) as light:
        sleep = await light.read_sleep_settings()
        wake = await light.read_wake_settings()
    if (
        sleep.enable_code != 0
        or wake.enable_code != 0
        or sleep.duration_minutes != sleep.remaining_minutes
        or not 1 <= sleep.duration_minutes <= 255
        or not 1 <= wake.duration_minutes <= 255
        or not 1 <= sleep.start_brightness_percent <= 100
        or not 1 <= wake.end_brightness_percent <= 100
        or not 0 <= wake.hour <= 23
        or not 0 <= wake.minute <= 59
        or any(
            value.default_light_code != 0 or value.rgb != (0, 0, 0)
            for value in (sleep, wake)
        )
    ):
        raise RuntimeError(
            "Both transitions must be disabled with restorable default settings"
        )

    async def write_sleep(light: H702AClient, value: H702ASleepSettings) -> None:
        await light.set_sleep(
            enabled=False,
            start_brightness_percent=value.start_brightness_percent,
            duration_minutes=value.duration_minutes,
        )

    async def write_wake(light: H702AClient, value: H702AWakeSettings) -> None:
        await light.set_wake(
            enabled=False,
            end_brightness_percent=value.end_brightness_percent,
            hour=value.hour,
            minute=value.minute,
            repeat_mask=value.repeat_mask,
            duration_minutes=value.duration_minutes,
        )

    duration = 15 if sleep.duration_minutes != 15 else 30
    return {
        "Sleep duration and restore": await _exercise_disabled_transition(
            device,
            H702AClient.read_sleep_settings,
            write_sleep,
            sleep,
            replace(sleep, duration_minutes=duration, remaining_minutes=duration),
        ),
        "Wake minute and restore": await _exercise_disabled_transition(
            device,
            H702AClient.read_wake_settings,
            write_wake,
            wake,
            replace(wake, minute=(wake.minute + 1) % 60),
        ),
    }


async def exercise_rhythm_sensitivity(device: DiscoveredDevice) -> dict[str, bool]:
    """Verify two Rhythm settings and restore the initially reported sensitivity."""
    initial = await inspect(device)
    original = initial.music_sensitivity
    if (initial.mode_code, initial.effect_code) != (0x13, 3) or not original:
        raise RuntimeError("Start in Rhythm with a reported, restorable sensitivity")
    results = {}
    try:
        for value in (23, 86):
            if value == original:
                results[f"Rhythm sensitivity {value}"] = True
                continue

            async def set_level(light: H702AClient, level=value) -> None:
                await light.set_music_mode(H702AMusicMode.RHYTHM, sensitivity=level)

            await _write(device, set_level)
            state = await inspect(device)
            results[f"Rhythm sensitivity {value}"] = state.music_sensitivity == value
    finally:
        restored = await inspect(device)
        if (restored.mode_code, restored.effect_code) != (
            0x13,
            3,
        ) or restored.music_sensitivity is None:
            raise RuntimeError(
                "Current Rhythm sensitivity could not be verified for restoration"
            )
        if restored.music_sensitivity != original:
            await _write(
                device,
                lambda light: light.set_music_mode(
                    H702AMusicMode.RHYTHM, sensitivity=original
                ),
            )
            restored = await inspect(device)
        if restored.music_sensitivity != original:
            raise RuntimeError(
                "Could not verify restoration of the original Rhythm sensitivity"
            )
    results["Rhythm sensitivity restore"] = True
    return results


async def _exercise_bulb_brightness(device: DiscoveredDevice, index: int) -> bool:
    original = (await inspect(device)).bulbs
    if original is None or not original[index].brightness_percent:
        return False
    level = original[index].brightness_percent
    changed = 42 if level != 42 else 57
    try:
        await _write(
            device, lambda light: light.set_bulbs_brightness((index,), changed)
        )
        readback = (await inspect(device)).bulbs
        expected = (
            original[:index]
            + (replace(original[index], brightness_percent=changed),)
            + original[index + 1 :]
        )
        return readback == expected
    finally:
        await _write(device, lambda light: light.set_bulbs_brightness((index,), level))
        if (await inspect(device)).bulbs != original:
            raise RuntimeError(
                "Could not verify restoration of the selected bulb brightness"
            )


async def exercise_effects(
    device: DiscoveredDevice,
    scenes: tuple[H702AScene, ...],
    diy_effects: tuple[H702ADiyEffect, ...],
) -> dict[str, bool]:
    """Verify colors and effects via fresh connections and restore the active effect."""
    initial = await inspect(device)
    brightness = initial.brightness_percent
    restore = _restoration(initial, scenes, diy_effects)
    stored_rgb = initial.stored_rgb
    if (
        restore is None
        or initial.power_state is not True
        or brightness is None
        or not 1 <= brightness <= 100
        or stored_rgb is None
    ):
        raise RuntimeError(
            "Supply the current effect before testing so the verifier can restore it"
        )

    results = {}
    try:
        for rgb in ((255, 0, 0), (255, 127, 0)):

            async def set_rgb(light: H702AClient, color=rgb) -> None:
                await light.set_rgb(*color)

            await _write(device, set_rgb)
            results[f"RGB {rgb}"] = (await inspect(device)).rgb == rgb

        bulbs = (await inspect(device)).bulbs
        results["selected bulb RGB"] = False
        if bulbs is not None and len(bulbs) >= 3:
            selected = (0, len(bulbs) - 1)
            blue = (0, 0, 255)
            await _write(device, lambda light: light.set_bulbs_rgb(selected, *blue))
            changed_bulbs = (await inspect(device)).bulbs
            expected = tuple(
                replace(bulb, rgb=blue) if index in selected else bulb
                for index, bulb in enumerate(bulbs)
            )
            results["selected bulb RGB"] = changed_bulbs == expected
            results["selected bulb brightness"] = await _exercise_bulb_brightness(
                device, 0
            )

        for kelvin, tint in ((3400, (255, 198, 130)), (4000, (255, 213, 161))):

            async def set_kelvin(light: H702AClient, degrees=kelvin) -> None:
                await light.set_color_temperature(degrees)

            await _write(device, set_kelvin)
            observed = await inspect(device)
            results[f"Kelvin {kelvin} tint"] = (
                observed.color_temperature_kelvin == kelvin or observed.rgb == tint
            )

        for mode, code in ((H702AMusicMode.RHYTHM, 3), (H702AMusicMode.SWAY, 0x9B)):

            async def set_music(light: H702AClient, music=mode) -> None:
                await light.set_music_mode(music)

            await _write(device, set_music)
            observed = await inspect(device)
            results[f"music {mode.value} selected"] = (
                observed.mode_code,
                observed.effect_code,
            ) == (0x13, code)

        for scene in scenes:

            async def set_scene(light: H702AClient, selected=scene) -> None:
                await light.apply_scene(selected)

            await _write(device, set_scene)
            observed = await inspect(device)
            results[f"scene {scene.name} ({scene.code})"] = (
                observed.mode_code,
                observed.effect_code,
            ) == (0x04, scene.code)

        for effect in diy_effects:

            async def set_diy(light: H702AClient, selected=effect) -> None:
                await light.apply_diy(selected)

            await _write(device, set_diy)
            observed = await inspect(device)
            results[f"DIY {effect.code}"] = (
                observed.mode_code,
                observed.effect_code,
            ) == (0x0A, effect.code)
    finally:
        try:
            await _write(device, lambda light: light.set_rgb(*stored_rgb))
        finally:
            try:
                await _write(device, restore)
            finally:
                await _write(device, lambda light: light.set_brightness(brightness))

    observed = await inspect(device)
    results["restore"] = (
        observed.mode_code,
        observed.effect_code,
        observed.brightness_percent,
        observed.power_state,
        observed.stored_rgb,
    ) == (initial.mode_code, initial.effect_code, brightness, True, stored_rgb)
    return results


def _restoration(
    state: H702AState,
    scenes: tuple[H702AScene, ...],
    diy_effects: tuple[H702ADiyEffect, ...],
) -> Callable[[H702AClient], Awaitable[None]] | None:
    if state.mode_code == 0x04:
        scene = next((item for item in scenes if item.code == state.effect_code), None)
        if scene is not None:
            scene.frames()

            async def restore_scene(light: H702AClient) -> None:
                await light.apply_scene(scene)

            return restore_scene
    elif state.mode_code == 0x0A:
        effect = next(
            (item for item in diy_effects if item.code == state.effect_code), None
        )
        if effect is not None:
            effect.frames()

            async def restore_diy(light: H702AClient) -> None:
                await light.apply_diy(effect)

            return restore_diy
    return None


async def exercise_wave_speed(
    device: DiscoveredDevice,
    wave: H702AScene,
    diy_effects: tuple[H702ADiyEffect, ...],
) -> dict[str, bool]:
    """Verify Wave upload acknowledgements and restore the known active DIY."""
    variants = tuple(wave.with_speed(step) for step in range(3))
    original = await inspect(device)
    restore = _restoration(original, (), diy_effects)
    if restore is None or original.power_state is not True or original.bulbs is None:
        raise RuntimeError("Start with a powered-on DIY supplied by --diy-file")

    def saved_settings(state: H702AState) -> tuple[object, ...]:
        return state.power_state, state.brightness_percent, state.bulbs

    original_effect = original.mode_code, original.effect_code
    wave_effect = 0x04, wave.code
    original_settings = saved_settings(original)
    result = {}
    try:
        for step, variant in enumerate(variants):
            await _write(device, lambda light, scene=variant: light.apply_scene(scene))
            observed = await inspect(device)
            if (observed.mode_code, observed.effect_code) != wave_effect:
                raise RuntimeError("Controller did not report Wave after activation")
            result[f"Wave step {step} acknowledged"] = (
                saved_settings(observed) == original_settings
            )
    finally:
        observed = await inspect(device)
        if (observed.mode_code, observed.effect_code) == wave_effect:
            await _write(device, restore)
            observed = await inspect(device)
        result["original effect and settings restored"] = (
            observed.mode_code,
            observed.effect_code,
        ) == original_effect and saved_settings(observed) == original_settings
    return result


async def exercise_phone_mic(device: DiscoveredDevice) -> dict[str, bool]:
    """Write two dim colors at app cadence and verify saved settings afterward."""
    async with _light(device) as light:
        original = await light.read_state()
        if original.power_state is not True or original.bulbs is None:
            raise RuntimeError("Phone Mic test requires power on and saved bulb state")
        for color in ((40, 0, 0), (0, 0, 40)):
            for _ in range(20):
                await light.send_phone_mic_color(*color)
                await asyncio.sleep(0.05)

    observed = await inspect(device)
    return {
        "Phone Mic GATT writes": True,
        "saved power, effect, brightness and bulb records": (
            observed.power_state,
            observed.mode_code,
            observed.effect_code,
            observed.brightness_percent,
            observed.bulbs,
        )
        == (
            original.power_state,
            original.mode_code,
            original.effect_code,
            original.brightness_percent,
            original.bulbs,
        ),
    }


def _load_diy(path: Path) -> tuple[tuple[str, H702ADiyEffect], ...]:
    entries = []
    for record in json.loads(path.read_text()):
        effect = H702ADiyEffect(
            record["code"], b64decode(record["parameters"], validate=True)
        )
        name = record.get("name", str(effect.code))
        if not isinstance(name, str) or not name:
            raise ValueError("DIY preset name must be a nonempty string")
        entries.append((name, effect))
    return tuple(entries)


async def _run(args: argparse.Namespace) -> int:
    if args.list_cloud_diy is not None:
        try:
            scenes = await fetch_h702a_diy_scenes(
                args.list_cloud_diy or getenv("GOVEE_DEVICE_ID"),
                api_key=getenv("GOVEE_API_KEY"),
                account_token=getenv("GOVEE_ACCOUNT_TOKEN"),
                client_id=getenv("GOVEE_CLIENT_ID"),
            )
        except (H702ADiySyncError, TimeoutError, ValueError) as error:
            print(str(error) or "Govee DIY request timed out.")
            return 1
        if scenes is None:
            print("Skipped cloud DIY sync because no credentials were supplied.")
            return 0
        for scene in scenes:
            print(scene.name)
        return 0
    diy = _load_diy(args.diy_file) if args.diy_file else ()
    if args.list_diy:
        for name, _ in diy:
            print(name)
        return 0
    selected_diy = None
    if args.apply_diy is not None:
        matches = [effect for name, effect in diy if name == args.apply_diy]
        if len(matches) != 1:
            print("Choose a unique name from --list-diy.")
            return 2
        selected_diy = matches[0]
        selected_diy.frames()

    selector = args.address.casefold() if args.address else None
    devices = await GoveeScanner().scan(
        timeout=args.scan_seconds,
        device_filter=DeviceFilter(
            predicate=lambda device: (
                _PROFILE.matches(device)
                and (selector is None or device.address.casefold() == selector)
            )
        ),
    )
    if not devices:
        print("No matching H702A advertised over Bluetooth.")
        return 2
    if len(devices) > 1:
        print(f"Found {len(devices)} H702As. Select one with --address.")
        return 2
    if selected_diy is not None:
        device = devices[0]
        await _write(device, lambda light: light.apply_diy(selected_diy))
        observed = await inspect(device)
        if (observed.mode_code, observed.effect_code) != (0x0A, selected_diy.code):
            print("The selected DIY did not match the device's active effect.")
            return 1
        print(f"Active DIY {args.apply_diy}")
        return 0
    if args.check_readbacks:
        report = await check_readbacks(devices[0])
        for record, passed in report.items():
            print(f"{record}: {'pass' if passed else 'fail'}")
        return 0 if all(report.values()) else 1
    if args.settings or args.rhythm or args.transitions or args.phone_mic:
        if args.phone_mic:
            report = await exercise_phone_mic(devices[0])
        elif args.settings:
            report = await exercise_settings(devices[0])
        elif args.rhythm:
            report = await exercise_rhythm_sensitivity(devices[0])
        else:
            report = await exercise_transitions(devices[0])
        for case, passed in report.items():
            print(f"{case}: {'pass' if passed else 'fail'}")
        return 0 if all(report.values()) else 1
    if args.effects or args.exercise or args.wave_speed:
        firmware = args.firmware or (await inspect(devices[0])).firmware_version
        if firmware:
            print(f"Firmware: {firmware}")
        if args.exercise:
            report = await exercise_basics(devices[0])
        else:
            scenes = ()
            if args.catalog:
                scenes = tuple(
                    scene
                    for scene in parse_h702a_scenes(
                        json.loads(args.catalog.read_text())
                    )
                    if scene.name in ("Rainbow", "Joyful", "Wave")
                )
            diy_effects = tuple(effect for _, effect in diy)
            if args.wave_speed:
                wave = next((scene for scene in scenes if scene.code == 14074), None)
                if wave is None:
                    raise ValueError("--wave-speed requires Wave in --catalog")
                report = await exercise_wave_speed(devices[0], wave, diy_effects)
            else:
                report = await exercise_effects(devices[0], scenes, diy_effects)
        for operation, passed in report.items():
            print(f"{operation}: {'pass' if passed else 'fail'}")
        return 0 if all(report.values()) else 1

    state = await inspect(devices[0])
    print(
        f"Observed power={state.power_state}, brightness={state.brightness_percent}%, "
        f"bulbs={state.bulb_count}, firmware={state.firmware_version}"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", help="Select one H702A by its BLE identifier.")
    parser.add_argument("--scan-seconds", type=float, default=8)
    parser.add_argument("--firmware", help="Record the firmware shown in Govee Home.")
    parser.add_argument("--catalog", type=Path, help="Local H702A scene catalog JSON.")
    parser.add_argument(
        "--diy-file", type=Path, help="Local JSON array of code and Base64 parameters."
    )
    acceptance = parser.add_mutually_exclusive_group()
    acceptance.add_argument(
        "--list-cloud-diy",
        nargs="?",
        const="",
        metavar="DEVICE_ID",
        help="List cloud DIY names. Defaults to GOVEE_DEVICE_ID when no ID is given.",
    )
    acceptance.add_argument(
        "--list-diy",
        action="store_true",
        help="List names from --diy-file without connecting.",
    )
    acceptance.add_argument(
        "--apply-diy",
        metavar="NAME",
        help="Play a named preset from --diy-file and check the active DIY.",
    )
    acceptance.add_argument(
        "--check-readbacks",
        action="store_true",
        help="Check bulb records, timer slots, and power-memory readback without changing settings.",
    )
    acceptance.add_argument(
        "--rhythm",
        action="store_true",
        help="Check Rhythm sensitivities 23 and 86 and restore the active Rhythm setting.",
    )
    acceptance.add_argument(
        "--settings",
        action="store_true",
        help="Change a disabled timer and power-memory mode, then restore both.",
    )
    acceptance.add_argument(
        "--transitions",
        action="store_true",
        help="Change and restore disabled Sleep and Wake settings.",
    )
    acceptance.add_argument(
        "--phone-mic",
        action="store_true",
        help="Send dim red and blue Phone Mic frames and verify saved settings.",
    )
    acceptance.add_argument(
        "--wave-speed",
        action="store_true",
        help="Test Wave speed uploads and restore a known DIY. Supply --catalog and --diy-file.",
    )
    acceptance.add_argument(
        "--effects",
        action="store_true",
        help="Test colors, music selection, and supplied effects, then restore the active effect.",
    )
    acceptance.add_argument(
        "--exercise",
        action="store_true",
        help="Temporarily change power and brightness, then restore observed settings.",
    )
    args = parser.parse_args()
    if (args.list_diy or args.apply_diy is not None) and args.diy_file is None:
        parser.error("--list-diy and --apply-diy require --diy-file")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
