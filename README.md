# PeekBead

A Raspberry Pi 4 touchscreen kiosk with two screens. **Jellyfin** follows one playback device at a time and shows its progress, with album covers for music when Jellyfin has them. **Services** checks the HTTP endpoints you choose from the Pi. Display settings include the Jellyfin palette and Tumlo-inspired themes.

![PeekBead showing a sample track at 800 × 480, with album art, playback progress, and the clock.](docs/now-playing.png)

## Preview on macOS

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run this from the project directory.

```sh
uv sync --locked --python 3.12
uv run --locked --python 3.12 python -m peekbead --demo
```

Open [the local display](http://127.0.0.1:8765) in a browser. Use an 800 × 480 viewport to preview the original Touch Display. Demo mode includes four active playback sessions, an idle device, and sample services.

## Connect to your home Jellyfin server

1. Make sure the device running the display can connect to your Jellyfin server.
2. On Jellyfin, enable Quick Connect. Give your account access from the Pi according to your Jellyfin network settings. If Jellyfin treats the Pi as remote, its global and user-specific remote access settings both apply. [Quick Connect](https://jellyfin.org/docs/general/server/quick-connect/) · [Jellyfin networking](https://jellyfin.org/docs/general/post-install/networking/)
3. Run the display without `--demo`. Tap **Set up Quick Connect**, enter the Jellyfin URL, and request a code. If you use an admin account, check **Allow administrator sign-in** before requesting the code. On another device, sign in to Jellyfin with that account and enter the code in **Settings → Quick Connect**. The kiosk saves the account’s token in a local file with mode 0600. An administrator token has administrator access on Jellyfin.
4. To see playback from other Jellyfin accounts, check **See other users’ devices**. Non-admin accounts also need Jellyfin’s **Allow remote control of other users** permission and can see the clients Jellyfin makes available for remote control. [Session access rules](https://github.com/jellyfin/jellyfin/blob/v12.4/Emby.Server.Implementations/Session/SessionManager.cs) · [Jellyfin user permissions](https://jellyfin.org/docs/general/server/users/adding-managing-users/)
5. Tap the header gear and choose **Devices**, select a device, and tap **Pin selected device**. The kiosk saves the pin by device ID. It stays on that device when playback stops, the device drops out of the session list, or the Pi restarts.

From **Devices**, select a device and tap **Rename device** to set a nickname for this kiosk. **Use Jellyfin name** restores the original label. The kiosk keeps the same device ID and pin when the nickname changes.

The kiosk checks playback about every four seconds while at least one visible browser tab is showing the Jellyfin module. It stops when the last viewer switches modules, hides the tab, or leaves the page. Returning to Jellyfin triggers an immediate check.

Use **Settings → Jellyfin → Updates** to pause or resume playback checks and artwork requests. The setting persists across restarts.

The header gear opens **Devices**, **Modules**, and **Settings**. While media is playing or paused, the header controls fade after five seconds of inactivity. Tap a blank spot in the header to hide the controls immediately or show them again. The clock brings the controls back. Tapping the title or artist line replays overflowing text. The footer shows the device and a badge for the codec, bit depth, and sample rate when Jellyfin reports them.

Open **Settings → Album cover** to preview and save the image fit, corner radius, and edge softness. **Fill square** crops the edges of rectangular covers to fill the tile. **Show entire cover** fits the full image inside it.

Under **Settings → Layout**, choose **Large cover** to fill the main area with album artwork and show the track title above the playback controls. Large cover hides weather, date, and clock. Tap a blank part of the display to bring back the header controls. **Side by side** is the default and also appears when a cover is unavailable. The header overlays either layout when visible.

Track titles stay on one line and shrink within a readable range. In **Settings → Title scrolling**, choose **Once**, **Twice**, or **Continuous** and adjust the speed. **Once** is the default. An overflowing artist line scrolls once. Tap or click either line to replay it. When your system reduces motion, a tap reveals the rest of the text without animation. When Jellyfin has the album’s release year, it appears alongside the artist and album.

When the selected music player supports Jellyfin remote control, **Previous**, **Play/Pause**, and **Next** appear above the centered progress bar. The commands go to the player you’re following.

Open **Settings → Clock & weather** to choose a 12-hour, 24-hour, or analog clock. Find your city and save it to show current weather on every module. Weather, the local date, and the clock stay visible at the far right. The display refreshes current conditions every 15 minutes. Clear the city to hide the weather widget. [Weather data by Open-Meteo](https://open-meteo.com/)

The kiosk web server listens on `127.0.0.1:8765`.

To sign in again or change servers, open **Settings → Jellyfin → Connection**. To revoke an old connection from Jellyfin, remove the matching **Now Playing Display** entry from Jellyfin’s Devices page. Settings default to `~/.config/peekbead/`. Set `PEEKBEAD_HOME` to use another local directory.

## Add home services

Open **Modules → Services → Manage services**. Add a friendly name and an HTTP(S) health URL for each NAS or container endpoint you want to check. The Pi checks the address every 30 seconds. It reports whether the endpoint answered, whether it required sign-in, and the HTTP status. Use a dedicated health endpoint for application checks. A sign-in page can return HTTP 200 even when a service behind it has a problem.

### Add a built-in module

Register the module in `Display.features` with its browser-safe snapshot, optional collector, and command handlers. Keep credentials and raw provider responses in the backend. Collectors run independently and retry after unexpected failures. Give the module a degraded state so the display can show when its data is unavailable.

Add the screen markup and a module file under `peekbead/static/`, then register its factory in `builtInScreens`. The shell owns navigation, the WebSocket, themes, the dialog, and which footer is visible. Each module owns its screen, optional footer content, and settings panels. Use Services as a small example.

The [original spec](docs/Spec.md) records the initial design and acceptance checks for reference.

## Install on a Raspberry Pi 4

1. Install Raspberry Pi OS with the Desktop for a Pi 4. Connect the original 7-inch Touch Display to the Pi 4’s DSI **DISPLAY** connector. In **Preferences → Control Centre → Screens**, set the screen orientation for your enclosure and check that touch follows the picture at each corner. [Original Touch Display setup](https://www.raspberrypi.com/documentation/accessories/display.html)
2. Install [uv](https://docs.astral.sh/uv/getting-started/installation/). If Chromium or curl are missing, install them with `sudo apt install chromium curl`. Run the following as the same user that logs into the desktop.

   ```sh
   git clone https://github.com/elav000/peekbead.git ~/peekbead
   cd ~/peekbead
   uv sync --locked --python /usr/bin/python3
   install -D -m 644 deploy/peekbead.service ~/.config/systemd/user/peekbead.service
   systemctl --user daemon-reload
   systemctl --user enable --now peekbead.service
   ```

### Open PeekBead manually

On the Pi’s desktop, open [http://127.0.0.1:8765](http://127.0.0.1:8765) in Chromium. Tap PeekBead’s **Fullscreen** icon in the header to enter or exit fullscreen. If the header controls have faded, tap the clock or a blank part of the display to show them again.

You can also use **F11** or the fullscreen icon beside **Zoom** in Chromium’s **⋮** menu. Use the browser’s controls to exit fullscreen started that way. You can stop here for manual use.

### Check the service over SSH

Run these commands on the Pi as the user who installed the service.

```sh
systemctl --user is-active peekbead.service
curl -fsS http://127.0.0.1:8765/health
```

The first command should print `active`. The second should return `{"ready":true}`. If either check fails, read the recent logs with `journalctl --user -u peekbead.service -n 50 --no-pager`.

### Update PeekBead over SSH

Run this from an SSH session on the Pi as the user who installed PeekBead.

```sh
cd ~/peekbead &&
  git pull --ff-only &&
  uv sync --locked --python /usr/bin/python3 &&
  systemctl --user restart peekbead.service
```

Reload the PeekBead page in Chromium after the service restarts.

### Optional Chromium autostart

Use this section if you want Chromium to open PeekBead in kiosk mode automatically when the Labwc desktop session starts. Add this line to `~/.config/labwc/autostart`.

```sh
"$HOME/peekbead/deploy/launch-kiosk.sh" &
```

The launcher waits for PeekBead before opening Chromium. Log out and back in to try it. Enable desktop autologin if you want the display to open after a reboot without signing in. Press **Alt+F4** to exit Chromium. Remove the autostart line to return to manual use. [Raspberry Pi Chromium kiosk guide](https://www.raspberrypi.com/tutorials/how-to-use-a-raspberry-pi-in-kiosk-mode/)

## Credits

The optional palettes are adapted from the FastFrame theme presets used by Spotifast and its Tumlo fork. Spotifast also inspired the playback format badge. [Spotifast](https://github.com/crmne/spotifast) · [FastFrame](https://github.com/crmne/fastframe) · [Tumlo](https://github.com/elav000/tumlo)

The README screenshot uses fictional playback data and cover art generated for the demo with OpenAI ImageGen.

## License

PeekBead is licensed under the [MIT License](LICENSE). See the [third-party notices](THIRD_PARTY_NOTICES.md) for the theme palettes.
