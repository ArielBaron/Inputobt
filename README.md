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
  2. scan.py — discovers and selects keyboard/mouse devices
                (external/USB by default)
  │
  ▼
  3. read.py — input engine
        │  (uses the devices selected by scan.py)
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

So `bluetooth.py` is used in two ways: `main.py` calls into it directly to do the one-time adapter/pairing setup (1), and `read.py` (3) imports `bluetooth.py` as a library so each translated HID report can be pushed out via `bluetooth.send()` as events stream in. `main.py` resolves the input devices through `scan.py` (2) up front and passes the selected list to `read.py`; when `read.py` is run standalone it performs the scan itself.

The device announces itself over Bluetooth as a composite HID keyboard+mouse using a hand-built SDP record (`sdp_record.xml`), and speaks raw L2CAP directly (bypassing BlueZ's built-in `input` plugin) so it has full control over pairing, report framing, and reconnection behavior.

## Components

| File | Responsibility |
|---|---|
| `main.py` | Parses selection flags, resolves which input device(s) to relay, then orchestrates startup: configure adapter → bind L2CAP listeners → register HID profile & pairing agent → wait for connection → hand off to the input loop → clean up on exit. |
| `bluetooth.py` | All BlueZ/D-Bus and raw Bluetooth socket work: adapter configuration, dual L2CAP listeners (control PSM `0x11` + interrupt PSM `0x13`), an auto-accepting pairing agent, HID profile registration, and `send()` for pushing HID reports out to the connected device. |
| `sdp_record.xml` | The Bluetooth Service Discovery Protocol record advertised to connecting devices — declares this as a HID device and includes the raw HID report descriptor (report ID 1 = 8-byte keyboard report, report ID 2 = 4-byte mouse report). |
| `scan.py` | Enumerates `/dev/input` devices via `evdev`, groups interfaces by physical device, and resolves the selection flags (`--external`/`--internal`/`--choose`/`--event`) to at most one keyboard and one mouse. |
| `translate.py` | Converts evdev keycodes/events into USB HID scancodes and packs them into HID report byte strings, tracking currently-held keys/modifiers/buttons for correct rollover behavior. |
| `read.py` | Async event loop: opens each selected input device, routes events to the right translator, and forwards the resulting HID reports to `bluetooth.send()` (or prints them locally when run standalone). |

## Requirements

- Arch Linux host with a Bluetooth adapter
- BlueZ installed and running (`bluetoothd`)
- Root privileges (raw L2CAP sockets and BlueZ system D-Bus calls require it)
- Python 3.8+

Install everything with the bundled script:

```bash
./install.sh
```

It installs `bluez`, `bluez-utils`, and `python` with `pacman`, creates a local
`venv`, installs the Python packages from `requirements.txt` (`evdev`,
`dbus-next`) into that venv, and enables the Bluetooth service. It is safe to
re-run.

The installer does not leave any permanent Bluetooth configuration behind. It
does remove an `inputobt.conf` drop-in left by earlier versions and restores
the stock `bluetooth.service`.

At runtime, `main.py` temporarily restarts `bluetoothd` with
`--noplugin=input` so InputOBT can own the HID PSMs, and restores the stock
service on exit (including `Ctrl+C`/`SIGTERM`). BlueZ's built-in `input` plugin
otherwise listens on the same HID control/interrupt PSMs (`17`/`19`) and
refuses HID connections from phones (`Refusing connection ... unknown
device`), so the phone ends up connected only for calls/audio. Because the
switch is temporary, **the host can still use Bluetooth keyboards/mice when
the relay is not running**; it just cannot use them while InputOBT is active.

> Prefer doing it by hand? Install the system packages
> (`sudo pacman -S bluez bluez-utils python`), then run
> `python -m venv venv && ./venv/bin/pip install -r requirements.txt`.
>
> `evdev` reads directly from `/dev/input/event*`, so the user running the script (root, via `sudo`) needs access to those device nodes — this is normally already true when running with `sudo`.

## Usage

### Choosing input devices

`main.py` and `read.py` accept the same selection flags:

| Flag | Selects |
|---|---|
| `--external` | USB-attached devices (**default**) |
| `--internal` | laptop/built-in devices |
| `--choose` | interactive picker; select one or more (e.g. `1,2` or `all`) |
| `--event PATH` | the physical device owning that `/dev/input/eventN` node (repeatable) |

```bash
sudo ./venv/bin/python main.py --internal
sudo ./venv/bin/python read.py --choose
./venv/bin/python scan.py --event /dev/input/event5
```

Every mode relays **at most one keyboard and one mouse** (a combo receiver
counts as a single device). Interfaces are grouped by physical device (`phys`),
so all parts of one device — e.g. a keyboard's extra media-key node — are
relayed together.

`--external` and `--internal` stop with an error if they find two or more
keyboards, or two or more mice, and ask you to re-run with `--choose` or
`--event`. `--choose` lets you pick up to one keyboard and one mouse in one
run: enter multiple indices separated by commas, spaces, or `and` (e.g.
`1,2`, `1 2`, `1 and 2`), or `all`. A selection with two of the same kind is
rejected and you are prompted again. `--event` is also repeatable, e.g.
`--event /dev/input/event3 --event /dev/input/event7`, and enforces the same
limit.

Passing more than one selection flag (e.g. `--external --internal`) is rejected
by the argument parser.

### Full run (Bluetooth relay)

```bash
sudo ./venv/bin/python main.py
```

This will:
1. Restart `bluetoothd` with `--noplugin=input` using a transient systemd unit (`inputobt-bluetoothd`).
2. Power on and make the local Bluetooth adapter discoverable/pairable.
3. Bind the control (PSM `0x11`) and interrupt (PSM `0x13`) L2CAP listeners.
4. Register the HID SDP profile and an auto-accepting pairing agent.
5. Print a prompt and wait for a phone/tablet to discover, pair, and connect.
6. Once both L2CAP channels are connected, start reading from the selected keyboard/mouse device(s) and relaying their input as HID reports.
7. On `Ctrl+C`/`SIGTERM`, clean up sockets, disconnect any remote device, unregister the BlueZ profile/agent, turn off discoverability, and restore the stock `bluetooth.service`.

Stale links are cancelled aggressively: any connection left over from an
earlier run is disconnected at startup, a device that connects but does not
open the HID channels within a few seconds is disconnected again during
pairing, and every connected device is disconnected on exit. This prevents a
phone from sitting in an audio-only "connected" state after a failed pairing.

Because the daemon is restarted, any headphones or other Bluetooth devices
connected to the host are disconnected when the relay starts and again when it
stops. On a dedicated relay machine that is expected; on a daily driver it is
the cost of not leaving a permanent Bluetooth override behind.

On the connecting device: open Bluetooth settings, find this machine in the device list, and pair. Pairing requests are auto-accepted by the built-in agent.

### Standalone test mode (no Bluetooth)

To verify device detection and HID report translation without needing a Bluetooth connection:

```bash
sudo ./venv/bin/python read.py
```

This scans for input devices and prints each translated HID report to the terminal instead of sending it anywhere. Add any selection flag (e.g. `read.py --internal`) to choose what it reads from.

You can also inspect device discovery on its own:

```bash
./venv/bin/python scan.py --choose
```

## Configuration notes

- **Device selection**: defaults to `--external` (devices whose `phys` starts with `usb-`). Use `--internal` for built-in/laptop hardware, `--choose` to pick interactively, or `--event /dev/input/eventN` to pin a specific node. See [Choosing input devices](#choosing-input-devices).
- **Bluetooth adapter**: `bluetooth.py` hardcodes `/org/bluez/hci0` as the adapter to configure. If your host has multiple adapters, edit this path.
- **Device class**: the adapter is set to Bluetooth class `5, 192` (Peripheral: keyboard/pointing combo) via `btmgmt`.
- **Key mapping**: `translate.py`'s `KEY_MAP` / `MODIFIER_MAP` cover the common alphanumeric keys, function keys, arrows, and standard modifiers. Extend these tables if you need additional keys (numpad, media keys, international layouts, etc.).
- **Bluetooth profile UUID**: InputOBT registers a `Profile1` wrapper under the private UUID `1f16e7c0-b59b-11e3-95d2-0002a5d5c51b` so BlueZ never treats it as its own HID profile or tries to manage the HID PSMs; the hand-built SDP record still advertises the real HID UUID (`0x1124`) and PSMs, so connecting devices see a normal HID keyboard/mouse. A `UUID already registered` error means an old copy of `bluetooth.py` is trying to register `0x1124` directly (the built-in `input` plugin also claims that UUID).
- **BlueZ `input` plugin**: the private UUID fixes registration only; the `input` plugin also listens on PSMs `17`/`19` and refuses HID connections from phones. `main.py` therefore restarts `bluetoothd` with `--noplugin=input` for the duration of the run (via the transient `inputobt-bluetoothd` unit) and restores the stock service on exit. If that switch fails, startup aborts with a clear error instead of silently letting the phone connect audio-only.
- **Touchpads**: absolute pointing devices (`ABS_X` / `ABS_MT_POSITION_X`) are detected and their absolute motion is converted to relative HID mouse deltas, scaled from the axis range. Physical buttons (left/right/middle) work; tap-to-click and two-finger scrolling are not synthesized, since those are typically gesture features handled by libinput on the host.

## Troubleshooting

- **Phone pairs but only says "connected for calls and audio"**: the temporary
  `--noplugin=input` daemon did not take over. Run `main.py` with `sudo` and
  check the startup output for `Restarting Bluetooth with --noplugin=input`.
  Verify the unit with `systemctl status inputobt-bluetoothd` and
  `systemctl show inputobt-bluetoothd -p ExecStart`. If the phone bonded
  during an earlier failed attempt, "Forget" it on the phone and remove it on
  the host (`bluetoothctl remove <PHONE-MAC>`), then pair again so the phone
  re-reads the HID SDP record.
- **`PSM 0x0011 is already owned ...`** at startup: the built-in `input`
  plugin is still listening, meaning the temporary daemon was not the one that
  won. Check `systemctl status inputobt-bluetoothd` and
  `journalctl -u inputobt-bluetoothd`; then retry.
- **Input does not arrive after connecting**: check
  `journalctl -u inputobt-bluetoothd` for `Refusing connection from ...
  unknown device`. If it appears, the stock daemon is answering HID instead;
  verify with `systemctl show inputobt-bluetoothd -p ExecStart`.
- **`Another InputOBT instance is already running (PID ...)`**: only one relay
  may run at a time, since it owns `bluetoothd` and the HID PSMs. Stop the
  other instance. The lock lives in `/run/inputobt.lock` and is released
  automatically when that process exits, even if it crashed.

## Design decisions

**Why read raw USB input devices via `evdev` instead of hooking X11/Wayland?**
The whole point of this project is to avoid higher-level input management entirely. X11/Wayland sit on top of the kernel's input layer and add their own event routing, compositor/session dependencies, and abstraction — none of which this project needs or wants. Reading directly from `/dev/input` via `evdev` means InputOBT works the same regardless of display server, desktop environment, or even whether a GUI session is running at all, and it gets the input events in their most raw, direct form.

**Why raw L2CAP sockets instead of BlueZ's built-in HID `input` plugin?**
Same philosophy, applied to the Bluetooth side. Going through BlueZ's own HID profile handling would mean routing through another layer of abstraction and losing direct control over report framing and timing. Since USB HID reports are already the exact byte format Bluetooth HID expects, `bluetooth.py` talks directly to the two L2CAP PSMs (control `0x11`, interrupt `0x13`) so `translate.py`'s output maps as cleanly and directly as possible onto the wire — USB HID in, Bluetooth HID out, no translation layer in between beyond what's strictly necessary.

**Why register the Bluetooth profile under a private UUID?**
InputOBT registers its `Profile1` wrapper under a private UUID (`1f16e7c0-…`) rather than HID `0x1124`, while the hand-built SDP record still advertises HID `0x1124` and the two HID PSMs. The profile UUID is only BlueZ's internal handle for the SDP registration; the remote host only ever sees the HID service in that record. Keeping it private means BlueZ never treats this as its own HID profile and never tries to manage the HID PSMs — InputOBT owns those sockets directly. It also avoids the `UUID already registered` clash when BlueZ's built-in `input` plugin is enabled, since that plugin claims `0x1124`.

The private UUID does not, however, stop the `input` plugin from **listening on PSMs `17`/`19`** for the HID-device role. That plugin refuses connections from devices it does not already know as HID hosts — exactly what a phone pairing with us is. That is why `main.py` temporarily restarts `bluetoothd` with `--noplugin=input` (as the transient `inputobt-bluetoothd` unit) and restores the stock service on exit: without it, the phone's HID connection is intercepted and refused, and only its audio profiles connect. Keeping this temporary means the host regains its normal Bluetooth HID-host support (Bluetooth keyboards/mice) as soon as the relay stops.

**Why default to USB-only devices?**
`--external` (the default) reflects how the project is currently used — a physical USB keyboard/mouse plugged into the host, not the host's own built-in input. It is a personal-use default, not a hard architectural constraint: `--internal` selects built-in/laptop hardware, `--choose` lets you pick interactively, and `--event` pins a specific node. See [Choosing input devices](#choosing-input-devices).

## Disclaimer

This is a hobby project, built for personal use and experimentation. It has not been security-reviewed or hardened, does raw Bluetooth/D-Bus/socket handling with root privileges, and auto-accepts incoming pairing requests (see the security note below). Expect bugs, rough edges, and behavior that hasn't been tested against every device/OS combination. Use at your own risk, and don't run it on a machine or network where that risk is unacceptable.

## UP NEXT

Things known to be missing or incomplete, planned for later:

- **Reconnect handling**: if the paired device disconnects mid-session, the interrupt socket is dropped but nothing re-arms the accept loop to listen for a new incoming connection — currently requires restarting `main.py` to pair again.
- **Relay more than one keyboard/mouse at once**: selection currently resolves to at most one keyboard and one mouse; allow explicitly combining extra devices.
- **Multi-adapter / multi-peer support**: the code currently assumes one Bluetooth adapter (`hci0`) and one connected device at a time.
- **Persistent bonding config**: pairing trust is granted per-session by setting `Trusted=true` on the remote device, with no explicit bonding/key storage management beyond what BlueZ handles itself.
- **systemd service**: `install.sh` installs dependencies and enables `bluetooth`, but there is no service unit for InputOBT itself yet; it still runs as a foreground script under `sudo`.

## Security note

The pairing agent (`HIDAgent`) auto-accepts all pairing confirmations and service authorizations, and marks the remote device trusted so reconnects and HID enumeration succeed. This is convenient for personal use but means **any nearby device can pair with the host without a manual confirmation step**. Don't run this on a host you wouldn't want strangers pairing with over Bluetooth.
