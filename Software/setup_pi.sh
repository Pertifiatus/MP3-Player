#!/bin/bash
# One-time provisioning script for a freshly flashed Raspberry Pi OS card.
# Run on the Pi itself (not cross-compiled/executed remotely) - needs sudo,
# so run it interactively: bash setup_pi.sh
set -e

# Resolve paths relative to this script's own location, not the caller's CWD -
# so it works whether invoked as ./setup_pi.sh, bash Software/setup_pi.sh, or
# via an absolute path.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# --- system packages ---
sudo apt update

# Add a temporary raw swapfile before the big install below - this CM4 only
# has ~905MB RAM (confirmed via `free -h`) and Raspberry Pi OS's default
# zram swap competes with that same physical RAM pool instead of adding
# real headroom. Installing nodejs/bluez/pipewire/wireplumber/ffmpeg in one
# go OOM-killed apt without this. Uses plain fallocate/mkswap/swapon
# (util-linux, always present) instead of a swap-manager package - works
# the same regardless of whether the OS ships dphys-swapfile or zram-only.
SETUP_SWAPFILE=/var/tmp/setup-swap
sudo swapoff "$SETUP_SWAPFILE" 2>/dev/null || true
sudo fallocate -l 1G "$SETUP_SWAPFILE"
sudo chmod 600 "$SETUP_SWAPFILE"
sudo mkswap "$SETUP_SWAPFILE" > /dev/null
sudo swapon "$SETUP_SWAPFILE"

# (JS runtime for yt-dlp: deno via pip below, not apt's nodejs - too old.)
# mpv: player.py's actual playback backend (see its own docstring) - without
# it AudioPlayer can't even spawn, so nothing plays at all, BT or jack.
# pipewire/pipewire-audio/wireplumber/libspa-0.2-bluetooth: player.py forces
# mpv's --ao=pipewire (confirmed live the only backend that actually reaches a
# Bluetooth A2DP sink here - plain ALSA has no route to one, no hardware
# sound card exists). libspa-0.2-bluetooth is the actual piece that lets
# PipeWire/WirePlumber register the A2DP profile with BlueZ - without it,
# bluetoothctl never advertises an Audio Sink/Source UUID at all.
# Split into smaller installs (not one big list) - keeps peak concurrent
# dpkg postinst/trigger memory pressure down, same end result.
sudo apt install -y python3-pip python3-pil python3-numpy i2c-tools rfkill
sudo apt install -y ffmpeg mpv
sudo apt install -y bluez bluez-firmware
sudo apt install -y pipewire pipewire-audio wireplumber libspa-0.2-bluetooth

# --- i2c-dev module ---
sudo modprobe i2c-dev
echo "i2c-dev" | sudo tee /etc/modules-load.d/i2c-dev.conf
# whole 240x240 display frame (115200 B) in one SPI transfer, see mp3player.service
echo "options spidev bufsiz=131072" | sudo tee /etc/modprobe.d/spidev.conf
# spidev is loaded from the initramfs (auto_initramfs=1), which has its own copy
# of modprobe.d - without a rebuild the option is ignored and main.py crashes
# with "Message too long" (14.12.2026)
sudo update-initramfs -u
# SPI clock follows the core clock; keep it at 500 MHz so display frames don't
# slow from ~46 to ~85 ms when ondemand idles the core (see sdcard-boot-config.txt).
# Takes effect after the next reboot.
grep -q '^core_freq_min=' /boot/firmware/config.txt \
  || echo "core_freq_min=500" | sudo tee -a /boot/firmware/config.txt

# --- python packages ---
pip3 install --break-system-packages \
  luma.lcd luma.oled \
  adafruit-circuitpython-gc9a01a adafruit-blinka adafruit-blinka-displayio \
  adafruit-circuitpython-neopixel rpi_ws281x smbus2

# yt-dlp specifically: --upgrade, and separate from the install above - piwheels
# (the ARM wheel cache pip resolves against here) lags PyPI's source releases,
# observed live installing a 17-month-old yt-dlp that silently extracted 0
# videos from every playlist (YouTube changed its playlist page's internal
# format; old yt-dlp warns "Unsupported lockup view model content type" and
# just returns nothing instead of erroring). --upgrade forces pip to check for
# and take a newer release instead of treating an already-satisfied old one as
# done.
# [default] pulls in yt-dlp-ejs (the JS challenge solver scripts), deno is the
# JS runtime that runs them - apt's nodejs (20.19) is too old, yt-dlp reports
# it as "unsupported" and ~40% of downloads then fail. deno lands in
# ~/.local/bin, sync_youtube.py's DENO_PATH points there.
pip3 install --break-system-packages --upgrade "yt-dlp[default]" deno

# Remove the temporary swapfile only now - the pip installs above (deno alone
# is a 41MB wheel) OOM-froze the Pi mid-install when swap was already gone.
sudo swapoff "$SETUP_SWAPFILE"
sudo rm -f "$SETUP_SWAPFILE"

# --- GPIO16 soft-power-hold ---
sudo tee /etc/systemd/system/gpio16-hold.service > /dev/null <<'EOF'
[Unit]
Description=Hold GPIO16 high while running (TPS63020 EN latch)
DefaultDependencies=no
After=local-fs.target
Before=basic.target shutdown.target
Conflicts=shutdown.target

[Service]
ExecStart=/usr/bin/gpioset -C gpio16-hold -c gpiochip0 16=1
Restart=no

[Install]
WantedBy=sysinit.target
EOF

sudo tee /etc/systemd/system/gpio16-poweroff.service > /dev/null <<'EOF'
[Unit]
Description=Drive GPIO16 low to cut power (TPS63020 EN release) on poweroff/halt
DefaultDependencies=no
After=gpio16-hold.service
Before=poweroff.target halt.target

[Service]
Type=oneshot
ExecStart=/usr/bin/gpioset -c gpiochip0 16=0

[Install]
WantedBy=poweroff.target halt.target
EOF

sudo tee /etc/systemd/system/gpio9-pullup.service > /dev/null <<'EOF'
[Unit]
Description=Switch GPIO9 (power button node) to internal pull-up after GPIO16 hold is active
After=gpio16-hold.service
Requires=gpio16-hold.service

[Service]
Type=oneshot
ExecStart=/usr/bin/pinctrl set 9 ip pu
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF

# --- Bluetooth soft-rfkill unblock (hci0 comes up soft-blocked on this board
# by default - confirmed via /sys/class/rfkill/rfkill0/soft=1, hard=0 - not a
# hardware switch, just needs clearing once per boot). See connectivity.py's
# module docstring, which already assumed this service's existence. ---
sudo tee /etc/systemd/system/bluetooth-unblock.service > /dev/null <<'EOF'
[Unit]
Description=Clear the Bluetooth radio's soft rfkill block at boot
Before=bluetooth.service

[Service]
Type=oneshot
ExecStart=/usr/sbin/rfkill unblock bluetooth
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF

# --- BlueZ: classic-only (BR/EDR) controller mode, for AirPods reconnect ---
# AirPods are dual-mode; in BlueZ's default "dual" mode they tend to bond over
# LE only, so no classic link key gets stored ("Paired" flips back to "no" on
# disconnect) and every reconnect needs a fresh pair - A2DP is BR/EDR-only.
# bredr forces a classic bond. Costs BLE, which nothing in this project uses.
# JustWorksRepairing=always: accept a re-pair silently if the headset ever
# drops its own key. Takes effect on bluetooth.service restart; devices
# paired before this change must be removed + paired once more.
# AlwaysPairable=true: bluetoothd otherwise starts with Pairable/bondable OFF,
# and a pair done then stores no link key at all ("Paired: no" right after
# pairing, confirmed live 14.12.2026) - the actual cause of AirPods needing a
# fresh pair every time. With it on, the bond persists across reboots.
for kv in "ControllerMode = bredr" "JustWorksRepairing = always" "AlwaysPairable = true"; do
    key="${kv%% *}"
    if grep -qE "^#?\s*$key\s*=" /etc/bluetooth/main.conf; then
        sudo sed -i -E "s|^#?\s*$key\s*=.*|$kv|" /etc/bluetooth/main.conf
    else
        sudo sed -i "/^\[General\]/a $kv" /etc/bluetooth/main.conf
    fi
done
sudo systemctl restart bluetooth

sudo cp "$SCRIPT_DIR/mp3player.service" /etc/systemd/system/
sudo cp "$SCRIPT_DIR/charge_control.service" /etc/systemd/system/
sudo cp "$SCRIPT_DIR/led_service.service" /etc/systemd/system/

sudo systemctl daemon-reload
sudo systemctl enable --now gpio16-hold.service
sudo systemctl enable gpio16-poweroff.service
sudo systemctl enable --now gpio9-pullup.service
sudo systemctl enable --now bluetooth-unblock.service
sudo systemctl enable mp3player.service
sudo systemctl enable charge_control.service
sudo systemctl enable led_service.service

# --- PipeWire/WirePlumber Bluetooth audio (user services, see connectivity.py's
# setup notes and player.py's --ao=pipewire) ---
# enable-linger: mp3player.service itself runs as a plain system unit (no
# login session), so without this, PipeWire/WirePlumber's *user* services
# would never start at boot - only while pkenner is actually logged in.
sudo loginctl enable-linger pkenner
#
# WirePlumber's default "main" profile gates its Bluetooth monitor on a
# logind "seat active" state (see wireplumber.lua bluez.lua's
# startStopMonitor()) that a headless SSH-only device never reaches - it
# gets stuck at "online", so the bluez5 SPA monitor (and therefore A2DP
# registration with BlueZ) silently never starts, confirmed live via
# WIREPLUMBER_DEBUG=4 (bluetoothctl never gets an Audio Sink/Source UUID).
# WirePlumber ships a ready-made "main-embedded" profile for exactly this
# (systemwide/headless, no logind seat-gating, no runtime-state persistence)
# - it just needs to actually be selected, which is a -p CLI flag, not an
# env var (WIREPLUMBER_PROFILE does nothing on 0.5.x - confirmed live).
mkdir -p ~/.config/systemd/user/wireplumber.service.d
cat > ~/.config/systemd/user/wireplumber.service.d/override.conf <<'EOF'
[Service]
ExecStart=
ExecStart=/usr/bin/wireplumber -p main-embedded
EOF
systemctl --user daemon-reload
systemctl --user enable --now pipewire pipewire-pulse wireplumber

# --- NOPASSWD sudoers rule for the power-button shutdown path only ---
echo 'pkenner ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff' | sudo tee /etc/sudoers.d/mp3player-poweroff > /dev/null
sudo chmod 440 /etc/sudoers.d/mp3player-poweroff

# --- NOPASSWD sudoers rule for exactly the nmcli calls in connectivity.py
# (WiFi radio on/off, rescan, connect, connection up/down/delete) ---
sudo tee /etc/sudoers.d/mp3player-nmcli > /dev/null <<'EOF'
pkenner ALL=(root) NOPASSWD: /usr/bin/nmcli radio wifi on, /usr/bin/nmcli radio wifi off, /usr/bin/nmcli dev wifi rescan, /usr/bin/nmcli dev wifi connect *, /usr/bin/nmcli connection up *, /usr/bin/nmcli connection down *, /usr/bin/nmcli connection delete *
EOF
sudo chmod 440 /etc/sudoers.d/mp3player-nmcli
sudo visudo -c

# --- boot speed: cloud-init and NetworkManager-wait-online cost ~8.5s
# combined (measured via systemd-analyze blame) and serve no purpose once the
# device's network-config/user-data are applied - cloud-init's own config
# doesn't change again after the first boot, and mp3player.service doesn't
# need confirmed network connectivity to start (it has no such dependency).
sudo systemctl disable cloud-init-local.service cloud-init-main.service cloud-init-network.service cloud-config.service cloud-final.service
sudo systemctl disable NetworkManager-wait-online.service
sudo touch /etc/cloud/cloud-init.disabled

echo "--- done ---"
