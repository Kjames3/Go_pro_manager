# Go_pro_manager
Project in which multiple go_pro cameras can be synced, controlled and viewed

## One-camera test (HERO13 Black, Wi-Fi)

`gopro_test.py` checks that one camera can be controlled through a travel router.
It has not yet been run against a real camera.

### Install (once)
```powershell
py -3.13 -m venv .venv
```
```powershell
.venv\Scripts\python -m pip install -r requirements.txt
```
If `py` is not found, use the full path to a Python 3.11-3.13 `python.exe`.

### Prepare
1. Charge the camera, insert an SD card, update its firmware.
2. Turn on the travel router and connect the laptop to it.
3. On the camera: Preferences > Wireless Connections > Connect Device > GoPro Quik app
   (this puts it in Bluetooth pairing mode).

### Set up the camera (once)
```powershell
.venv\Scripts\python gopro_test.py setup FrontCam --ssid YourRouterName
```
It asks for the router's Wi-Fi password. Run it again if the camera's address changes.

### Test
```powershell
.venv\Scripts\python gopro_test.py run FrontCam
```
Click the video window, then press **R** to start and stop recording and **Q** to quit.
If Windows Firewall asks, allow Python on the network type your router is listed as.

Files are saved to `recordings\` as `FrontCam_YYYY-MM-DD_take01.MP4`.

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
