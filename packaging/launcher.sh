#!/bin/sh
# Contents/MacOS/raw2jpeg — the bundle's executable.
# Finder launches this with no useful working directory, so everything is
# resolved from the bundle's own location.
exec "@PYTHON@" -m raw2jpeg.gui "$@"
