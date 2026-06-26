#!/usr/bin/env python3
"""
main.py — Central Execution Engine.
Orchestrates startup sequence:
  1. Configure Bluetooth adapter (power, discoverable, pairable)
  2. Bind dual L2CAP listeners (PSM 17 control + PSM 19 interrupt)
  3. Register HID profile and pairing agent with BlueZ
  4. Wait for phone pairing and connection
  5. Start input event loop, forwarding events to Bluetooth
  6. Clean up and exit

Run with: sudo ./venv/bin/python main.py
"""

import asyncio
import sys
import bluetooth
import read


async def main():
    print("=== STARTING INPUTOBT CORE CONTROL ===")
    listeners = None
    
    try:
        # 1. Spin up the underlying Linux Bluetooth parameters
        await bluetooth.setup_adapter()
        
        # 2. Bind BOTH L2CAP listeners (PSM 17 control + PSM 19 interrupt)
        #    This must happen BEFORE profile registration, so BlueZ knows
        #    where to route incoming HID connections
        listeners = await bluetooth.setup_l2cap_listener()
        
        # 3. Fire up profiles AND block until both channels connect
        await bluetooth.initialize_profiles()
        
        print("\n[+] Bluetooth link established!")
        print("[*] Transitioning directly to hardware tracking setup...\n")
        
        # 4. Hand over control to the async input event engine
        await read.start_input_engine()
        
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
        
        print("[*] Cleaning up BlueZ profile registers...")
        await bluetooth.unregister_profiles()
        print("[+] Cleanup complete. Main pipeline terminated cleanly.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)