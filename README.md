# TingyWatch

A Raspberry Pi Zero 2 W handheld / watch prototype — the hardware precursor to [Sonde](https://github.com/sofialobynicheva/sonde). Runs a custom Python UI on a 2-inch ST7789 SPI display driven by a 5-way joystick, with off-grid Meshtastic LoRa messaging, offline Wikipedia search, iPhone Bluetooth media controls, Wi-Fi management, and battery monitoring.

## Features

- **Custom display UI (`watch.py`, `ui.py`, `display.py`):** Renders directly to a 320×240 ST7789 screen over SPI0.
- **Off-grid LoRa (`lora-tingywatch.yaml`, `heltec_send.py`, `radio_test.py`):** RFM95W radio on SPI1 running through `meshtasticd`.
- **Offline knowledge (`wiki.py`, `wiki_packs.sh`, `texmath.py`):** Searches local Kiwix `.zim` Wikipedia packs and renders math text on-device.
- **Connectivity (`bt.py`, `wifi.py`, `polkit/`):** iPhone Bluetooth pairing & AMS media controls, plus on-device NetworkManager Wi-Fi scanning/switching without running the UI as root.
- **Power & sensors (`sensors_test.py`):** MAX17048 fuel gauge with low-battery safe shutdown, BME280, LSM303AGR compass, and PA1010D GPS.
- **Mac notifications (`mac/`):** Receives Claude Code hook alerts over `ntfy.sh`.

## Setup

Full SD-card rebuild instructions, Pi header pinout, `meshtasticd` configuration, and troubleshooting notes are in [SETUP.md](SETUP.md).
