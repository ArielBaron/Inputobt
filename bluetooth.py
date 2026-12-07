#!/usr/bin/env python3
"""
bluetooth.py — Bluetooth Infrastructure and D-Bus Communication Layer.
Handles local radio management, auto-pairing authorization, and reliable 
dual-PSM L2CAP socket management for HID control and data channels.

It also temporarily restarts bluetoothd without BlueZ's built-in ``input``
plugin (which would otherwise own the HID PSMs) and restores the stock
Bluetooth service on exit.
"""

import asyncio
import errno
import os
import shutil
import socket
import struct
import subprocess
from pathlib import Path
from dbus_next import BusType, Variant, DBusError
from dbus_next.aio import MessageBus
from dbus_next.message import Message, MessageType
from dbus_next.service import ServiceInterface, method

HID_UUID = "00001124-0000-1000-8000-00805f9b34fb"

# The profile we register through BlueZ's ProfileManager1. This intentionally
# is NOT the HID UUID: BlueZ's built-in `input` plugin already claims 0x1124,
# and registering it again fails with "UUID already registered". BlueZ only
# needs *a* profile to publish our hand-built SDP record; the record itself
# (sdp_record.xml) advertises the real HID UUID and PSMs to the remote host.
PROFILE_UUID = "1f16e7c0-b59b-11e3-95d2-0002a5d5c51b"

PROFILE_PATH = "/inputobt/profile"
AGENT_PATH = "/inputobt/agent"
ADAPTER_PATH = "/org/bluez/hci0"

# Transient systemd unit used to run bluetoothd without BlueZ's built-in HID
# `input` plugin for the duration of a relay run. It lives only in /run; the
# stock bluetooth.service is restored on exit.
BLUETOOTHD_UNIT = "inputobt-bluetoothd"
BLUETOOTHD_CANDIDATES = (
    "/usr/lib/bluetooth/bluetoothd",
    "/usr/libexec/bluetooth/bluetoothd",
)

# How long a device may stay connected without opening the HID channels before
# the pairing watchdog tears the stale link down (seconds). Phones often pair,
# connect an audio profile, and only then try HID; give them a moment.
_HID_CONNECT_GRACE = 8.0

# HIDP transactions that can arrive on the control channel (PSM 17).
# Values match the Bluetooth HID profile and Linux's net/bluetooth/hidp/hidp.h.
HIDP_TRANS_HANDSHAKE = 0x00
HIDP_TRANS_HID_CONTROL = 0x10
HIDP_TRANS_GET_REPORT = 0x40
HIDP_TRANS_SET_REPORT = 0x50
HIDP_TRANS_GET_PROTOCOL = 0x60
HIDP_TRANS_SET_PROTOCOL = 0x70
HIDP_TRANS_GET_IDLE = 0x80
HIDP_TRANS_SET_IDLE = 0x90
HIDP_TRANS_DATA = 0xA0

HIDP_DATA_RTYPE_OTHER = 0x00
HIDP_PROTO_REPORT = 0x01

HIDP_HANDSHAKE_SUCCESS = 0x00
HIDP_HANDSHAKE_UNSUPPORTED = 0x03
HIDP_HANDSHAKE_INVALID = 0x04

# Module-level state — both sockets are populated by their respective accept loops
_interrupt_socket = None       # PSM 19 — where HID reports actually go
_control_socket = None         # PSM 17 — control channel (handshake, commands)
_l2cap_control_listener = None  # PSM 17 listening socket
_l2cap_interrupt_listener = None # PSM 19 listening socket
_connection_ready = None       # asyncio.Event that fires when BOTH channels are connected
_bus = None                    # system bus kept alive for the exported profile/agent
_pairing_watchdog_task = None  # disconnects links that never open the HID channels
_restore_bluetooth_on_exit = False  # set once InputOBT mode has been prepared


async def _system_bus():
    """Return a shared system-bus connection.

    The bus must stay alive for as long as the exported Profile1/Agent1 objects
    are needed — if it is garbage collected, BlueZ drops the profile and the
    pairing agent along with it.
    """
    global _bus
    if _bus is None:
        _bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    return _bus


def _property_value(properties, name):
    """Unwrap a D-Bus property value that may be wrapped in a Variant."""
    value = properties.get(name)
    return value.value if isinstance(value, Variant) else value


async def _adapter_address():
    """Return the local adapter's Bluetooth address (e.g. AA:BB:...)."""
    bus = await _system_bus()
    intro = await bus.introspect("org.bluez", ADAPTER_PATH)
    proxy = bus.get_proxy_object("org.bluez", ADAPTER_PATH, intro)
    properties = proxy.get_interface("org.freedesktop.DBus.Properties")
    value = await properties.call_get("org.bluez.Adapter1", "Address")
    if isinstance(value, Variant):
        value = value.value
    return str(value)


async def _managed_objects():
    """Return BlueZ's full object tree (path -> interfaces -> properties)."""
    bus = await _system_bus()
    intro = await bus.introspect("org.bluez", "/")
    proxy = bus.get_proxy_object("org.bluez", "/", intro)
    manager = proxy.get_interface("org.freedesktop.DBus.ObjectManager")
    return await manager.call_get_managed_objects()


async def _connected_device_paths():
    """List the D-Bus paths of remote devices that are currently connected."""
    objects = await _managed_objects()
    paths = []
    for path, interfaces in objects.items():
        device = interfaces.get("org.bluez.Device1")
        if device is not None and _property_value(device, "Connected"):
            paths.append(path)
    return paths


async def disconnect_remote_devices(reason=""):
    """Force every connected remote device to disconnect.

    Phones happily keep an audio/HFP link alive even when no HID channel was
    ever established. Tearing those links down is the only way to stop a stale
    connection from lingering after a failed or interrupted pairing.
    """
    try:
        paths = await _connected_device_paths()
    except Exception as error:
        print(f"[bluetooth.py Warning] Could not enumerate connected devices: {error}")
        return

    if not paths:
        return

    bus = await _system_bus()
    for path in paths:
        try:
            intro = await bus.introspect("org.bluez", path)
            proxy = bus.get_proxy_object("org.bluez", path, intro)
            device = proxy.get_interface("org.bluez.Device1")
            await device.call_disconnect()
            print(f"[bluetooth.py] Disconnected {path}{reason}.")
        except Exception as error:
            print(
                f"[bluetooth.py Warning] Could not disconnect {path}: {error}"
            )


def _run(args, timeout=20):
    """Run a command and return the completed process (no shell)."""
    return subprocess.run(
        args, capture_output=True, text=True, timeout=timeout
    )


def _systemctl(action, unit, check=False):
    """Run ``systemctl <action> <unit>``."""
    result = _run(["systemctl", action, unit])
    if check and result.returncode != 0:
        raise RuntimeError(
            f"systemctl {action} {unit} failed: "
            f"{(result.stderr or result.stdout).strip()}"
        )
    return result


def _unit_active(unit):
    """Return True if the systemd unit is currently active."""
    try:
        return _run(
            ["systemctl", "is-active", "--quiet", unit], timeout=5
        ).returncode == 0
    except Exception:
        return False


def _unit_has_input_flag(unit):
    """Return True if the unit's ExecStart disables BlueZ's input plugin."""
    try:
        result = _run(
            ["systemctl", "show", unit, "--property=ExecStart", "--value"],
            timeout=5,
        )
    except Exception:
        return False
    return result.returncode == 0 and "--noplugin=input" in result.stdout


def _bluetoothd_path():
    """Locate the bluetoothd binary installed by BlueZ."""
    for candidate in BLUETOOTHD_CANDIDATES:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise RuntimeError(
        "Could not find bluetoothd. Install the 'bluez' package first."
    )


async def _wait_for_bluez(timeout=12.0):
    """Block until the adapter is visible on the system bus again."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    last_error = None

    while loop.time() < deadline:
        try:
            objects = await _managed_objects()
            if ADAPTER_PATH in objects:
                return
        except Exception as error:
            last_error = error
        await asyncio.sleep(0.25)

    raise RuntimeError(
        f"BlueZ did not become ready within {timeout:g}s: {last_error}"
    )


async def _name_owner_pid(name):
    """PID currently owning a D-Bus name, or 0 if the name is unowned.

    These calls go to the bus daemon, never to ``org.bluez`` itself, so they
    cannot accidentally D-Bus-activate the stock bluetooth service while we
    are waiting for the temporary daemon to come up.
    """
    bus = await _system_bus()

    reply = await bus.call(
        Message(
            destination="org.freedesktop.DBus",
            path="/org/freedesktop/DBus",
            interface="org.freedesktop.DBus",
            member="GetNameOwner",
            signature="s",
            body=[name],
        )
    )
    if reply is None or reply.message_type != MessageType.METHOD_RETURN:
        return 0
    owner = reply.body[0]

    reply = await bus.call(
        Message(
            destination="org.freedesktop.DBus",
            path="/org/freedesktop/DBus",
            interface="org.freedesktop.DBus",
            member="GetConnectionUnixProcessID",
            signature="s",
            body=[owner],
        )
    )
    if reply is None or reply.message_type != MessageType.METHOD_RETURN:
        return 0
    return int(reply.body[0])


def _unit_main_pid(unit):
    """Return the main PID of a systemd unit (0 if it has none)."""
    try:
        result = _run(
            ["systemctl", "show", unit, "--property=MainPID", "--value"],
            timeout=5,
        )
        return int(result.stdout.strip())
    except Exception:
        return 0


async def _wait_for_temporary_bluez(timeout=12.0):
    """Wait until the temporary daemon (not the stock one) owns org.bluez."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    last_error = None

    while loop.time() < deadline:
        try:
            pid = _unit_main_pid(BLUETOOTHD_UNIT)
            if pid and await _name_owner_pid("org.bluez") == pid:
                await _wait_for_bluez()
                return
            if not _unit_active(BLUETOOTHD_UNIT):
                last_error = RuntimeError("the temporary bluetoothd unit exited")
                break
        except Exception as error:
            last_error = error
        await asyncio.sleep(0.2)

    raise RuntimeError(
        "the temporary bluetoothd did not take over org.bluez: "
        f"{last_error}"
    )


async def _start_inputobt_bluetoothd(bluetoothd):
    """Start a transient bluetoothd without the built-in input plugin.

    ``bluetooth.service`` declares ``BusName=org.bluez``, so a second
    ``Type=dbus`` unit cannot be created for the same name. Run bluetoothd in
    the foreground as a ``Type=simple`` unit and wait for it to acquire the
    bus name ourselves. A D-Bus request during the gap can resurrect the
    stock daemon; if that happens, stop it and try once more.
    """
    last_error = None

    for _attempt in range(2):
        _systemctl("stop", "bluetooth")
        _systemctl("stop", BLUETOOTHD_UNIT)
        _systemctl("reset-failed", BLUETOOTHD_UNIT)

        result = _run(
            [
                "systemd-run",
                "--unit", BLUETOOTHD_UNIT,
                "--service-type=simple",
                "--property=StateDirectory=bluetooth",
                "--property=StateDirectoryMode=0700",
                "--collect",
                bluetoothd, "--noplugin=input", "--nodetach",
            ]
        )
        if result.returncode != 0:
            raise RuntimeError(
                "Could not start a temporary bluetoothd: "
                f"{(result.stderr or result.stdout).strip()}"
            )

        try:
            await _wait_for_temporary_bluez()
            return
        except Exception as error:
            last_error = error

        # The stock daemon won the D-Bus-activation race. Tear everything
        # down and try once more.
        _systemctl("stop", BLUETOOTHD_UNIT)
        _systemctl("stop", "bluetooth")

    raise RuntimeError(
        f"Could not start a temporary bluetoothd: {last_error}"
    )


async def ensure_bluetoothd():
    """Make bluetoothd run without BlueZ's built-in HID ``input`` plugin.

    InputOBT listens on the HID PSMs (17/19) itself. The stock plugin also
    listens there and refuses HID connections from phones, so it has to be
    disabled while the relay runs. We do that with a transient systemd unit
    and restore the stock service on exit, instead of writing a persistent
    drop-in under /etc.
    """
    global _restore_bluetooth_on_exit

    print("[bluetooth.py] Ensuring bluetoothd runs without the HID input plugin...")

    if os.geteuid() != 0:
        raise RuntimeError(
            "InputOBT must run as root (it restarts bluetoothd and opens raw "
            "L2CAP sockets). Re-run it with sudo."
        )

    if shutil.which("systemctl") is None or shutil.which("systemd-run") is None:
        raise RuntimeError(
            "systemd is required to switch bluetoothd temporarily. Install "
            "systemd, or start bluetoothd yourself with --noplugin=input."
        )

    # Reuse a transient unit left over from a previous (possibly crashed) run.
    if _unit_active(BLUETOOTHD_UNIT):
        print("[+] Reusing the InputOBT bluetoothd from a previous run.")
        _restore_bluetooth_on_exit = True
        await _wait_for_bluez()
        return

    # Already running with the flag (e.g. an old drop-in). Reuse it, but still
    # restore the stock service on exit so a one-off manual setup does not
    # silently become permanent.
    if _unit_active("bluetooth") and _unit_has_input_flag("bluetooth"):
        print("[+] bluetooth.service already runs with --noplugin=input.")
        _restore_bluetooth_on_exit = True
        await _wait_for_bluez()
        return

    bluetoothd = _bluetoothd_path()
    print(
        "[*] Restarting Bluetooth with --noplugin=input "
        "(the stock service is restored on exit)..."
    )
    _restore_bluetooth_on_exit = True

    try:
        await _start_inputobt_bluetoothd(bluetoothd)
    except Exception:
        restore_bluetoothd()
        raise

    print("[+] Bluetooth is running without the built-in input plugin.")


def restore_bluetoothd():
    """Stop the temporary daemon and bring the stock service back."""
    global _restore_bluetooth_on_exit

    if not _restore_bluetooth_on_exit:
        return
    _restore_bluetooth_on_exit = False

    print("[*] Restoring the stock Bluetooth service...")
    try:
        if _unit_active(BLUETOOTHD_UNIT):
            _systemctl("stop", BLUETOOTHD_UNIT)
        _systemctl("start", "bluetooth", check=True)
        print("[+] Stock Bluetooth service restored.")
    except Exception as error:
        print(f"  [bluetooth.py Warning] Could not restore stock Bluetooth: {error}")
        print("  Start it manually with: sudo systemctl start bluetooth")


class HIDProfile(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.Profile1")

    @method()
    def NewConnection(self, device: 'o', fd: 'h', properties: 'a{sv}'):
        # BlueZ only calls this if it accepted the L2CAP channel itself. We bind
        # the HID PSMs directly, so normally it is never used. Log it for
        # diagnostics; the fd stays owned by BlueZ.
        print(f"[bluetooth.py] HID profile connection notification: {device}")

    @method()
    def RequestDisconnection(self, device: 'o'):
        print(f"[bluetooth.py] Remote disconnect requested for: {device}")

    @method()
    def Release(self):
        pass


class HIDAgent(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.Agent1")

    @method()
    async def RequestConfirmation(self, device: 'o', passkey: 'u'):
        print(f"\n  [Agent] Pairing request from {device} (Passkey: {passkey:06d}) -> AUTO-ACCEPTING")
        await self._mark_trusted(device)

    @method()
    async def AuthorizeService(self, device: 'o', uuid: 's'):
        # Allow every service the host asks for. Rejecting unrelated UUIDs
        # here can make some hosts abort an otherwise-fine HID pairing, and
        # this agent already auto-accepts all pairings (see README security
        # note), so filtering buys little.
        print(f"  [Agent] Service authorization requested: {uuid} -> ALLOWING")
        await self._mark_trusted(device)

    @staticmethod
    async def _mark_trusted(device_path):
        """Mark the remote device Trusted=true so reconnects and HID service
        enumeration don't fail the authorization check."""
        path = str(device_path)
        try:
            bus = await _system_bus()
            intro = await bus.introspect("org.bluez", path)
            proxy = bus.get_proxy_object("org.bluez", path, intro)
            properties = proxy.get_interface("org.freedesktop.DBus.Properties")
            await properties.call_set(
                "org.bluez.Device1", "Trusted", Variant('b', True)
            )
            print(f"  [Agent] -> {path} marked as trusted.")
        except Exception as error:
            print(f"  [Agent] -> Could not mark {path} trusted: {error}")

    # Standard BlueZ interface requirements (guaranteed safe fallbacks)
    @method()
    def RequestPinCode(self, device: 'o') -> 's': return "0000"
    @method()
    def RequestPasskey(self, device: 'o') -> 'u': return 0
    @method()
    def DisplayPinCode(self, device: 'o', pincode: 's'): pass
    @method()
    def DisplayPasskey(self, device: 'o', passkey: 'u', entered: 'y'): pass
    @method()
    async def RequestAuthorization(self, device: 'o'):
        print(f"  [Agent] Authorization request from {device} -> ALLOWING")
        await self._mark_trusted(device)
    @method()
    def Cancel(self): pass
    @method()
    def Release(self): pass


async def setup_adapter():
    """Configures local Bluetooth controller attributes to make it pairable."""
    print("[bluetooth.py] Initializing local radio attributes...")
    bus = await _system_bus()

    introspection = await bus.introspect("org.bluez", ADAPTER_PATH)
    proxy = bus.get_proxy_object("org.bluez", ADAPTER_PATH, introspection)
    properties = proxy.get_interface("org.freedesktop.DBus.Properties")

    # Force the radio on now; discoverability is enabled only after the
    # pairing agent is registered (see initialize_profiles), so a phone can
    # never see the host before there is an agent able to answer it.
    await properties.call_set("org.bluez.Adapter1", "Powered", Variant('b', True))

    # Start from a clean slate: drop any audio/HFP link left behind by an
    # earlier run so it cannot masquerade as (or hold up) this session.
    await disconnect_remote_devices(" (stale connection cleaned up at startup)")

    await _set_device_class()


async def _set_device_class():
    """Advertise the adapter as a Peripheral keyboard/mouse combo.

    BlueZ has been observed to clear the class of device when an external
    Profile1 is registered, so this is applied both before and after
    registration (see initialize_profiles).
    """
    try:
        result = subprocess.run(
            ["btmgmt", "--timeout", "1", "--index", "0", "class", "5", "192"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            print(f"  [bluetooth.py Warning] Could not enforce Peripheral Class: "
                  f"{result.stderr.strip() or result.stdout.strip()}")
    except Exception as e:
        print(f"  [bluetooth.py Warning] Could not enforce Peripheral Class: {e}")


def _bind_l2cap(psm, address):
    """Bind + listen a raw L2CAP SEQPACKET socket on the given PSM.

    The socket is bound to the adapter's own address (not BDADDR_ANY) so that
    it clearly owns the PSM. BlueZ's built-in ``input`` plugin listens on the
    same HID PSMs; if it is still loaded the bind fails here instead of
    silently losing incoming HID connections to that plugin.

    Requiring authentication and encryption at the L2CAP layer matches what
    real HID peripherals do and what Android/modern hosts expect; without it
    the host may connect and then immediately drop the link.
    """
    sock = socket.socket(
        socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP
    )
    flags = (
        socket.L2CAP_LM_AUTH
        | socket.L2CAP_LM_ENCRYPT
        | socket.L2CAP_LM_TRUSTED
    )
    try:
        sock.setsockopt(
            socket.SOL_L2CAP, socket.L2CAP_LM, struct.pack("i", flags)
        )
    except OSError as error:
        print(f"  [bluetooth.py Warning] Could not set L2CAP security: {error}")

    try:
        sock.bind((address, psm))
        sock.listen(1)
        sock.setblocking(False)
    except OSError as error:
        sock.close()
        if error.errno == errno.EADDRINUSE:
            raise RuntimeError(
                f"PSM 0x{psm:04x} is already owned by another Bluetooth "
                "profile. BlueZ's built-in `input` plugin listens on the HID "
                "control/interrupt PSMs and refuses connections from phones. "
                "InputOBT should have restarted bluetoothd with "
                "--noplugin=input; check `systemctl status "
                f"{BLUETOOTHD_UNIT}` and `journalctl -u {BLUETOOTHD_UNIT}`."
            ) from error
        raise
    return sock


async def setup_l2cap_listener():
    """
    Bind TWO L2CAP sockets — PSM 0x0011 (control) and PSM 0x0013 (interrupt).
    Both must be listening before the phone connects, otherwise the phone's
    interrupt channel connection attempt fails and tears down the entire pairing.
    
    Returns: (control_listener, interrupt_listener) tuple
    """
    global _l2cap_control_listener, _l2cap_interrupt_listener, _connection_ready
    
    _connection_ready = asyncio.Event()
    address = await _adapter_address()

    print(
        f"[bluetooth.py] Binding dual L2CAP listeners on {address} "
        "(PSM 0x0011 + 0x0013)..."
    )

    try:
        # --- PSM 17 (0x0011) — Control Channel ---
        control_sock = _bind_l2cap(0x0011, address)
        _l2cap_control_listener = control_sock
        print("[+] L2CAP control listener active on PSM 0x0011")

        # --- PSM 19 (0x0013) — Interrupt Channel ---
        try:
            interrupt_sock = _bind_l2cap(0x0013, address)
        except Exception:
            control_sock.close()
            _l2cap_control_listener = None
            raise
        _l2cap_interrupt_listener = interrupt_sock
        print("[+] L2CAP interrupt listener active on PSM 0x0013")

        # Start both accept loops in background
        asyncio.create_task(_accept_control_channel(control_sock))
        asyncio.create_task(_accept_interrupt_channel(interrupt_sock))

        return (control_sock, interrupt_sock)

    except Exception as e:
        print(f"[-] Failed to bind L2CAP listeners: {e}")
        print("    Make sure you're running with sudo and BlueZ is installed.")
        raise


async def _accept_control_channel(listener_sock):
    """
    Accept incoming L2CAP control channel (PSM 17) connections and answer the
    HIDP handshake commands hosts send before using the interrupt channel.
    """
    global _control_socket
    loop = asyncio.get_event_loop()
    
    while True:
        try:
            client_sock, addr = await loop.sock_accept(listener_sock)
            print(f"[bluetooth.py] Accepted control channel (PSM 17) from {addr}")
            client_sock.setblocking(False)
            _control_socket = client_sock
            asyncio.create_task(_control_loop(client_sock))
            _signal_ready()
            break
        except Exception as e:
            print(f"[bluetooth.py] Control channel accept error: {e}")
            await asyncio.sleep(0.1)


async def _control_loop(sock):
    """Minimal HIDP control-channel responder (SET/GET_PROTOCOL, reports)."""
    loop = asyncio.get_event_loop()
    try:
        while True:
            data = await loop.sock_recv(sock, 1024)
            if not data:
                print("[bluetooth.py] Control channel closed by host.")
                return

            transaction = data[0] & 0xF0
            if transaction == HIDP_TRANS_SET_PROTOCOL:
                # Acknowledge the protocol switch (boot vs report). We only
                # implement the report protocol, which is what the SDP record
                # advertises, but the host still expects a handshake.
                await loop.sock_sendall(sock, bytes([HIDP_HANDSHAKE_SUCCESS]))
                print("[bluetooth.py] HIDP SET_PROTOCOL acknowledged.")
            elif transaction in (HIDP_TRANS_SET_REPORT, HIDP_TRANS_SET_IDLE):
                # Output/LED reports and idle-rate changes: acknowledge so the
                # host doesn't block waiting for a reply.
                await loop.sock_sendall(sock, bytes([HIDP_HANDSHAKE_SUCCESS]))
            elif transaction == HIDP_TRANS_GET_PROTOCOL:
                # DATA reply carrying the current protocol mode.
                await loop.sock_sendall(
                    sock, bytes([HIDP_TRANS_DATA, HIDP_PROTO_REPORT])
                )
            elif transaction == HIDP_TRANS_GET_IDLE:
                # DATA reply carrying the idle rate; 0 means "never idle".
                await loop.sock_sendall(
                    sock, bytes([HIDP_TRANS_DATA | HIDP_DATA_RTYPE_OTHER, 0x00])
                )
            elif transaction == HIDP_TRANS_GET_REPORT:
                # We don't implement report queries; answer "unsupported"
                # so the host falls back to interrupt reports instead of hanging.
                await loop.sock_sendall(sock, bytes([HIDP_HANDSHAKE_UNSUPPORTED]))
                print(f"[bluetooth.py] Unsupported HIDP request 0x{data[0]:02x}.")
            elif transaction == HIDP_TRANS_HID_CONTROL:
                # HID_CONTROL transactions have no reply by design.
                pass
            else:
                print(f"[bluetooth.py] Ignoring HIDP control data: {data.hex()}")
    except asyncio.CancelledError:
        raise
    except Exception as e:
        print(f"[bluetooth.py] Control channel closed: {e}")


async def _accept_interrupt_channel(listener_sock):
    """
    Accept incoming L2CAP interrupt channel (PSM 19) connections.
    This is where actual HID input reports flow. Once this connects,
    we're ready to send keyboard/mouse events.
    """
    global _interrupt_socket, _connection_ready
    loop = asyncio.get_event_loop()
    
    while True:
        try:
            client_sock, addr = await loop.sock_accept(listener_sock)
            print(f"[bluetooth.py] Accepted interrupt channel (PSM 19) from {addr}")
            client_sock.setblocking(False)
            _interrupt_socket = client_sock
            
            # Signal that both channels are now ready
            _signal_ready()
            
            print("[bluetooth.py] Data socket pipe captured and configured as non-blocking!")
            break
        except Exception as e:
            print(f"[bluetooth.py] Interrupt channel accept error: {e}")
            await asyncio.sleep(0.1)


def _signal_ready():
    """Fire the ready event once both L2CAP channels are connected."""
    if _connection_ready and _control_socket is not None and _interrupt_socket is not None:
        _connection_ready.set()


def _hid_ready():
    return _connection_ready is not None and _connection_ready.is_set()


async def _pairing_watchdog():
    """Disconnect links that connect but never open the HID channels.

    A phone can pair, connect A2DP/HFP, and then get stuck without HID. Left
    alone that stale link survives the session. This watchdog gives each new
    link a grace period to open PSM 17/19, then forces it down so it cannot
    linger (and so the phone can retry from a clean state).
    """
    loop = asyncio.get_running_loop()
    pending_since = None

    while True:
        await asyncio.sleep(2)

        if _hid_ready():
            return

        try:
            paths = await _connected_device_paths()
        except Exception:
            continue

        if _hid_ready():
            return

        if not paths:
            pending_since = None
            continue

        if pending_since is None:
            pending_since = loop.time()
            print(
                f"\n[bluetooth.py] Device linked without HID; giving it "
                f"{_HID_CONNECT_GRACE:g}s to open the HID channels..."
            )
            continue

        if loop.time() - pending_since >= _HID_CONNECT_GRACE:
            print(
                "\n[bluetooth.py] HID channels never opened; cancelling the "
                "stale connection."
            )
            await disconnect_remote_devices(" (no HID channel)")
            pending_since = None


async def ensure_pairing():
    """
    Blocks until both L2CAP channels (control PSM 17 and interrupt PSM 19)
    have connected. The host normally opens control first and interrupt
    second, but we don't rely on that ordering.
    """
    global _connection_ready, _pairing_watchdog_task

    print("[bluetooth.py] Entering pairing enforcement mode...")
    print("[*] Open your phone's Bluetooth menu, select this machine, and complete pairing.")

    _pairing_watchdog_task = asyncio.create_task(_pairing_watchdog())
    try:
        dots = 0
        while _connection_ready is not None and not _connection_ready.is_set():
            print(f"\r[*] Waiting for phone connection handshake{'.' * (dots % 4)}    ", end="", flush=True)
            dots += 1
            await asyncio.sleep(1)
    finally:
        watchdog = _pairing_watchdog_task
        _pairing_watchdog_task = None
        if watchdog is not None:
            watchdog.cancel()
            try:
                await watchdog
            except asyncio.CancelledError:
                pass

    print("\n[+] Connection confirmed. Breaking wait lock.")


async def initialize_profiles():
    """Registers custom HID specifications and active pairing authentication with BlueZ."""
    print("[bluetooth.py] Exporting HID Profile and active Authentication Agent...")
    
    sdp_path = Path(__file__).resolve().with_name("sdp_record.xml")
    if not sdp_path.exists():
        raise FileNotFoundError(f"'{sdp_path}' is missing")

    sdp_xml = sdp_path.read_text()
    bus = await _system_bus()
    bus.export(PROFILE_PATH, HIDProfile())
    bus.export(AGENT_PATH, HIDAgent())

    intro = await bus.introspect("org.bluez", "/org/bluez")
    proxy = bus.get_proxy_object("org.bluez", "/org/bluez", intro)
    profile_manager = proxy.get_interface("org.bluez.ProfileManager1")
    agent_manager = proxy.get_interface("org.bluez.AgentManager1")

    # Register the agent BEFORE the profile. Its presence makes BlueZ use
    # MITM-protected SSP, and it must be the default agent before a phone
    # attempts to pair (otherwise the pairing request has no one to answer).
    try:
        await agent_manager.call_register_agent(AGENT_PATH, "DisplayYesNo")
    except DBusError as error:
        print(f"  [bluetooth.py] Agent re-registration ({error})...")
        try:
            await agent_manager.call_unregister_agent(AGENT_PATH)
        except DBusError:
            pass
        await agent_manager.call_register_agent(AGENT_PATH, "DisplayYesNo")

    try:
        await agent_manager.call_request_default_agent(AGENT_PATH)
    except DBusError as error:
        print(f"  [bluetooth.py Warning] Could not become the default agent: {error}")

    print("[+] Pairing agent registered (DisplayYesNo).")

    # Register the profile under PROFILE_UUID, not HID_UUID. BlueZ's built-in
    # `input` plugin already owns 0x1124; the HID UUID lives in the SDP record
    # instead, which is what the remote host actually reads.
    options = {
        "Role": Variant('s', 'server'),
        "RequireAuthentication": Variant('b', True),
        "RequireAuthorization": Variant('b', False),
        "ServiceRecord": Variant('s', sdp_xml),
    }

    try:
        await profile_manager.call_register_profile(
            PROFILE_PATH, PROFILE_UUID, options
        )
    except DBusError as error:
        print(f"  [bluetooth.py] Profile re-registration ({error})...")
        try:
            await profile_manager.call_unregister_profile(PROFILE_PATH)
        except DBusError:
            pass
        await profile_manager.call_register_profile(
            PROFILE_PATH, PROFILE_UUID, options
        )

    print("[+] Profiles exposed successfully.")
    print("[+] HID service advertised via SDP (UUID 0x1124).")

    # Registering an external profile can clear the Class of Device, so put
    # the Peripheral keyboard/mouse class back before anything can pair.
    await _set_device_class()

    # Only now make the host discoverable: the agent exists, so an incoming
    # pairing request can be answered immediately.
    adapter_intro = await bus.introspect("org.bluez", ADAPTER_PATH)
    adapter_proxy = bus.get_proxy_object("org.bluez", ADAPTER_PATH, adapter_intro)
    adapter_props = adapter_proxy.get_interface("org.freedesktop.DBus.Properties")
    await adapter_props.call_set("org.bluez.Adapter1", "Pairable", Variant('b', True))
    await adapter_props.call_set("org.bluez.Adapter1", "Discoverable", Variant('b', True))
    await adapter_props.call_set("org.bluez.Adapter1", "DiscoverableTimeout", Variant('u', 0))
    print("[+] Adapter is discoverable and pairable.")
    
    # Block progress until both L2CAP channels are connected
    await ensure_pairing()


async def unregister_profiles():
    """
    Formally unregisters the HID profile and Agent, and powers down 
    the active pairing broadcasts so the prompts completely disappear.
    """
    global _l2cap_control_listener, _l2cap_interrupt_listener
    global _control_socket, _interrupt_socket, _pairing_watchdog_task
    
    try:
        # 1. Close both L2CAP listener sockets and any accepted channels
        if _l2cap_control_listener is not None:
            try:
                _l2cap_control_listener.close()
                print("  [bluetooth.py] Control L2CAP listener socket closed.")
            except Exception:
                pass
            _l2cap_control_listener = None
        
        if _l2cap_interrupt_listener is not None:
            try:
                _l2cap_interrupt_listener.close()
                print("  [bluetooth.py] Interrupt L2CAP listener socket closed.")
            except Exception:
                pass
            _l2cap_interrupt_listener = None

        for name, sock in (("control", _control_socket), ("interrupt", _interrupt_socket)):
            if sock is not None:
                try:
                    sock.close()
                    print(f"  [bluetooth.py] {name.capitalize()} channel socket closed.")
                except Exception:
                    pass
        _control_socket = None
        _interrupt_socket = None

        # Stop the watchdog: it must not race the teardown below.
        watchdog = _pairing_watchdog_task
        _pairing_watchdog_task = None
        if watchdog is not None:
            watchdog.cancel()
            try:
                await watchdog
            except asyncio.CancelledError:
                pass

        # Aggressively cancel every remote link (audio/HFP included) so no
        # stale connection survives the relay exiting or crashing.
        await disconnect_remote_devices(" (shutdown)")

        bus = await _system_bus()

        # 2. Turn OFF the discovery beacon so your computer stops advertising
        intro_adapter = await bus.introspect("org.bluez", ADAPTER_PATH)
        proxy_adapter = bus.get_proxy_object("org.bluez", ADAPTER_PATH, intro_adapter)
        properties = proxy_adapter.get_interface("org.freedesktop.DBus.Properties")
        
        print("  [bluetooth.py] Turning off pairing visibility broadcasts...")
        try:
            await properties.call_set("org.bluez.Adapter1", "Pairable", Variant('b', False))
            await properties.call_set("org.bluez.Adapter1", "Discoverable", Variant('b', False))
        except Exception: pass

        # 3. Drop the custom agent and HID device hooks
        intro_bluez = await bus.introspect("org.bluez", "/org/bluez")
        proxy_bluez = bus.get_proxy_object("org.bluez", "/org/bluez", intro_bluez)
        profile_manager = proxy_bluez.get_interface("org.bluez.ProfileManager1")
        agent_manager = proxy_bluez.get_interface("org.bluez.AgentManager1")
        
        print("  [bluetooth.py] Dropping active profile and agent contracts...")
        try:
            await profile_manager.call_unregister_profile(PROFILE_PATH)
        except Exception: pass
        try:
            await agent_manager.call_unregister_agent(AGENT_PATH)
        except Exception: pass
        
        # Give D-Bus a minimal window to dispatch these packets out of the system buffer
        await asyncio.sleep(0.2)

    except Exception as e:
        print(f"  [bluetooth.py Warning] Cleanup error: {e}")


def send(kind, report_bytes):
    """Adds mandatory Bluetooth HID framing wrapper and pushes down the interrupt socket."""
    global _interrupt_socket
    if _interrupt_socket is None:
        return

    report_id = 0x01 if kind == "keyboard" else 0x02
    payload = bytes([0xA1, report_id]) + report_bytes
    
    try:
        # Commit the packet to the active non-blocking interrupt channel (PSM 19)
        _interrupt_socket.send(payload)
    except BlockingIOError:
        # Ring buffer full. Dropping the event silently protects loop timing.
        pass
    except OSError:
        print("\n[-] Error: Target device connection pipe has disconnected.")
        _interrupt_socket = None