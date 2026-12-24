#!/bin/sh
# Full check of a release: clean build, package, install into an empty profile, run everything on it.
cd "$(dirname "$0")/.." || exit 1
set -e
pwsh -NoProfile -File scripts/package.ps1
python tests/test_engine.py
ZIP=$(ls dist/native_sculpt-*.zip | tail -1)
export NS_PROFILE=.testprofile/installed NS_INSTALLED=1
rm -rf .testprofile/installed; mkdir -p .testprofile/installed
export BLENDER_USER_RESOURCES="$(cygpath -m "$PWD")/$NS_PROFILE"
"/c/Program Files/Blender Foundation/Blender 5.2/blender.exe" --command extension install-file -r user_default --enable "$(cygpath -w "$PWD/$ZIP")"
sh scripts/blender.sh tests/test_blender.py | grep -E "^(PASS|FAIL|BLENDER|EXIT|\w*Error)"
sh scripts/blender.sh tests/test_blender.py --gpu-backend vulkan | grep -E "^(PASS|FAIL|BLENDER|EXIT|\w*Error)"
sh scripts/blender.sh tests/bench_viewport.py | grep -v "Warning: 1"
