# Go_pro_manager
Project in which multiple go_pro cameras can be synced, controlled and viewed

## Wi-Fi control for HERO13 Black

`gopro_test.py` shows and records one or more cameras through a travel router.
It has been tested with two HERO13 Black cameras on a GL.iNet router.

### Install (once per laptop)
You need Windows, [Git](https://git-scm.com/download/win), and access to this private repository
(ask the owner to add your GitHub account; Git will ask you to sign in). Then paste this one line
into PowerShell:
```powershell
git clone https://github.com/Kjames3/Go_pro_manager.git; cd Go_pro_manager; .\install.cmd
```
It installs Python if needed, then everything else. To update later, run `git pull` and `.\install.cmd`.

### Install on Ubuntu 22.04 (Linux)
Open a terminal, then paste this one line (it asks for your password to install system packages,
and adds Python 3.12 from the deadsnakes repository because Ubuntu 22.04 ships 3.10):
```bash
git clone https://github.com/Kjames3/Go_pro_manager.git && cd Go_pro_manager && bash install.sh
```
On Linux, use `./gopro.sh` wherever this guide says `.\gopro`. This has not been tested on a Linux
laptop yet, so tell the owner if a step fails. If the live view stays black, allow the cameras'
video through the firewall (`sudo ufw allow from 192.168.0.0/16 to any proto udp`).

### Quick start
```powershell
.\gopro scan
```
lists the cameras in range and their 4-digit IDs. Then set up each camera once (see below) and use
`.\gopro run`. The router login is already saved in `wifi.json`, so setup won't ask for it.

**Set cameras up from one laptop only.** Setting a camera up again, on any laptop, gives it a new
login, so the laptop that had it before must run `setup` for it again.

### Prepare
1. Charge the camera, insert an SD card, update its firmware.
2. Turn on the travel router and connect the laptop to it.
3. On the camera: Preferences > Wireless Connections > Connect Device > GoPro Quik app
   (this puts it in Bluetooth pairing mode).

### Set up each camera (once)
```powershell
.\gopro setup FrontCam --serial 1234
```
Give each camera its own name. With several cameras switched on, add `--serial` and the
last 4 digits of its serial number so the right one is paired. It asks for the router's Wi-Fi password, unless `wifi.json` holds it (see below). Run it again if the camera's address changes.

### Run
```powershell
.\gopro run
```
This opens every camera you have set up. Add names (`run FrontCam`) to open only some.
The window adds a tile as each camera connects and resizes its grid to fit. Click it, then press
**R** to start and stop all connected cameras and **Q** to quit. Files from the same recording share
a run number. A warning names any camera that was offline and did not start.
If Windows Firewall asks, allow Python on the network type your router is listed as.

Files are saved to `recordings\` as `FrontCam_YYYY-MM-DD_run01.MP4`.

### Renaming a camera
Click a camera's name in the top-left of its tile, type the new name and press **Enter** (**Esc**
cancels). Names may use letters, numbers, `-` and `_`, and can't be changed while recording.
The new name is saved and used in file names from then on; earlier files keep their old names.

### Counting takes
A **run** is one recording (R to start, R to stop). A **take** is one pose attempt inside a run:
press **Space** each time someone blocks a camera to separate takes, or **U** to undo the last one.
The bottom of the window shows both counts. Each take is saved to `recordings\\takes.csv` with its
approximate position (within a second or two) in every camera's video.

### What to note during the test
- Does the live view keep moving while recording? (The terminal prints frames/s on stop.)
- How far from the router does it still work?
- How long does the file copy take, and how fast does the battery drain?

### If something fails
- **Camera unreachable:** turn off "AP isolation" / "client isolation" on the router, and don't use its guest network.
- **Laptop leaves the router:** Windows may switch to a network with internet. Turn off auto-connect for other networks.
- **Setup can't find the Wi-Fi name:** check that the router's 2.4 GHz band is on.
- **"No live view":** check Windows Firewall first. Marking the router's network as Private helps.
- **Camera address changed:** run `setup` again. It refreshes the address and keeps the login.
- **Window says "Not Responding" after stopping:** expected while files copy. Watch the terminal.

### Saving the router login (optional)
Put the router's name and password in `wifi.json` and `setup` stops asking for them. The file is plain
text, so only do this in a private repository, and change the router password if it is ever shared.
