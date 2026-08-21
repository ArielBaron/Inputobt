# InputOBT

Turn a Linux machine into a Bluetooth HID relay. InputOBT reads raw input events from a physical USB keyboard and/or mouse plugged into the host, translates them into standard USB HID reports, and broadcasts them over a Bluetooth L2CAP link so any HID-capable device (phone, tablet, smart TV, etc.) can pair with the host and receive that keyboard/mouse input as if it were a native Bluetooth peripheral.

In short: plug a USB keyboard/mouse into your Linux box, pair your phone to it over Bluetooth, and your phone sees a keyboard + mouse.

## How it works

`main.py` orchestrates the whole pipeline in stages:

```
main.py
  │
  ├─ 1. bluetooth.py — basic BT setup
  │     (power on adapter, bind L2CAP listeners, register HID profile
  │      + pairing agent, wait until a device connects)
  │
  ▼
  2. scan.py — discovers USB keyboard/mouse devices
  │
  ▼
  3. read.py — input engine
        │  (uses the devices found by scan.py)
        │
        └─ for each raw evdev event:
              translate.py   — evdev codes → USB HID report bytes
                    │
                    ▼
              bluetooth.send()  — imported from bluetooth.py, pushes
                                   the report down the BT interrupt
                                   channel (L2CAP PSM 0x13)
                    │
                    ▼
              Paired phone / tablet
```

So `bluetooth.py` is used in two ways: `main.py` calls into it directly to do the one-time adapter/pairing setup (1), and `read.py` (3) — which calls `scan.py` (2) to find devices before its event loop starts — imports `bluetooth.py` as a library so each translated HID report can be pushed out via `bluetooth.send()` as events stream in.

The device announces itself over Bluetooth as a composite HID keyboard+mouse using a hand-built SDP record (`sdp_record.xml`), and speaks raw L2CAP directly (bypassing BlueZ's built-in `input` plugin) so it has full control over pairing, report framing, and reconnection behavior.

## Components

| File | Responsibility |
|---|---|
| `main.py` | Orchestrates startup: configure adapter → bind L2CAP listeners → register HID profile & pairing agent → wait for connection → hand off to the input loop → clean up on exit. |
| `bluetooth.py` | All BlueZ/D-Bus and raw Bluetooth socket work: adapter configuration, dual L2CAP listeners (control PSM `0x11` + interrupt PSM `0x13`), an auto-accepting pairing agent, HID profile registration, and `send()` for pushing HID reports out to the connected device. |
| `sdp_record.xml` | The Bluetooth Service Discovery Protocol record advertised to connecting devices — declares this as a HID device and includes the raw HID report descriptor (report ID 1 = 8-byte keyboard report, report ID 2 = 4-byte mouse report). |
| `scan.py` | Enumerates `/dev/input` devices via `evdev`, classifies each as keyboard and/or mouse, and (by default) filters to USB-connected hardware only. |
| `translate.py` | Converts evdev keycodes/events into USB HID scancodes and packs them into HID report byte strings, tracking currently-held keys/modifiers/buttons for correct rollover behavior. |
| `read.py` | Async event loop: opens each discovered input device, routes events to the right translator, and forwards the resulting HID reports to `bluetooth.send()` (or prints them locally when run standalone). |

## Requirements

- Linux host with a Bluetooth adapter and BlueZ installed and running (`bluetoothd`)
- Root privileges (raw L2CAP sockets and BlueZ system D-Bus calls require it)
- Python 3.8+
- Python packages:
  - `evdev`
  - `dbus-next`

```bash
sudo apt install bluez python3-dev
python3 -m venv venv
./venv/bin/pip install evdev dbus-next
```

> `evdev` reads directly from `/dev/input/event*`, so the user running the script (root, via `sudo`) needs access to those device nodes — this is normally already true when running with `sudo`.

## Usage

### Full run (Bluetooth relay)

```bash
sudo ./venv/bin/python main.py
```

This will:
1. Power on and make the local Bluetooth adapter discoverable/pairable.
2. Bind the control (PSM `0x11`) and interrupt (PSM `0x13`) L2CAP listeners.
3. Register the HID SDP profile and an auto-accepting pairing agent.
4. Print a prompt and wait for a phone/tablet to discover, pair, and connect.
5. Once both L2CAP channels are connected, start reading from all detected USB keyboard/mouse devices and relaying their input as HID reports.
6. On `Ctrl+C`, clean up sockets, unregister the BlueZ profile/agent, and turn off discoverability.

On the connecting device: open Bluetooth settings, find this machine in the device list, and pair. Pairing requests are auto-accepted by the built-in agent.

### Standalone test mode (no Bluetooth)

To verify device detection and HID report translation without needing a Bluetooth connection:

```bash
sudo ./venv/bin/python read.py
```

This scans for input devices and prints each translated HID report to the terminal instead of sending it anywhere.

You can also inspect device discovery on its own:

```bash
sudo ./venv/bin/python scan.py
```

## Configuration notes

- **USB-only filter**: `scan.py` sets `EXTERNAL_ONLY = True`, so only devices whose `phys` starts with `usb-` are exposed. Set this to `False` to also include built-in/internal keyboards and trackpads.
- **Bluetooth adapter**: `bluetooth.py` hardcodes `/org/bluez/hci0` as the adapter to configure. If your host has multiple adapters, edit this path.
- **Device class**: the adapter is set to Bluetooth class `5, 192` (Peripheral: keyboard/pointing combo) via `btmgmt`.
- **Key mapping**: `translate.py`'s `KEY_MAP` / `MODIFIER_MAP` cover the common alphanumeric keys, function keys, arrows, and standard modifiers. Extend these tables if you need additional keys (numpad, media keys, international layouts, etc.).

## Design decisions

**Why read raw USB input devices via `evdev` instead of hooking X11/Wayland?**
The whole point of this project is to avoid higher-level input management entirely. X11/Wayland sit on top of the kernel's input layer and add their own event routing, compositor/session dependencies, and abstraction — none of which this project needs or wants. Reading directly from `/dev/input` via `evdev` means InputOBT works the same regardless of display server, desktop environment, or even whether a GUI session is running at all, and it gets the input events in their most raw, direct form.

**Why raw L2CAP sockets instead of BlueZ's built-in HID `input` plugin?**
Same philosophy, applied to the Bluetooth side. Going through BlueZ's own HID profile handling would mean routing through another layer of abstraction and losing direct control over report framing and timing. Since USB HID reports are already the exact byte format Bluetooth HID expects, `bluetooth.py` talks directly to the two L2CAP PSMs (control `0x11`, interrupt `0x13`) so `translate.py`'s output maps as cleanly and directly as possible onto the wire — USB HID in, Bluetooth HID out, no translation layer in between beyond what's strictly necessary.

**Why filter to USB-only devices by default?**
`EXTERNAL_ONLY = True` in `scan.py` reflects how the project is currently used — a physical USB keyboard/mouse plugged into the host, not the host's own built-in input. This is a personal-use default, not a hard architectural constraint. A runtime toggle (rather than a hardcoded flag) to include internal devices is planned — see Up Next below.

## Disclaimer

This is a hobby project, built for personal use and experimentation. It has not been security-reviewed or hardened, does raw Bluetooth/D-Bus/socket handling with root privileges, and auto-accepts incoming pairing requests (see the security note below). Expect bugs, rough edges, and behavior that hasn't been tested against every device/OS combination. Use at your own risk, and don't run it on a machine or network where that risk is unacceptable.

## UP NEXT

Things known to be missing or incomplete, planned for later:

- **Reconnect handling**: if the paired device disconnects mid-session, the interrupt socket is dropped but nothing re-arms the accept loop to listen for a new incoming connection — currently requires restarting `main.py` to pair again.
- **Toggle for internal/external device filtering**: `EXTERNAL_ONLY` in `scan.py` is a hardcoded flag; plan to expose this as a runtime option instead.
- **Multi-adapter / multi-peer support**: the code currently assumes one Bluetooth adapter (`hci0`) and one connected device at a time.
- **Persistent bonding config**: pairing trust is currently granted per-session via `bluetoothctl trust`, with no explicit bonding/key storage management beyond what BlueZ handles itself.
- **systemd service / installer**: currently runs as a foreground script under `sudo`; no packaging or service unit yet.

## Security note

The pairing agent (`HIDAgent`) auto-accepts all pairing confirmations and only authorizes the HID service UUID (rejecting everything else). This is convenient for personal use but means **any nearby device can pair with the host without a manual confirmation step**. Don't run this on a host you wouldn't want strangers pairing with over Bluetooth.
