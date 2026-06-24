#!/usr/bin/env python3
"""
read.py — Asynchronous evdev hardware listener.
Reads events from local input devices. Routes to Bluetooth when active,
otherwise dumps to the local terminal screen for standalone testing.
"""

import sys
import asyncio
from evdev import InputDevice, ecodes
from scan import scan_devices
from translate import make_keyboard_state, make_mouse_state, translate_key, translate_mouse

# Import Bluetooth module for integrated run mode
import bluetooth

async def start_input_engine():
    """
    Scans hardware and loops continuously reading physical buttons.
    """
    # Simple check: If we ran this file directly, don't use bluetooth
    IS_STANDALONE = (__name__ == "__main__")

    interfaces = scan_devices()
    keyboard_state = make_keyboard_state()
    mouse_state = make_mouse_state()
    
    tasks = []

    # Inner worker loop running for each device found
    async def read_device_stream(device, iface):
        print(f"[*] Monitoring: {iface['name']}")
        try:
            async for event in device.async_read_loop():
                report = None

                # Handle Key Presses
                if event.type == ecodes.EV_KEY:
                    if iface["is_mouse"]:
                        report = translate_mouse(mouse_state, event.code, event.value)
                    else:
                        report = translate_key(keyboard_state, event.code, event.value)

                # Handle Mouse Movement
                elif event.type == ecodes.EV_REL:
                    report = translate_mouse(mouse_state, event.code, event.value)

                # Route the translated bytes based on how the script was executed
                if report:
                    kind = "mouse" if iface["is_mouse"] else "keyboard"
                    
                    if IS_STANDALONE:
                        # Print straight to screen — completely ignores bt.py
                        print(f"    -> [Local Test] {kind.upper()}: {report.hex()}")
                    else:
                        # Pass straight down to the live Bluetooth link
                        bluetooth.send(kind, report)

        except asyncio.CancelledError:
            pass
        finally:
            device.close()

    # Assign a loop to each found hardware device
    for iface in interfaces:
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
    try:
        asyncio.run(start_input_engine())
    except KeyboardInterrupt:
        print("\n[*] Input engine stopped.")