#!/bin/sh
# run_random.sh - shuffled fullscreen photo slideshow (the random.exe port).
#
#   ./run_random.sh FOLDER [SECONDS]
#
# Same viewer, same keys, only the order differs: photoshow.py --random.

HERE=$(cd "$(dirname "$0")" && pwd)
[ -d "$HOME/heic_tools/lib" ] && PYTHONPATH="$HOME/heic_tools/lib${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
exec python3 "$HERE/photoshow.py" "$@" --random
