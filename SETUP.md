# TingyWatch — rebuild from a blank SD card

## 1. Flash
Raspberry Pi Imager → Raspberry Pi OS Lite (64-bit, Debian 13).
Hostname `tingywatch`, user `sofialoby`, enable SSH, WiFi country US.

## 2. Packages
```
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y git i2c-tools nmap python3-venv python3-pip python3-spidev python3-gpiozero python3-picamera2 python3-numpy python3-pil python3-meshtastic
sudo apt install -y fonts-inter fonts-dejavu-core   # UI font + fallback for math symbols
```

## 3. Interfaces
`sudo raspi-config` → Interface Options: SPI on, I2C on,
Serial port: login shell NO, serial hardware YES.

## 4. /boot/firmware/config.txt (add at the end)
```
dtoverlay=spi1-1cs
dtoverlay=miniuart-bt
core_freq=400
core_freq_min=400
```
Make sure `dtoverlay=vc4-kms-v3d` is still there. `miniuart-bt` keeps the good UART
(`/dev/ttyAMA0`) for the GPS and gives Bluetooth the mini UART, whose speed comes from the
core clock, so the clock is locked (400 MHz also keeps the display's SPI at exactly 40 MHz).
Bluetooth is set up in step 14. (Before Dec 17 this was `dtoverlay=disable-bt`.)

## 5. Free the serial port for the GPS (/dev/ttyAMA0, pins 8/10)
```
sudo cp /boot/firmware/cmdline.txt /boot/firmware/cmdline.txt.bak
sudo sed -i -E 's/console=(serial0|ttyAMA0)[^ ]* ?//' /boot/firmware/cmdline.txt
sudo systemctl mask serial-getty@ttyAMA0.service
echo 'KERNEL=="ttyAMA0", GROUP="dialout", MODE="0660"' | sudo tee /etc/udev/rules.d/99-tingywatch-serial.rules
sudo reboot
```
Check: `cat /proc/consoles` → only tty1. `ls -l /dev/ttyAMA0` → root dialout.

## 6. Repo + Python
Make an SSH key (`ssh-keygen -t ed25519`), add `~/.ssh/id_ed25519.pub` to GitHub, then:
```
git clone git@github.com:sofialobynicheva/tingywatch.git && cd tingywatch
python3 -m venv --system-site-packages venv
venv/bin/pip install adafruit-blinka adafruit-circuitpython-bme280 adafruit-circuitpython-lsm303-accel adafruit-circuitpython-lis2mdl adafruit-circuitpython-gps adafruit-circuitpython-max1704x
```

## 7. meshtasticd
```
echo 'deb http://download.opensuse.org/repositories/network:/Meshtastic:/beta/Debian_13/ /' | sudo tee /etc/apt/sources.list.d/network:Meshtastic:beta.list
curl -fsSL https://download.opensuse.org/repositories/network:Meshtastic:beta/Debian_13/Release.key | gpg --dearmor | sudo tee /etc/apt/trusted.gpg.d/network_Meshtastic_beta.gpg > /dev/null
sudo apt update && sudo apt install -y meshtasticd
sudo cp ~/tingywatch/lora-tingywatch.yaml /etc/meshtasticd/config.d/
sudo systemctl enable meshtasticd && sudo systemctl reset-failed meshtasticd; sudo systemctl restart meshtasticd
python3 -m meshtastic --host localhost --set lora.region US
python3 -m meshtastic --host localhost --set-owner "TingyWatch" --set-owner-short "TW"
python3 -m meshtastic --host localhost --set position.gps_mode ENABLED
```
Private channel: the URL is a secret and is NOT in this repo.
Get it from your saved copy, or from Heltec A:
`python3 -m meshtastic --host <heltec-ip> --info | grep "Primary channel URL"`
then `python3 -m meshtastic --host localhost --seturl "<url>"`.
Node ID stays !9eaeebf5 (it comes from the WiFi chip's MAC).

## 8. Wiring (Pi header pin numbers)
- Display (SPI0): VCC 1, GND 6, DIN 19, CLK 23, CS 24, DC 22, RST 13, BL 33
- Joystick: COM 30, UP 29, DWN 31, LFT 32, RHT 37, MID 18
- RFM95W radio (SPI1): VIN 4 (5V), GND 20, SCK 40, MISO 35, MOSI 38, CS 11, RST 15, G0 16. 78 mm wire on ANT.
- I2C chain: BME280 VIN 17, GND 9, SDI 3, SCK 5 → STEMMA → LSM303AGR → PA1010D GPS
- GPS serial: TXO → 10, RXI → 8

## 9. Health checks
- `ls /dev/spidev*` → spidev0.0 and spidev1.0
- `venv/bin/python radio_test.py` → RegVersion 0x12
- `i2cdetect -y 1` → 10, 19, 1e, 36, 77 (36 = fuel gauge, only there with the battery connected)
- `i2cget -y 1 0x77 0xD0` → 0x60
- `sudo journalctl -u meshtasticd -b | grep -i -E "rf95|gps"` → RF95 init success, no "No GNSS Module"

## Problems we hit
- `start-limit-hit` → `sudo systemctl reset-failed meshtasticd`
- "Blank MAC Address" → `General: MACAddressSource: wlan0` (already in the yaml)
- "caught missed RX_DONE", nothing transmitted → G0 wire (pin 16)
- `Input/output error` on every command → SD card not fully seated
- Serial "Permission denied" / "No GNSS Module" → login console on ttyAMA0 (step 5)

## 10. Passwordless sudo, limited to exactly what the app needs
`/etc/sudoers.d/tingywatch-shutdown` lets the app run `/usr/sbin/shutdown` (MID held 3 s, or low battery).
`/etc/sudoers.d/tingywatch-service` lets the Mac's `deploy.sh` restart the app:
```
sofialoby ALL=(root) NOPASSWD: /usr/bin/systemctl restart tingywatch, /usr/bin/systemctl stop tingywatch, /usr/bin/systemctl start tingywatch
```
Install with `sudo visudo -f /etc/sudoers.d/tingywatch-service` (visudo checks the syntax,
so a typo can't lock you out of sudo).

## 11. Notifications from the Mac (ntfy.sh)
The watch listens on a secret ntfy topic stored in `~/tingywatch/data/ntfy_topic` (chmod 600, gitignored).
It must contain the same topic as `~/.tingy_topic` on the Mac. To copy it over from the Mac:
`ssh sofialoby@tingywatch.local 'umask 077; cat > ~/tingywatch/data/ntfy_topic' < ~/.tingy_topic`
Mac side: `mac/tingy_notify.py` is registered as a Claude Code `Stop` hook and a `Notification`
hook (matcher `permission_prompt`) in `~/.claude/settings.json`, and `tingy "msg"` in `~/.zshrc` calls it.

## 12. Offline library (wiki packs)
```
sudo apt install -y wamerican        # word list for "did you mean"
venv/bin/pip install libzim          # 3.x, bundles libzim 9.8
mkdir -p ~/wiki
nohup sh ~/tingywatch/wiki_packs.sh > ~/wiki/packs.log 2>&1 &   # on wall power; ~24 GB, a few hours
tail -f ~/wiki/packs.log
```
- `wiki_packs.sh` lists the packs (Kiwix ZIM files), downloads each as `.zim.part` with
  `wget -c` (resumes), and renames it to `.zim` only after its SHA-256 matches Kiwix's.
  Packs Kiwix replaced with newer versions: change the dates in the list
  (see https://download.kiwix.org/zim/).
- The app's `wiki.py` worker opens every `~/wiki/*.zim` when it starts. Restart the app after
  adding packs: `sudo systemctl restart tingywatch`.

## 13. WiFi from the watch (Settings app)
The app stays a normal user. A polkit rule lets `sofialoby` do exactly three NetworkManager
actions: scan (`wifi.scan`), connect/disconnect (`network-control`) and add/forget saved networks
(`settings.modify.system`).
```
sudo cp ~/tingywatch/polkit/50-tingywatch-wifi.rules /etc/polkit-1/rules.d/
sudo chmod 644 /etc/polkit-1/rules.d/50-tingywatch-wifi.rules
nmcli general permissions | grep -E "wifi.scan|network-control|modify.system"   # all three: yes
```
polkit reloads rules by itself. Passwords for new networks go to NetworkManager over D-Bus
(not on a command line) and are stored root-only in `/etc/NetworkManager/system-connections/`.
The Pi Zero 2 W only sees 2.4 GHz networks (iPhone hotspot: Maximize Compatibility).

## 14. Bluetooth: iPhone music controls (Apple Media Service)
Needs step 4's `miniuart-bt` + `core_freq_min=400`. Then:
```
sudo apt install -y pi-bluetooth        # Raspberry Pi's helper that brings up the BT chip
sudo reboot
bluetoothctl show | grep -E "Powered|Roles"   # Powered: yes, roles central + peripheral
vcgencmd measure_clock core                    # 400000000, also when idle
```
No permission rule needed: BlueZ's D-Bus policy (`/usr/share/dbus-1/system.d/bluetooth.conf`)
lets normal users talk to it. `bt.py` (in the app) advertises as TingyWatch, pairs only in
pair mode with numeric comparison, and subscribes to the phone's AMS. Pair from the watch:
Settings > Bluetooth > Pair a phone, then iPhone Settings > Bluetooth > TingyWatch (under
Other Devices); check the 6-digit codes match, tap Pair on the phone and MID on the watch.
Pairing keys are kept by BlueZ in `/var/lib/bluetooth/` (root only).
Rollback: `sudo cp /boot/firmware/config.txt.before-bt /boot/firmware/config.txt && sudo reboot`.
