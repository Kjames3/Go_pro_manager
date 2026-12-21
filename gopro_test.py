"""Control one or more HERO13 Blacks over Wi-Fi (COHN).

  scan   - list GoPros in pairing range and their 4-digit IDs.
  setup  - once per camera: Bluetooth pairing, join the router, save the login.
  run    - grid of live views; R starts/stops all cameras, Space counts a take, click a name to rename it, Q quits.

Recordings are made on the camera's SD card, then copied to the laptop and
named after the camera. Nothing is ever deleted from the camera.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import datetime as dt
import getpass
import json
import math
import os
import queue
import re
import sys
import threading
import time
from pathlib import Path

# Must be set before cv2 is imported: keep the live view close to real time.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "fflags;nobuffer|flags;low_delay")
# A live view that skips a moment makes the video decoder print harmless errors; hide them.
# Setting log levels from inside Python is not reliable on Windows, so send the decoder's
# (C-level) error output to nowhere. Python's own messages and errors still show.
sys.stderr.flush()
_python_stderr = os.fdopen(os.dup(2), "w")
os.dup2(os.open(os.devnull, os.O_WRONLY), 2)
sys.stderr = _python_stderr

import cv2
import numpy as np
import requests

HERE = Path(__file__).resolve().parent
COHN_DB = HERE / "cohn_db.json"  # camera logins (written by the GoPro SDK)
WIFI = HERE / "wifi.json"  # router name and password, so setup need not ask
NAMES = HERE / "cameras.json"  # friendly name -> last 4 digits of serial
RECORDINGS = HERE / "recordings"
WINDOW = "GoPro Manager"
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


def next_run(folder: Path, name: str, day: str) -> int:
    pattern = re.compile(rf"{re.escape(name)}_{day}_run(\d+)", re.IGNORECASE)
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

    def stop(self, run: int | None = None) -> list[Path]:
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
        run = run or next_run(self.folder, self.name, day)
        saved = []
        for index, camera_path in enumerate(new, 1):
            suffix = f"_part{index}" if len(new) > 1 else ""
            destination = self.folder / f"{self.name}_{day}_run{run:02d}{suffix}.MP4"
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


def rename_camera(station: "Station", new: str) -> None:
    """Use a new name from now on: in the window, in file names, and in cameras.json."""
    old, station.label, station.recorder.name = station.label, new, new
    if station.serial:
        names = {n: s for n, s in load_names().items() if s != station.serial}
        names[new] = station.serial
        NAMES.write_text(json.dumps(names, indent=2))
    print(f"Renamed {old} to {new} (files saved earlier keep the old name)")


# ---------------------------------------------------------------- cameras in the window
class Station(threading.Thread):
    """One camera. All its network calls run here, so the window never freezes."""

    def __init__(self, name: str, camera: Camera, port: int, folder: Path = RECORDINGS) -> None:
        super().__init__(daemon=True)
        self.label, self.camera, self.port = name, camera, port
        self.serial = ""  # last 4 digits of the camera's serial; set when loaded from cameras.json
        self.recorder = Recorder(camera, name, folder)
        self.preview = Preview(port)
        self.commands: queue.Queue = queue.Queue()
        self.online = False
        self.seen = False  # gets a tile once it has connected at least once
        self.activity = ""  # "starting" or "saving" while busy
        self.started = 0.0
        self.frames_at_start = 0

    def send(self, command: str, run: int = 0) -> None:
        self.activity = "starting" if command == "start" else "saving" if command == "stop" else ""
        self.commands.put((command, run))

    def run(self) -> None:
        next_ping = next_stream = 0.0
        while True:
            try:
                command, number = self.commands.get(timeout=0.2)
            except queue.Empty:
                command, number = "", 0
            if command == "quit":
                break
            if command:
                self.execute(command, number)
            now = time.monotonic()
            if now < next_ping:
                continue
            next_ping = now + 3
            self.ping()
            # (Re)start the live view if it has gone quiet, e.g. after a dropout.
            quiet_limit = 3 if self.recorder.active else 5
            if self.online and now >= next_stream and now - self.preview.last > quiet_limit:
                next_stream = now + (4 if self.recorder.active else 10)
                if self.preview.last:
                    print(f"{self.label}: live view stopped, restarting it")
                self.start_stream()
        self.preview.running = False
        try:
            self.camera.get("gopro/camera/stream/stop", timeout=2)
        except requests.RequestException:
            pass

    def start_stream(self) -> None:
        try:
            self.camera.get(f"gopro/camera/stream/start?port={self.port}")
        except requests.RequestException as error:
            print(f"{self.label}: live view did not start (recording still works): {error}")

    def ping(self) -> None:
        """Keeps the camera awake and tracks whether it is reachable."""
        try:
            self.camera.get("gopro/camera/keep_alive", timeout=2)
        except requests.RequestException:
            if self.online:
                print(f"{self.label}: lost contact (out of range?)")
            self.online = False
            return
        if not self.online:
            print(f"{self.label}: connected")
        self.online = True
        if not self.seen:
            self.seen = True
            self.preview.start()

    def execute(self, command: str, run: int) -> None:
        try:
            if command == "start":
                self.recorder.start()
                self.started, self.frames_at_start = time.monotonic(), self.preview.count
                # The camera drops the live view when recording begins, so bring it back at once.
                time.sleep(1)
                self.start_stream()
            else:
                seconds = time.monotonic() - self.started
                fps = (self.preview.count - self.frames_at_start) / max(seconds, 0.1)
                print(f"{self.label}: live view while recording: {fps:.1f} frames/s over {seconds:.0f} s")
                self.recorder.stop(run)
        except (requests.RequestException, TimeoutError, OSError) as error:
            print(f"{self.label}: camera command failed: {error}")
        finally:
            self.activity = ""


class TakeLog:
    """Pose takes marked during runs, saved to takes.csv so counts survive a restart."""

    FIELDS = ["date", "run", "take", "clock", "camera", "seconds_into_video"]

    def __init__(self, path: Path) -> None:
        self.path = path
        self.rows: list[dict[str, str]] = []
        if path.exists():
            with open(path, newline="") as handle:
                self.rows = list(csv.DictReader(handle))

    def today(self, run: int | None = None) -> int:
        """How many takes today, or in one of today's runs."""
        day = dt.date.today().isoformat()
        return len({(r["run"], r["take"]) for r in self.rows if r["date"] == day and run in (None, int(r["run"]))})

    def last_run(self) -> int:
        day = dt.date.today().isoformat()
        return max((int(r["run"]) for r in self.rows if r["date"] == day), default=0)

    def mark(self, run: int, offsets: dict[str, float]) -> int:
        """Add a take, noting where it falls in each recording camera's video (approximate)."""
        take = self.today(run) + 1
        now = dt.datetime.now()
        for camera, seconds in offsets.items():
            self.rows.append(dict(zip(self.FIELDS, [
                now.date().isoformat(), str(run), str(take), now.strftime("%H:%M:%S"), camera, f"{seconds:.1f}"])))
        self.save()
        return take

    def undo(self, run: int) -> None:
        day, last = dt.date.today().isoformat(), str(self.today(run))
        self.rows = [r for r in self.rows if (r["date"], r["run"], r["take"]) != (day, str(run), last)]
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "w", newline="") as handle:
            writer = csv.DictWriter(handle, self.FIELDS)
            writer.writeheader()
            writer.writerows(self.rows)


class Session:
    """Starts and stops all cameras together under one shared run number."""

    HELP = "R = start/stop all   SPACE = count a take   U = undo take   Q = quit"

    def __init__(self, stations: list[Station], folder: Path = RECORDINGS) -> None:
        self.stations = stations
        self.log = TakeLog(folder / "takes.csv")
        day = dt.date.today().isoformat()
        on_disk = max(next_run(st.recorder.folder, st.label, day) for st in stations) - 1
        self.run = max(on_disk, self.log.last_run())  # latest run today
        self.message = self.HELP
        self.editing: Station | None = None  # camera whose name is being typed
        self.buffer = ""

    def begin_rename(self, station: Station) -> None:
        if self.recording() or any(st.activity for st in self.stations):
            self.message = "Can't rename while recording or saving"
            return
        self.editing, self.buffer = station, station.label
        self.message = "Type the new name   ENTER = save   ESC = cancel"

    def edit_key(self, key: int) -> None:
        """Handle a key press while a name is being typed."""
        station = self.editing
        if station is None:
            return
        if key == 27:  # Esc
            self.editing, self.message = None, self.HELP
        elif key in (8, 127):  # Backspace
            self.buffer = self.buffer[:-1]
        elif key in (13, 10):  # Enter
            new = self.buffer.strip()
            taken = {st.label.lower() for st in self.stations if st is not station}
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", new):
                self.message = "Names may only use letters, numbers, - and _ (ESC = cancel)"
            elif new.lower() in taken:
                self.message = f"'{new}' is already used by another camera"
            else:
                rename_camera(station, new)
                self.editing, self.message = None, self.HELP
        elif 32 <= key < 127 and len(self.buffer) < 24:
            self.buffer += chr(key)

    def recording(self) -> list[Station]:
        return [st for st in self.stations if st.recorder.active]

    def counter(self) -> str:
        if self.recording():
            return f"RUN {self.run}   TAKES THIS RUN: {self.log.today(self.run)}   TODAY: {self.log.today()}"
        return f"RUNS TODAY: {self.run}   TAKES TODAY: {self.log.today()}"

    def mark(self) -> None:
        offsets = {st.label: time.monotonic() - st.started for st in self.recording() if not st.activity}
        if not offsets:
            self.message = "Take NOT counted: start recording first (R)"
            return
        take = self.log.mark(self.run, offsets)
        self.message = self.HELP
        print(f"Run {self.run}: take {take} counted")

    def undo(self) -> None:
        if self.recording() and self.log.today(self.run):
            self.log.undo(self.run)
            print(f"Run {self.run}: removed the last take")

    def toggle(self) -> None:
        if any(st.activity for st in self.stations):
            return  # still starting or saving
        recording = self.recording()
        if recording:
            print(f"Run {self.run} finished with {self.log.today(self.run)} takes")
            for st in recording:
                st.send("stop", self.run)
            self.message = self.HELP
            return
        ready = [st for st in self.stations if st.online]
        missing = [st.label for st in self.stations if not st.online]
        if not ready:
            self.message = "No cameras connected"
            return
        # One number for every camera, so matching files are easy to find later.
        self.run += 1
        for st in ready:
            st.send("start")
        self.message = self.HELP
        if missing:
            self.message = f"NOT RECORDING: {', '.join(missing)}"
            print(self.message)


# ---------------------------------------------------------------- window
def grid_layout(count: int, max_width: int = 1600, max_height: int = 900) -> tuple[int, int, int, int]:
    """(columns, rows, tile width, tile height) with 16:9 tiles that fit the screen."""
    columns = max(1, math.ceil(math.sqrt(count)))
    rows = max(1, math.ceil(count / columns))
    width = min(960, max_width // columns, (max_height // rows) * 16 // 9)
    return columns, rows, width, width * 9 // 16


def draw_tile(st: Station, width: int, height: int, text: str | None = None) -> np.ndarray:
    frame = st.preview.frame
    live = frame is not None and time.monotonic() - st.preview.last < 2
    if live:
        tile = cv2.resize(frame, (width, height))
    else:
        tile = np.zeros((height, width, 3), np.uint8)
        text = "No live view" if st.online else "OFFLINE"
        cv2.putText(tile, text, (width // 2 - 80, height // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (180, 180, 180), 2)
    state = st.activity.upper() or ("REC" if st.recorder.active else "idle")
    if not st.online:
        state += " (offline)"
    color = (0, 0, 255) if st.recorder.active else (255, 255, 255)
    if text is not None:  # name being typed
        cv2.rectangle(tile, (6, 6), (width - 6, 46), (0, 0, 0), -1)
        cv2.putText(tile, text + "_", (16, 34), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
    else:
        cv2.putText(tile, f"{st.label}  {state}", (16, 34), cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2)
    return tile


def compose(stations: list[Station], message: str, counter: str = "", editing: "Station | None" = None, typed: str = "") -> np.ndarray:
    shown = [st for st in stations if st.seen]
    columns, rows, width, height = grid_layout(len(shown))
    canvas = np.zeros((rows * height + 76, columns * width, 3), np.uint8)
    for index, st in enumerate(shown):
        row, column = divmod(index, columns)
        canvas[row * height : (row + 1) * height, column * width : (column + 1) * width] = draw_tile(
            st, width, height, typed if st is editing else None)
    if not shown:
        cv2.putText(canvas, "Waiting for cameras...", (300, height // 2), cv2.FONT_HERSHEY_SIMPLEX, 1, (180, 180, 180), 2)
    waiting = [st.label for st in stations if not st.seen]
    if waiting:
        message += f"   Waiting for: {', '.join(waiting)}"
    cv2.putText(canvas, counter, (12, rows * height + 32), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 255), 2)
    cv2.putText(canvas, message, (12, rows * height + 62), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
    return canvas


def tile_at(stations: list[Station], x: int, y: int) -> Station | None:
    """The camera whose name (top-left of its tile) is at this point in the window."""
    shown = [st for st in stations if st.seen]
    columns, _, width, height = grid_layout(len(shown))
    column, row = x // width, y // height
    index = row * columns + column
    if column < columns and index < len(shown) and (x % width) < min(width, 420) and (y % height) < 52:
        return shown[index]
    return None


def run(args: argparse.Namespace) -> None:
    names = load_names()
    wanted = args.names or list(names)
    unknown = [n for n in wanted if n not in names]
    if unknown or not wanted:
        problem = f"Unknown camera(s): {', '.join(unknown)}." if unknown else "No cameras set up yet; run 'setup' first."
        raise SystemExit(f"{problem} Set up so far: {', '.join(names) or 'none'}")
    # Each camera sends its live view to its own port.
    stations = [Station(n, Camera.from_saved(names[n]), args.port + i) for i, n in enumerate(wanted)]
    for st in stations:
        st.serial = names[st.label]
    session = Session(stations, stations[0].recorder.folder)
    clicks: list[tuple[int, int]] = []

    def on_mouse(event: int, x: int, y: int, *_: object) -> None:
        if event == cv2.EVENT_LBUTTONDOWN:
            clicks.append((x, y))

    for st in stations:
        st.start()

    quitting = stop_tried = mouse_ready = False
    try:
        while True:
            cv2.imshow(WINDOW, compose(stations, session.message, session.counter(), session.editing, session.buffer))
            if not mouse_ready:
                try:
                    cv2.setMouseCallback(WINDOW, on_mouse)
                    mouse_ready = True
                except cv2.error:
                    pass
            while clicks:
                if (hit := tile_at(stations, *clicks.pop())) and not quitting:
                    session.begin_rename(hit)
            key = cv2.waitKey(30) & 0xFF
            if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                quitting = True
            elif session.editing:  # typing a name: keys are letters, not commands
                if key != 255:
                    session.edit_key(key)
            elif key == ord("q"):
                quitting = True
            elif key == ord("r") and not quitting:
                session.toggle()
            elif key == ord(" ") and not quitting:
                session.mark()
            elif key == ord("u") and not quitting:
                session.undo()
            if quitting and not any(st.activity for st in stations):
                # Stop and save once; don't retry forever if a camera is out of range.
                if stop_tried or not any(st.recorder.active for st in stations):
                    break
                stop_tried = True
                session.toggle()
                session.message = "Saving before exit..."
    finally:
        for st in stations:
            if st.recorder.active:
                print(f"{st.label}: may still be recording, check the camera and its SD card.")
            st.send("quit")
        for st in stations:
            st.join(timeout=5)
        cv2.destroyAllWindows()


# ---------------------------------------------------------------- setup
def no_wifi_driver():
    """A stand-in for the GoPro library's own Wi-Fi driver, which we never use.

    Setup talks over Bluetooth and the router, so we don't want the library demanding
    a Wi-Fi adapter, a sudo password or an English-language system.
    """
    from open_gopro.network.wifi.controller import SsidState, WifiController

    class NoWifi(WifiController):
        async def connect(self, ssid, password, timeout=15):
            return False

        async def disconnect(self):
            return True

        def current(self):
            return None, SsidState.DISCONNECTED

        def available_interfaces(self):
            return ["none"]

        def power(self, power):
            return True

        @property
        def is_on(self):
            return False

    return NoWifi

async def scan(_: argparse.Namespace) -> None:
    from bleak import BleakScanner

    print("Looking for cameras over Bluetooth (15 seconds)...")
    found = await BleakScanner.discover(timeout=15, return_adv=True)
    cameras = sorted(
        ((adv.local_name or dev.name or ""), adv.rssi)
        for dev, adv in found.values()
        if (adv.local_name or dev.name or "").lower().startswith("gopro")
    )
    for name, signal in cameras:
        print(f"  {name}   (signal {signal} dBm; the ID to use is the last 4 digits)")
    if not cameras:
        print("No cameras found. Turn them on and check Bluetooth is enabled on this laptop.")
    print("Already set up on this laptop:", ", ".join(f"{n} ({s})" for n, s in load_names().items()) or "none")


def patient_cohn(cohn_db: Path):
    """A COHN feature that waits its turn.

    The GoPro library starts asking the camera for its COHN status the moment Bluetooth
    connects, while it is still sending its own start-up commands. On some computers
    (seen on Ubuntu) the camera's answers get mixed up and opening fails with "received
    incorrect response". This version waits until the start-up commands are finished.
    """
    from open_gopro.features import CohnFeature
    from tinydb import TinyDB

    class PatientCohn(CohnFeature):
        def __init__(self) -> None:
            super().__init__(TinyDB(cohn_db, indent=4))
            self._my_turn = asyncio.Event()

        async def _track_status(self) -> None:
            await self._my_turn.wait()
            await super()._track_status()

        async def wait_until_ready(self) -> None:
            self._my_turn.set()  # the library calls this once its own commands are done
            await super().wait_until_ready()

    return PatientCohn()


async def setup(args: argparse.Namespace) -> None:
    from open_gopro import WirelessGoPro
    from returns.pipeline import is_successful

    name = check_name(args.name)
    ssid, password = args.ssid, ""
    saved = json.loads(WIFI.read_text()) if WIFI.exists() else {}
    ssid = ssid or saved.get("ssid", "")
    if not ssid:
        raise SystemExit("Give the router's name with --ssid, or put it in wifi.json")
    if ssid == saved.get("ssid") and saved.get("password") and "PUT-" not in saved["password"]:
        password = saved["password"]
    else:
        password = getpass.getpass(f"Wi-Fi password for '{ssid}': ")
    print("Looking for the camera over Bluetooth...")
    camera = WirelessGoPro(
        target=args.serial, interfaces={WirelessGoPro.Interface.BLE}, cohn_db=COHN_DB, wifi_adapter=no_wifi_driver()
    )
    camera.cohn = patient_cohn(COHN_DB)
    async with camera as gopro:
        saved = await gopro.cohn.is_configured
        if not saved:
            joined = await gopro.access_point.connect(ssid, password)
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
    print("Set up the other cameras the same way, then: python gopro_test.py run")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("scan", help="list cameras in range and their IDs")
    s = commands.add_parser("setup", help="pair a camera and join it to the router")
    s.add_argument("name", help="name for this camera, used in file names")
    s.add_argument("--ssid", help="router's Wi-Fi name (default: from wifi.json)")
    s.add_argument("--serial", help="last 4 digits of the serial (needed if several cameras are on)")
    r = commands.add_parser("run", help="live view and record")
    r.add_argument("names", nargs="*", help="cameras to show (default: all that are set up)")
    r.add_argument("--port", type=int, default=8554, help="first UDP port for live views")
    args = parser.parse_args()
    if args.command == "scan":
        asyncio.run(scan(args))
    elif args.command == "setup":
        asyncio.run(setup(args))
    else:
        run(args)


if __name__ == "__main__":
    sys.exit(main())
