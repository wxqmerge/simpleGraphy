#!/bin/sh
# run_slideshow.sh - sequential fullscreen photo slideshow (the slideshow.exe port).
#
#   ./run_slideshow.sh FOLDER [SECONDS]
#   ./run_slideshow.sh FOLDER 8 --start IMG_1234
#   SDL_VIDEODRIVER=dummy ./run_slideshow.sh FOLDER --shot /tmp/frame.png
#
# Needs a display for real use: a monitor plus an X session, or
#   SDL_VIDEODRIVER=kmsdrm   with the user in the video/render groups.
# PYTHONPATH is pointed at the isolated Pillow + pillow-heif so HEIC works too;
# remove that line if you have your own Pillow >= 9.1.

HERE=$(cd "$(dirname "$0")" && pwd)
[ -d "$HOME/heic_tools/lib" ] && PYTHONPATH="$HOME/heic_tools/lib${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
exec python3 "$HERE/photoshow.py" "$@"
