#!/bin/sh
# Run a test script in an isolated Blender profile: scripts/blender.sh [-b] script.py [blender options] [-- args]
# On OpenGL, the main target, unless the options say --gpu-backend vulkan.
cd "$(dirname "$0")/.." || exit 1
export BLENDER_USER_RESOURCES="$(cygpath -m "$PWD")/${NS_PROFILE:-.testprofile}"
mkdir -p "$BLENDER_USER_RESOURCES"
bg=""; [ "$1" = "-b" ] && { bg="-b"; shift; }
s="$1"; shift
exec "/c/Program Files/Blender Foundation/Blender 5.2/blender.exe" $bg --python-exit-code 1 --enable-event-simulate \
  --gpu-backend opengl --gpu-vsync off --no-window-focus -p 0 0 1920 1080 --python "$s" "$@" 2>&1
