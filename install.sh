#!/usr/bin/env bash
# Installs everything needed to run the GoPro manager on Ubuntu/Debian. Safe to run again.
# Needs sudo for the system packages (you will be asked for your password).
set -euo pipefail
cd "$(dirname "$0")"

find_python() {
    for v in 3.13 3.12 3.11; do
        if command -v "python$v" >/dev/null 2>&1; then echo "python$v"; return 0; fi
    done
    return 1
}

echo "Installing system packages (Bluetooth and the video window libraries)..."
sudo apt-get update -qq
sudo apt-get install -y -qq bluez software-properties-common \
    libgl1 libglib2.0-0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-image0 \
    libxcb-keysyms1 libxcb-render-util0 libxcb-shape0 libxcb-xinerama0

if ! PYTHON=$(find_python); then
    # Ubuntu 22.04 ships Python 3.10, but the GoPro libraries need 3.11 to 3.13.
    echo "Python 3.11-3.13 not found. Adding the deadsnakes repository and installing Python 3.12..."
    sudo add-apt-repository -y ppa:deadsnakes/ppa
    sudo apt-get update -qq
    sudo apt-get install -y -qq python3.12 python3.12-venv
    PYTHON=python3.12
fi
# Ubuntu splits the venv module into its own package.
if ! "$PYTHON" -c "import ensurepip" >/dev/null 2>&1; then
    sudo apt-get install -y -qq "${PYTHON}-venv"
fi

if [ ! -x .venv/bin/python ]; then
    echo "Creating the Python environment..."
    "$PYTHON" -m venv .venv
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
