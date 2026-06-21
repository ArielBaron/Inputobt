#!/usr/bin/env bash
set -e

echo "=== BLUEmouse startup ==="

if ! systemctl is-active --quiet bluetooth; then
    echo "starting bluetooth service..."
    sudo systemctl start bluetooth
fi

echo "configuring adapter..."
bluetoothctl power on
sleep 1
bluetoothctl discoverable on
bluetoothctl pairable on
bluetoothctl agent NoInputNoOutput
bluetoothctl default-agent

# set class of device to keyboard+mouse peripheral
sudo hciconfig hci0 class 0x002540
sleep 1

echo ""
echo "=== adapter state ==="
bluetoothctl show

echo ""
echo "=== starting BLUEmouse daemon ==="
sudo python read.py