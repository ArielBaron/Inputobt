#!/usr/bin/env python3
import struct

# evdev keycode → USB/Bluetooth HID scancode
# based on USB HID Usage Tables (Usage Page 0x07)
KEY_MAP = {
    1:   0x29,  # KEY_ESC
    2:   0x1E,  # KEY_1
    3:   0x1F,  # KEY_2
    4:   0x20,  # KEY_3
    5:   0x21,  # KEY_4
    6:   0x22,  # KEY_5
    7:   0x23,  # KEY_6
    8:   0x24,  # KEY_7
    9:   0x25,  # KEY_8
    10:  0x26,  # KEY_9
    11:  0x27,  # KEY_0
    12:  0x2D,  # KEY_MINUS
    13:  0x2E,  # KEY_EQUAL
    14:  0x2A,  # KEY_BACKSPACE
    15:  0x2B,  # KEY_TAB
    16:  0x14,  # KEY_Q
    17:  0x1A,  # KEY_W
    18:  0x08,  # KEY_E
    19:  0x15,  # KEY_R
    20:  0x17,  # KEY_T
    21:  0x1C,  # KEY_Y
    22:  0x18,  # KEY_U
    23:  0x0C,  # KEY_I
    24:  0x12,  # KEY_O
    25:  0x13,  # KEY_P
    26:  0x2F,  # KEY_LEFTBRACE
    27:  0x30,  # KEY_RIGHTBRACE
    28:  0x28,  # KEY_ENTER
    30:  0x04,  # KEY_A
    31:  0x16,  # KEY_S
    32:  0x07,  # KEY_D
    33:  0x09,  # KEY_F
    34:  0x0A,  # KEY_G
    35:  0x0B,  # KEY_H
    36:  0x0D,  # KEY_J
    37:  0x0E,  # KEY_K
    38:  0x0F,  # KEY_L
    39:  0x33,  # KEY_SEMICOLON
    40:  0x34,  # KEY_APOSTROPHE
    41:  0x35,  # KEY_GRAVE
    43:  0x31,  # KEY_BACKSLASH
    44:  0x1D,  # KEY_Z
    45:  0x1B,  # KEY_X
    46:  0x06,  # KEY_C
    47:  0x19,  # KEY_V
    48:  0x05,  # KEY_B
    49:  0x11,  # KEY_N
    50:  0x10,  # KEY_M
    51:  0x36,  # KEY_COMMA
    52:  0x37,  # KEY_DOT
    53:  0x38,  # KEY_SLASH
    55:  0x55,  # KEY_KPASTERISK
    57:  0x2C,  # KEY_SPACE
    58:  0x39,  # KEY_CAPSLOCK
    59:  0x3A,  # KEY_F1
    60:  0x3B,  # KEY_F2
    61:  0x3C,  # KEY_F3
    62:  0x3D,  # KEY_F4
    63:  0x3E,  # KEY_F5
    64:  0x3F,  # KEY_F6
    65:  0x40,  # KEY_F7
    66:  0x41,  # KEY_F8
    67:  0x42,  # KEY_F9
    68:  0x43,  # KEY_F10
    87:  0x44,  # KEY_F11
    88:  0x45,  # KEY_F12
    103: 0x52,  # KEY_UP
    105: 0x50,  # KEY_LEFT
    106: 0x4F,  # KEY_RIGHT
    108: 0x51,  # KEY_DOWN
}

# evdev modifier codes → HID modifier bitmask
MODIFIER_MAP = {
    29:  0x01,  # KEY_LEFTCTRL
    42:  0x02,  # KEY_LEFTSHIFT
    56:  0x04,  # KEY_LEFTALT
    125: 0x08,  # KEY_LEFTMETA
    97:  0x10,  # KEY_RIGHTCTRL
    54:  0x20,  # KEY_RIGHTSHIFT
    100: 0x40,  # KEY_RIGHTALT
    126: 0x80,  # KEY_RIGHTMETA
}

# evdev mouse button codes → HID button bitmask
BUTTON_MAP = {
    272: 0x01,  # BTN_LEFT
    273: 0x02,  # BTN_RIGHT
    274: 0x04,  # BTN_MIDDLE
}

def make_keyboard_state():
    return {
        "modifiers":   0x00,  # bitmask of currently held modifiers
        "active_keys": set()  # set of HID scancodes currently held
    }

def make_mouse_state():
    return {
        "buttons": 0x00  # bitmask of currently held mouse buttons
    }

def translate_key(state, code, value):
    """
    Takes a keyboard event (code, value) and current keyboard state.
    Updates state to reflect what is currently held.
    Returns 8-byte HID keyboard report (current snapshot).
    Returns None if event is unrecognized or a repeat.
    """
    # ignore repeat events — target device handles its own repeat
    if value == 2:
        return None

    if code in MODIFIER_MAP:
        mask = MODIFIER_MAP[code]
        if value == 1:
            state["modifiers"] |= mask   # key down — turn bit on
        else:
            state["modifiers"] &= ~mask  # key up   — turn bit off

    elif code in KEY_MAP:
        hid_code = KEY_MAP[code]
        if value == 1:
            state["active_keys"].add(hid_code)     # key down — add to snapshot
        else:
            state["active_keys"].discard(hid_code) # key up   — remove from snapshot

    else:
        return None

    # build 8-byte snapshot of everything currently held
    # byte 0:   modifier bitmask
    # byte 1:   reserved (always 0x00)
    # bytes 2-7 up to 6 active keys, zero padded (6-key rollover)
    keys = list(state["active_keys"])[:6]
    keys += [0x00] * (6 - len(keys))

    return struct.pack("BB6B", state["modifiers"], 0x00, *keys)

def translate_mouse(state, code, value):
    """
    Takes a mouse event (code, value) and current mouse state.
    Updates state if a button changed.
    Returns 4-byte HID mouse report (current snapshot).
    Returns None if event is unrecognized or should be ignored.
    """
    x      = 0
    y      = 0
    scroll = 0

    if code in BUTTON_MAP:
        # button event — update state
        mask = BUTTON_MAP[code]
        if value == 1:
            state["buttons"] |= mask   # button down — turn bit on
        else:
            state["buttons"] &= ~mask  # button up   — turn bit off

    elif code == 0:   # REL_X
        x = max(-127, min(127, value))

    elif code == 1:   # REL_Y
        y = max(-127, min(127, value))

    elif code == 8:   # REL_WHEEL
        scroll = max(-127, min(127, value))

    elif code == 11:  # REL_WHEEL_HI_RES — ignore, we use REL_WHEEL
        return None

    else:
        return None

    # build 4-byte snapshot
    # byte 0: button bitmask (currently held)
    # byte 1: x delta (signed)
    # byte 2: y delta (signed)
    # byte 3: scroll delta (signed)
    return struct.pack("Bbbb", state["buttons"], x, y, scroll)