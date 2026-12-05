#!/bin/sh
# Regenerates sdl3/ from c3lang/vendor's SDL3 bindings and an SDL's headers.
#
# Usage: ./update.sh [VENDOR_COMMIT]                          (default: the commit below)
#        SDL_INCLUDE=path/to/SDL/include ./update.sh          (default: vendored/SDL/include)
#
# Run it after moving the vendored/SDL submodule to another SDL release, with SDL_INCLUDE for any other SDL
# (like the latest one), or with a newer vendor commit to pick up their changes. Then run ./check_abi.sh.
set -eu

commit="${1:-14d9ba2e48e24151da00ee1abefa65214648a4c9}"

dir="$(cd "$(dirname "$0")" && pwd)"
sdl_include="${SDL_INCLUDE:-$dir/vendored/SDL/include}"
if [ ! -f "$sdl_include/SDL3/SDL.h" ]; then
	echo "No SDL3/SDL.h in $sdl_include (run: git submodule update --init)" >&2
	exit 1
fi
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# Only libraries/sdl3.c3l (and the license) of the vendor repository are needed
git clone --quiet --filter=blob:none --no-checkout https://github.com/c3lang/vendor.git "$tmp/vendor"
git -C "$tmp/vendor" sparse-checkout set --no-cone /LICENSE /libraries/sdl3.c3l/
git -C "$tmp/vendor" checkout --quiet "$commit"

rm -f "$dir"/sdl3/*.c3i
python3 -I "$dir/convert_vendor_sdl3.py" "$tmp/vendor/libraries/sdl3.c3l" "$sdl_include" "$dir/sdl3"

# The bindings are the vendor library's (MIT), and their documentation is SDL's (zlib)
{
	echo "The bindings in this directory are converted from c3lang/vendor's sdl3.c3l:"
	echo
	cat "$tmp/vendor/LICENSE"
	echo
	echo
	echo "Their documentation comments are taken from SDL's headers:"
	echo
	cat "$sdl_include/../LICENSE.txt"
} > "$dir/sdl3/LICENSE"
echo "sdl3/ regenerated from c3lang/vendor $commit and $sdl_include"
