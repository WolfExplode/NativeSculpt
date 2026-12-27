# Goal

A sculpting program inside Blender that a ZBrush user can switch to: the same speed at 30M to 100M
points, the same working habits, and the tools used every day. It stays an add-on. Blender takes
about 1.5 ms of a frame, so a fork would not make sculpting faster.

A stage is finished when the engine tests and Blender tests pass and sculpting at 10M, 41M and 100M
is not slower than before.

## Stages

**0.6 Workflow (BBrush) and everyday tools** (built)
- Polygroups: from the mask, from what is visible, one per part, by normals; Ctrl+Shift+click isolates them
- Mask with a rectangle or lasso; grow, shrink, blur and sharpen the mask
- Brushes: Clay Buildup, Flatten, Trim Dynamic, Pinch, Snake Hook, Layer
- Alphas, lazy mouse
- From BBrush: a remembered Shift brush, Ctrl+W, Ctrl +/-, Shift+wheel, Ctrl+right drag, silhouette,
  vertex groups to and from the mask, line and ellipse tools, switching objects. NativeSculpt replaces BBrush

**0.6.1 Speed next to ZBrush** (built)
- Small strokes, picking, whole-mesh strokes and distant drawing; the comparison is in BENCHMARKS.md

**0.7 DynaMesh** (built)
- Remesh with even quads, only where the sculpt changed; Ctrl+drag; overlapping parts become one
- Sculpt booleans in Object Mode, on the keys of Hard Ops, while the engine keeps the sculpt, with a live preview.
  Applied in place, only around the cut, or as an exact cut that keeps the points of both and sharp edges
- Repairs broken meshes, and welds parts that are close to each other
- Blur and Polish, only for the last strokes
- Carve: brushes that dig in open holes instead of pushing the far side out, or cut straight through
- Next: keep polygroups apart

**0.8 Part of Blender's Sculpt Mode** (built)
- Works in the real Sculpt Mode, with one undo history and Blender's brushes, tools, menus and shortcuts
- Wireframe that shows the level the screen has room for
- Mirror on Y and Z, custom falloff curves, lights and color of Solid shading
- Polygroups are Blender's face sets, in the mesh, with Blender's brush for them
- Next: matcaps, Auto-Smooth, hidden parts saved in the file

**Later: whole-surface speed and memory**
- Layer strength over a whole 94M mesh: 319 ms drawn, target 100 ms
- Level down after a whole edit at 94M: 1.4 s the first time, target 0.5 s
- Engine memory at 94M: 12 GB now, target 7 GB (derive connectivity, pack normals)

**0.9 Feel**
- Pen pressure curves, checked with a real tablet (needs the user)
- Saved brushes with their own settings, stroke types (drag rect, spray), radial symmetry

**0.10 New shapes**
- Project between two sculpts, several objects (as SubTools)

**1.0 Finish**
- Painting colors, matcaps, sharp shading on cut edges
- Whole-surface changes on Vulkan as fast as on OpenGL. Strokes are (built)

Quad retopology (as ZRemesher) is not planned yet; Blender's own can be used on a finished sculpt.
