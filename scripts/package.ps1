# Clean build, then dist/native_sculpt-<version>.zip, installable in Blender 5.2.
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
# Never load the user's own Blender profile or add-ons.
$env:BLENDER_USER_RESOURCES = "$root/.testprofile/package"
New-Item -ItemType Directory -Force $env:BLENDER_USER_RESOURCES | Out-Null
& "$PSScriptRoot/build.ps1" -Clean
New-Item -ItemType Directory -Force "$root/dist" | Out-Null
Copy-Item "$root/LICENSE", "$root/THIRD_PARTY.md" "$root/native_sculpt"
try {
  & 'C:\Program Files\Blender Foundation\Blender 5.2\blender.exe' --factory-startup --command extension build --source-dir "$root/native_sculpt" --output-dir "$root/dist"
  if ($LASTEXITCODE) { throw 'packaging failed' }
} finally { Remove-Item "$root/native_sculpt/LICENSE", "$root/native_sculpt/THIRD_PARTY.md" }
