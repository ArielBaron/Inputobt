#!/usr/bin/env python3
"""
read.py — Asynchronous evdev hardware listener.
Reads events from the selected input devices. Routes to Bluetooth when active,
otherwise dumps to the local terminal screen for standalone testing.
"""

import argparse
import asyncio
import sys

from evdev import InputDevice, ecodes

import bluetooth
from scan import (
    DEFAULT_MODE,
    DeviceSelectionError,
    add_scan_arguments,
    resolve_devices,
    resolve_from_args,
)
from translate import (
    ABS_DIVISOR,
    make_abs_state,
    make_keyboard_state,
    make_mouse_state,
    reset_abs,
    translate_abs,
    translate_key,
    translate_mouse,
)


def _abs_divisor(device, code):
    """Pick raw-units-per-HID-count from the device's axis range."""
    try:
        info = device.absinfo(code)
    except Exception:
        return ABS_DIVISOR
    span = info.max - info.min
    if span <= 0:
        return ABS_DIVISOR
    # Aim for roughly 500 HID counts across the whole axis.
    return max(1, span // 500)


async def start_input_engine(devices=None, mode=DEFAULT_MODE, event=None):
    """
    Loops continuously reading physical buttons from the selected devices.
    """
    # Simple check: If we ran this file directly, don't use bluetooth
    IS_STANDALONE = (__name__ == "__main__")

    if devices is None:
        devices = resolve_devices(mode=mode, event=event)

    keyboard_state = make_keyboard_state()
    mouse_state = make_mouse_state()

    tasks = []

    # Inner worker loop running for each device found
    async def read_device_stream(device, iface):
        print(f"[*] Monitoring: {iface['name']}")

        # Absolute touchpad/touchscreen state, scaled from the axis range.
        abs_state = make_abs_state()
        try:
            caps = device.capabilities()
        except Exception:
            caps = {}
        abs_codes = {
            entry[0] if isinstance(entry, tuple) else entry
            for entry in caps.get(ecodes.EV_ABS, [])
        }
        abs_state["use_mt"] = ecodes.ABS_MT_POSITION_X in abs_codes
        if abs_state["use_mt"]:
            abs_state["divisor_x"] = _abs_divisor(device, ecodes.ABS_MT_POSITION_X)
            abs_state["divisor_y"] = _abs_divisor(device, ecodes.ABS_MT_POSITION_Y)
        else:
            abs_state["divisor_x"] = _abs_divisor(device, ecodes.ABS_X)
            abs_state["divisor_y"] = _abs_divisor(device, ecodes.ABS_Y)

        try:
            async for event in device.async_read_loop():
                report = None

                # Handle Key Presses
                if event.type == ecodes.EV_KEY:
                    if iface["is_mouse"]:
                        # Lifting a finger ends the touch; reset the position.
                        if event.code == ecodes.BTN_TOUCH and event.value == 0:
                            reset_abs(abs_state)
                        report = translate_mouse(mouse_state, event.code, event.value)
                    else:
                        report = translate_key(keyboard_state, event.code, event.value)

                # Handle Relative Mouse Movement
                elif event.type == ecodes.EV_REL:
                    if iface["is_mouse"]:
                        report = translate_mouse(mouse_state, event.code, event.value)

                # Handle Absolute Movement (touchpad / touchscreen)
                elif event.type == ecodes.EV_ABS:
                    if iface["is_mouse"]:
                        report = translate_abs(mouse_state, abs_state, event.code, event.value)

                # Route the translated bytes based on how the script was executed
                if report:
                    kind = "mouse" if iface["is_mouse"] else "keyboard"

                    if IS_STANDALONE:
                        # Print straight to screen — completely ignores bluetooth.py
                        print(f"    -> [Local Test] {kind.upper()}: {report.hex()}")
                    else:
                        # Pass straight down to the live Bluetooth link
                        bluetooth.send(kind, report)

        except asyncio.CancelledError:
            pass
        finally:
            device.close()

    # Assign a loop to each selected hardware device
    for iface in devices:
        try:
            dev = InputDevice(iface["path"])
            tasks.append(asyncio.create_task(read_device_stream(dev, iface)))
        except Exception as e:
            print(f"  [!] Skipping {iface['path']}: {e}")

    if not tasks:
        print("[-] Error: No input devices found.")
        return

    if IS_STANDALONE:
        print("[!] Running in STANDALONE mode. (Bluetooth bypassed)")
    print(f"[+] Watching {len(tasks)} input hardware devices...")
    await asyncio.gather(*tasks)


# Standalone runner execution block
if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Read input devices and print HID reports (no Bluetooth)."
    )
    add_scan_arguments(parser)
    args = parser.parse_args()

    try:
        selected = resolve_from_args(args)
    except DeviceSelectionError as error:
        print(f"[-] {error}", file=sys.stderr)
        sys.exit(1)

    try:
        asyncio.run(start_input_engine(devices=selected))
    except KeyboardInterrupt:
        print("\n[*] Input engine stopped.")
