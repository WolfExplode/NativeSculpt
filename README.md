# NativeSculpt

Blender 5.2 add-on (Windows x64) that sculpts dense meshes with a native C++ engine.

**Status: work in progress. Do not use it on work you have not backed up.** The engine tests pass,
but the Blender safety tests (save/reload, mode switch, disabling the add-on, deleting the object)
have not been written or run yet, and no installable zip has been built.

## Build and test

- `pwsh scripts/build.ps1 -Clean` builds `native_sculpt/ns_engine.dll` (Visual Studio 2022, CMake)
- `python tests/test_engine.py` runs the engine tests (needs numpy)
- `sh scripts/blender.sh tests/bench_viewport.py` runs the benchmark in an isolated profile

## Controls (while a session runs, started from the NativeSculpt sidebar tab)

| Input | Action |
|---|---|
| Left drag | Sculpt; on empty space, rotate the view |
| Shift / Alt / Ctrl / Ctrl+Alt | Smooth / invert / mask / unmask |
| Ctrl drag / click on empty space | Clear / invert mask |
| D, Shift+D, Ctrl+D | Level up, level down, divide |
| S or F, U or Shift+F | Brush size, strength |
| X | X symmetry |
| 1-7 | Clay, Draw, Move, Inflate, Crease, Smooth, Mask |
| Ctrl+Z, Ctrl+Shift+Z | Undo, redo |
| Tab | Finish and enter Edit Mode |

Apart from sculpting and masking with the left button, these shortcuts are untested.

## Known problems

- In the first UI smoke test one of three simulated strokes was not registered. Not investigated.
- Slow strokes on the Vulkan backend, see BENCHMARKS.md.
- Shape keys and the Multires modifier are refused. Vertex groups stay on level 1.
