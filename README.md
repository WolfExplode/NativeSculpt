# NativeSculpt

A Blender 5.2 add-on (Windows x64) that sculpts dense meshes with a native C++ engine, without
forking Blender. On a 10.3M-vertex mesh its Draw brush takes about 3 ms per frame where Blender's
own takes 23-28 ms. At 100M vertices a typical sculpting frame takes about 5 ms on a Ryzen 9 7900X with 64 GB
and an RTX 3090 ([BENCHMARKS.md](BENCHMARKS.md)).

It has ZBrush-style subdivision levels, morph targets, sculpt layers, masks, polygroups, hiding, trimming, DynaMesh and shortcuts,
and the workflow of the BBrush add-on, which it replaces. What comes next is in [ROADMAP.md](ROADMAP.md). It is new and has only
been tested by scripts, so keep backups of important files.

## Install

1. In Blender: **Edit > Preferences > Get Extensions**, open the menu at the top right, choose
   **Install from Disk** and pick `native_sculpt-<version>.zip` (made by `scripts/package.ps1`, in `dist/`).
2. Use the **OpenGL** backend (**Preferences > System > Display Graphics > Backend**, then restart Blender). NativeSculpt is made
   for it first. **Vulkan** works too, and sculpting is as fast there up to about 40M vertices, but at 100M a frame takes about
   13 ms instead of 7.

Needs a CPU with AVX2.

## Use

Select a mesh and enter **Sculpt Mode** as usual. NativeSculpt takes over by itself; its button in the header switches between
it and Blender's own sculpting. Leave with Tab, Ctrl+Tab or the mode menu. There is nothing to start or finish.

Everything is where Blender's Sculpt Mode has it, and is Blender's own unless noted:

| Place | What is there |
|---|---|
| Brush shelf, tool header, right click | Blender's brushes with their size, strength, direction, pen pressure, spacing, falloff (also custom curves) and Stabilize Stroke. An **Alpha** for all brushes is in the Texture popover, because Blender's own brushes cannot take a texture from your file |
| Toolbar | Box, Lasso and Line for **Mask**, **Hide** and **Trim**. Added: **Ellipse Hide**, **Line Slice** |
| Header menus | **Sculpt**, **Mask** and **Face Sets** list what NativeSculpt does |
| Tool header, right, and the sidebar (N) | Mirror X, Y and Z. **Remesh** is DynaMesh. Added: Held Keys, Morph Target |
| Properties editor, Object Data tab | Added while sculpting: **Subdivision** and **Sculpt Layers** |
| Viewport Overlays | **Wireframe** and its opacity, drawn by NativeSculpt while sculpting (see below) |
| Sculpt Mode Overlays | Face set colors (these are the polygroups) and their opacity, silhouette |

The sculpt has the color and the lights of Solid shading.

**Undo** is Blender's: strokes, moved objects and everything else are undone in the order they were made, also after leaving Sculpt
Mode. The number of steps is **Preferences > System > Undo Steps** (32 unless you raise it). Sculpts using more than 4 GB of memory
are let go when you leave the mode; undoing back into such a session shows the sculpt as it was last written.

**Brushes** NativeSculpt has: Draw, Draw Sharp, Clay, Clay Strips, Clay Thumb, Layer, Inflate, Blob, Crease, Smooth, Flatten, Fill,
Scrape, Plateau, Trim, Pinch, Grab, Snake Hook, Mask and Face Set Paint. The shelf also gets the add-on's own **Morph** brush, next to Smooth and Flatten. Some are close
relatives rather than copies: Clay Thumb works like Clay, Blob like Inflate, and settings such as Auto-Smooth, Hardness and Normal Radius
have no effect. For the others (Cloth, Pose, Paint, ...) a message says so; turn off NativeSculpt in the header to use them.

**Held keys:** while Shift, or the key that masks, is held, the tool header shows the brush it picks, with the size and strength it will
use. During the stroke that is Blender's active brush, so the shelf and the toolbar show it too, and its own falloff, spacing, pen
pressure and texture apply. Afterwards the chosen brush is back. With the BBrush and ZBrush shortcuts, Ctrl+Shift shows the hide or cut tool.
With the BBrush shortcuts that brush is Blender's active one as soon as the key is held: the shelf, the cursor and the header show it, and
it has Blender's own size and strength for it (one for all brushes when they are unified). A brush picked in the shelf with Shift held is the Shift brush from then on.

**Gizmo:** with version 3.3 or later of the separate Gizmo Plus add-on, **Ctrl+T** switches a gizmo on and off that moves, rotates and
scales what is visible and not masked. Drag on the sculpt to put it there, with X along the drag and Z out of the surface; it
snaps to borders of polygroups and masks and to sharp edges. Ctrl still masks and Ctrl+Shift still hides meanwhile (BBrush and ZBrush
shortcuts), and mirroring, layers and subdivision levels work as with a brush.

### Shortcuts

Choose them in the add-on preferences. **BBrush** (the default) keeps your own keys of Sculpt Mode, whatever your keymap has, and
adds those of the BBrush add-on:

| Input | Action |
|---|---|
| Drag, Alt, Shift, Ctrl, Ctrl+Alt | Sculpt, invert, smooth (or another Shift brush), paint mask, erase mask |
| Ctrl or Ctrl+Shift held | The toolbar shows the mask tools, or the hide and trim tools. The one you click is remembered |
| Ctrl + drag, click beside the sculpt | Mask with a shape, or clear the mask when it misses; invert the mask |
| Ctrl + click on the sculpt, with Alt | Blur, sharpen mask |
| Ctrl+Shift + drag | The chosen hide or trim tool. Trim Box and Lasso cut the inside away |
| Ctrl+Shift + click on the sculpt, beside it | Isolate or hide the polygroup; show everything |
| X | Delete what is visible, like an isolated polygroup, and show the rest. Does nothing while nothing is hidden |
| Ctrl+W | New face set from the mask, which is cleared, or from what is visible |
| Ctrl + plus / minus | Grow / shrink the polygroup under the pointer; beside the sculpt, the mask |
| F, Shift+F, Ctrl+F | Drag sideways for the size, up or down for the strength: of the brush, of the Shift brush, of the mask brush. The first direction counts. Ctrl snaps to tens of the size, tenths of the strength. Type a number to set the size, or after moving up or down the strength. Click or Enter to confirm, right click or Esc to cancel. When your keymap has another key for the size, that one |
| Left, right arrow | Turn the brush's texture or alpha by 1°, with Shift by 15°, instead of changing the frame |
| Shift + wheel, Ctrl + wheel | Blender's size of the Shift brush, of the mask brush. One for all brushes when Size is unified |
| Right click | Brush menu. Shift + right button is left to other add-ons |
| Click on another object | Go on with that one |

**Blender** has those of Blender's Sculpt Mode as it comes:

| Input | Action |
|---|---|
| Drag, Ctrl, Shift, Alt | Sculpt, invert, smooth (or another Shift brush, see Held Keys), mask. Ctrl+Alt unmasks |
| V, G, C, S, P, I, K, Shift+C, Shift+T, M | Blender's brushes. F, Shift+F, `[`, `]`: size and strength |
| B, Ctrl+Shift + right drag, Ctrl + right drag | Box mask, lasso mask, lasso unmask |
| A, Alt+W, Alt+M, Ctrl+I | Mask menu, face set menu, clear mask, invert mask |
| H, Shift+H, Alt+H | Hide the face set or part under the pointer, show only that one, show all |
| Ctrl+1 to 5, Alt+1, Alt+2 | Subdivision level, lower, higher |
| Ctrl+R, R | Remesh, its resolution |
| Ctrl+W | New face set from the mask, or without a mask from what is visible |
| Ctrl+Alt+W | Shrink the face set under the pointer |
| Alt+Q | Go on with the object under the pointer |
| Ctrl with a tool of the toolbar | Unmask, keep instead of hide or cut |

**ZBrush** changes these of Blender's:

| Input | Action |
|---|---|
| Drag on empty space | Rotate the view |
| Alt + drag | Invert the brush, or the tool of the toolbar |
| Ctrl + drag, Ctrl+Alt + drag | Paint mask, erase mask |
| Ctrl + drag from empty space | Mask with a rectangle (Alt: unmask). Clears the mask when it misses the sculpt, or remeshes when DynaMesh is on and there is no mask |
| Ctrl + click on empty space | Invert mask |
| Ctrl + click on the sculpt, with Alt | Blur, sharpen mask |
| Ctrl + plus / minus | Grow / shrink mask |
| Ctrl+Shift + drag | The chosen hide or cut tool (see below). Alt reverses it, Space moves the shape, Esc cancels |
| Ctrl+Shift + drag / click on empty space | Invert what is hidden / show everything |
| Ctrl+Shift + click on the sculpt | Isolate that polygroup, or hide it when something is hidden already |
| Ctrl+Shift+A, Ctrl+Shift+I | Show everything, invert what is hidden |
| D, Shift+D, Ctrl+D | Higher level, lower level, divide |
| S, U | Brush size, strength |
| Shift + wheel; Ctrl + wheel, Ctrl + right drag | Size of the Shift brush; of the mask brush |
| X | X symmetry on or off |
| 1 to 9, 0 | Clay, Draw, Grab, Inflate, Crease Sharp, Smooth, Mask, Morph, Clay Strips, Scrape. With Shift: choose the Shift brush |

**Layers** (Object Data tab): `+` adds a layer and records into it. The dot switches recording, the slider sets the
strength, the eye hides the layer. The bottom button merges a layer down, or into the base sculpt.

**Mask:** with the BBrush and ZBrush shortcuts, the shapes under Held Keys make Ctrl+drag draw that shape on the sculpt too. Shapes mask all the way through.
The **Mask** menu also turns the mask into a **vertex group**, adds it to one, or takes the mask from one. With subdivision
levels, Blender's vertex groups belong to level 1, so they are only as fine as that level.

**Polygroups:** **Face Set from Masked or Visible** does the same as Ctrl+W, **Face Sets from Loose Parts** gives every connected part its own. **Face Sets by
Normals** gives every side its own, like ZBrush's Group by Normals: connected faces that point the same way, up to the **Max Angle** below
it in the menu. Patches smaller than 1/10000 of the visible faces join a neighbor, so fine detail does not end up in specks. They
are Blender's face sets: those a mesh already has are taken over, and what you make here is in the mesh afterwards, also for Blender's
own tools. As in Blender, faces in no other set have number 1 and stay white, a new set gets the next number, and Ctrl+W with
everything visible and no mask puts all faces back into one set. They follow subdivision levels and cuts.
The **Face Set Paint** brush paints a new face set with every stroke. Inverted (Alt, or Ctrl with the Blender shortcuts) it goes on
with the one where the stroke begins. As in Blender, mask and strength make the painted area smaller, and below a strength of
about 0.22 it paints nothing. Shift smooths the surface, not the borders of the face sets. While only one group is visible, Ctrl+Shift+click uses
connected parts instead.

**Wireframe** (Viewport Overlays) draws only as many lines as fit on the screen, so it stays fast on dense sculpts. From far away
you see the edges of a lower subdivision level; those of the higher ones fade in as you come closer. Sculpts without levels, such as
after a remesh, have only their own edges, which appear once you are close enough. The angle threshold (the number on the Wireframe
slider) has no effect. Outside Sculpt Mode Blender draws its own wireframe, with every edge.

**Silhouette** (Sculpt Mode Overlays) shows the outline of the sculpt in a corner of the view. Drag it to move it, or drag
its corner towards the middle of the view to resize it. Choosing a corner puts it back.

**Hide and cut:** use the tools of the toolbar, or with the BBrush and ZBrush shortcuts pick what Ctrl+Shift+drag does under **Held Keys**.
Ctrl+Shift works as in ZBrush, so a box or lasso keeps the inside there:

- **Isolate Box / Isolate Lasso** show only what the shape touches (green). With **Alt** they hide what is inside (red).
  Hidden parts cannot be sculpted, masked or picked. Hiding works on every subdivision level and can be undone.
- **Trim Line** cuts off the red side of a line; **Alt** changes the side. **Trim Box / Trim Lasso** keep the inside,
  with **Alt** they cut it away. Cuts go all the way through and are closed with faces as dense as the mesh.
- **Slice Line** cuts the sculpt into two closed parts. Ctrl+Shift+click then isolates one of them.
- **Delete Hidden** (Sculpt menu) deletes the hidden parts and leaves the border open. **Delete Visible** (X with the BBrush shortcuts)
  deletes the visible ones instead and shows the rest: Ctrl+Shift+click a polygroup, then X. Deleting whole pieces of a DynaMesh,
  like one you cut off, leaves the rest exactly as it is, and Carve goes on without a new Remesh.
- Cutting needs a sculpt without subdivision levels, as in ZBrush. **Keep Highest Level Only** gets you there, and undo
  brings the levels back. Layers, mask, morph target, UVs and materials are kept; the new faces have no UVs.
- With **X Symmetry**, hiding also uses the mirrored shape. Trimming cuts the half you draw on and mirrors that cut.

**Carve** (in the tool header) is for brushes that dig in: Draw, Clay, Clay Strips, Inflate and Layer when they subtract, and Crease.
It has two modes:

- **Dig** works like the brush until that gets to the far side. The far side stays where it is instead of being pushed out, and a
  hole opens there while you go on.
- **Cut Through** is an eraser: everything under the brush goes, right through the sculpt along the view, whatever the strength and
  falloff. The stroke can start beside the sculpt, and the edge of the brush is enough to cut. With the ZBrush shortcuts this
  takes the place of turning the view by dragging beside the sculpt, for strokes that cut. You see it at once, and the mesh is cut when you release the button. The mask does not protect from it, and with
  mirroring, parts that are cut from another direction only show then.

- Holes need a sculpt made with DynaMesh: press **Remesh** once, also after opening the file again, trimming, or
  deleting part of a connected surface. On other meshes, and with
  subdivision levels, layers, a morph target or hidden parts, the brush stops at the far side and tells you why.
- Only the place around the stroke is remeshed. A hole and its stroke are one step for undo.
- In Dig mode with UVs, colors or vertex groups, and with Layer, the hole opens when you release the button.
- Dig removes loose crumbs next to a new hole, up to an eighth of the brush radius each way. Larger pieces that you cut out stay.

**Levels:** changes on a low level keep the detail of the higher ones. Levels are the engine's own;
Blender's Multires modifier is not used.

- **Divide** adds a level. With **Smooth** on, the surface is smoothed and the lower levels move onto it,
  as in ZBrush. With Smooth off the shape does not change.
- **Level** and the arrows change the level.
- **Delete Lower / Delete Higher** remove the levels below or above the current one.
- **Reconstruct Lower Level** finds the coarser mesh that the lowest level was divided from and adds it as
  level 1. Press it again for more levels. Use it on imported meshes, or after applying a Multires modifier.
- **Recalculate Cage** recalculates a lower level so that dividing it leads back to the level above. It brings back the
  original base mesh when nothing was sculpted. After heavy sculpting the cage can get uneven.

**DynaMesh** (the Remesh panel): rebuilds the sculpt from even quads, for building up a shape without caring about its faces.

- **Resolution** is the number of faces along the longest side. The **Remesh** button remeshes. With the ZBrush shortcuts it turns on
  **Remesh with Ctrl+Drag**: from then on Ctrl+drag beside the sculpt remeshes it, as in ZBrush. With a mask, the first
  drag clears the mask. With subdivision levels, Ctrl+drag only clears the mask.
- Parts that overlap become one, and what ends up inside is gone: push parts into each other, remesh, and they are welded.
- **Blur** (0 to 100) smooths the surface on the way: low values only take off roughness, high ones melt details away and round
  edges. **Polish** smooths and flattens too, but keeps edges. Masked parts are left alone.
- **History** (10) is how many strokes back Blur and Polish reach. The newest stroke is smoothed fully, older ones less and less,
  and everything else keeps its hard edges and detail. A boolean or cut counts as one stroke, and only along the cut. Nothing is
  smoothed twice by remeshing again. 0 smooths the whole sculpt, once for each time Blur is raised. A stroke over a hard edge still
  rounds it there. The history is not saved in the file, and with subdivision levels everything is smoothed.
- **Weld Nearby Parts** also joins parts that do not touch, up to the **Merge Distance** (in % of the longest side, exact to about one
  face). It works for the Remesh button, Ctrl+drag and Union. Only separate parts are joined: creases, lips or fingers of one
  part stay open. At high resolutions the distance is limited to 48 faces.
- It repairs broken meshes: holes are closed, faces that are not joined to their neighbors are, hidden inner faces go, and faces or
  whole parts that are inside out are turned around. The result is always one closed, manifold surface per part.
- At the same resolution only the places sculpted since the last remesh are rebuilt. All other points stay exactly
  where they are. After changing the resolution, or opening the file again, the whole sculpt is rebuilt once.
- After a stroke the new faces are put into the mesh where the old ones were, so the time follows from the size of the stroke: at
  18.8M faces 8 to 70 ms, against 1.6 s for the whole sculpt. Blur and Polish add 40 to 130 ms at 8M.
  Booleans work the same way. The mesh is still made anew (about 0.5 s at 11M) with Weld Nearby Parts, with levels, layers, a morph
  target or hidden parts, when the mesh has UVs, colors or vertex groups, and when much of it changed or is to be smoothed.
- More than about 60 million faces are made only when there is enough free memory, and never more than 140 million.
- Subdivision levels, layers and the morph target become part of the new mesh; undo brings them back. Mask, polygroups,
  materials, vertex groups and point colors are carried over, UVs are not. Sculpts with subdivision levels keep only
  mask, polygroups and materials.

**Sculpt Booleans:** combine a sculpt with other objects in Object Mode. They work like Boolean modifiers, but the engine does them, so they
are made for dense sculpts. Select the other objects, then the sculpt, and press a key. They wait in the **Modifiers tab** until you apply them,
and the view shows the result meanwhile.

| Key | |
|---|---|
| Ctrl + = | Union |
| Ctrl + - | Difference |
| Ctrl + 8 | Intersect |
| Ctrl + / | Slash: cuts the object out and keeps what was cut out as a new object |
| Ctrl+Shift + / | Inset: presses the object into the surface, to an even depth |

- With **Hard Ops**, its keys for these are used, whatever you set them to. On everything that is not a sculpt they still do what Hard
  Ops does. To have that on a sculpt too, turn off **Boolean Keys for the Sculpt** in the panel.
- The other objects turn into wireframes, dense ones (over 5000 faces) into a coarse cage outside the sculpt while the cut keeps all their detail. You can move and change them until you apply. Their modifiers count. With only such an
  object selected, another key changes its operation.
- The **preview** follows while you move the other objects, at any density of the sculpt, since no mesh is made for it. It cannot show details
  finer than about 1/190 of the sculpt where surfaces meet. Slash shows the piece that comes off in orange. The first 32 booleans are shown.
  In Sculpt Mode the preview stays, but brushes still work on the sculpt as it was: apply first to sculpt on what was cut.
- **Apply** does the selected boolean, **Apply All** all that are turned on, from top to bottom. It is also in Object > Apply. The other objects
  are hidden afterwards. One undo step brings everything back.
- **Method** (per object): **Remeshed** makes new even faces around the cut, best when you want to keep sculpting there. **Exact** keeps the
  points and faces of both objects and puts the cutter's own surface into the sculpt, with a sharp edge where they meet: best for the
  imprint of a detailed object, and for hard edges. It works on any closed sculpt, without a Remesh first.
- After an exact cut the faces are as large as they were in each object, with small triangles along the edge. Remesh before
  sculpting across that edge. It needs surfaces that do not run through themselves, and says so if one does: use Remeshed then.
  Separate parts of the cutter may overlap. An exact Apply at 39M vertices takes 2 to 2.6 s.
- **Resolution** is that of DynaMesh, for Remeshed. Auto makes the faces as large as those of the sculpt, but at least 128 along the longest side.
- **The first Apply** with Remeshed, on a sculpt that was not remeshed at that resolution makes the whole mesh anew: 4.7 s at 39M vertices. After that only what is around
  the cut is made: a cutter a third as wide as the sculpt takes 0.3 s there. Handing the mesh to Blender adds 0.6 s, and its first redraw of it about 2.5 s.
  This holds until the file is opened again. The engine keeps a sculpt in memory for it after the last boolean, while it uses no more than what is left free.
  Intersect, very large cutters, and meshes with UVs, colors or vertex groups still take the whole time.
- Exact keeps UVs, mask and polygroups. Levels and layers become part of the new mesh.
- Remeshed follows the same rules as DynaMesh: levels and layers become part of the new mesh, UVs are lost, and points away from
  the object stay where they are when the resolution is the same. New faces get the first material, and a polygroup of their own
  if the sculpt has polygroups.
- While booleans wait, the engine keeps the sculpt and draws it, also in Object Mode, so Blender does not have to handle the dense mesh. A box shows that
  it is selected. Click it to select it; box select does not find it. Apply Transform, Set Origin and Duplicate work. Join is taken back: apply first.
- **Take Over Boolean Modifiers** makes sculpt booleans of those that are on the object already.

**Dense sculpts:** set **Blender Level** (Subdivision panel, Object Data tab) to a lower level from about 40M vertices up. Blender's
mesh then stops at that level, while the full sculpt is stored in the .blend file and opens again in Sculpt Mode. Without it Blender keeps and draws its own copy of the whole mesh, which at 100M vertices can use up
64 GB. Renders, exports and other modes see the level that was written; 0 writes the sculpted level.

| Vertices | Engine memory | Peak in the benchmark |
|---|---|---|
| 41M | about 5 GB | 17 GB (whole mesh written) |
| 100M | 12 GB | 23 GB (Blender Level 5 of 7) |

**Morph target:** one stored shape per object, tied to the level it was stored on.

- **Store**, **Switch** and **Delete** store, exchange and delete it.
- The **Morph brush** in the brush shelf paints the stored shape back, down to the exact points. With **Ctrl** (**Alt** with the
  ZBrush shortcuts) it pushes away from it. It comes from an asset library named NativeSculpt, which the add-on adds to
  Preferences > File Paths and turns off together with itself.
  It respects masks, symmetry, pressure and the recorded layer.
- The **Morph** slider blends the whole surface: 100 is the target, negative values exaggerate.
- **Create Difference Mesh** makes a closed mesh of everything that changed, as a new object hidden in the Outliner.

## Your data

- While you sculpt, the object holds a tiny stand-in for its mesh, so that Blender does not have to handle the dense one. The sculpt
  is written into the real mesh when you leave Sculpt Mode, save, render or open an export dialog, and every 3 minutes (add-on
  preferences). That waits until mouse and keyboard have been still for 5 seconds, or until it is 6 minutes overdue. Levels, layers and masks are stored in the .blend file.
- Scripts that read or export the mesh during a session see the stand-in: leave Sculpt Mode first. The same goes for the vertex group
  and UV lists in the Properties editor, which are empty meanwhile. Materials and mirror settings can be changed at any time.
- An autosave made while sculpting repairs itself when it is opened with NativeSculpt enabled. Without the add-on the object looks
  empty there, but its mesh is still in the file.
- After a crash you can lose what was sculpted since the last write.
- If the object is deleted during a session, undo the deletion or use **Recover Sculpt**.
- If the mesh topology is changed outside a session, the old levels and layers no longer fit. They
  are kept in a hidden datablock, but there is no button to bring them back.

## Known problems

- Blender's brush shelf takes 4 to 6 ms of every redraw, with or without NativeSculpt. Hide it for the highest frame rates.
- Matcaps are not used: the sculpt keeps the lights of Studio lighting.
- **Vulkan:** at 41M vertices, the strength of a layer that covers everything takes about 0.3 s per step, and the first level change
  after such an edit about 1 s. When a level is first shown, one redraw can take up to 0.3 s. The wireframe is not smoothed.
  At 100M, turning the view takes 10 to 17 ms per redraw, against 2 to 3 ms on OpenGL.
- Above about 40M vertices, changes to the whole surface stay slow: at 100M, the strength of a layer that covers
  everything takes 0.4 s, and the first level change after such an edit 2.3 s. After local edits these are fast.
- At 100M the display can stall for about 0.2 s a few times in the first second after a level is first shown, while
  the graphics driver takes in the hidden parts.
- Delete Lower writes the whole level to Blender once, whatever the Blender Level.
- Dividing stops at about 268M faces.
- Dense meshes imported without subdivision levels draw slower when far away. Reconstruct Lower Level fixes that
  where it applies.
- Meshes with shape keys, or with a Multires modifier, are refused. Apply the modifier first.
- Renders and exports show sculpt booleans only after applying them. With Remeshed, their edges are only as sharp as the DynaMesh resolution allows. New faces have no
  vertex colors (black) or vertex groups. Unapplied Boolean modifiers on the sculpted object itself do nothing during
  a session: apply them before.
- From BBrush, polyline shapes and Line Project are missing.
- What is hidden is not saved: a sculpt opens with everything visible.
- DynaMesh cannot use a flat sheet without any volume. Holes are closed with a flat or slightly cone-shaped cap.
- Weld Nearby Parts may not reach between two sharp tips. Parts cut apart with Subtract or Slice are welded again by the next remesh
  when the gap is smaller than the Merge Distance.
- DynaMesh has no Groups yet. Parts thinner than one face of the chosen resolution get
  holes or disappear, and floating bits of a few faces are removed. Where the surface runs through itself in a
  tight fold, a few faces can end up turned over.
- After a cut the shading is smoothed over the sharp edge, along one row of faces.
- After a cut at 41M vertices, the next write to Blender takes about 7 s once.
- Cuts through the open border of a mesh stay open there.
- A closed cut gets the polygroup of one of its edges.
- Face sets have Blender's palette, but usually not the same color for the same set: Blender picks a random start for each mesh and
  does not tell add-ons which. Face set numbers above 65535 are replaced by lower ones.
- Edit Face Set other than grow and shrink, the box and lasso tools for face sets, and face sets from materials, UV seams and so on need Blender's
  own sculpting: turn NativeSculpt off in the header for them.
- Not included from ZBrush: ZRemesher, painting, several sculpts at once, curves with several points, Project Morph and MorphDist, smooth UVs (Suv), Freeze Subdivision Levels, and
  dividing only the unmasked part. Divide always adds a level to the whole mesh.
- UVs of divided levels are interpolated from level 1. After Reconstruct Lower Level, UVs that did not follow the
  coarser mesh evenly shift slightly.
- Hiding a layer that was sculpted on several levels can differ slightly after Delete Lower or Reconstruct.
- Vertex groups, vertex colors and sharp edges stay on level 1 and are missing on higher levels. UVs
  and materials are carried over.
- During a session the sculpt is shown as in Solid shading in every shading mode: no textures, modifiers, shadows, cavity or
  anti-aliasing.
- Pen pressure is tested in the engine only, not with a real tablet.
- On objects with uneven scale the brush is stretched with the object.
- Sculpts with polygroups cannot restore their levels in versions before 0.8.
- Files saved with 0.2 cannot restore their levels in 0.1. Files from 0.1 open in 0.2 and later.

## Development

- `pwsh scripts/build.ps1 [-Clean]`: build the engine (Visual Studio 2022, CMake)
- `python tests/test_engine.py`: engine tests (numpy)
- `sh scripts/blender.sh tests/test_blender.py`: safety and control tests in a real window, on OpenGL. New drawing is made and
  tuned for OpenGL first, but has to work on Vulkan: add `--gpu-backend vulkan` to test that. Set `NS_OUT` and
  `NS_PROFILE` to different folders to run several parts at once, with `-- part=1/3` and so on
- `sh scripts/blender.sh tests/bench_mode.py -- levels=6`: times entering, undoing and leaving at 41M vertices
- `sh scripts/blender.sh tests/bench_cut.py`: times hiding and cutting
- `sh scripts/blender.sh tests/bench_local.py`: times remeshing again after a stroke, with the redraw
- `sh scripts/blender.sh tests/bench_navigate.py --gpu-backend vulkan -- levels=6`: times turning, moving and zooming the view
- `sh scripts/blender.sh tests/bench_work.py -- n=82 levels=5`: lists slow frames while sculpting and turning at 41M vertices, and
  how long the regular write to the real mesh takes
- `sh scripts/blender.sh tests/bench_undo.py -- levels=5 boolean cutter=860`: lists what holds Blender up after Ctrl+Z, here with a
  dense boolean waiting
- `python tests/bench_tools.py 64 6`: times masking and polygroups at 100M vertices
- `sh scripts/verify_release.sh`: clean build, package, install in an empty profile, run everything

The tests use their own Blender profile in `.testprofile/`.

GPL-3.0-or-later. See [THIRD_PARTY.md](THIRD_PARTY.md).
