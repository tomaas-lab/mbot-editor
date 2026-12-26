#!/bin/sh
# Clear AppImage library overrides before delegating to the host system tool
# so external links open cleanly in the user's browser on Linux desktops.
unset LD_LIBRARY_PATH
unset APPIMAGE
unset APPDIR
exec "/usr/bin/${0##*/}" "$@"
