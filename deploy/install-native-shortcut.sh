#!/bin/sh
set -eu

if [ "$(uname -s)" != Linux ]; then
    echo 'This shortcut is for a Linux desktop.' >&2
    exit 1
fi

binary="$HOME/.local/bin/peekbead-slint"
if [ ! -x "$binary" ]; then
    echo 'Install peekbead-slint in ~/.local/bin before creating the shortcut.' >&2
    exit 1
fi

desktop=$(xdg-user-dir DESKTOP 2>/dev/null || true)
if [ -z "$desktop" ] || [ "$desktop" = "$HOME" ]; then
    desktop="$HOME/Desktop"
fi

# Exec arguments are quoted after desktop-entry string escapes are decoded.
escaped=$(printf '%s' "$binary" | sed -e 's/[\`"$]/\\&/g' -e 's/\\/\\\\/g' -e 's/%/%%/g')
shortcut="$desktop/PeekBead.desktop"
mkdir -p "$desktop"
cat > "$shortcut" <<ENTRY
[Desktop Entry]
Type=Application
Name=PeekBead
Icon=multimedia-player
Exec="$escaped" --fullscreen
Terminal=false
ENTRY
chmod +x "$shortcut"
printf '%s\n' "$shortcut"
