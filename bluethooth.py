# bluetooth.py
# Output side — Bluetooth HID peripheral.
# Owns everything about D-Bus, SDP, sockets, and HID report framing.
# The socket never leaves this file — not even as a pass-through.

import socket
import asyncio
# from dbus_next.aio import MessageBus
# from dbus_next.service import ServiceInterface, method

HID_UUID = "00001124-0000-1000-8000-00805f9b34fb"

_socket = None  # private to this file — set once a device connects

def setup_adapter():
    # one-time radio setup, run once at startup
    # internally:
    #   btmgmt power on / connectable on / discoverable on / pairable on
    #   bluetoothctl agent NoInputNoOutput / default-agent
    #   hciconfig hci0 class 0x002540   <- CoD: keyboard+mouse
    ...

# ─── required scaffolding ──────────────────────────────────
# dbus-next forces a class here — the ONLY class in the project.
# It does nothing but trigger a plain function the instant it fires.
#
# class _HIDProfile(ServiceInterface):
#     def __init__(self, on_connect):
#         super().__init__("org.bluez.Profile1")
#         self._on_connect = on_connect
#
#     @method()
#     def NewConnection(self, path: 'o', fd: 'h', properties: 'a{sv}'):
#         # fires once per channel (ctrl PSM 17, then intr PSM 19)
#         self._on_connect(fd, properties)   # immediately hands off

def _load_sdp_record():
    # reads sdp_record.xml, returns it as a string for RegisterProfile()
    ...

def wait_for_connection():
    """
    Registers the HID profile, blocks until the interrupt channel
    (PSM 19) connects, stores the socket internally.
    Returns nothing — nothing outside this file needs the socket itself.
    """
    global _socket

    async def _wait():
        # bus = await MessageBus().connect()
        # sdp_xml = _load_sdp_record()
        # profile = _HIDProfile(on_connect=...)
        # export profile on bus, call ProfileManager1.RegisterProfile(...)
        # await asyncio.Event() set inside on_connect
        # discard ctrl socket, keep wrapped intr socket
        ...
        return wrapped_socket

    _socket = asyncio.run(_wait())

def send(kind, report_bytes):
    """
    kind: "keyboard" or "mouse"
    report_bytes: raw output from translate.py (8 or 4 bytes)

    Adds the HID header (0xA1 + report ID) and sends.
    Raises ConnectionError on a dead socket — caller decides what to do.
    """
    global _socket
    report_id = 0x01 if kind == "keyboard" else 0x02
    try:
        _socket.send(bytes([0xA1, report_id]) + report_bytes)
    except OSError:
        raise ConnectionError("device disconnected")