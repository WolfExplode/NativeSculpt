# Goal

A sculpting program inside Blender that a ZBrush user can switch to: the same speed at 30M to 100M
points, the same working habits, and the tools used every day. It stays an add-on. Blender takes
about 1.5 ms of a frame, so a fork would not make sculpting faster.

A stage is finished when the engine tests and Blender tests pass and sculpting at 10M, 41M and 100M
is not slower than before.

## Stages

**0.6 Workflow (BBrush) and everyday tools** (built)
- Polygroups: from the mask, from what is visible, one per part; Ctrl+Shift+click isolates them
- Mask with a rectangle or lasso; grow, shrink, blur and sharpen the mask
- Brushes: Clay Buildup, Flatten, Trim Dynamic, Pinch, Snake Hook, Layer
- Alphas, lazy mouse
- From BBrush: a remembered Shift brush, Ctrl+W, Ctrl +/-, Shift+wheel, Ctrl+right drag, silhouette

**0.6.1 Speed next to ZBrush** (built)
- Small strokes, picking, whole-mesh strokes and distant drawing; the comparison is in BENCHMARKS.md

**0.7 DynaMesh** (built)
- Remesh with even quads, only where the sculpt changed; Ctrl+drag; overlapping parts become one
- Next: subtract a part, keep polygroups apart, polish

**Later: whole-surface speed and memory**
- Layer strength over a whole 94M mesh: 319 ms drawn, target 100 ms
- Level down after a whole edit at 94M: 1.4 s the first time, target 0.5 s
- Engine memory at 94M: 12 GB now, target 7 GB (derive connectivity, pack normals)

**0.8 Feel**
- Pen pressure curves, checked with a real tablet (needs the user)
- Saved brushes with their own settings, stroke types (drag rect, spray), symmetry on Y and Z, radial

**0.9 New shapes**
- Project between two sculpts, several objects (as SubTools)

**1.0 Finish**
- Painting colors, matcaps, sharp shading on cut edges
- Vulkan without hitches. This needs vertex buffer updates in Blender's Python API

Quad retopology (as ZRemesher) is not planned yet; Blender's own can be used on a finished sculpt.
