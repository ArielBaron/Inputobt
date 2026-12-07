#!/usr/bin/env python3
"""
main.py — Central Execution Engine.
Orchestrates startup sequence:
  1. Resolve which input device(s) to relay (external/USB by default)
  2. Restart bluetoothd without BlueZ's built-in HID input plugin
  3. Configure Bluetooth adapter (power, discoverable, pairable)
  4. Bind dual L2CAP listeners (PSM 17 control + PSM 19 interrupt)
  5. Register HID profile and pairing agent with BlueZ
  6. Wait for phone pairing and connection
  7. Start input event loop, forwarding events to Bluetooth
  8. Clean up and restore the stock Bluetooth service

Run with: sudo ./venv/bin/python main.py [--external|--internal|--choose|--event PATH]
"""

import argparse
import asyncio
import fcntl
import os
import signal
import sys

import bluetooth
import read
import scan

# Only one relay may control bluetoothd at a time: a second instance would
# fail to bind the HID PSMs and then restore the stock service on exit, pulling
# Bluetooth out from under the first. The lock lives in /run and is released
# automatically when the process exits (even on a crash).
LOCK_PATH = "/run/inputobt.lock"


def acquire_run_lock():
    """Take an exclusive, non-blocking lock for this InputOBT run."""
    try:
        fd = os.open(LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)
    except PermissionError:
        print(
            "[-] InputOBT must run as root; re-run it with sudo.",
            file=sys.stderr,
        )
        sys.exit(1)
    except OSError as error:
        print(f"[-] Could not open {LOCK_PATH}: {error}", file=sys.stderr)
        sys.exit(1)

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            pid = os.read(fd, 32).decode().strip()
        except OSError:
            pid = ""
        os.close(fd)
        owner = f" (PID {pid})" if pid else ""
        print(
            f"[-] Another InputOBT instance is already running{owner}.",
            file=sys.stderr,
        )
        sys.exit(1)

    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode())
    return fd


async def main(devices):
    print("=== STARTING INPUTOBT CORE CONTROL ===")
    listeners = None
    profiles_started = False

    try:
        # 0. Put bluetoothd into InputOBT mode (no built-in HID input plugin)
        #    before touching the adapter or the D-Bus API.
        await bluetooth.ensure_bluetoothd()

        # 1. Spin up the underlying Linux Bluetooth parameters
        await bluetooth.setup_adapter()

        # 2. Bind BOTH L2CAP listeners (PSM 17 control + PSM 19 interrupt)
        #    This must happen BEFORE profile registration, so BlueZ knows
        #    where to route incoming HID connections
        listeners = await bluetooth.setup_l2cap_listener()

        # 3. Fire up profiles AND block until both channels connect
        profiles_started = True
        await bluetooth.initialize_profiles()

        print("\n[+] Bluetooth link established!")
        print("[*] Transitioning directly to hardware tracking setup...\n")

        # 4. Hand over control to the async input event engine
        await read.start_input_engine(devices=devices)

    except KeyboardInterrupt:
        print("\n[*] Interrupted by user. Shutting down...")

    finally:
        # Clean up both L2CAP listeners if they were opened
        if listeners is not None:
            control_listener, interrupt_listener = listeners
            try:
                control_listener.close()
            except Exception:
                pass
            try:
                interrupt_listener.close()
            except Exception:
                pass

        # Only touch BlueZ if we got far enough to export objects. If the run
        # was interrupted during adapter setup, going through the D-Bus
        # cleanup can block; skip straight to restoring the stock service.
        if listeners is not None or profiles_started:
            print("[*] Cleaning up BlueZ profile registers...")
            try:
                await asyncio.wait_for(
                    bluetooth.unregister_profiles(), timeout=10
                )
            except asyncio.TimeoutError:
                print(
                    "  [main.py Warning] BlueZ cleanup timed out; "
                    "restoring Bluetooth anyway."
                )
            except Exception as error:
                print(f"  [main.py Warning] BlueZ cleanup failed: {error}")

        # Only after BlueZ is finished with us: drop the temporary daemon and
        # bring the stock Bluetooth service back.
        bluetooth.restore_bluetoothd()
        print("[+] Cleanup complete. Main pipeline terminated cleanly.")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Relay input devices over Bluetooth HID."
    )
    scan.add_scan_arguments(parser)
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    lock_fd = acquire_run_lock()

    try:
        # Resolve the input device up front so ambiguity is reported before
        # the Bluetooth adapter is touched or a device is asked to pair.
        try:
            devices = scan.resolve_from_args(args)
        except scan.DeviceSelectionError as error:
            print(f"[-] {error}", file=sys.stderr)
            sys.exit(1)

        # Treat SIGTERM like Ctrl+C so the finally-block can always restore the
        # stock Bluetooth service, even when the process is stopped by a
        # supervisor.
        def _handle_sigterm(signum, frame):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, _handle_sigterm)

        try:
            asyncio.run(main(devices))
        except KeyboardInterrupt:
            sys.exit(0)
    finally:
        os.close(lock_fd)
