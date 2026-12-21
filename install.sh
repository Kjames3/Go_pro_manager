#!/usr/bin/env bash
# Installs everything needed to run the GoPro manager on Ubuntu/Debian. Safe to run again.
# It only uses sudo/apt for packages that are missing, and carries on if apt is broken.
set -euo pipefail
cd "$(dirname "$0")"

find_python() {
    for v in 3.13 3.12 3.11; do
        if command -v "python$v" >/dev/null 2>&1; then echo "python$v"; return 0; fi
    done
    return 1
}

# --- system packages (Bluetooth and the video window libraries), only the ones that are missing
PACKAGES="bluez libgl1 libglib2.0-0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxcb-shape0 libxcb-xinerama0"
missing=""
for p in $PACKAGES; do
    dpkg -s "$p" >/dev/null 2>&1 || missing="$missing $p"
done
if [ -n "$missing" ]; then
    echo "Installing system packages:$missing"
    if ! { sudo apt-get update -qq && sudo apt-get install -y -qq $missing; }; then
        echo
        echo "WARNING: apt could not install:$missing"
        echo "         (apt may have an unfinished update; that is a problem with this laptop's"
        echo "         package system, not with this project.) Continuing without them."
        echo
    fi
fi

# --- Python environment in .venv (the GoPro libraries need Python 3.11 to 3.13)
ready=0
if [ -x .venv/bin/python ]; then
    ready=1
elif PYTHON=$(find_python); then
    echo "Creating the Python environment with $PYTHON..."
    if ! "$PYTHON" -c "import ensurepip" >/dev/null 2>&1; then
        sudo apt-get install -y -qq "${PYTHON}-venv" || true
    fi
    if "$PYTHON" -m venv .venv; then ready=1; else rm -rf .venv; fi
fi
if [ "$ready" = 0 ] && command -v conda >/dev/null 2>&1; then
    echo "Creating the Python environment with conda (no apt needed)..."
    if conda create -y -q -p .venv -c conda-forge --override-channels python=3.12; then ready=1; else rm -rf .venv; fi
fi
if [ "$ready" = 0 ]; then
    # Ubuntu 22.04 ships Python 3.10, so add Python 3.12 from the deadsnakes repository.
    echo "Installing Python 3.12 from the deadsnakes repository..."
    if sudo add-apt-repository -y ppa:deadsnakes/ppa && sudo apt-get update -qq \
        && sudo apt-get install -y -qq python3.12 python3.12-venv && python3.12 -m venv .venv; then
        ready=1
    else
        rm -rf .venv
    fi
fi
if [ "$ready" = 0 ]; then
    echo "Could not set up Python 3.11-3.13. Install conda (miniconda) or fix apt, then run this again."
    exit 1
fi

echo "Installing the libraries (a few minutes the first time)..."
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt
.venv/bin/python -c "import cv2, open_gopro" || { echo "The libraries did not install correctly."; exit 1; }
chmod +x gopro.sh

cat <<'MSG'

Installed. Next:
  1. Make sure Bluetooth is on (Settings > Bluetooth), connect this laptop to the router,
     turn the cameras on and put each one in pairing mode (Preferences > Wireless Connections
     > Connect Device > GoPro Quik app).
  2. ./gopro.sh scan                          (shows each camera's 4-digit ID)
  3. ./gopro.sh setup Cam1 --serial 1234      (one camera at a time, use its ID)
  4. ./gopro.sh run                           (live view and recording)
If the live view says "No live view", allow it through the firewall: sudo ufw allow from 192.168.0.0/16 to any proto udp
MSG
