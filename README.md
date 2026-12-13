# PeekBead

A touchscreen dashboard for Raspberry Pi 4. Follow Jellyfin playback with album art, progress, and player controls, or use the Services screen to check HTTP endpoints on your network. Open PeekBead as a native Slint app or in Chromium.

[Install on Pi](#install-on-a-raspberry-pi-4) · [Update over SSH](#refresh-peekbead-over-ssh) · [Connect Jellyfin](#connect-jellyfin) · [Try on macOS](#try-it-on-macos)

![PeekBead playing a sample track at the original Touch Display’s 800 × 480 resolution.](docs/now-playing.png)

## Install on a Raspberry Pi 4

1. Make sure your Pi can reach your Jellyfin server. Use a 64-bit desktop installation with ARM64 userspace. Connect the original touchscreen to the Pi 4’s DSI **DISPLAY** connector and set its orientation in your desktop display settings. [Touch Display setup](https://www.raspberrypi.com/documentation/accessories/display.html)
2. Clone the repo for the desktop shortcut and service files.

   ```sh
   git clone https://github.com/elav000/peekbead.git ~/peekbead
   ```

3. Download `peekbead-ubuntu-22.04-arm` from a successful [GitHub Actions build](https://github.com/elav000/peekbead/actions/workflows/ci.yml), or [build from source](#build-from-source). For the download, extract the ZIP and the tar archive inside. Run these commands from the extracted folder.

   ```sh
   install -Dm755 peekbead-slint ~/.local/bin/peekbead-slint &&
     install -Dm755 peekbead ~/.local/bin/peekbead
   ```

   If the downloaded app reports missing graphics libraries, install `libgl1 libegl1 libfontconfig1 libxkbcommon0 libxkbcommon-x11-0` with apt.
4. Run `sh ~/peekbead/deploy/install-native-shortcut.sh`, then open **PeekBead** from the desktop. It opens fullscreen. Press **Esc** to leave fullscreen. If you prefer Chromium, see [Browser mode](#browser-mode).

### Build from source

Install [Rust 1.95 or newer](https://www.rust-lang.org/tools/install) and the Pi build packages, then build from the checkout.

```sh
sudo apt install build-essential cmake pkg-config libfontconfig1-dev \
  libgl1-mesa-dev libwayland-dev libx11-xcb-dev libxcb1-dev \
  libxkbcommon-dev libxkbcommon-x11-dev

cd ~/peekbead &&
  cargo build --locked --release --workspace &&
  install -Dm755 target/release/peekbead-slint ~/.local/bin/peekbead-slint &&
  install -Dm755 target/release/peekbead ~/.local/bin/peekbead
```

## Refresh PeekBead over SSH

Close the native window if it’s open. Pull the update as your Pi desktop user.

```sh
cd ~/peekbead && git pull --ff-only
```

Replace both binaries using the matching ARM64 download or the [source build commands](#build-from-source). The update reads your existing Jellyfin connection, pinned device, and display settings from `~/.config/peekbead/`.

- **Desktop app** · Reopen the shortcut. If you’re switching from the old browser service, run `systemctl --user disable --now peekbead.service` once to free port 8765, then create the shortcut as in step 4.
- **Existing Chromium service** · Install the updated unit and reload Chromium after the restart.

  ```sh
  install -D -m 644 deploy/peekbead.service ~/.config/systemd/user/peekbead.service &&
    systemctl --user daemon-reload &&
    systemctl --user restart peekbead.service
  ```

Check either display over SSH with `curl -fsS http://127.0.0.1:8765/health`. Expect `{"ready":true}`.

## Connect Jellyfin

1. Enable **Quick Connect** on your Jellyfin server. If Jellyfin sees the Pi as remote, check the account’s remote access permissions. [Quick Connect](https://jellyfin.org/docs/general/server/quick-connect/) · [Networking](https://jellyfin.org/docs/general/post-install/networking/)
2. In PeekBead, go to **Settings → Jellyfin → Connection** and enter the server URL. Approve the code from **Settings → Quick Connect** in Jellyfin.
3. Open **Devices**, select a player, and optionally pin it or give it a nickname.

Using an admin account requires **Allow administrator sign-in**. To see devices from other accounts, enable shared device discovery. Non-admin accounts also need Jellyfin’s **Allow remote control of other users** permission. [Jellyfin user permissions](https://jellyfin.org/docs/general/server/users/adding-managing-users/)

Quick Connect saves the access token in `~/.config/peekbead/connection.json` by default. The file stores the token in plaintext with owner-only `0600` permissions. An admin token carries admin access.

- **Settings** has themes, cover layouts and styling, title scrolling, and clock and weather options. Tap a blank area to reveal the controls during playback. [Weather by Open-Meteo](https://open-meteo.com/)
- **Modules → Services → Manage services** adds health URLs for your NAS, containers, or other home services.
- **Settings → Jellyfin → Updates** pauses polling. Playback checks also pause when no visible screen is following Jellyfin. Players that support Jellyfin remote control get previous, play/pause, and next buttons.

## Browser mode

Open [the local display](http://127.0.0.1:8765) in Chromium while the native app is running, or run `~/.local/bin/peekbead` for browser-only use.

To start the browser service at login, run this from the checkout.

```sh
install -D -m 644 deploy/peekbead.service ~/.config/systemd/user/peekbead.service &&
  systemctl --user daemon-reload &&
  systemctl --user enable --now peekbead.service
```

Use `peekbead-slint --connect` to attach a native window to the running service. For optional Labwc browser autostart, add `"$HOME/peekbead/deploy/launch-kiosk.sh" &` to `~/.config/labwc/autostart`.

## Try it on macOS

With [Rust 1.95 or newer](https://www.rust-lang.org/tools/install), run from the checkout.

```sh
cargo run --locked -p peekbead-slint -- --demo
```

Choose **Devices → Desk Speakers** for the demo album art, or view the same demo in [your browser](http://127.0.0.1:8765).

## Development and credits

The Rust service lives in [server/](server/), the Slint app in [native/](native/), and the browser UI in [web/](web/). See the [original spec](docs/Spec.md) for design notes.

<details>
<summary>Architecture diagram</summary>

![PeekBead’s native and browser interfaces connect to a local Rust service that handles Jellyfin, service checks, weather, and settings.](docs/architecture.svg)

[Editable Excalidraw drawing](docs/architecture.excalidraw) · [Diagram source](docs/architecture.flow.json)

</details>

The themes and codec badge draw on [Spotifast](https://github.com/crmne/spotifast), [FastFrame](https://github.com/crmne/fastframe), and [Tumlo](https://github.com/elav000/tumlo). The screenshot uses fictional playback and generated cover art.

[MIT License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
