#!/bin/sh
# Build the wheels that have the native extension iommi._rust into dist/, for macOS, Linux and Windows.
# All of them are cross compiled on a Mac. It needs rustup, uv and zig (brew install zig).
#
# Run it after `uv build`: the pure python wheel is what the other platforms get, and the wheels are
# checked against it.
#
#     rust/build_wheels.sh [directory, dist by default]
set -e
cd "$(dirname "$0")/.."
dist=${1:-dist}

apple="aarch64-apple-darwin x86_64-apple-darwin"
# zig is the linker for these
other="x86_64-unknown-linux-gnu aarch64-unknown-linux-gnu x86_64-unknown-linux-musl aarch64-unknown-linux-musl x86_64-pc-windows-gnu"

# shellcheck disable=SC2086
rustup target add $apple $other

maturin() {
    uvx 'maturin>=1.17,<2' "$@"
}

for target in $apple; do
    maturin build --release --locked --target "$target" --out "$dist"
done
for target in $other; do
    maturin build --release --locked --target "$target" --zig --out "$dist"
done

uv run python rust/check_wheels.py "$dist"
