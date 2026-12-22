# NativeSculpt

A Blender 5.2 add-on (Windows x64) that sculpts dense meshes with a native C++ engine, without
forking Blender. On a 10.3M-vertex mesh its Draw brush takes about 3 ms per frame where Blender's
own takes 23-28 ms ([BENCHMARKS.md](BENCHMARKS.md)).

It has ZBrush-style subdivision levels, sculpt layers, masks and shortcuts. It is new and has only
been tested by scripts, so keep backups of important files.

## Install

1. In Blender: **Edit > Preferences > Get Extensions**, open the menu at the top right, choose
   **Install from Disk** and pick `native_sculpt-<version>.zip` (made by `scripts/package.ps1`, in `dist/`).
2. Keep **Preferences > System > Display Graphics > Backend** on **OpenGL**. Vulkan works but hitches.

Needs a CPU with AVX2.

## Use

Select a mesh, press **N**, open the **NativeSculpt** tab and press **Start Sculpting**. Press
**Finish** when done. While a session runs the original object is hidden and the engine draws it.

| Input | Action |
|---|---|
| Left drag | Sculpt. On empty space: rotate the view |
| Shift + drag | Smooth |
| Alt + drag | Invert the brush |
| Ctrl + drag, Ctrl+Alt + drag | Paint mask, erase mask |
| Ctrl + drag / click on empty space | Clear / invert mask |
| D, Shift+D | Higher, lower subdivision level |
| Ctrl+D | Divide (add a level) |
| S or F | Brush size: move, then click |
| U or Shift+F | Strength: move, then click |
| X | X symmetry on or off |
| Ctrl+I | Invert mask |
| 1 to 7 | Clay, Draw, Move, Inflate, Crease, Smooth, Mask |
| Ctrl+Z, Ctrl+Shift+Z or Ctrl+Y | Undo, redo sculpt steps |
| Esc or right click during a stroke | Cancel the stroke |
| Tab | Finish and enter Edit Mode |

**Layers:** `+` adds a layer and records into it. The dot switches recording, the slider sets the
strength, the eye hides the layer. The bottom button merges a layer down, or into the base sculpt.

**Levels:** changes on a low level keep the detail of the higher ones.

## Your data

- The sculpt is written into the object's mesh when you finish, when you save, and every 3 minutes
  while you pause (add-on preferences). Levels, layers and masks are stored in the .blend file.
- After a crash you can lose what was sculpted since the last write.
- If the object is deleted during a session, undo the deletion or use **Recover Sculpt**.
- If the mesh topology is changed outside a session, the old levels and layers no longer fit. They
  are kept in a hidden datablock, but there is no button to bring them back.

## Known problems

- **Vulkan:** occasional 50-130 ms hitches while sculpting.
- Meshes with shape keys, or with a Multires modifier, are refused.
- Vertex groups, vertex colors and sharp edges stay on level 1 and are missing on higher levels. UVs
  and materials are carried over.
- During a session the sculpt is shown with the add-on's own shading: no materials, textures,
  modifiers, shadows or anti-aliasing.
- Pen pressure is tested in the engine only, not with a real tablet.
- On objects with uneven scale the brush is stretched with the object.
- Files saved with sculpt data need the same data format version of the add-on to restore levels.

## Development

- `pwsh scripts/build.ps1 [-Clean]`: build the engine (Visual Studio 2022, CMake)
- `python tests/test_engine.py`: engine tests (numpy)
- `sh scripts/blender.sh tests/test_blender.py`: safety and control tests in a real window
- `sh scripts/verify_release.sh`: clean build, package, install in an empty profile, run everything

The tests use their own Blender profile in `.testprofile/`.

GPL-3.0-or-later. See [THIRD_PARTY.md](THIRD_PARTY.md).
