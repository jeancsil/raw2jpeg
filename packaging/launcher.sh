#!/bin/sh
# Contents/MacOS/raw2jpeg — the bundle's executable.
# Finder launches this with launchd's bare PATH (no Homebrew bin dirs),
# so the GPU helper's absolute location is passed explicitly here rather
# than relying on `which` to find it.
export RAW2JPEG_GPU_HELPER="@GPU_HELPER@"
exec "@PYTHON@" -m raw2jpeg.gui "$@"
