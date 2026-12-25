#!/bin/bash
# Clean power-off: sudo bash install_shutdown.sh (setup_pi.sh runs it too).
#
# GPIO16 (TPS63020 EN) used to be pulled low by gpio16-poweroff.service, which was
# only ordered after gpio16-hold - the power went away while other services were
# still stopping and before the SD card was unmounted (fsck: "Dirty bit is set",
# 25.12.2026). systemd runs system-shutdown hooks last, after unmounting.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"

mkdir -p /usr/lib/systemd/system-shutdown /etc/systemd/system.conf.d
cat > /usr/lib/systemd/system-shutdown/mp3player-power-cut <<'EOF'
#!/bin/sh
# $1 = poweroff | halt | reboot | kexec. GPIO16 stays high without its hold process
# (pinctrl-bcm2835 persist_gpio_outputs=Y), so this is the only thing cutting power.
case "$1" in
    poweroff|halt)
        sync
        /usr/bin/pinctrl set 16 op dl
        # Stay here until the 5V rail is gone. Returning lets the SoC reset while the
        # caps still feed it: GPIO9 falls back to pull-down, Q1 conducts through D1
        # and latches the power on again. Also covers a still-held power button.
        sleep 60 ;;
esac
EOF
chmod 755 /usr/lib/systemd/system-shutdown/mp3player-power-cut

# The power now waits for every service - don't let a hung one hold it for 90 s.
cat > /etc/systemd/system.conf.d/mp3player.conf <<'EOF'
[Manager]
DefaultTimeoutStopSec=10s
EOF

install -m 644 "$DIR/led_service.service" /etc/systemd/system/led_service.service
# Last, so a failure above leaves the old power-off in place.
if [ -e /etc/systemd/system/gpio16-poweroff.service ]; then
    systemctl disable gpio16-poweroff.service
    rm /etc/systemd/system/gpio16-poweroff.service
fi
systemctl daemon-reexec
systemctl restart led_service.service
echo "Fertig - installiert, der Player laeuft weiter. (Die LEDs haben nur kurz neu gestartet.)"
