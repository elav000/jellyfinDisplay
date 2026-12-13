# PeekBead

A Raspberry Pi 4 touchscreen dashboard with a native desktop app and an optional browser interface. Both use the same Rust service. **Jellyfin** follows one playback device at a time and shows its progress, with album covers for music when Jellyfin has them. **Services** checks the HTTP endpoints you choose from the Pi. Display settings include the Jellyfin palette and Tumlo-inspired themes.

![The PeekBead browser interface showing a sample track at 800 × 480, with album art, playback progress, and the clock.](docs/now-playing.png)

## Try it on macOS

Install [Rust 1.95 or newer](https://www.rust-lang.org/tools/install), then run this from the project directory.

```sh
cargo run --locked -p peekbead-slint -- --demo
```

The native window opens at 800 × 480, the original Touch Display resolution. Demo mode includes four active sessions, an idle device, and sample services. Choose **Devices → Desk Speakers** to see sample album art. Open [the local web display](http://127.0.0.1:8765) to compare the browser interface against the same session.

The native app starts and stops its local service with the window. Use **F11** or the fullscreen button in the header to enter fullscreen and **Esc** to leave it. Pass `--port PORT` to choose a local port. To use a running PeekBead service, pass `--connect` and its port.

## Connect to your home Jellyfin server

1. Make sure the device running the display can connect to your Jellyfin server.
2. On Jellyfin, enable Quick Connect. Give your account access from the Pi according to your Jellyfin network settings. If Jellyfin treats the Pi as remote, its global and user-specific remote access settings both apply. [Quick Connect](https://jellyfin.org/docs/general/server/quick-connect/) · [Jellyfin networking](https://jellyfin.org/docs/general/post-install/networking/)
3. Run the display without `--demo`. Tap **Set up Quick Connect**, enter the Jellyfin URL, and request a code. If you use an admin account, check **Allow administrator sign-in** before requesting the code. On another device, sign in to Jellyfin with that account and enter the code in **Settings → Quick Connect**. The kiosk saves the account’s token in a local file with mode 0600. An administrator token has administrator access on Jellyfin.
4. To see playback from other Jellyfin accounts, check **See other users’ devices**. Non-admin accounts also need Jellyfin’s **Allow remote control of other users** permission and can see the clients Jellyfin makes available for remote control. [Session access rules](https://github.com/jellyfin/jellyfin/blob/v12.4/Emby.Server.Implementations/Session/SessionManager.cs) · [Jellyfin user permissions](https://jellyfin.org/docs/general/server/users/adding-managing-users/)
5. Tap the header gear and choose **Devices**, select a device, and tap **Pin selected device**. The kiosk saves the pin by device ID. It stays on that device when playback stops, the device drops out of the session list, or the Pi restarts.

From **Devices**, select a device and tap **Rename** to set a nickname for this kiosk. **Use Jellyfin device name** restores the original label. The kiosk keeps the same device ID and pin when the nickname changes.

The kiosk checks playback about every four seconds while at least one visible native window or browser tab is showing the Jellyfin module. It stops when the last viewer switches modules, minimizes the window, hides the tab, or leaves the page. Returning to Jellyfin triggers an immediate check.

Use **Settings → Jellyfin → Updates** to pause or resume playback checks and artwork requests. The setting persists across restarts.

The header gear opens **Devices**, **Modules**, and **Settings**. While media is playing or paused, the header controls fade after five seconds of inactivity. Tap a blank spot in the header to hide the controls immediately or show them again. The clock brings the controls back. Tapping the title or artist line replays overflowing text. The footer shows the device and a badge for the codec, bit depth, and sample rate when Jellyfin reports them.

Open **Settings → Album cover** to preview and save the image fit, corner radius, and edge softness. **Fill square** crops the edges of rectangular covers to fill the tile. **Show entire cover** fits the full image inside it.

Under **Settings → Layout**, choose **Large cover** to fill the main area with album artwork and show the track title above the playback controls. Large cover hides weather, date, and clock. Tap a blank part of the display to bring back the header controls. **Side by side** is the default and also appears when a cover is unavailable. The header overlays either layout when visible.

Track titles stay on one line and shrink within a readable range. In **Settings → Title scrolling**, choose **Once**, **Twice**, or **Continuous** and adjust the speed. **Once** is the default. Overflowing artist and album lines scroll once. Tap any overflowing field to replay it. With **Reduce motion** enabled, tapping reveals the rest of the text without animation. When Jellyfin has the album’s release year, it appears alongside the artist and album.

When the selected music player supports Jellyfin remote control, **Previous**, **Play/Pause**, and **Next** appear above the centered progress bar. The commands go to the player you’re following and trigger an immediate playback refresh.

Open **Settings → Clock & weather** to choose a 12-hour, 24-hour, or analog clock. Find your city and save it to show current weather on every module. Weather, the local date, and the clock stay visible at the far right. The display refreshes current conditions every 15 minutes. Clear the city to hide the weather widget. [Weather data by Open-Meteo](https://open-meteo.com/)

The kiosk web server listens on `127.0.0.1:8765`.

To sign in again or change servers, open **Settings → Jellyfin → Connection**. To revoke an old connection from Jellyfin, remove the matching **Now Playing Display** entry from Jellyfin’s Devices page. Settings default to `~/.config/peekbead/`. Set `PEEKBEAD_HOME` to use another local directory.

## Add home services

Open **Modules → Services → Manage services**. Add a friendly name and an HTTP(S) health URL for each NAS or container endpoint you want to check. The Pi checks the address every 30 seconds. It reports whether the endpoint answered, whether it required sign-in, and the HTTP status. Use a dedicated health endpoint for application checks. A sign-in page can return HTTP 200 even when a service behind it has a problem.

### Add a built-in module

The Rust service under `server/` owns provider credentials, settings, collectors, and the public display snapshot. Services shows how to implement a module with its own settings, commands, and poller. Register the module’s snapshot and commands in the display server.

The **Slint app** uses the view state in `native/src/dashboard.rs` and the view components in `native/ui/`. The **browser app** keeps its markup, styles, and modules in `web/`. Register a new browser module in `builtInScreens` and its assets in the Rust server. Both clients announce which screen they’re displaying over the same WebSocket protocol.

The [original spec](docs/Spec.md) records the initial design and acceptance checks for reference.

## Install on a Raspberry Pi 4

Already have PeekBead on your Pi? See [Refresh PeekBead over SSH](#refresh-peekbead-over-ssh).

1. Use 64-bit Raspberry Pi OS with the Desktop. Connect the original 7-inch Touch Display to the Pi 4’s DSI **DISPLAY** connector. In **Preferences → Control Centre → Screens**, set the screen orientation and check that touch follows the picture. [Original Touch Display setup](https://www.raspberrypi.com/documentation/accessories/display.html)
2. Choose an ARM64 artifact from [GitHub Actions](https://github.com/elav000/peekbead/actions/workflows/ci.yml), or build from source with Rust 1.95 or newer. For a source build, run:

   ```sh
   sudo apt install build-essential cmake pkg-config libfontconfig1-dev libgl1-mesa-dev libwayland-dev libx11-xcb-dev libxcb1-dev libxkbcommon-dev libxkbcommon-x11-dev
   git clone https://github.com/elav000/peekbead.git ~/peekbead
   cd ~/peekbead
   cargo build --locked --release --workspace
   install -Dm755 target/release/peekbead-slint ~/.local/bin/peekbead-slint
   install -Dm755 target/release/peekbead ~/.local/bin/peekbead
   ```

   For an artifact, extract the archive and install the included `peekbead-slint` and `peekbead` binaries in `~/.local/bin`. If the native app reports missing graphics libraries, install `libgl1 libegl1 libfontconfig1 libxkbcommon0 libxkbcommon-x11-0` with apt.
3. Run `sh deploy/install-native-shortcut.sh` from the checkout. Open **PeekBead** on the desktop to launch it fullscreen. The shortcut launches on demand. Press **Esc** to leave fullscreen.

If you already have the older PeekBead service at port 8765, stop it before opening the standalone native app. Existing connection, device, and appearance settings are read from the same configuration directory.

```sh
systemctl --user disable --now peekbead.service
```

### Optional browser interface

Open [http://127.0.0.1:8765](http://127.0.0.1:8765) in Chromium while the native app is running. To run the browser interface by itself, start `~/.local/bin/peekbead`. Tap the fullscreen icon in the header to enter or exit fullscreen. Tap a blank part of the display to reveal the header.

For a persistent browser service, run the following from the checkout. This installs and **enables the service at login**. When it’s running, use `peekbead-slint --connect` to open a native window attached to it.

```sh
install -D -m 644 deploy/peekbead.service ~/.config/systemd/user/peekbead.service
systemctl --user daemon-reload
systemctl --user enable --now peekbead.service
```

Check a running service over SSH with `curl -fsS http://127.0.0.1:8765/health`. The response is `{"ready":true}`. For the systemd service, use `systemctl --user status peekbead.service` to view recent logs.

### Refresh PeekBead over SSH

Close the native window if it’s open. On your first update from the Python version, install [Rust 1.95 or newer](https://www.rust-lang.org/tools/install) and the build packages listed above. Then run these commands as your Pi desktop user.

```sh
cd ~/peekbead &&
  git pull --ff-only &&
  cargo build --locked --release --workspace &&
  install -Dm755 target/release/peekbead-slint ~/.local/bin/peekbead-slint &&
  install -Dm755 target/release/peekbead ~/.local/bin/peekbead
```

You can also download `peekbead-ubuntu-22.04-arm` from a successful [GitHub Actions build](https://github.com/elav000/peekbead/actions/workflows/ci.yml) for the commit you pulled. Extract the ZIP and the tar archive inside, then install the included `peekbead-slint` and `peekbead` binaries in `~/.local/bin`.

**Use the desktop app.** If you used the old browser service, disable it once to free port 8765. Create the shortcut on your first native install, then open **PeekBead** on the Pi desktop. For later updates, reopen the existing shortcut.

```sh
systemctl --user disable --now peekbead.service  # Only if you installed the browser service
sh deploy/install-native-shortcut.sh
```

**Keep using Chromium with the service.** Install the updated unit so it starts the Rust binary, then restart the service and reload the page.

```sh
install -D -m 644 deploy/peekbead.service ~/.config/systemd/user/peekbead.service &&
  systemctl --user daemon-reload &&
  systemctl --user restart peekbead.service
```

The update reads your existing Jellyfin connection, pinned device, and display settings from `~/.config/peekbead/`. Once your chosen display is running, check it over SSH with `curl -fsS http://127.0.0.1:8765/health`. It should return `{"ready":true}`.

### Optional Chromium autostart

If you run the browser service and want Chromium to open it automatically on the Labwc desktop, add this line to `~/.config/labwc/autostart`.

```sh
"$HOME/peekbead/deploy/launch-kiosk.sh" &
```

The launcher waits for PeekBead before opening Chromium. Press **Alt+F4** to exit Chromium. Remove the autostart line to return to manual use. [Raspberry Pi Chromium kiosk guide](https://www.raspberrypi.com/tutorials/how-to-use-a-raspberry-pi-in-kiosk-mode/)

## Credits

The optional palettes are adapted from the FastFrame theme presets used by Spotifast and its Tumlo fork. Spotifast also inspired the playback format badge. [Spotifast](https://github.com/crmne/spotifast) · [FastFrame](https://github.com/crmne/fastframe) · [Tumlo](https://github.com/elav000/tumlo)

The README screenshot uses fictional playback data and cover art generated for the demo with OpenAI ImageGen.

## License

PeekBead is licensed under the [MIT License](LICENSE). See the [third-party notices](THIRD_PARTY_NOTICES.md) for the theme palettes.
