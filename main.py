# main.py
# The single entry point for BLUEmouse.
# Orchestrates startup order and connects the two halves:
#   - bluetooth.py  : the output side  (Bluetooth HID peripheral)
#   - read.py       : the input side   (evdev event loop)
#
# Neither bluetooth.py nor read.py know about each other.
# main.py is the only file that knows both exist.
#
# Run with: sudo python main.py
# (root needed for raw L2CAP sockets and evdev grab)

import bluetooth
import read

# ─────────────────────────────────────────────
# PHASE 1: system setup
# ─────────────────────────────────────────────
# Run the shell commands that configure the adapter.
# These are one-time setup — done before anything tries to connect.
#
# bluetooth.setup_adapter()
#   internally runs:
#     btmgmt power on
#     btmgmt connectable on
#     btmgmt discoverable on
#     btmgmt pairable on
#     hciconfig hci0 class 0x0025C0     ← CoD: keyboard+mouse combo
#
# Returns: nothing, raises on failure

bluetooth.setup_adapter()

# ─────────────────────────────────────────────
# PHASE 2: register HID profile
# ─────────────────────────────────────────────
# Register the SDP record with BlueZ via D-Bus.
# This embeds our HID descriptor (from descriptor.py) so the target
# knows what reports to expect before it even connects.
#
# bluetooth.register_hid_profile()
#   internally:
#     imports HID_DESCRIPTOR from descriptor.py
#     builds the full SDP record structure
#     calls org.bluez.ProfileManager1.RegisterProfile() over D-Bus
#
# Must happen before any device scans for us.
# Returns: profile object (kept alive for the session)

profile = bluetooth.register_hid_profile()

# ─────────────────────────────────────────────
# PHASE 3: open sockets and wait for connection
# ─────────────────────────────────────────────
# Open L2CAP server sockets on PSM 17 (control) and PSM 19 (interrupt).
# Block here until a device connects to both.
# Then run the HID handshake on the control channel.
#
# bluetooth.wait_for_connection()
#   internally:
#     creates AF_BLUETOOTH / BTPROTO_L2CAP sockets
#     binds ctrl_sock to PSM 17, intr_sock to PSM 19
#     listen() on both
#     accept() on both  ← blocks until device connects
#     handles GET_PROTOCOL / SET_PROTOCOL handshake on ctrl_sock
#
# Returns: (ctrl_client, intr_client) — the active connection sockets

print("Waiting for device to connect...")
ctrl_client, intr_client = bluetooth.wait_for_connection()
print("Connected. Starting input forwarding.")

# ─────────────────────────────────────────────
# PHASE 4: build the send function
# ─────────────────────────────────────────────
# Wrap the interrupt socket into a simple callable.
# read.py will call this on every input event — it doesn't need to
# know what a socket is or what 0xA1 means.
#
# The Report ID prefix (0x01 or 0x02) is added here, not in read.py,
# because that's a Bluetooth concern, not an evdev concern.

def send_keyboard(report_bytes):
    # report_bytes is the 8-byte snapshot from translate.py
    intr_client.send(bytes([0xA1, 0x01]) + report_bytes)

def send_mouse(report_bytes):
    # report_bytes is the 4-byte snapshot from translate.py
    intr_client.send(bytes([0xA1, 0x02]) + report_bytes)

# ─────────────────────────────────────────────
# PHASE 5: start the input event loop
# ─────────────────────────────────────────────
# Hand read.py the two send functions and let it run.
# read.py scans devices, opens them, grabs them exclusively,
# and runs the select() loop — calling send_keyboard or send_mouse
# on every event.
#
# read.start() blocks until disconnected or interrupted.
# On return, we fall through to reconnect handling below.

try:
    read.start(
        on_keyboard=send_keyboard,
        on_mouse=send_mouse
    )

# ─────────────────────────────────────────────
# PHASE 6: disconnection handling
# ─────────────────────────────────────────────
except ConnectionError:
    # Device disconnected mid-session.
    # read.py releases .grab() on all devices before raising.
    # We close the dead client sockets and go back to waiting.
    print("Device disconnected. Waiting for reconnect...")
    ctrl_client.close()
    intr_client.close()

    # Skip Phase 1 and 2 — adapter and SDP record stay registered.
    # Go straight back to Phase 3.
    ctrl_client, intr_client = bluetooth.wait_for_connection()

    # TODO: wrap phases 3-6 in a loop for indefinite reconnect support 