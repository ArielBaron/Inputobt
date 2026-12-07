#!/usr/bin/env python3
"""
scan.py — Input device discovery and selection.

Enumerates /dev/input event nodes, groups them by physical device (phys),
and exposes four ways to pick what InputOBT should relay:

  --external  USB-attached devices (default)
  --internal  built-in / laptop devices
  --choose    interactive picker over all detected devices (one or more)
  --event     pin the physical device owning a given /dev/input/eventN node
              (repeatable)

The --external/--internal modes resolve to at most one keyboard and one
mouse. If a mode finds more than one of either kind, selection aborts and
asks the user to disambiguate with --choose or --event. --choose lets you
combine several devices (e.g. a keyboard and a mouse).
"""

import argparse
import os
import sys
from evdev import InputDevice, list_devices, ecodes

MODE_EXTERNAL = "external"
MODE_INTERNAL = "internal"
MODE_CHOOSE = "choose"
MODE_EVENT = "event"
DEFAULT_MODE = MODE_EXTERNAL
VALID_MODES = (MODE_EXTERNAL, MODE_INTERNAL, MODE_CHOOSE, MODE_EVENT)


class DeviceSelectionError(Exception):
    """Raised when a scan cannot resolve to at most one keyboard and one mouse."""


def is_external(device):
    # USB devices always start with "usb-"
    # internal devices use "isa", "serio", or have no phys at all
    return (device.phys or "").startswith("usb-")


def _codes(capabilities, event_type):
    """Extract just the codes from a capabilities() entry list."""
    codes = set()
    for entry in capabilities.get(event_type, []):
        # EV_ABS entries are (code, AbsInfo) tuples; others are plain ints.
        codes.add(entry[0] if isinstance(entry, tuple) else entry)
    return codes


def _classify(device):
    capabilities = device.capabilities()
    keys = _codes(capabilities, ecodes.EV_KEY)
    rels = _codes(capabilities, ecodes.EV_REL)
    abs_axes = _codes(capabilities, ecodes.EV_ABS)

    is_keyboard = ecodes.KEY_A in keys

    # Relative mice (REL_X) plus absolute pointing devices such as touchpads
    # and touchscreens (ABS_X / ABS_MT_POSITION_X plus a touch/click button).
    has_pointer_button = (
        ecodes.BTN_LEFT in keys
        or ecodes.BTN_TOUCH in keys
        or ecodes.BTN_TOOL_FINGER in keys
    )
    is_abs_pointer = (
        ecodes.ABS_X in abs_axes or ecodes.ABS_MT_POSITION_X in abs_axes
    ) and has_pointer_button

    is_mouse = ecodes.REL_X in rels or is_abs_pointer
    return is_keyboard, is_mouse


def _base_phys(device):
    phys = device.phys or ""
    if phys:
        return phys.rsplit("/input", 1)[0]
    # No phys: keep the node unique instead of collapsing everything together.
    return device.path


def _group_devices():
    """
    Walk every input event node and group them by physical device.

    Each group looks like:
        {
            "name": str,
            "phys": str,                 # physical-device key
            "is_keyboard": bool,         # any interface reports KEY_A
            "is_mouse": bool,            # any interface reports REL_X
            "paths": [str, ...],         # every event node (used by --event)
            "interfaces": [ {...}, ... ] # only keyboard/mouse nodes
        }
    """
    groups = {}

    for path in list_devices():
        try:
            device = InputDevice(path)
        except Exception:
            continue

        try:
            phys = _base_phys(device)
            is_keyboard, is_mouse = _classify(device)

            group = groups.setdefault(phys, {
                "name": device.name,
                "phys": phys,
                "is_keyboard": False,
                "is_mouse": False,
                "paths": [],
                "interfaces": [],
            })

            group["paths"].append(device.path)

            if is_keyboard:
                group["is_keyboard"] = True
            if is_mouse:
                group["is_mouse"] = True

            if is_keyboard or is_mouse:
                group["interfaces"].append({
                    "name": device.name,
                    "phys": phys,
                    "is_keyboard": is_keyboard,
                    "is_mouse": is_mouse,
                    "path": device.path,
                })
        except Exception:
            continue
        finally:
            device.close()

    return list(groups.values())


def _matches_mode(group, mode):
    if mode == MODE_EXTERNAL:
        return group["phys"].startswith("usb-")
    if mode == MODE_INTERNAL:
        return not group["phys"].startswith("usb-")
    return True


def _kind_label(group):
    kinds = []
    if group["is_keyboard"]:
        kinds.append("keyboard")
    if group["is_mouse"]:
        kinds.append("mouse")
    return "+".join(kinds)


def scan_devices(mode=DEFAULT_MODE):
    """Return the physical-device groups matching the requested mode."""
    if mode not in VALID_MODES:
        raise ValueError(f"unknown scan mode: {mode!r}")

    groups = [g for g in _group_devices() if g["is_keyboard"] or g["is_mouse"]]
    return [g for g in groups if _matches_mode(g, mode)]


def _print_detection(groups, header):
    print(header)
    if not groups:
        print("  (none)")
    for group in groups:
        print(f"  [{_kind_label(group)}] {group['name']} ({group['phys']})")
        for iface in group["interfaces"]:
            print(f"    {iface['path']} ({iface['phys']})")
    print()


def _flatten(groups):
    interfaces = []
    for group in groups:
        interfaces.extend(group["interfaces"])
    return interfaces


def _check_ambiguity(groups, mode):
    keyboards = [g for g in groups if g["is_keyboard"]]
    mice = [g for g in groups if g["is_mouse"]]

    if not keyboards and not mice:
        raise DeviceSelectionError(
            f"No {mode} devices found. Try --internal, --choose, or --event <path>."
        )

    for plural, found in (("keyboards", keyboards), ("mice", mice)):
        if len(found) > 1:
            listing = "\n".join(f"    {g['name']} ({g['phys']})" for g in found)
            raise DeviceSelectionError(
                f"Found {len(found)} {mode} {plural}:\n{listing}\n"
                f"  Re-run with --choose to pick one, or "
                f"--event /dev/input/eventN to pin one."
            )


def _check_pair_limit(groups):
    """Reject a selection with more than one keyboard or more than one mouse."""
    keyboards = [g for g in groups if g["is_keyboard"]]
    mice = [g for g in groups if g["is_mouse"]]

    for plural, found in (("keyboards", keyboards), ("mice", mice)):
        if len(found) > 1:
            listing = "\n".join(f"    {g['name']} ({g['phys']})" for g in found)
            raise DeviceSelectionError(
                f"At most one keyboard and one mouse can be relayed at a time, "
                f"but {len(found)} {plural} were selected:\n{listing}"
            )


def _select_auto(groups, mode):
    """Resolve to at most one keyboard and one mouse."""
    _check_ambiguity(groups, mode)

    keyboards = [g for g in groups if g["is_keyboard"]]
    mice = [g for g in groups if g["is_mouse"]]

    selected = list(keyboards)
    for group in mice:
        if all(group is not chosen for chosen in selected):
            selected.append(group)

    return selected


def _parse_choice(raw, count):
    """
    Parse a picker response into a list of zero-based group indices.

    Accepts one or more indices separated by commas, whitespace, or "and"
    (e.g. "1", "1,2", "1 2", "1 and 2"), and the word "all". Returns None
    if the response is not valid.
    """
    raw = raw.strip().lower()
    if raw == "all":
        return list(range(count))

    normalized = raw.replace(",", " ").replace(" and ", " ")
    indices = []
    for token in normalized.split():
        try:
            choice = int(token)
        except ValueError:
            return None
        if not 1 <= choice <= count:
            return None
        if choice - 1 not in indices:
            indices.append(choice - 1)

    return indices or None


def _select_choose(groups, prompt):
    if not groups:
        raise DeviceSelectionError("No devices found to choose from.")

    print("=== choose a device ===")
    for index, group in enumerate(groups, start=1):
        print(f"  [{index}] [{_kind_label(group)}] {group['name']} ({group['phys']})")
        for iface in group["interfaces"]:
            print(f"        {iface['path']}")
    print()

    while True:
        raw = prompt(
            f"Select device(s) [1-{len(groups)}] "
            f"(e.g. 1,2 or all): "
        ).strip()
        if not raw:
            continue

        indices = _parse_choice(raw, len(groups))
        if indices is None:
            print(f"  Enter one or more numbers from 1-{len(groups)} "
                  f"(e.g. 1,2).")
            continue

        selected = [groups[index] for index in indices]
        try:
            _check_pair_limit(selected)
        except DeviceSelectionError as error:
            print(f"  {error}")
            continue

        return _flatten(selected)


def _select_event(groups, event_paths):
    if not event_paths:
        raise DeviceSelectionError(
            "--event requires a path, e.g. --event /dev/input/event5."
        )
    if isinstance(event_paths, str):
        event_paths = [event_paths]

    selected = []
    missing = []

    for event_path in event_paths:
        target = event_path
        if not target.startswith("/"):
            target = f"/dev/input/{target}"
        target = os.path.realpath(target)

        match = None
        for group in groups:
            if any(os.path.realpath(path) == target for path in group["paths"]):
                match = group
                break

        if match is None:
            missing.append(event_path)
        elif all(match is not chosen for chosen in selected):
            selected.append(match)

    if missing:
        raise DeviceSelectionError(
            f"Not a keyboard or mouse event node: {', '.join(missing)}. "
            f"Run with --choose to see the available devices."
        )

    _check_pair_limit(selected)
    return _flatten(selected)


def resolve_devices(mode=DEFAULT_MODE, event=None, prompt=input):
    """
    Resolve the selection flags to a flat list of interface dicts.

    `event` may be a path or a list of paths. For --external/--internal this
    raises DeviceSelectionError when the mode finds no device, or more than one
    keyboard / one mouse, and the ambiguity cannot be resolved.
    """
    if mode not in VALID_MODES:
        raise ValueError(f"unknown scan mode: {mode!r}")

    if event:
        mode = MODE_EVENT

    all_groups = scan_devices(MODE_CHOOSE)

    if mode == MODE_EVENT:
        return _select_event(all_groups, event)

    if mode == MODE_CHOOSE:
        return _select_choose(all_groups, prompt)

    matching = [g for g in all_groups if _matches_mode(g, mode)]
    _print_detection(matching, f"=== {mode} devices ===")
    return _flatten(_select_auto(matching, mode))


def add_scan_arguments(parser):
    """Attach the shared device-selection flags to an argparse parser."""
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--external",
        dest="mode",
        action="store_const",
        const=MODE_EXTERNAL,
        help="scan USB-attached devices (default)",
    )
    group.add_argument(
        "--internal",
        dest="mode",
        action="store_const",
        const=MODE_INTERNAL,
        help="scan built-in / laptop devices",
    )
    group.add_argument(
        "--choose",
        dest="mode",
        action="store_const",
        const=MODE_CHOOSE,
        help="interactively pick one or more devices",
    )
    group.add_argument(
        "--event",
        metavar="PATH",
        action="append",
        help="pin the physical device owning this /dev/input/eventN node "
             "(repeatable)",
    )
    parser.set_defaults(mode=DEFAULT_MODE, event=None)
    return parser


def resolve_from_args(args, prompt=input):
    mode = MODE_EVENT if args.event else args.mode
    return resolve_devices(mode=mode, event=args.event, prompt=prompt)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Scan and select input devices.")
    add_scan_arguments(parser)
    args = parser.parse_args()

    try:
        interfaces = resolve_from_args(args)
    except DeviceSelectionError as error:
        print(f"[-] {error}", file=sys.stderr)
        sys.exit(1)

    print("=== selected interfaces ===")
    for iface in interfaces:
        kind = "+".join(filter(None, [
            "keyboard" if iface["is_keyboard"] else "",
            "mouse" if iface["is_mouse"] else "",
        ]))
        print(f"  [{kind}] {iface['name']} — {iface['path']}")
