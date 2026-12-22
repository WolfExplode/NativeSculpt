# Clean or incremental build of the engine DLL. Usage: scripts/build.ps1 [-Clean]
param([switch]$Clean)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
if ($Clean) {
  if (Test-Path "$root/build") { Remove-Item "$root/build" -Recurse -Force }
  if (Test-Path "$root/native_sculpt/ns_engine.dll") { Remove-Item "$root/native_sculpt/ns_engine.dll" }
}
$args2 = @('-S', $root, '-B', "$root/build", '-G', 'Visual Studio 17 2022', '-A', 'x64')
& cmake @args2 | Select-Object -Last 2
& cmake --build "$root/build" --config Release
if ($LASTEXITCODE) { throw 'build failed' }
Get-Item "$root/native_sculpt/Release/ns_engine.dll" -ErrorAction SilentlyContinue | Move-Item -Destination "$root/native_sculpt/ns_engine.dll" -Force
Get-Item "$root/native_sculpt/ns_engine.dll" | Select-Object Name, Length
