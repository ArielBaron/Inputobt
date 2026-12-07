#!/usr/bin/env bash
#
# install.sh — set up InputOBT on Arch Linux.
#
# Installs the BlueZ system packages, creates a local venv, installs the Python
# dependencies into that venv, and enables the Bluetooth service. Re-runnable:
# an existing venv is reused.

set -euo pipefail

cd "$(dirname "$0")"

if ! command -v pacman >/dev/null 2>&1; then
    echo "[-] This installer targets Arch Linux (pacman not found)." >&2
    echo "    Install bluez, bluez-utils and python manually, then run:" >&2
    echo "    python -m venv venv && ./venv/bin/pip install -r requirements.txt" >&2
    exit 1
fi

if [ "$EUID" -eq 0 ]; then
    SUDO=""
else
    SUDO="sudo"
fi

echo "[*] Installing system packages..."
$SUDO pacman -S --needed --noconfirm bluez bluez-utils python

echo "[*] Preparing Python virtual environment..."
if [ ! -d venv ]; then
    python -m venv venv
fi
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt

echo "[*] Removing any Bluetooth override left by an earlier InputOBT version..."
DROPIN=/etc/systemd/system/bluetooth.service.d/inputobt.conf
removed=0
if [ -e "$DROPIN" ]; then
    $SUDO rm -f "$DROPIN"
    $SUDO rmdir --ignore-fail-on-non-empty \
        /etc/systemd/system/bluetooth.service.d 2>/dev/null || true
    $SUDO systemctl daemon-reload
    removed=1
fi

# Clear a temporary daemon left behind by an interrupted InputOBT run so the
# stock service can take the Bluetooth bus name back.
if $SUDO systemctl is-active --quiet inputobt-bluetoothd; then
    $SUDO systemctl stop inputobt-bluetoothd
    removed=1
fi

$SUDO systemctl enable bluetooth
if [ "$removed" -eq 1 ] || ! $SUDO systemctl is-active --quiet bluetooth; then
    $SUDO systemctl restart bluetooth
    echo "[+] Stock Bluetooth service restored."
fi

cat <<'EOF'

[+] Install complete.

InputOBT manages the Bluetooth daemon itself. When you start main.py it
temporarily restarts bluetoothd with --noplugin=input (BlueZ's built-in input
plugin would otherwise own HID PSMs 17/19 and refuse the phone), and on exit
it restores the stock Bluetooth service. Nothing under /etc is changed, so
this machine can still use Bluetooth keyboards/mice when the relay is not
running.

Run the relay with:
    sudo ./venv/bin/python main.py

Test device detection without Bluetooth:
    sudo ./venv/bin/python read.py --external
    ./venv/bin/python scan.py --choose
EOF
