# HID Report Descriptor Breakdown

The hex blob inside sdp_record.xml tells the connecting device exactly what
bytes to expect from us and how to interpret them. Every byte has a meaning.

---

## Full hex string

```
05010906a101850175019508050719e029e715002501810295017508810395057501
050819012905910295017503910395067508150026ff000507190029ff8100c00501
0902a10185020901a1000509190129031500250175019503810275059501810105010930
093109381581257f750895038106c0c0
```

---

## Report 1 — Keyboard (8 bytes)

```
0x05, 0x01,        // Usage Page (Generic Desktop Controls)
0x09, 0x06,        // Usage (Keyboard)
0xA1, 0x01,        // Collection (Application) — start of keyboard report

0x85, 0x01,        //   Report ID (1)
                   //   every keyboard report starts with byte 0xA1 0x01

// --- modifier byte (byte 0 of our 8-byte report) ---
0x75, 0x01,        //   Report Size (1 bit per field)
0x95, 0x08,        //   Report Count (8 fields = 8 bits = 1 byte)
0x05, 0x07,        //   Usage Page (Keyboard/Keypad)
0x19, 0xE0,        //   Usage Minimum (Left Control = 0xE0)
0x29, 0xE7,        //   Usage Maximum (Right Meta = 0xE7)
0x15, 0x00,        //   Logical Minimum (0 = not pressed)
0x25, 0x01,        //   Logical Maximum (1 = pressed)
0x81, 0x02,        //   Input (Data, Variable, Absolute)
                   //   → 8 x 1-bit fields, one per modifier key

// --- reserved byte (byte 1 of our 8-byte report, always 0x00) ---
0x95, 0x01,        //   Report Count (1 field)
0x75, 0x08,        //   Report Size (8 bits)
0x81, 0x03,        //   Input (Constant) — ignored by host

// --- LED output (for Num Lock / Caps Lock lights, we ignore this) ---
0x95, 0x05,        //   Report Count (5)
0x75, 0x01,        //   Report Size (1 bit each)
0x05, 0x08,        //   Usage Page (LEDs)
0x19, 0x01,        //   Usage Minimum (Num Lock)
0x29, 0x05,        //   Usage Maximum (Kana)
0x91, 0x02,        //   Output (Data, Variable, Absolute)
0x95, 0x01,        //   Report Count (1)
0x75, 0x03,        //   Report Size (3 bits padding)
0x91, 0x03,        //   Output (Constant) — padding to full byte

// --- key slots (bytes 2-7 of our 8-byte report) ---
0x95, 0x06,        //   Report Count (6 key slots)
0x75, 0x08,        //   Report Size (8 bits each)
0x15, 0x00,        //   Logical Minimum (0)
0x26, 0xFF, 0x00,  //   Logical Maximum (255)
0x05, 0x07,        //   Usage Page (Keyboard/Keypad)
0x19, 0x00,        //   Usage Minimum (0x00)
0x29, 0xFF,        //   Usage Maximum (0xFF)
0x81, 0x00,        //   Input (Data, Array) — 6 bytes, one HID scancode each

0xC0,              // End Collection
```

**Resulting keyboard report format (10 bytes total sent over socket):**
```
[0xA1] [0x01] [modifier] [0x00] [key1] [key2] [key3] [key4] [key5] [key6]
  ^      ^        ^         ^      ^                                    ^
  |      |        |         |      |                                    |
  |      |        |         |      +--- up to 6 simultaneous HID scancodes
  |      |        |         +--------- reserved byte, always 0x00
  |      |        +------------------- modifier bitmask (shift/ctrl/alt/meta)
  |      +---------------------------- report ID 1 = keyboard
  +----------------------------------- HID input report header
```

---

## Report 2 — Mouse (4 bytes)

```
0x05, 0x01,        // Usage Page (Generic Desktop Controls)
0x09, 0x02,        // Usage (Mouse)
0xA1, 0x01,        // Collection (Application) — start of mouse report

0x85, 0x02,        //   Report ID (2)
                   //   every mouse report starts with byte 0xA1 0x02

0x09, 0x01,        //   Usage (Pointer)
0xA1, 0x00,        //   Collection (Physical)

// --- button byte (byte 0 of our 4-byte report) ---
0x05, 0x09,        //     Usage Page (Button)
0x19, 0x01,        //     Usage Minimum (Button 1 = left click)
0x29, 0x03,        //     Usage Maximum (Button 3 = middle click)
0x15, 0x00,        //     Logical Minimum (0 = not pressed)
0x25, 0x01,        //     Logical Maximum (1 = pressed)
0x75, 0x01,        //     Report Size (1 bit each)
0x95, 0x03,        //     Report Count (3 buttons)
0x81, 0x02,        //     Input (Data, Variable, Absolute)
                   //     → 3 x 1-bit button fields

// --- padding to fill the byte ---
0x75, 0x05,        //     Report Size (5 bits)
0x95, 0x01,        //     Report Count (1)
0x81, 0x01,        //     Input (Constant) — 5 padding bits

// --- movement bytes (bytes 1-3 of our 4-byte report) ---
0x05, 0x01,        //     Usage Page (Generic Desktop)
0x09, 0x30,        //     Usage (X axis)
0x09, 0x31,        //     Usage (Y axis)
0x09, 0x38,        //     Usage (Wheel)
0x15, 0x81,        //     Logical Minimum (-127)
0x25, 0x7F,        //     Logical Maximum (127)
0x75, 0x08,        //     Report Size (8 bits each)
0x95, 0x03,        //     Report Count (3 axes)
0x81, 0x06,        //     Input (Data, Variable, Relative)
                   //     → 3 signed bytes: x delta, y delta, scroll delta

0xC0,              //   End Collection (Physical)
0xC0,              // End Collection (Application)
```

**Resulting mouse report format (6 bytes total sent over socket):**
```
[0xA1] [0x02] [buttons] [x] [y] [scroll]
  ^      ^        ^      ^    ^     ^
  |      |        |      |    |     +--- scroll wheel delta (-127 to 127)
  |      |        |      |    +--------- Y axis delta       (-127 to 127)
  |      |        |      +-------------- X axis delta       (-127 to 127)
  |      |        +--------------------- button bitmask (bit0=left, bit1=right, bit2=middle)
  |      +------------------------------ report ID 2 = mouse
  +------------------------------------ HID input report header
```

---

## Key point: report IDs

Because we have two reports (keyboard and mouse) the connecting device needs
to know which format to use for each packet. This is done via the report ID
prepended to every packet:

- `0xA1 0x01` = keyboard report follows
- `0xA1 0x02` = mouse report follows

This means our translate.py output bytes need to be prefixed before sending:

```python
# keyboard
socket.send(bytes([0xA1, 0x01]) + keyboard_report)

# mouse
socket.send(bytes([0xA1, 0x02]) + mouse_report)
```