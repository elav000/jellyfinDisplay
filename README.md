# Jellyfin Display

A Raspberry Pi 4 touchscreen kiosk with two screens. **Jellyfin** follows one playback device at a time and shows its progress, with album covers for music when Jellyfin has them. **Services** checks the HTTP endpoints you choose from the Pi, including endpoints you reach over Tailscale. Display settings include the Jellyfin palette and Tumlo-inspired themes.

![Jellyfin Display showing a sample track at 800 × 480, with album art, playback progress, and the clock.](docs/now-playing.png)

## Preview on macOS

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run this from the project directory.

```sh
uv sync --locked --python 3.12
uv run --locked --python 3.12 python -m jellyfin_display --demo
```

Open [the local display](http://127.0.0.1:8765) in a browser. Use an 800 × 480 viewport to preview the original Touch Display. Demo mode includes four active playback sessions, an idle device, and sample services.

## Connect to your home Jellyfin server

1. Join the Pi to your tailnet. From the Pi, check that the Jellyfin URL resolves and opens. Use the tailnet HTTPS address if you already have [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) or another HTTPS proxy in front of Jellyfin. You can also use the server’s MagicDNS name with its Jellyfin port, such as `http://media-server:8096`. Include any Jellyfin base path such as `/jellyfin`. [Tailscale setup](https://tailscale.com/docs/how-to/quickstart) · [Jellyfin’s Tailscale guide](https://jellyfin.org/docs/general/post-install/networking/tailscale/)
2. On Jellyfin, enable Quick Connect. Give your account access from the Pi according to your Jellyfin network settings. If Jellyfin treats the Pi as remote, its global and user-specific remote access settings both apply. [Quick Connect](https://jellyfin.org/docs/general/server/quick-connect/) · [Jellyfin networking](https://jellyfin.org/docs/general/post-install/networking/)
3. Run the display without `--demo`. Tap **Set up Quick Connect**, enter the Jellyfin URL, and request a code. If you use an admin account, check **Allow administrator sign-in** before requesting the code. On another device, sign in to Jellyfin with that account and enter the code in **Settings → Quick Connect**. The kiosk saves the account’s token in a local file with mode 0600. An administrator token has administrator access on Jellyfin.
4. To see playback from other Jellyfin accounts, check **See other users’ devices**. Non-admin accounts also need Jellyfin’s **Allow remote control of other users** permission and can see the clients Jellyfin makes available for remote control. The kiosk only observes playback. [Session access rules](https://github.com/jellyfin/jellyfin/blob/v12.4/Emby.Server.Implementations/Session/SessionManager.cs) · [Jellyfin user permissions](https://jellyfin.org/docs/general/server/users/adding-managing-users/)
5. Open **Devices**, select a device, and tap **Pin selected device**. The kiosk saves the pin by device ID. It stays on that device when playback stops, the device drops out of the session list, or the Pi restarts.

From **Devices**, select a device and tap **Rename device** to set a nickname for this kiosk. **Use Jellyfin name** restores the original label. The kiosk keeps the same device ID and pin when the nickname changes.

While playback is active, the header controls fade after five seconds of inactivity. Tap a blank spot in the header to hide the controls immediately or show them again. The clock stays visible and also brings the controls back. Tapping the title or artist line replays overflowing text. The footer shows the playback method and a badge for the codec, bit depth, sample rate, and bitrate when Jellyfin reports them.

Open **Settings → Album cover** to preview and save the image fit, corner radius, and edge softness. **Fill square** crops the edges of rectangular covers to fill the tile. **Show entire cover** fits the full image inside it.

Track titles stay on one line and shrink within a readable range. In **Settings → Title scrolling**, choose **Once**, **Twice**, or **Continuous** and adjust the speed. **Once** is the default. An overflowing artist line scrolls once. Tap or click either line to replay it. When your system reduces motion, a tap reveals the rest of the text without animation. When Jellyfin has the album’s release year, it appears alongside the artist and album.

Open **Settings → Clock & weather** to choose a 12-hour, 24-hour, or analog clock. Find your city and save it to show current weather beside the clock on every module. The clock sits at the far right and uses the kiosk’s local time. The display refreshes current conditions every 15 minutes. Clear the city to hide the widget. [Weather data by Open-Meteo](https://open-meteo.com/)

The kiosk web server listens on `127.0.0.1:8765`. Tailscale is the route from the Pi to your home services.

To sign in again or change servers, open **Settings → Jellyfin connection**. To revoke an old connection from Jellyfin, remove the matching **Now Playing Display** entry from Jellyfin’s Devices page. Settings default to `~/.config/jellyfin-display/`. Set `JELLYFIN_DISPLAY_HOME` to use another local directory.

## Add home services

Open **Modules → Services → Manage services**. Add a friendly name and an HTTP(S) health URL for each NAS or container endpoint you want to check. The Pi checks the address every 30 seconds. It reports whether the endpoint answered, whether it required sign-in, and the HTTP status. Use a dedicated health endpoint for application checks. A sign-in page can return HTTP 200 even when a service behind it has a problem.

To add another built-in screen, add its data collection in the Python backend and expose a browser-safe snapshot through the shared WebSocket. Add the screen and its selector to the kiosk interface. The theme, settings dialog, connection handling, and footer are shared.

## Run at boot on a Raspberry Pi 4

1. Install Raspberry Pi OS with the Desktop for a Pi 4. Connect the original 7-inch Touch Display to the Pi 4’s DSI **DISPLAY** connector. In **Preferences → Control Centre → Screens**, set the screen orientation for your enclosure and check that touch follows the picture at each corner. Set desktop autologin for the kiosk user and disable screen blanking if the display should stay visible. [Original Touch Display setup](https://www.raspberrypi.com/documentation/accessories/display.html) · [Raspberry Pi Chromium kiosk guide](https://www.raspberrypi.com/tutorials/how-to-use-a-raspberry-pi-in-kiosk-mode/)
2. Copy this project into `~/jellyfinDisplay` on the Pi and install [uv](https://docs.astral.sh/uv/getting-started/installation/). If Chromium or curl are missing, install them with `sudo apt install chromium curl`. Run the following as the same user that logs into the desktop.

   ```sh
   cd ~/jellyfinDisplay
   uv sync --locked --python /usr/bin/python3
   install -D -m 644 deploy/jellyfin-display.service ~/.config/systemd/user/jellyfin-display.service
   systemctl --user daemon-reload
   systemctl --user enable --now jellyfin-display.service
   ```

3. Add the following line to `~/.config/labwc/autostart`. The launcher waits for the local backend before starting Chromium.

   ```sh
   "$HOME/jellyfinDisplay/deploy/launch-kiosk.sh" &
   ```

4. Log out and back in or reboot. The screen should open to Jellyfin setup. Check that the kiosk fills the screen, the touch targets register, and the display recovers after reconnecting to Tailscale. The last module choice is saved in Chromium’s kiosk profile.

Check backend logs with `journalctl --user -u jellyfin-display.service -e`. After updating the project, run `uv sync --locked --python /usr/bin/python3` and `systemctl --user restart jellyfin-display.service`. To exit Chromium for troubleshooting, use Alt+F4 with a keyboard. To stop it launching next login, remove the kiosk line from `~/.config/labwc/autostart`.

## Credits

The optional palettes are adapted from the FastFrame theme presets used by Spotifast and its Tumlo fork. Spotifast also inspired the playback format badge. [Spotifast](https://github.com/crmne/spotifast) · [FastFrame](https://github.com/crmne/fastframe) · [Tumlo](https://github.com/elav000/tumlo)

The README screenshot uses fictional playback data and cover art generated for the demo with OpenAI ImageGen.

## License

Jellyfin Display is licensed under the [MIT License](LICENSE). See the [third-party notices](THIRD_PARTY_NOTICES.md) for the theme palettes.
