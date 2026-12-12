#!/bin/sh
set -eu

url=http://127.0.0.1:8765
until curl --silent --fail --max-time 2 "$url/health" >/dev/null; do
    sleep 2
done

profile="${XDG_DATA_HOME:-$HOME/.local/share}/jellyfin-display/chromium"
exec chromium --kiosk --no-first-run --noerrdialogs --user-data-dir="$profile" "$url"
