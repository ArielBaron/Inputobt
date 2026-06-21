#!/usr/bin/env python3
from evdev import InputDevice, ecodes
import select
from scan import scan_devices
from translate import make_keyboard_state, make_mouse_state, translate_key, translate_mouse

# human readable lookups — just for logging, never used in translation logic
TYPE_NAMES = {
    0: "EV_SYN",
    1: "EV_KEY",
    2: "EV_REL",
    3: "EV_ABS",
}

KEY_ACTIONS = {
    0: "up",
    1: "down",
    2: "repeat",
}

def log_event(event, iface, report):
    type_name = TYPE_NAMES.get(event.type, f"type({event.type})")

    if event.type == ecodes.EV_KEY:
        key_name = ecodes.KEY.get(event.code, f"code({event.code})")
        action   = KEY_ACTIONS.get(event.value, f"value({event.value})")
        print(
            f"[{'mouse' if iface['is_mouse'] else 'keyboard'}] {iface['name']}\n"
            f"           raw  → type={event.type} code={event.code} value={event.value}\n"
            f"           human→ {type_name} {key_name} {action}\n"
            f"           bytes→ {report.hex() if report else 'ignored'}\n"
        )

    elif event.type == ecodes.EV_REL:
        rel_name = ecodes.REL.get(event.code, f"code({event.code})")
        print(
            f"[mouse]    {iface['name']}\n"
            f"           raw  → type={event.type} code={event.code} value={event.value:+d}\n"
            f"           human→ {type_name} {rel_name} {event.value:+d}\n"
            f"           bytes→ {report.hex() if report else 'ignored'}\n"
        )

def read_events():
    interfaces = scan_devices()

    # create state dicts — owned here, passed to translator each event
    keyboard_state = make_keyboard_state()
    mouse_state    = make_mouse_state()

    devices = []
    for iface in interfaces:
        try:
            devices.append((InputDevice(iface["path"]), iface))
        except Exception as e:
            print(f"  failed to open {iface['path']}: {e}")

    if not devices:
        print("no devices opened, exiting")
        return

    print("=== reading events (ctrl+c to stop) ===\n")

    fd_map = {dev.fd: (dev, iface) for dev, iface in devices}

    try:
        while True:
            r, _, _ = select.select(fd_map.keys(), [], [])
            for fd in r:
                dev, iface = fd_map[fd]
                for event in dev.read():
                    report = None

                    if event.type == ecodes.EV_KEY:
                        if iface["is_mouse"]:
                            # EV_KEY on a mouse interface = mouse button
                            report = translate_mouse(mouse_state, event.code, event.value)
                        else:
                            # EV_KEY on keyboard interface = keyboard key
                            report = translate_key(keyboard_state, event.code, event.value)

                    elif event.type == ecodes.EV_REL:
                        # all relative motion events are mouse
                        report = translate_mouse(mouse_state, event.code, event.value)

                    log_event(event, iface, report)

    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        for dev, _ in devices:
            dev.close()

if __name__ == "__main__":
    read_events()