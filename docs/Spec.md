# Jellyfin Display — Raspberry Pi touchscreen kiosk

Historical design reference. See the [README](../README.md) for current behavior and setup.

## Goal

Build a touchscreen kiosk for the Raspberry Pi 4 and original Raspberry Pi 7-inch Touch Display v1.1. Target an 800 × 480 landscape viewport. Jellyfin is the default built-in module, and the kiosk can switch between Jellyfin and other home dashboards. The Pi reaches Jellyfin and home services over Tailscale.

## Technology and deployment

- Python with Starlette and dependencies managed with uv. Vanilla HTML, CSS and JavaScript. Persist settings to local files.
- Preview on macOS at 800 × 480 with demo data. Deploy with Raspberry Pi OS Desktop, Chromium kiosk mode, a systemd user service, and labwc autostart.
- Serve the kiosk on loopback. The backend calls home services at the configured tailnet URLs. Keep Jellyfin credentials on the Pi.
- Verify the mounted panel’s landscape orientation, touch alignment, and reboot behavior on the physical hardware. [Raspberry Pi Touch Display documentation](https://www.raspberrypi.com/documentation/accessories/display.html)

## Modules

- **Jellyfin.** A read-only now-playing screen for one manually selected playback device, with persistent pinning, local device nicknames and album covers for music. Movie and TV views use a text layout.
- **Services.** Check user-configured HTTP(S) URLs from the Pi and show reachability, HTTP status and response time. A later module could show NAS storage, backup freshness or container metrics through the respective service’s API.
- Use shared navigation, themes, and settings. New built-in modules contribute a screen and browser-safe state through the shared backend. Restore the last screen in the Chromium kiosk profile.
- Keep the clock and optional current weather in the shared header. Offer 12-hour digital, 24-hour digital, and analog clock styles. Weather uses a city selected on the kiosk and refreshes every 15 minutes.

## Jellyfin authentication and sessions

- First-run setup and reauthentication use interactive Quick Connect. Enter the Jellyfin base URL on the display and approve the short code while signed in to the intended account on another Jellyfin client. Administrator sign-in requires an explicit choice in setup. Persist the resulting user token in a restricted local file. Support revocation through Jellyfin and reauthorization on the display.
- Jellyfin’s plain `GET /Sessions` limits non-admin visibility to the account’s own sessions and sessions with no user. Preserve this scope in the kiosk for administrators until shared discovery is enabled. For non-admin shared discovery, require Jellyfin’s permission to control other users and use `controllableByUserId` to find the devices the account can control. Administrator shared discovery uses the full session list.
- Jellyfin restricts the registered-device inventory. Keep a local cache of devices reported during the running process and persist the pinned device’s identity and label. A device absent from a successful sessions response is **not reporting**. A failed server request gives a separate server status.
- Verify the actual target device with the selected account and Jellyfin version. Device identity uses `DeviceId`. Display names may change and session IDs are transient. Where multiple sessions on one device report active playback, show an ambiguity state.

[Jellyfin Quick Connect](https://jellyfin.org/docs/general/server/quick-connect/) · [Jellyfin session filtering](https://github.com/jellyfin/jellyfin/blob/v12.4/Emby.Server.Implementations/Session/SessionManager.cs) · [Jellyfin device API authorization](https://github.com/jellyfin/jellyfin/blob/v12.4/Jellyfin.Api/Controllers/DevicesController.cs)

## Playback and visual design

- Provide an explicit device picker showing the name, client, user and playing title where available. Nicknames are saved against the device ID on the kiosk and can be reset to the Jellyfin name. A pinned device stays selected when idle or missing, and playback reappears automatically. Unpin to change devices. Without a pin, keep the manual selection for the current app run.
- Use Jellyfin’s session metadata for movies, episodes and music. Prioritize series, season and episode number, and episode title for TV. Show track, artist and album for music. Leave unavailable diagnostics blank and use reported output when transcoding.
- Poll Jellyfin about every four seconds. Push normalized snapshots over WebSocket and recover with reconnect backoff. Interpolate progress with monotonic time, freeze on pause, reconcile seeks, cap extrapolation after stale reports, and clamp progress to known runtime. Handle live sessions and missing duration.
- Fetch resized music covers only for the selected session. Serve them from the kiosk and cache them in the browser. Keep the Jellyfin token on the backend.
- Use a charcoal Jellyfin theme with purple accent, large text, and touch targets sized for the kiosk. Offer persistent theme selection with the eight palettes available in Tumlo and a Jellyfin default. Keep the main Jellyfin screen within 800 × 480.
- Center the art and metadata in the space above one footer row. Place the device name at the left, progress in the middle, and stream details at the right. Keep the clock and weather visible when the overlaid header controls fade during playback.
- Remote controls can be considered separately after checking Jellyfin permissions and client support.

## Acceptance checks

- Pin one device with four concurrent streams. Verify a device can change session IDs, go idle or stop reporting and resume without the display switching to another device.
- Restart the kiosk and verify the pin and theme survive. Pause, resume and seek while watching progress.
- Verify 800 × 480 layout and touch on the original display. Check long titles, missing duration and unavailable diagnostics.
- Interrupt server access and confirm the app recovers. Revoke the token and confirm Quick Connect can restore access.
- Check that the browser receives no user access token or Quick Connect exchange secret.
- Switch to Services, add a tailnet endpoint, and confirm its state recovers when the endpoint returns.
