# BLUEmouse

A Linux daemon that reads raw keyboard and mouse input from `/dev/input` and
transmits it over Bluetooth HID to a target device (Android, Windows, iPhone).

---

## What this is

Most input sharing tools work at the display server level (X11/Wayland).
This works entirely below that — at the kernel input layer and Bluetooth
protocol layer. This means it works regardless of compositor, window manager,
or whether a display server is running at all.

---

## How it works
### 0. Handle bluethooth base settings
Arch is the easiest case then. Just one file to edit:

```bash
sudo nano /etc/systemd/system/bluetooth.service.d/override.conf
```

Create that file with:

```ini
[Service]
ExecStart=
ExecStart=/usr/lib/bluetooth/bluetoothd --noplugin=input
```

Then restart:

```bash
sudo systemctl daemon-reload
sudo systemctl restart bluetooth
```

Verify it took effect:

```bash
sudo systemctl status bluetooth
```

You should see `--noplugin=input` in the active command line.

That's the only system config needed. Once that's done we can write `bluetooth.py` and go straight to testing. Want to do that now?
### 1. The Linux input subsystem

Every input device on Linux is exposed as a character device file under
`/dev/input/eventX`. The kernel writes raw `input_event` structs into these
files whenever something happens:

```c
struct input_event {
    struct timeval time;  // timestamp
    __u16 type;           // EV_KEY, EV_REL, EV_ABS...
    __u16 code;           // which key or axis
    __s32 value;          // 1 press, 0 release, 2 repeat / delta for motion
};
```

By default multiple programs can read the same event file simultaneously —
the kernel fans events out to all readers. This means your compositor and
this daemon both see every event at the same time.

Later, `.grab()` will be used to lock a device exclusively to this daemon,
preventing the local system from processing those inputs at all.

### 2. Device scanning (`scan.py`)

Scans all `/dev/input/` paths and classifies each interface by its
**capabilities** (what event types it can produce) rather than by name:

- **keyboard** — has `EV_KEY` and `KEY_A` in its keymap
- **mouse** — has `EV_REL` and `REL_X` in its capabilities

Physical devices (like a gaming mouse) expose multiple interfaces to the
kernel. These are grouped by their `phys` path (which encodes the physical
USB port location) and then split back into individual interfaces so the
reader knows exactly what each file produces.

By default only external USB devices are included (`EXTERNAL_ONLY = True`).

Returns a flat list of interfaces:

```python
[
    {
        "name":        "Razer Razer DeathAdder Essential",
        "phys":        "usb-0000:00:14.0-5",
        "is_keyboard": False,
        "is_mouse":    True,
        "path":        "/dev/input/event6"
    },
    ...
]
```

### 3. Translation (`translate.py`)

Pure functions — no I/O, no device handles. Takes raw evdev integers,
returns HID-spec bytes.

#### Why translation is needed

Linux evdev codes and Bluetooth HID scancodes are completely different
numbering systems. For example:

| Key   | evdev code | HID scancode |
|-------|------------|--------------|
| A     | 30         | 0x04         |
| ESC   | 1          | 0x29         |
| Space | 57         | 0x2C         |

#### Keyboard report (8 bytes, sent on every key state change)

```
[modifier] [0x00] [key1] [key2] [key3] [key4] [key5] [key6]
```

- **byte 0** — modifier bitmask (each bit = one modifier key)
- **byte 1** — reserved, always 0x00
- **bytes 2-7** — up to 6 simultaneously held keys (6-key rollover), zero padded

Modifiers use bitwise OR to combine — Left Ctrl (0x01) + Left Shift (0x02)
= 0x03. Released with AND NOT.

#### Mouse report (4 bytes, sent on every mouse state change)

```
[buttons] [x] [y] [scroll]
```

- **byte 0** — button bitmask (left=0x01, right=0x02, middle=0x04)
- **byte 1** — X delta, signed 8-bit (-127 to 127)
- **byte 2** — Y delta, signed 8-bit (-127 to 127)
- **byte 3** — scroll delta, signed 8-bit (-127 to 127)

#### The snapshot model

The target device does not receive "key down" or "key up" commands. It
receives a **full snapshot** of everything currently held on every event.
It diffs consecutive snapshots itself to determine what changed.

This means we must track state:

```python
keyboard_state = {
    "modifiers":   0x00,  # bitmask of currently held modifiers
    "active_keys": set()  # HID scancodes of currently held keys
}

mouse_state = {
    "buttons": 0x00  # bitmask of currently held mouse buttons
}
```

#### Event routing

Mouse buttons arrive as `EV_KEY` events on the mouse's keyboard interface.
Routing is based on `iface["is_mouse"]`, not `event.type`:

```
EV_KEY  on keyboard interface  →  translate_key()   →  8-byte keyboard report
EV_KEY  on mouse interface     →  translate_mouse()  →  4-byte mouse report
EV_REL  (always mouse)         →  translate_mouse()  →  4-byte mouse report
```

### 4. Reading (`read.py`)

Opens all interfaces returned by the scanner, owns the state dicts, runs
a `select()` loop reading events from all file descriptors simultaneously,
routes each event to the correct translator, and logs both the raw event
and the resulting bytes.

Currently logs output to stdout. The Bluetooth layer will replace this
with actual socket sends.

---

## File structure

```
scan.py       — device discovery and classification
translate.py  — pure evdev → HID byte translation
read.py       — event loop, state management, routing
test.py       — translator unit tests
```

---

## What's next

- Bluetooth HID profile registration via BlueZ D-Bus
- L2CAP socket setup (PSM 17 control, PSM 19 interrupt)
- SDP descriptor for keyboard + mouse composite device
- `.grab()` to lock devices exclusively to this daemon
- `.grab()` to lock devices exclusively to this daemon# Inputobt
