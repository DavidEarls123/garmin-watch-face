#!/usr/bin/env bash
# Overhead Radar – one-time setup on a Raspberry Pi (Raspberry Pi OS Bookworm, desktop).
#
#   sudo ./tools/setup-pi.sh                         # online data only (adsb.lol)
#   sudo ./tools/setup-pi.sh --with-receiver         # + RTL-SDR dongle (V3 or similar) and readsb
#   sudo ./tools/setup-pi.sh --with-receiver --rtlsdr-v4   # RTL-SDR Blog V4: also installs its driver
#   sudo ./tools/setup-pi.sh --with-receiver --lat 53.2707 --lon -9.0568 --name Galway --theme greenchart
#   looks: scope, glass, chart, greenchart, phosphor, amber, devils, minimal (changeable later on screen)
#   --scale 2.25 suits the 1080 px Waveshare 5"; use 1.67 for an 800 px screen, 1 for 480 px
#
# What it does:
#   1. installs Chromium (for the full-screen page)
#   2. with --with-receiver: installs readsb (wiedehopf's installer), blacklists the TV-tuner driver
#      and sets the receiver's location; with --rtlsdr-v4 also the RTL-SDR Blog V4 driver
#   3. creates a systemd service for server.py (source "hybrid" with a receiver, "adsblol" without)
#   4. opens the radar full screen when the desktop starts
# Safe to run again; each step checks what is already there.

set -euo pipefail

LAT=53.2707
LON=-9.0568
NAME=Galway
THEME=scope
SCALE=2.25   # 1080 px Waveshare 5" shown at the size of a 480 px layout, so buttons and text are finger-sized
RECEIVER=0
V4=0
KIOSK=1

while [[ $# -gt 0 ]]; do
    case "$1" in
        --with-receiver) RECEIVER=1 ;;
        --rtlsdr-v4) RECEIVER=1; V4=1 ;;
        --no-kiosk) KIOSK=0 ;;
        --lat) LAT="$2"; shift ;;
        --lon) LON="$2"; shift ;;
        --name) NAME="$2"; shift ;;
        --theme) THEME="$2"; shift ;;
        --scale) SCALE="$2"; shift ;;
        -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1 (try --help)"; exit 1 ;;
    esac
    shift
done

if [[ $EUID -ne 0 ]]; then
    echo "Run with sudo: sudo $0 $*"; exit 1
fi
RUN_USER="${SUDO_USER:-pi}"
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
step() { echo; echo "==> $*"; }

step "Packages"
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 curl ca-certificates
if ! command -v chromium >/dev/null && ! command -v chromium-browser >/dev/null; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq chromium || DEBIAN_FRONTEND=noninteractive apt-get install -y -qq chromium-browser
fi
BROWSER="$(command -v chromium || command -v chromium-browser)"

SOURCE=adsblol
if [[ $RECEIVER -eq 1 ]]; then
    SOURCE=hybrid

    step "readsb (decodes ADS-B from the dongle)"
    if ! systemctl list-unit-files readsb.service >/dev/null 2>&1 || ! command -v readsb >/dev/null; then
        tmp="$(mktemp -d)"
        curl -fsSL -o "$tmp/readsb-install.sh" https://raw.githubusercontent.com/wiedehopf/adsb-scripts/master/readsb-install.sh
        # NO_TAR1090: skip the extra web map; the radar page replaces it
        NO_TAR1090=1 bash "$tmp/readsb-install.sh"
        rm -rf "$tmp"
    else
        echo "readsb already installed"
    fi

    if [[ $V4 -eq 1 ]]; then
    step "RTL-SDR Blog V4 driver (the stock library may not support the V4's tuner)"
    if [[ ! -f /usr/local/lib/.rtlsdr-blog-installed ]]; then
        DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git cmake build-essential pkg-config libusb-1.0-0-dev
        # readsb is already built, so the distribution's library can go (as the vendor's guide does)
        DEBIAN_FRONTEND=noninteractive apt-get purge -y -qq '^librtlsdr' || true
        rm -rf /usr/lib/librtlsdr* /usr/include/rtl-sdr* /usr/local/lib/librtlsdr* /usr/local/include/rtl-sdr* /usr/local/include/rtl_* /usr/local/bin/rtl_*
        tmp="$(mktemp -d)"
        git clone --depth 1 https://github.com/rtlsdrblog/rtl-sdr-blog "$tmp/rtl-sdr-blog"
        cmake -S "$tmp/rtl-sdr-blog" -B "$tmp/build" -DINSTALL_UDEV_RULES=ON >/dev/null
        make -C "$tmp/build" -j"$(nproc)" >/dev/null
        make -C "$tmp/build" install >/dev/null
        cp "$tmp/rtl-sdr-blog/rtl-sdr.rules" /etc/udev/rules.d/
        rm -rf "$tmp"
        ldconfig
        touch /usr/local/lib/.rtlsdr-blog-installed
    else
        echo "RTL-SDR Blog driver already installed"
    fi
    fi
    echo 'blacklist dvb_usb_rtl28xxu' > /etc/modprobe.d/blacklist-dvb_usb_rtl28xxu.conf
    udevadm control --reload-rules || true

    step "Receiver location"
    if command -v readsb-set-location >/dev/null; then
        readsb-set-location "$LAT" "$LON" || true
    fi
    systemctl restart readsb || true
fi

step "Display"
# The Waveshare 5" round screen shows the boot logo but goes black once Linux starts unless HDMI sound is off.
CONFIG=/boot/firmware/config.txt
if [[ -f $CONFIG ]] && grep -q '^dtoverlay=vc4-kms-v3d$' "$CONFIG"; then
    sed -i 's/^dtoverlay=vc4-kms-v3d$/dtoverlay=vc4-kms-v3d,noaudio/' "$CONFIG"
    echo "HDMI sound turned off (needed by the round screen); takes effect after a reboot"
else
    echo "Display settings already fine"
fi

step "Overhead Radar service ($SOURCE)"
cat > /etc/systemd/system/overhead-radar.service <<EOF
[Unit]
Description=Overhead Radar
After=network-online.target readsb.service
Wants=network-online.target

[Service]
ExecStart=/usr/bin/python3 $APP_DIR/server.py --source $SOURCE --lat $LAT --lon $LON --name "$NAME" --theme $THEME
Restart=always
RestartSec=5
User=$RUN_USER

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now overhead-radar
systemctl restart overhead-radar

if [[ $KIOSK -eq 1 ]]; then
    step "Full-screen start at login"
    # Raspberry Pi OS Lite has no desktop: add a minimal one (labwc) that logs in automatically
    # on the screen and opens only the radar.
    if ! command -v labwc >/dev/null && ! command -v wayfire >/dev/null; then
        echo "No desktop found (Raspberry Pi OS Lite): installing a minimal display for the radar"
        DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends labwc fonts-dejavu-core
        if command -v raspi-config >/dev/null; then
            raspi-config nonint do_boot_behaviour B2 || true   # console autologin on the screen
        fi
        PROFILE="$RUN_HOME/.profile"
        touch "$PROFILE"; chown "$RUN_USER:$RUN_USER" "$PROFILE"
        # shellcheck disable=SC2016  # expanded at login, not now
        grep -q 'exec labwc' "$PROFILE" || echo 'if [ -z "$WAYLAND_DISPLAY" ] && [ "$(tty)" = "/dev/tty1" ]; then exec labwc; fi' >> "$PROFILE"
    fi
    LINE="$BROWSER --kiosk --force-device-scale-factor=$SCALE --noerrdialogs --disable-infobars --password-store=basic --check-for-update-interval=31536000 http://localhost:8000 &"
    # labwc (current Raspberry Pi OS desktop)
    install -d -o "$RUN_USER" -g "$RUN_USER" "$RUN_HOME/.config/labwc"
    AUTOSTART="$RUN_HOME/.config/labwc/autostart"
    touch "$AUTOSTART"; chown "$RUN_USER:$RUN_USER" "$AUTOSTART"
    grep -q 'localhost:8000' "$AUTOSTART" || echo "$LINE" >> "$AUTOSTART"
    # wayfire (earlier Bookworm desktop)
    WAYFIRE="$RUN_HOME/.config/wayfire.ini"
    if [[ -f "$WAYFIRE" ]] && ! grep -q 'localhost:8000' "$WAYFIRE"; then
        grep -q '^\[autostart\]' "$WAYFIRE" || printf '\n[autostart]\n' >> "$WAYFIRE"
        sed -i "/^\[autostart\]/a radar = $LINE" "$WAYFIRE"
    fi
fi

step "Checks"
sleep 2
if curl -fsS http://localhost:8000/api/config >/dev/null; then echo "Radar server: running on http://localhost:8000"; else echo "Radar server: NOT responding. See: journalctl -u overhead-radar -n 50"; fi
if [[ $RECEIVER -eq 1 ]]; then
    if [[ -s /run/readsb/aircraft.json ]]; then echo "readsb: writing /run/readsb/aircraft.json"; else echo "readsb: no data yet. Plug in the dongle, reboot, then: journalctl -u readsb -n 50"; fi
    echo "Tip: after a day running, 'sudo readsb-gain autogain' tunes the gain."
fi
echo
echo "Done. Reboot to start the full-screen display:  sudo reboot"
