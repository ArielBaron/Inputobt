#!/usr/bin/env python3
from evdev import InputDevice, list_devices, ecodes
from collections import defaultdict

# when True, only expose USB-connected devices
# set to False later when we add a selection UI
EXTERNAL_ONLY = True

def classify_device(device):
    capabilities = device.capabilities()
    has_keys = ecodes.EV_KEY in capabilities
    has_rel  = ecodes.EV_REL in capabilities
    is_keyboard = has_keys and ecodes.KEY_A in capabilities.get(ecodes.EV_KEY, [])
    is_mouse    = has_rel  and ecodes.REL_X in capabilities.get(ecodes.EV_REL, [])
    return is_keyboard, is_mouse

def is_external(device):
    # USB devices always start with "usb-"
    # internal devices use "isa", "serio", or have no phys at all
    return (device.phys or "").startswith("usb-")

def scan_devices():
    # group all interfaces by physical device first (unified view)
    # structure: { base_phys: { name, is_keyboard, is_mouse, interfaces: [device, ...] } }
    unified = {}

    for path in list_devices():
        try:
            device = InputDevice(path)
            is_keyboard, is_mouse = classify_device(device)

            if not is_keyboard and not is_mouse:
                continue

            if EXTERNAL_ONLY and not is_external(device):
                continue

            base_phys = (device.phys or device.path).rsplit("/input", 1)[0]

            if base_phys not in unified:
                unified[base_phys] = {
                    "name":        device.name,
                    "is_keyboard": False,
                    "is_mouse":    False,
                    "interfaces":  []
                }

            if is_keyboard:
                unified[base_phys]["is_keyboard"] = True
            if is_mouse:
                unified[base_phys]["is_mouse"] = True

            unified[base_phys]["interfaces"].append(device)

        except Exception:
            pass

    # log the unified view so the user can see physical devices clearly
    print("=== detected devices ===")
    for base_phys, info in unified.items():
        kind = "+".join(filter(None, [
            "keyboard" if info["is_keyboard"] else "",
            "mouse"    if info["is_mouse"]    else ""
        ]))
        print(f"  [{kind}] {info['name']} ({base_phys})")
        for d in info["interfaces"]:
            print(f"    {d.path} ({d.phys})")
    print()

    # flatten into one entry per interface for the translator to consume
    # each interface knows exactly what it does
    result = []
    for base_phys, info in unified.items():
        for device in info["interfaces"]:
            caps = device.capabilities()
            has_keys = ecodes.EV_KEY in caps and ecodes.KEY_A in caps.get(ecodes.EV_KEY, [])
            has_rel  = ecodes.EV_REL in caps and ecodes.REL_X in caps.get(ecodes.EV_REL, [])
            result.append({
                "name":        info["name"],
                "phys":        base_phys,
                "is_keyboard": has_keys,
                "is_mouse":    has_rel,
                "path":        device.path
            })

    return result

if __name__ == "__main__":
    interfaces = scan_devices()
    print("=== interfaces returned to translator ===")
    for i in interfaces:
        kind = "+".join(filter(None, [
            "keyboard" if i["is_keyboard"] else "",
            "mouse"    if i["is_mouse"]    else ""
        ]))
        print(f"  [{kind}] {i['name']} — {i['path']}")