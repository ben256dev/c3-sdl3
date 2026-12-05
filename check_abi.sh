#!/bin/sh
# Compares every struct layout, constant and function in sdl3/ with an SDL's headers.
#
# Usage: ./check_abi.sh [SDL_DIR]   (default: vendored/SDL; any directory with include/SDL3/SDL.h)
#
# Only the headers are needed: the check compiles small C and C3 programs that never call SDL.
set -eu
dir="$(cd "$(dirname "$0")" && pwd)"
python3 -I "$dir/check_abi.py" "$dir/sdl3" "${1:-$dir/vendored/SDL}"
