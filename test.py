#!/usr/bin/env python3
from translate import (
    make_keyboard_state,
    make_mouse_state,
    translate_key,
    translate_mouse,
)

passed = 0
failed = 0

def test(name, result, expected):
    global passed, failed
    if result == expected:
        print(f"  PASS: {name}")
        passed += 1
    else:
        print(f"  FAIL: {name}")
        print(f"        expected: {expected.hex()}")
        print(f"        got:      {result.hex() if result else None}")
        failed += 1

def test_none(name, result):
    global passed, failed
    if result is None:
        print(f"  PASS: {name}")
        passed += 1
    else:
        print(f"  FAIL: {name}")
        print(f"        expected: None")
        print(f"        got:      {result.hex()}")
        failed += 1

# ─── keyboard tests ───────────────────────────────────────────

print("\n=== keyboard ===")

s = make_keyboard_state()

# single key press
test("A down",
    translate_key(s, 30, 1),
    bytes([0x00, 0x00, 0x04, 0x00, 0x00, 0x00, 0x00, 0x00]))

# key still in snapshot after press
test("A still held after B pressed",
    translate_key(s, 48, 1),  # B down
    bytes([0x00, 0x00, 0x04, 0x05, 0x00, 0x00, 0x00, 0x00]))

# release one key, other stays
test("B released, A still held",
    translate_key(s, 48, 0),  # B up
    bytes([0x00, 0x00, 0x04, 0x00, 0x00, 0x00, 0x00, 0x00]))

# release last key
test("A released, nothing held",
    translate_key(s, 30, 0),  # A up
    bytes([0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]))

# modifier only
test("left shift down",
    translate_key(s, 42, 1),
    bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]))

# modifier + key
test("shift + A",
    translate_key(s, 30, 1),
    bytes([0x02, 0x00, 0x04, 0x00, 0x00, 0x00, 0x00, 0x00]))

# release key, modifier still held
test("A released, shift still held",
    translate_key(s, 30, 0),
    bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]))

# release modifier
test("shift released, nothing held",
    translate_key(s, 42, 0),
    bytes([0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]))

# multiple modifiers
test("left ctrl down",
    translate_key(s, 29, 1),
    bytes([0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]))

test("left ctrl + left shift",
    translate_key(s, 42, 1),
    bytes([0x03, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]))

test("ctrl + shift + V (paste)",
    translate_key(s, 47, 1),
    bytes([0x03, 0x00, 0x19, 0x00, 0x00, 0x00, 0x00, 0x00]))

# clean up
translate_key(s, 29, 0)
translate_key(s, 42, 0)
translate_key(s, 47, 0)

# repeat events should return None
test_none("repeat ignored",
    translate_key(s, 30, 2))

# unknown key returns None
test_none("unknown key ignored",
    translate_key(s, 999, 1))

# ─── mouse tests ──────────────────────────────────────────────

print("\n=== mouse ===")

m = make_mouse_state()

# movement
test("move right",
    translate_mouse(m, 0, 5),
    bytes([0x00, 5, 0, 0]))

test("move left",
    translate_mouse(m, 0, -1),
    bytes([0x00, 0xFF, 0, 0]))  # -1 as signed byte

test("move down",
    translate_mouse(m, 1, 3),
    bytes([0x00, 0, 3, 0]))

test("move up",
    translate_mouse(m, 1, -3),
    bytes([0x00, 0, 0xFD, 0]))  # -3 as signed byte

# scroll
test("scroll up",
    translate_mouse(m, 8, 1),
    bytes([0x00, 0, 0, 1]))

test("scroll down",
    translate_mouse(m, 8, -1),
    bytes([0x00, 0, 0, 0xFF]))  # -1 as signed byte

# buttons
test("left button down",
    translate_mouse(m, 272, 1),
    bytes([0x01, 0, 0, 0]))

# button held while moving
test("move right with left held",
    translate_mouse(m, 0, 5),
    bytes([0x01, 5, 0, 0]))

test("right button down, left still held",
    translate_mouse(m, 273, 1),
    bytes([0x03, 0, 0, 0]))

test("left released, right still held",
    translate_mouse(m, 272, 0),
    bytes([0x02, 0, 0, 0]))

test("right released, nothing held",
    translate_mouse(m, 273, 0),
    bytes([0x00, 0, 0, 0]))

# clamp large deltas
test("clamp large x delta",
    translate_mouse(m, 0, 200),
    bytes([0x00, 127, 0, 0]))

test("clamp large negative x delta",
    translate_mouse(m, 0, -200),
    bytes([0x00, 0x81, 0, 0]))  # -127 as signed byte

# hi res scroll ignored
test_none("hi res scroll ignored",
    translate_mouse(m, 11, 120))

# unknown code ignored
test_none("unknown mouse code ignored",
    translate_mouse(m, 999, 1))

# ─── summary ──────────────────────────────────────────────────

print(f"\n{passed + failed} tests — {passed} passed, {failed} failed")