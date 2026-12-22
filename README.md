# NativeSculpt

A Blender 5.2 add-on (Windows x64) that sculpts dense meshes with a native C++ engine, without
forking Blender. On a 10.3M-vertex mesh its Draw brush takes about 3 ms per frame where Blender's
own takes 23-28 ms. At 100M vertices a typical sculpting frame takes about 5 ms on a Ryzen 9 7900X with 64 GB
and an RTX 3090 ([BENCHMARKS.md](BENCHMARKS.md)).

It has ZBrush-style subdivision levels, morph targets, sculpt layers, masks, polygroups, hiding, trimming, DynaMesh and shortcuts,
and the controls of the BBrush add-on. What comes next is in [ROADMAP.md](ROADMAP.md). It is new and has only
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
| Shift + drag | The Shift brush: Smooth, unless you choose another |
| Alt + drag | Invert the brush |
| Ctrl + drag, Ctrl+Alt + drag | Paint mask, erase mask |
| Ctrl + drag from empty space | Mask with a rectangle (Alt: unmask). Clears the mask when it misses the sculpt, or remeshes when DynaMesh is on and there is no mask |
| Ctrl + click on empty space | Invert mask |
| Ctrl + click on the sculpt, with Alt | Blur, sharpen mask |
| Ctrl+W | New polygroup from the mask, or without a mask from what is visible |
| Ctrl + plus / minus | Grow / shrink mask |
| Ctrl+Shift + drag | The chosen hide or cut tool (see below). Alt reverses it, Space moves the shape, Esc cancels |
| Ctrl+Shift + drag / click on empty space | Invert what is hidden / show everything |
| Ctrl+Shift + click on the sculpt | Isolate that polygroup, or hide it when something is hidden already |
| Ctrl+Shift+A, Ctrl+Shift+I | Show everything, invert what is hidden |
| D, Shift+D | Higher, lower subdivision level |
| Ctrl+D | Divide (add a level) |
| S or F | Brush size: move, then click |
| U or Shift+F | Strength: move, then click |
| Shift + wheel | Size of the Shift brush |
| Ctrl + wheel, Ctrl + right drag | Size of the mask brush |
| X | X symmetry on or off |
| Ctrl+I | Invert mask |
| 1 to 9, 0 | Clay, Draw, Move, Inflate, Crease, Smooth, Mask, Morph, Clay Buildup, Trim Dynamic |
| Shift + number, Shift + click on a brush | Choose the Shift brush |
| Ctrl+Z, Ctrl+Shift+Z or Ctrl+Y | Undo, redo sculpt steps |
| Esc or right click during a stroke | Cancel the stroke |
| Tab | Finish and enter Edit Mode |

**Layers:** `+` adds a layer and records into it. The dot switches recording, the slider sets the
strength, the eye hides the layer. The bottom button merges a layer down, or into the base sculpt.

**Brushes:** besides the usual ones there are **Clay Buildup**, **Flatten** (hPolish), **Trim Dynamic**, **Pinch**,
**Snake Hook** and **Layer**, which raises by one even height per stroke.

- **Alpha** shapes Draw, Clay, Clay Buildup, Inflate and Layer with a gray image. White is full strength.
- **Lazy Mouse** pulls the brush on a string of that length, for steady lines. Move and Snake Hook ignore it.
- **Shift Size** and **Mask Size** at 0 follow the brush size.

**Mask:** **Rect** and **Lasso** in the Mask panel make Ctrl+drag draw that shape on the sculpt too. Shapes mask all the way through.

**Polygroups:** **Group** does the same as Ctrl+W, **Auto Groups** gives every connected part its own. They follow
subdivision levels and cuts, and are saved in the file. While only one group is visible, Ctrl+Shift+click uses
connected parts instead.

**Silhouette** shows the outline of the sculpt in a corner of the view.

**Hide and cut:** pick what Ctrl+Shift+drag does in the **Hide and Cut** panel or the tool header.

- **Select Rect / Select Lasso** show only what the shape touches (green). With **Alt** they hide what is inside (red).
  Hidden parts cannot be sculpted, masked or picked. Hiding works on every subdivision level and can be undone.
- **Trim Curve** cuts off the red side of a line; **Alt** changes the side. **Trim Rect / Trim Lasso** keep the inside,
  with **Alt** they cut it away. Cuts go all the way through and are closed with faces as dense as the mesh.
- **Slice Curve** cuts the sculpt into two closed parts. Ctrl+Shift+click then isolates one of them.
- **Del Hidden** deletes the hidden parts and leaves the border open.
- Cutting needs a sculpt without subdivision levels, as in ZBrush. **Keep Highest Level Only** gets you there, and undo
  brings the levels back. Layers, mask, morph target, UVs and materials are kept; the new faces have no UVs.
- With **X Symmetry**, hiding also uses the mirrored shape. Trimming cuts the half you draw on and mirrors that cut.

**Levels:** changes on a low level keep the detail of the higher ones. Levels are the engine's own;
Blender's Multires modifier is not used.

- **Divide** adds a level. With **Smt** on, the surface is smoothed and the lower levels move onto it,
  as in ZBrush. With Smt off the shape does not change.
- **SDiv** and the arrows change the level.
- **Del Lower / Del Higher** remove the levels below or above the current one.
- **Reconstruct Subdiv** finds the coarser mesh that the lowest level was divided from and adds it as
  level 1. Press it again for more levels. Use it on imported meshes, or after applying a Multires modifier.
- **Cage** recalculates a lower level so that dividing it leads back to the level above. It brings back the
  original base mesh when nothing was sculpted. After heavy sculpting the cage can get uneven.

**DynaMesh:** rebuilds the sculpt from even quads, for building up a shape without caring about its faces.

- **Resolution** is the number of faces along the longest side. The **DynaMesh** button remeshes, and turns on
  **Remesh with Ctrl+Drag**: from then on Ctrl+drag beside the sculpt remeshes it, as in ZBrush. With a mask, the first
  drag clears the mask. With subdivision levels, Ctrl+drag only clears the mask.
- Parts that overlap become one, and holes are closed.
- At the same resolution only the places sculpted since the last remesh are rebuilt. All other points stay exactly
  where they are. After changing the resolution, or opening the file again, the whole sculpt is rebuilt once.
- Subdivision levels, layers and the morph target become part of the new mesh; undo brings them back. Mask, polygroups,
  materials, vertex groups and point colors are carried over, UVs are not. Sculpts with subdivision levels keep only
  mask, polygroups and materials.

**Dense sculpts:** set **Blender Level** (Subdivision panel) to a lower level from about 40M vertices up. Blender's
mesh then stops at that level, while the full sculpt is stored in the .blend file and opens again with **Start
Sculpting**. Without it Blender keeps and draws its own copy of the whole mesh, which at 100M vertices can use up
64 GB. Renders, exports and other modes see the level that was written; 0 writes the sculpted level.

| Vertices | Engine memory | Peak in the benchmark |
|---|---|---|
| 41M | about 5 GB | 17 GB (whole mesh written) |
| 100M | 12 GB | 23 GB (Blender Level 5 of 7) |

**Morph target:** one stored shape per object, tied to the level it was stored on.

- **StoreMT**, **Switch** and **DelMT** store, exchange and delete it.
- The **Morph brush** paints the stored shape back, down to the exact points. **Alt** pushes away from it.
  It respects masks, symmetry, pressure and the recorded layer.
- The **Morph** slider blends the whole surface: 100 is the target, negative values exaggerate.
- **CreateDiff Mesh** makes a closed mesh of everything that changed, as a new object hidden in the Outliner.

## Your data

- The sculpt is written into the object's mesh when you finish, when you save, and every 3 minutes
  while you pause (add-on preferences). Levels, layers and masks are stored in the .blend file.
- After a crash you can lose what was sculpted since the last write.
- If the object is deleted during a session, undo the deletion or use **Recover Sculpt**.
- If the mesh topology is changed outside a session, the old levels and layers no longer fit. They
  are kept in a hidden datablock, but there is no button to bring them back.

## Known problems

- **Vulkan:** occasional 50-130 ms hitches while sculpting.
- Above about 40M vertices, changes to the whole surface stay slow: at 100M, the strength of a layer that covers
  everything takes 0.4 s, and the first level change after such an edit 2.3 s. After local edits these are fast.
- At 100M the display can stall for about 0.2 s a few times in the first second after a level is first shown, while
  the graphics driver takes in the hidden parts.
- Del Lower writes the whole level to Blender once, whatever the Blender Level.
- Dividing stops at about 268M faces.
- Dense meshes imported without subdivision levels draw slower when far away. Reconstruct Subdiv fixes that
  where it applies.
- Meshes with shape keys, or with a Multires modifier, are refused. Apply the modifier first.
- What is hidden is not saved: a sculpt opens with everything visible.
- DynaMesh has no subtracting, Groups, Polish or Blur yet. Parts thinner than one face of the chosen resolution get
  holes or disappear, and floating bits of a few faces are removed. Where the surface runs through itself in a
  tight fold, a few faces can end up turned over.
- After a cut the shading is smoothed over the sharp edge, along one row of faces.
- After a cut at 41M vertices, the next write to Blender takes about 7 s once.
- Cuts through the open border of a mesh stay open there.
- Polygroup colors need the OpenGL backend. A closed cut gets the polygroup of one of its edges.
- Polygroups are not turned into Blender's face sets.
- Not included from ZBrush: ZRemesher, painting, several sculpts at once, curves with several points, Project Morph and MorphDist, smooth UVs (Suv), Freeze Subdivision Levels, and
  dividing only the unmasked part. Divide always adds a level to the whole mesh.
- UVs of divided levels are interpolated from level 1. After Reconstruct Subdiv, UVs that did not follow the
  coarser mesh evenly shift slightly.
- Hiding a layer that was sculpted on several levels can differ slightly after Del Lower or Reconstruct.
- Vertex groups, vertex colors and sharp edges stay on level 1 and are missing on higher levels. UVs
  and materials are carried over.
- During a session the sculpt is shown with the add-on's own shading: no materials, textures,
  modifiers, shadows or anti-aliasing.
- Pen pressure is tested in the engine only, not with a real tablet.
- On objects with uneven scale the brush is stretched with the object.
- Sculpts with polygroups cannot restore their levels in versions before 0.6.
- Files saved with 0.2 cannot restore their levels in 0.1. Files from 0.1 open in 0.2 and later.

## Development

- `pwsh scripts/build.ps1 [-Clean]`: build the engine (Visual Studio 2022, CMake)
- `python tests/test_engine.py`: engine tests (numpy)
- `sh scripts/blender.sh tests/test_blender.py`: safety and control tests in a real window. Set `NS_OUT` and
  `NS_PROFILE` to different folders to run several parts at once, with `-- part=1/3` and so on
- `sh scripts/blender.sh tests/bench_cut.py`: times hiding and cutting
- `python tests/bench_tools.py 64 6`: times masking and polygroups at 100M vertices
- `sh scripts/verify_release.sh`: clean build, package, install in an empty profile, run everything

The tests use their own Blender profile in `.testprofile/`.

GPL-3.0-or-later. See [THIRD_PARTY.md](THIRD_PARTY.md).
