#!/usr/bin/env bash
# Runs the GoPro manager: ./gopro.sh scan | setup | run
here="$(cd "$(dirname "$0")" && pwd)"
# The video window works through X11 (also on Wayland desktops).
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-xcb}"
exec "$here/.venv/bin/python" "$here/gopro_test.py" "$@"
