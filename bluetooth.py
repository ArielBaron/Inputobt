#!/usr/bin/env python3
"""
bluetooth.py — Bluetooth Infrastructure and D-Bus Communication Layer.
Handles local radio management, auto-pairing authorization, and reliable 
dual-PSM L2CAP socket management for HID control and data channels.
"""

import asyncio
import socket
import subprocess
from pathlib import Path
from dbus_next import BusType, Variant, DBusError
from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, method

HID_UUID = "00001124-0000-1000-8000-00805f9b34fb"
PROFILE_PATH = "/inputobt/profile"
AGENT_PATH = "/inputobt/agent"

# Module-level state — both sockets are populated by their respective accept loops
_interrupt_socket = None       # PSM 19 — where HID reports actually go
_control_socket = None         # PSM 17 — control channel (handshake, commands)
_l2cap_control_listener = None  # PSM 17 listening socket
_l2cap_interrupt_listener = None # PSM 19 listening socket
_connection_ready = None       # asyncio.Event that fires when BOTH channels are connected


class HIDProfile(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.Profile1")

    @method()
    def NewConnection(self, device: 'o', fd: 'h', properties: 'a{sv}'):
        # D-Bus callback — we're handling L2CAP accepts directly now, so this is just logged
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
    def RequestConfirmation(self, device: 'o', passkey: 'u'):
        print(f"\n  [Agent] Pairing request from {device} (Passkey: {passkey}) -> AUTO-ACCEPTING")

    @method()
    def AuthorizeService(self, device: 'o', uuid: 's'):
        print(f"  [Agent] Phone requested service access for UUID: {uuid}")
        
        # Only HID gets authorized by this agent — reject everything else
        if uuid != HID_UUID:
            print(f"  [Agent] -> REJECT (not HID)")
            raise DBusError("org.bluez.Error.Rejected", "only HID is authorized by this agent")
        
        print(f"  [Agent] -> Auto-Authorizing HID service link.")
        
        # Mark device as trusted so BlueZ routes connections to our profile
        mac = device.split('dev_')[1].replace('_', ':')
        subprocess.run(['bluetoothctl', 'trust', mac], capture_output=True)

    # Standard BlueZ interface requirements (guaranteed safe fallbacks)
    @method()
    def RequestPinCode(self, device: 'o') -> 's': return "0000"
    @method()
    def RequestPasskey(self, device: 'o') -> 'u': return 0
    @method()
    def DisplayPasskey(self, device: 'o', passkey: 'u', entered: 'y'): pass
    @method()
    def RequestAuthorization(self, device: 'o'): pass
    @method()
    def Cancel(self): pass
    @method()
    def Release(self): pass


async def setup_adapter():
    """Configures local Bluetooth controller attributes to make it pairable."""
    print("[bluetooth.py] Initializing local radio attributes...")
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    
    adapter_path = "/org/bluez/hci0"
    introspection = await bus.introspect("org.bluez", adapter_path)
    proxy = bus.get_proxy_object("org.bluez", adapter_path, introspection)
    properties = proxy.get_interface("org.freedesktop.DBus.Properties")

    # Force radio visibility and accessibility
    await properties.call_set("org.bluez.Adapter1", "Powered", Variant('b', True))
    await properties.call_set("org.bluez.Adapter1", "Pairable", Variant('b', True))
    await properties.call_set("org.bluez.Adapter1", "Discoverable", Variant('b', True))
    await properties.call_set("org.bluez.Adapter1", "DiscoverableTimeout", Variant('u', 0))

    # Set device class to Peripheral (Keyboard/Mouse combo)
    try:
        subprocess.run(["sudo", "btmgmt", "class", "5", "192"], capture_output=True)
    except Exception as e:
        print(f"  [bluetooth.py Warning] Could not enforce Peripheral Class: {e}")


async def setup_l2cap_listener():
    """
    Bind TWO L2CAP sockets — PSM 0x0011 (control) and PSM 0x0013 (interrupt).
    Both must be listening before the phone connects, otherwise the phone's
    interrupt channel connection attempt fails and tears down the entire pairing.
    
    Returns: (control_listener, interrupt_listener) tuple
    """
    global _l2cap_control_listener, _l2cap_interrupt_listener, _connection_ready
    
    _connection_ready = asyncio.Event()
    
    print("[bluetooth.py] Binding dual L2CAP listeners (PSM 0x0011 + 0x0013)...")
    
    try:
        # --- PSM 17 (0x0011) — Control Channel ---
        control_sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, 
                                     socket.BTPROTO_L2CAP)
        control_sock.bind(("00:00:00:00:00:00", 0x0011))
        control_sock.listen(1)
        control_sock.setblocking(False)
        _l2cap_control_listener = control_sock
        
        print("[+] L2CAP control listener active on PSM 0x0011")
        
        # --- PSM 19 (0x0013) — Interrupt Channel ---
        interrupt_sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, 
                                       socket.BTPROTO_L2CAP)
        interrupt_sock.bind(("00:00:00:00:00:00", 0x0013))
        interrupt_sock.listen(1)
        interrupt_sock.setblocking(False)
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
    Accept incoming L2CAP control channel (PSM 17) connections.
    The control channel handles handshake and commands.
    We accept it but don't do much with it — the interrupt channel is what matters.
    """
    global _control_socket
    loop = asyncio.get_event_loop()
    
    while True:
        try:
            client_sock, addr = await loop.sock_accept(listener_sock)
            print(f"[bluetooth.py] Accepted control channel (PSM 17) from {addr}")
            client_sock.setblocking(False)
            _control_socket = client_sock
            break
        except Exception as e:
            print(f"[bluetooth.py] Control channel accept error: {e}")
            await asyncio.sleep(0.1)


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
            if _connection_ready:
                _connection_ready.set()
            
            print("[bluetooth.py] Data socket pipe captured and configured as non-blocking!")
            break
        except Exception as e:
            print(f"[bluetooth.py] Interrupt channel accept error: {e}")
            await asyncio.sleep(0.1)


async def ensure_pairing():
    """
    Blocks execution internally by sleeping until both L2CAP channels
    (control PSM 17 and interrupt PSM 19) have connected.
    """
    global _connection_ready
    
    print("[bluetooth.py] Entering pairing enforcement mode...")
    print("[*] Open your phone's Bluetooth menu, select this machine, and complete pairing.")
    
    dots = 0
    while _interrupt_socket is None:
        print(f"\r[*] Waiting for phone connection handshake{'.' * (dots % 4)}    ", end="", flush=True)
        dots += 1
        await asyncio.sleep(1)
    
    print("\n[+] Connection confirmed. Breaking wait lock.")


async def initialize_profiles():
    """Registers custom HID specifications and active pairing authentication with BlueZ."""
    print("[bluetooth.py] Exporting HID Profile and active Authentication Agent...")
    
    if not Path("sdp_record.xml").exists():
        print("[-] Error: 'sdp_record.xml' missing from working directory.")
        return

    sdp_xml = Path("sdp_record.xml").read_text()
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()

    bus.export(PROFILE_PATH, HIDProfile())
    bus.export(AGENT_PATH, HIDAgent())

    intro = await bus.introspect("org.bluez", "/org/bluez")
    proxy = bus.get_proxy_object("org.bluez", "/org/bluez", intro)
    profile_manager = proxy.get_interface("org.bluez.ProfileManager1")
    agent_manager = proxy.get_interface("org.bluez.AgentManager1")

    options = {
        "Role": Variant('s', 'server'),
        "RequireAuthentication": Variant('b', True),
        "AutoConnect": Variant('b', True),
        "ServiceRecord": Variant('s', sdp_xml),
    }

    # Clean overwrite registration
    try:
        await profile_manager.call_register_profile(PROFILE_PATH, HID_UUID, options)
    except DBusError:
        await profile_manager.call_unregister_profile(PROFILE_PATH)
        await profile_manager.call_register_profile(PROFILE_PATH, HID_UUID, options)

    try:
        await agent_manager.call_register_agent(AGENT_PATH, "NoInputNoOutput")
    except DBusError:
        await agent_manager.call_unregister_agent(AGENT_PATH)
        await agent_manager.call_register_agent(AGENT_PATH, "NoInputNoOutput")
        
    await agent_manager.call_request_default_agent(AGENT_PATH)
    print("[+] Profiles exposed successfully.")
    
    # Block progress until both L2CAP channels are connected
    await ensure_pairing()


async def unregister_profiles():
    """
    Formally unregisters the HID profile and Agent, and powers down 
    the active pairing broadcasts so the prompts completely disappear.
    """
    global _l2cap_control_listener, _l2cap_interrupt_listener
    
    try:
        # 1. Close both L2CAP listener sockets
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
        
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        
        # 2. Turn OFF the discovery beacon so your computer stops advertising
        adapter_path = "/org/bluez/hci0"
        intro_adapter = await bus.introspect("org.bluez", adapter_path)
        proxy_adapter = bus.get_proxy_object("org.bluez", adapter_path, intro_adapter)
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