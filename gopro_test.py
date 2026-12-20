"""One-camera test for a HERO13 Black over Wi-Fi (COHN).

  setup  - once per camera: Bluetooth pairing, join the router, save the login.
  run    - live view window; R starts/stops recording, Q quits.

Recordings are made on the camera's SD card, then copied to the laptop and
named after the camera. Nothing is ever deleted from the camera.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import getpass
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

# Must be set before cv2 is imported: keep the live view close to real time.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "fflags;nobuffer|flags;low_delay")

import cv2
import numpy as np
import requests

HERE = Path(__file__).resolve().parent
COHN_DB = HERE / "cohn_db.json"  # camera logins (written by the GoPro SDK)
NAMES = HERE / "cameras.json"  # friendly name -> last 4 digits of serial
RECORDINGS = HERE / "recordings"
STATUS_BUSY, STATUS_ENCODING = "8", "10"
VIDEO_PRESET_GROUP = 1000


# ---------------------------------------------------------------- names/files
def load_names() -> dict[str, str]:
    return json.loads(NAMES.read_text()) if NAMES.exists() else {}


def check_name(name: str) -> str:
    """Names become part of file names, so keep them file-system safe."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
        raise SystemExit(f"Camera name '{name}' may only use letters, numbers, - and _")
    return name


def next_take(folder: Path, name: str, day: str) -> int:
    pattern = re.compile(rf"{re.escape(name)}_{day}_take(\d+)", re.IGNORECASE)
    takes = [int(m.group(1)) for p in folder.glob("*") if (m := pattern.match(p.name))]
    return max(takes, default=0) + 1


# ---------------------------------------------------------------- camera
class Camera:
    """The few HTTP calls we need. `session` carries the certificate and login."""

    def __init__(self, base_url: str, session: requests.Session) -> None:
        self.base = base_url.rstrip("/")
        self.http = session

    @classmethod
    def from_saved(cls, serial: str) -> "Camera":
        from open_gopro.network.wifi.requests_session import create_less_strict_requests_session

        entries = json.loads(COHN_DB.read_text()).get("_default", {}) if COHN_DB.exists() else {}
        for entry in entries.values():
            if entry["serial"] == serial:
                cred = entry["credentials"]
                cert = HERE / f"cohn_{serial}.crt"
                cert.write_text(cred["certificate"])
                session = create_less_strict_requests_session(cert)
                session.verify = str(cert)
                session.auth = (cred["username"], cred["password"])
                return cls(f"https://{cred['ip_address']}", session)
        raise SystemExit(f"No saved login for camera {serial}. Run the 'setup' command first.")

    def get(self, path: str, timeout: float = 5, **kwargs) -> requests.Response:
        response = self.http.get(f"{self.base}/{path}", timeout=timeout, **kwargs)
        response.raise_for_status()
        return response

    def status(self) -> dict:
        return self.get("gopro/camera/state").json()["status"]

    def is_recording(self) -> bool:
        return bool(self.status().get(STATUS_ENCODING))

    def wait_until(self, recording: bool, timeout: float = 30) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            state = self.status()
            done = bool(state.get(STATUS_ENCODING)) == recording
            if done and (recording or not state.get(STATUS_BUSY)):
                return
            time.sleep(0.25)
        raise TimeoutError(f"Camera did not {'start' if recording else 'finish'} recording")

    def videos(self) -> set[str]:
        media = self.get("gopro/media/list", timeout=15).json().get("media", [])
        return {f"{d['d']}/{f['n']}" for d in media for f in d["fs"] if f["n"].upper().endswith(".MP4")}

    def download(self, camera_path: str, destination: Path) -> None:
        part = destination.with_name(destination.name + ".part")
        with self.get(f"videos/DCIM/{camera_path}", timeout=30, stream=True) as response:
            expected = int(response.headers.get("Content-Length", -1))
            done, shown = 0, 0.0
            with open(part, "wb") as handle:
                for chunk in response.iter_content(1024 * 1024):
                    handle.write(chunk)
                    done += len(chunk)
                    if time.monotonic() - shown > 1:
                        shown = time.monotonic()
                        print(f"  {destination.name}: {done / 1e6:.0f} MB", end="\r", flush=True)
        if expected >= 0 and done != expected:
            raise IOError(f"Incomplete download: got {done} of {expected} bytes")
        part.replace(destination)
        print(f"  saved {destination} ({done / 1e6:.0f} MB)")


class Recorder:
    """Start/stop recording, then fetch whatever new video files appeared."""

    def __init__(self, camera: Camera, name: str, folder: Path = RECORDINGS) -> None:
        self.camera, self.name, self.folder = camera, name, folder
        self.before: set[str] = set()
        self.active = False

    def start(self) -> None:
        # The shutter takes photos if the camera was left in photo mode.
        self.camera.get(f"gopro/camera/presets/set_group?id={VIDEO_PRESET_GROUP}")
        self.before = self.camera.videos()
        self.camera.get("gopro/camera/shutter/start")
        self.active = True  # set now so a failed wait still gets stopped on exit
        self.camera.wait_until(recording=True)
        print("Recording...")

    def stop(self) -> list[Path]:
        self.camera.get("gopro/camera/shutter/stop", timeout=15)
        self.camera.wait_until(recording=False)
        self.active = False
        # Long recordings are split into chapters, so there may be several files.
        # The media list can lag a moment behind the camera finishing.
        end = time.monotonic() + 5
        while not (found := self.camera.videos() - self.before) and time.monotonic() < end:
            time.sleep(0.5)
        new = sorted(found, key=lambda p: (p[-8:-4], p))
        if not new:
            print("No new video found on the camera.")
            return []
        self.folder.mkdir(parents=True, exist_ok=True)
        day = dt.date.today().isoformat()
        take = next_take(self.folder, self.name, day)
        saved = []
        for index, camera_path in enumerate(new, 1):
            suffix = f"_part{index}" if len(new) > 1 else ""
            destination = self.folder / f"{self.name}_{day}_take{take:02d}{suffix}.MP4"
            try:
                self.camera.download(camera_path, destination)
                saved.append(destination)
            except (requests.RequestException, OSError) as error:
                print(f"Download failed, the file is still on the SD card: {camera_path}\n  {error}")
        return saved


# ---------------------------------------------------------------- live view
class Preview(threading.Thread):
    """Reads the camera's UDP stream in the background and keeps the newest frame."""

    def __init__(self, port: int) -> None:
        super().__init__(daemon=True)
        self.url = f"udp://@0.0.0.0:{port}?overrun_nonfatal=1&fifo_size=5000000"
        self.frame: np.ndarray | None = None
        self.count = 0
        self.last = 0.0
        self.running = True

    def run(self) -> None:
        while self.running:
            capture = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
            while self.running and capture.isOpened():
                ok, frame = capture.read()
                if not ok:
                    break
                self.frame, self.last = frame, time.monotonic()
                self.count += 1
            capture.release()
            time.sleep(0.5)


def show(name: str, preview: Preview, recording: bool, message: str) -> int:
    live = preview.frame is not None and time.monotonic() - preview.last < 2
    if live:
        canvas = cv2.resize(preview.frame, (960, 540))
    else:
        canvas = np.zeros((540, 960, 3), np.uint8)
        cv2.putText(canvas, "No live view", (360, 270), cv2.FONT_HERSHEY_SIMPLEX, 1, (180, 180, 180), 2)
    label = f"{name}  {'REC' if recording else 'idle'}"
    color = (0, 0, 255) if recording else (255, 255, 255)
    cv2.putText(canvas, label, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1, color, 2)
    cv2.putText(canvas, message, (20, 520), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
    cv2.imshow("GoPro test", canvas)
    return cv2.waitKey(30) & 0xFF


def run(args: argparse.Namespace) -> None:
    names = load_names()
    if args.name not in names:
        raise SystemExit(f"Unknown camera '{args.name}'. Set up so far: {', '.join(names) or 'none'}")
    camera = Camera.from_saved(names[args.name])
    try:
        camera.status()
    except requests.RequestException as error:
        raise SystemExit(
            f"Cannot reach the camera: {error}\nCheck it is on and this laptop is on the same router. "
            "If the camera's address changed, run 'setup' again."
        )

    preview = Preview(args.port)
    preview.start()
    recorder = Recorder(camera, args.name)
    frames_at_start, started = 0, 0.0
    help_text = "R = start/stop recording   Q = quit"
    try:
        camera.get(f"gopro/camera/stream/start?port={args.port}")
    except requests.RequestException as error:
        print(f"Live view did not start (recording still works): {error}")

    next_ping = 0.0
    try:
        while True:
            key = show(args.name, preview, recorder.active, help_text)
            if time.monotonic() > next_ping:  # stops the camera from going to sleep
                next_ping = time.monotonic() + 3
                try:
                    camera.get("gopro/camera/keep_alive", timeout=2)
                except requests.RequestException:
                    print("Lost contact with the camera (out of range?)")
            if key == ord("q") or cv2.getWindowProperty("GoPro test", cv2.WND_PROP_VISIBLE) < 1:
                break
            if key != ord("r"):
                continue
            try:
                if not recorder.active:
                    recorder.start()
                    frames_at_start, started = preview.count, time.monotonic()
                else:
                    seconds = time.monotonic() - started
                    fps = (preview.count - frames_at_start) / max(seconds, 0.1)
                    # This is the main thing the test needs to answer.
                    print(f"Live view while recording: {fps:.1f} frames/s over {seconds:.0f} s")
                    show(args.name, preview, False, "Stopping and copying... see the terminal")
                    recorder.stop()
            except (requests.RequestException, TimeoutError) as error:
                print(f"Camera command failed: {error}")
    finally:
        preview.running = False
        if recorder.active:
            print("Stopping the recording before exit...")
            try:
                recorder.stop()
            except Exception as error:  # last chance: tell the user, don't hide it
                print(f"Could not stop it, check the camera: {error}")
        try:
            camera.get("gopro/camera/stream/stop", timeout=2)
        except requests.RequestException:
            pass
        cv2.destroyAllWindows()


# ---------------------------------------------------------------- setup
async def setup(args: argparse.Namespace) -> None:
    from open_gopro import WirelessGoPro
    from returns.pipeline import is_successful

    name = check_name(args.name)
    password = getpass.getpass(f"Wi-Fi password for '{args.ssid}': ")
    print("Looking for the camera over Bluetooth...")
    async with WirelessGoPro(target=args.serial, interfaces={WirelessGoPro.Interface.BLE}, cohn_db=COHN_DB) as gopro:
        saved = await gopro.cohn.is_configured
        if not saved:
            joined = await gopro.access_point.connect(args.ssid, password)
            if not is_successful(joined):
                print(f"Joining the network reported a problem, checking anyway: {joined.failure()}")
        result = await gopro.cohn.configure(force_reprovision=not saved)
        if not is_successful(result):
            raise SystemExit(f"Setup failed: {result.failure()}")
        serial = gopro.identifier
        address = result.unwrap().ip_address

    names = {n: s for n, s in load_names().items() if s != serial}  # renaming replaces the old name
    names[name] = serial
    NAMES.write_text(json.dumps(names, indent=2))
    print(f"Done. '{name}' (serial ...{serial}) is on the network at {address}.")
    print(f"Next: python gopro_test.py run {name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    s = commands.add_parser("setup", help="pair a camera and join it to the router")
    s.add_argument("name", help="name for this camera, used in file names")
    s.add_argument("--ssid", required=True, help="router's Wi-Fi name")
    s.add_argument("--serial", help="last 4 digits of the serial (needed if several cameras are on)")
    r = commands.add_parser("run", help="live view and record")
    r.add_argument("name")
    r.add_argument("--port", type=int, default=8554, help="UDP port for the live view")
    args = parser.parse_args()
    if args.command == "setup":
        asyncio.run(setup(args))
    else:
        run(args)


if __name__ == "__main__":
    sys.exit(main())
