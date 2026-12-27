# Benchmarks

Ryzen 9 7900X (12 cores), 64 GB, RTX 3090, Windows 10, Blender 5.2.5, 1920x1080 viewport.

- `sh scripts/blender.sh tests/bench_viewport.py` (add `--gpu-backend vulkan`, or `-- flat` for a mesh without levels)
- `sh scripts/blender.sh tests/bench_compare.py`

A frame is: one input sample, brush, normals, upload, full Blender window redraw and swap. VSync
is off, because it rounds every frame up to the monitor interval. Only frames with a dab count.
A frame ends when Blender hands it to the driver, so the GPU may still be drawing for a few ms.

## Targets, OpenGL (Blender's default here)

```
BENCH backend OPENGL NVIDIA GeForce RTX 3090/PCIe/SSE2  region 1920x1080
mesh 10328066 verts, 10328064 faces, 2048 chunks, 6 levels
first draw incl. index buffers: 2 ms
idle redraw                                  median    1.48  p95   10.22  max   10.44 ms  n=  60  
orbit                                        median    4.58  p95    6.70  max    9.11 ms  n=  60  
-- dab 200k: radius 304 px, 199959 vertices on the untouched surface
DRAW 200k (282 dabs)                         median    3.13  p95    8.59  max   13.42 ms  n= 240  PASS
CLAY 200k (282 dabs)                         median    1.94  p95    2.52  max    6.44 ms  n= 240  PASS
SMOOTH 200k (282 dabs)                       median    1.82  p95    2.28  max    5.73 ms  n= 240  PASS
MOVE 200k (240 dabs)                         median    1.63  p95    2.31  max    6.49 ms  n= 240  PASS
INFLATE 200k (282 dabs)                      median    1.80  p95    2.28  max    5.45 ms  n= 240  PASS
CREASE 200k (282 dabs)                       median    1.82  p95    2.29  max    5.88 ms  n= 240  PASS
MASK 200k (282 dabs)                         median    1.88  p95    4.63  max    7.01 ms  n= 240  PASS
-- dab 20k: radius 101 px, 19989 vertices on the untouched surface
DRAW 20k (282 dabs)                          median    1.77  p95    2.28  max    8.28 ms  n= 240  PASS
CLAY 20k (282 dabs)                          median    1.76  p95    2.40  max    5.92 ms  n= 240  PASS
SMOOTH 20k (282 dabs)                        median    1.75  p95    2.12  max    5.84 ms  n= 240  PASS
MOVE 20k (240 dabs)                          median    1.60  p95    1.98  max    7.94 ms  n= 240  PASS
INFLATE 20k (282 dabs)                       median    1.76  p95    2.27  max    6.44 ms  n= 240  PASS
CREASE 20k (282 dabs)                        median    1.81  p95    4.77  max    8.42 ms  n= 240  PASS
MASK 20k (282 dabs)                          median    1.74  p95    2.09  max    5.08 ms  n= 240  PASS
ALL STROKE FRAMES                            median    1.80  p95    3.85  max   13.42 ms  n=3360  PASS
stroke undo (to finished frame)              median    1.62  max   32.57 ms  target 50  PASS
stroke redo (to finished frame)              median    1.59  max   31.27 ms  target 50  PASS
layer strength, 60% of mesh in layer         median   32.14  max   32.63 ms  target 100  PASS
layer strength, one-stroke layer             median    1.87  max    5.86 ms  target 100  PASS
level 6 -> 5 after edits                     median   61.84  max  167.42 ms  target 500  PASS
level 5 -> 6 after edits                     median   85.24  max   87.94 ms  target 500  PASS
level 1 -> 6                                 median    4.08  max    4.61 ms  target 500  PASS
first write back, new topology at this level: 461 ms
write back (positions, levels, layers)       median   23.28  max   24.59 ms  target 1000  PASS
finish session: 108 ms
BENCH RESULT: all targets met
EXIT 0
```

The same mesh imported as one flat 10M level:

```
BENCH backend OPENGL NVIDIA GeForce RTX 3090/PCIe/SSE2  region 1920x1080
start on flat mesh: 0.79 s
mesh 10328066 verts, 10328064 faces, 2048 chunks, 1 levels
idle redraw                                  median    1.38  p95    1.95  max    2.42 ms  n=  60  
ALL STROKE FRAMES                            median    1.88  p95    4.21  max   11.46 ms  n=3360  PASS
stroke undo (to finished frame)              median    1.72  max   32.26 ms  target 50  PASS
stroke redo (to finished frame)              median    1.75  max   30.87 ms  target 50  PASS
layer strength, 62% of mesh in layer         median   26.37  max   29.28 ms  target 100  PASS
layer strength, one-stroke layer             median    2.03  max    4.24 ms  target 100  PASS
first write back, new topology at this level: 92 ms
write back (positions, levels, layers)       median   31.84  max   33.27 ms  target 1000  PASS
```

## Version 0.2: morph target and level tools

OpenGL, same mesh, run right after 0.1.0 on a PC that was also busy with other programs:

```
                                             0.1.0                        0.2.0
ALL STROKE FRAMES                 p95  8.00  max 57.85 ms     p95  7.46  max 16.21 ms
level 6 -> 5 after edits       median 67.21  max 182.18 ms  median 75.94  max 196.59 ms
level 5 -> 6 after edits       median 87.40  max  89.84 ms  median 90.04  max  90.34 ms
morph switch                                                median 48.70  max  48.74 ms
morph slider                                                median 36.85  max  37.30 ms
```

An earlier 0.2 run on the same busy PC had 10 of 3840 frames over 20 ms, the worst 340 ms (idle redraws were
also slow, 9 ms). One-time operations in that run: Cage 345 ms on level 5 and 617 ms on level 1 (which redoes
all levels above it), Del Lower on level 5 949 ms, Reconstruct of a 10M mesh with a 2.6M base 1.6 s.

## Version 0.3: 41M and 100M vertices, OpenGL

The engine draws by itself: about 1000 chunks per draw call instead of one call from Python per chunk. It also
stores less per vertex, and a stage no longer waits for worker threads that got no work. `idle redraw, GPU
finished too` includes waiting for the graphics card. `levels=6`, before (0.2) and after:

```
mesh 41312258 verts, 41312256 faces, 5990 chunks, 7 levels
                                                          0.2.0                              0.3.0
idle redraw                          median   8.35  p95  15.88  max  17.99    median  2.21  p95  2.84  max  3.40 ms
orbit                                median  15.32  p95  19.56  max  20.77    median  3.06  p95  3.59  max  3.96 ms
ALL STROKE FRAMES                    median  10.35  p95  16.35  max  48.06    median  3.87  p95  6.33  max 15.67 ms
morph switch                         median 168.60               max 182.02    median 152.91            max 180.28 ms
morph slider                         median 131.36               max 132.99    median 115.24            max 123.15 ms
level 7 -> 6 after edits             median 279.49              max 1038.37    median 376.35            max 647.29 ms
level 6 -> 7 after edits             median 338.69               max 344.95    median 379.00            max 398.19 ms
first write back                            4152 ms                                  1995 ms
memory used at the peak                     28.5 GB                                  17.1 GB
```

100M (`n=64 levels=6 limit=5 nostack`: Blender Level 5; Cage, Del Lower and Reconstruct left out):

```
mesh 100663298 verts, 100663296 faces, 16384 chunks, 7 levels
idle redraw                                  median    2.13  p95    2.62  max    2.76 ms  n=  60
idle redraw, GPU finished too                median    3.18  p95    5.98  max    6.14 ms  n=  30
orbit                                        median    4.14  p95   47.88  max   85.37 ms  n=  60  (first upload of the back)
ALL STROKE FRAMES                            median    5.12  p95    8.65  max   27.55 ms  n=3840  PASS
stroke undo (to finished frame)              median    5.37  max  234.77 ms  target 50  FAIL
morph switch                                 median  491.63  max  557.69 ms  target 100  FAIL
morph slider                                 median  297.54  max  324.41 ms  target 100  FAIL
layer strength, 100% of mesh in layer        median  446.20  max  481.03 ms  target 100  FAIL
layer strength, one-stroke layer             median   11.19  max   13.49 ms  target 100  PASS
level 7 -> 6 after edits                     median  920.96  max 2553.62 ms  target 500  FAIL
level 6 -> 7 after edits                     median  958.21  max 1031.79 ms  target 500  FAIL
write back (positions, levels, layers)       median 1213.83  max 1274.26 ms  target 1000  FAIL
finish session: 6973 ms (0.7 s in a separate run with three strokes)
memory used at the peak: 23.1 GB
```

Engine alone at 100M: 12.0 GB, was 15.9 GB. Writing back all 100M vertices took 4.2 s the first time and 0.4-0.6 s
after that. Blender's first redraw of that mesh took 6 s, and reopening the sculpt was stopped by the test at
33 GB used (5 GB left on this PC).

10M still meets every target: all stroke frames median 1.83, p95 3.54, max 10.98 ms. Vulkan, which still draws
through Python, is unchanged within its large variation (two runs each at 10M: worst frame 98 and 126 ms before,
123 and 196 ms after).

## Version 0.4: local level changes, morphing in place, OpenGL

Level changes only recalculate the parts that depend on something that moved. The morph slider reuses its undo
step, Switch exchanges the two shapes in place, and both skip parts that equal the target (in this benchmark only the
sculpted area differs). Hidden parts are uploaded, and drawn once, while idle. Median / worst, ms:

```
                                              41M 0.3.0       41M 0.4.0        100M 0.3.0       100M 0.4.0
all stroke frames, p95 / worst               6.61 / 14.94    6.44 / 11.50     8.65 / 27.55     7.99 / 16.34
stroke undo                                  2.83 / 76.84    4.65 /  8.11     5.37 / 234.8     5.90 /  9.99
morph switch                                152.9 / 180.3   26.82 / 28.46    491.6 / 557.7    55.19 / 56.15
morph slider                                115.2 / 123.2    8.74 / 29.31    297.5 / 324.4    12.18 / 59.93
top level -> one lower, after edits         314.4 / 694.5   63.34 / 668.2    921.0 / 2554     216.0 / 2340
one lower -> top level, after edits         314.6 / 316.7   17.11 / 51.22    958.2 / 1032     32.79 / 105.8
layer strength, layer on the whole mesh     144.5 / 148.9   140.2 / 150.8    446.2 / 481.0    376.8 / 392.1
write back                                  81.40 / 89.49   58.88 / 60.07    1214  / 1274     237.2 / 257.9
```

The worst change to a lower level is the first one, after an edit of the whole surface. Turning a fresh 100M mesh once
around: worst frame 286 ms before the hidden parts were drawn while idle, 15.5 ms after. Finishing the long 100M benchmark
session took 5.8 s. 10M meets every target; 0.3.0 and 0.4.0 are equal there while sculpting (two alternating runs
each: p95 4.67 and 4.81 against 4.89 and 4.99 ms).

`test_local_levels_*` runs random sessions (strokes, layers, masks, undo, level changes; closed, open and mixed meshes)
through the local and the full calculation, compares every level, and reloads the stored detail.

## Version 0.5: hiding and cutting

`sh scripts/blender.sh tests/bench_cut.py [-- levels=6]`, one level, until the redraw is finished, ms:

```
                                   10M       41M
isolate a rectangle                290       720
invert (median)                    157       341
Draw stroke frame, partly hidden   2.5       2.7
trim curve                         479      1471
undo of that                        96       317
trim rectangle, mirrored           921      3478
slice                             1293      2908
isolate a part by clicking         427      1039
delete hidden                      317       912
write back, new topology          2011      6959
```

Cutting at 100M was not measured. `bench_viewport.py` at 10M still meets every target.

## Version 0.6: polygroups, mask tools, new brushes

Sculpting speed is the same as in 0.5. Both were run in turn on a PC where other programs kept the graphics card
at 99%, so these times are higher than those above and only comparable with each other. Median / p95 / worst, ms:

```
                                   0.5.0                    0.6.0
all stroke frames, 10M (run 1)     4.68 /  6.87 / 10.53     4.73 /  6.95 / 11.48
all stroke frames, 10M (run 2)     4.70 /  6.84 / 10.88     3.80 /  6.00 /  9.73
all stroke frames, 41M             6.77 /  9.01 / 13.36     6.80 /  9.07 / 12.29
all stroke frames, 100M            8.78 / 11.30 / 15.54     8.74 / 11.32 / 16.64
```

Targets still missed, as in 0.5: strength of a layer on the whole mesh (152 ms at 41M, 426 ms at 100M), and the first
change to a lower level after an edit of the whole surface (0.8 s and 2.5 s).

`python tests/bench_tools.py 64 6`, engine only at 100M, ms: mask rectangle 147, grow 234, blur 278, group from mask
113, auto groups 710, isolate a polygroup 25. The new brushes take 1.1 to 1.5 per frame, 4.6 at worst.

Isolating took 1423 ms at first: every face wrote to one shared flag, so all threads waited for each other. Hiding had
the same fault since 0.5; the times listed for version 0.5 were measured with it.

## Against Blender's own Draw brush

Same mesh, mouse path, radius, strength and spacing setting, driven by the same simulated mouse
events (one move per pass of the event loop). The brushes are not identical, so the number of moved
vertices differs somewhat.

```
mesh 10328066 region 1574 942
NativeSculpt radius 75px     median     2.9  p95     4.3  max    10.8 ms   stroke end   13.7 ms   205923 vertices moved
Blender radius 75px          median    23.0  p95    28.9  max    43.4 ms   stroke end   52.5 ms   229922 vertices moved
NativeSculpt radius 230px    median     2.8  p95     8.8  max    12.0 ms   stroke end    5.2 ms   613298 vertices moved
Blender radius 230px         median    28.3  p95    35.3  max    50.9 ms   stroke end   35.0 ms   752672 vertices moved
```

## Vulkan

Strokes are on target since sculpted chunks are drawn from uniform buffers, which Blender's Python API can update. Before,
each change needed new vertex buffers, and getting memory for those took 50-190 ms every few dozen frames.

```
10M, stroke frames               median     p95      max
Vulkan, new vertex buffers       4.6-6.9          198.8 ms   69 of 1920 over 20 ms (large brushes only)
Vulkan, uniform buffers           4.79     6.77     12.3 ms   none of 3840 over 20 ms
OpenGL, same session              6.05     8.77     77.9 ms   1 of 3840 over 20 ms, outside our drawing

41M, Vulkan                       7.14    10.25     17.4 ms   none over 20 ms
41M, turning the view             4.25     5.56      6.0 ms
41M, layer strength, whole mesh    328               581 ms   target 100, missed
41M, first level down after that    59               991 ms   target 500, missed
```

At 100M OpenGL is clearly faster (one run each, one after the other):

```
100M, ms                         Vulkan median / max    OpenGL median / max
stroke frames                       13.3 /   73.0          6.9 /  176.0
stroke frames over 20 ms            140 of 3840            43 of 3840
turning the view                     9.5 /   14.0          4.8 /   15.4
morph switch                       170.9 /  172.1         59.4 /   59.7
layer strength, whole mesh         506.8 /  693.2        333.7 /  372.2
level down after edits             126.0 / 2363.8        167.9 / 1021.2
graphics memory, all programs           10.3 GB                6.5 GB
```

### Navigation

`tests/bench_navigate.py` drags with the middle mouse button, 700 positions per row, vsync off. Missed: frames that took longer
than one refresh at 165 Hz. Before: one run. After: two runs at 41M, one at 10M.

```
Vulkan                            missed          p99, ms          max, ms
                              before  after    before  after    before  after
41M, just opened                7.5%   0.4%      23.9    5.0       237    243
41M, turning                    0.3%   0-3%       4.8  4-10          8   5-41
41M, right after face sets     16.4%   6-8%      21.4  13-17       171  59-106
10M, just opened                1.8%   0.7%       9.2    5.0       139     71
10M, right after face sets      0.8%   0.1%       5.0    2.5       126      8
```

What helped: loading the whole level at once when it is first drawn, no loading or timed writes to Blender while the view
moves, and one shared buffer of colors for all chunks in the same polygroup.

What is left at 41M after face sets is mostly catching up with the edit: after a pause the longest frame was 10 ms, though 7%
still took over 6 ms. The second 41M run had more slow frames everywhere, and so had Blender without NativeSculpt around that time
(up to 35 ms on Vulkan and 70 ms on OpenGL), so other programs were part of it.

```
100M, ms (one run each)          Vulkan median / p99    OpenGL median / p99
turning                             16.6 / 35.5            2.3 /  6.2
moving                              11.2 / 32.8            2.2 /  6.3
zooming                             10.4 / 22.1            2.4 /  8.4
```

At 100M most of a Vulkan frame is the thousands of draw calls made from Python, which OpenGL leaves to the engine.

Other programs using the PC add slow frames on both backends: one run had 30 ms stalls even in the engine's own calculation.

## Optimization attempts

OpenGL, frames with a 200k-vertex Draw dab (median / worst):

1. New vertex buffer per changed chunk, all triangles drawn: 17.8 / 69.5 ms.
2. Skipping chunks that face away (closed meshes), quarter-resolution index buffers where faces are
   below pixel size, uploading only visible chunks, and updating buffers in place through a mapped
   ring: 6.5 / 13.9 ms.
3. Chunk borders at full resolution in all index buffers, so mixed detail has no pinholes: no
   measurable cost.

One earlier OpenGL run had 6 frames of 3360 between 35 and 77 ms. Five later runs of the same
benchmark (16,800 frames) had none above 14 ms. The cause was not found.

Vulkan, frames with uploads. Blender's Python API can only create vertex buffers, not change them, and the time was
lost while its Vulkan backend allocated memory for them. 8 solved it:

1. Create buffers while drawing: about 40 ms for occasional dabs.
2. First use in a tiny separate pass: no change.
3. Upload before the redraw instead of during it: spikes stay.
4. Tiny or chunk-sized buffer cycled per redraw: 50 ms for occasional dabs.
5. 5 MB buffer cycled per redraw, 3 kept: 2.8 ms, spikes to 120 ms. With 12 kept: fewer spikes (used now).
6. Larger (19 MB, 38 MB) buffers: 65-110 ms every frame.
7. Growing the memory pool once at session start, 5 variants: spikes stay.
8. Vertices of sculpted chunks in uniform buffers, read by the vertex shader (used now): no spikes. Drawing everything that way
   costs about 3 ms more per frame with 1000 chunks in view, so chunks that were not sculpted keep vertex buffers.
9. A reserve of unused uniform buffers, filled while idle: the first dab on new places went from 55-70 ms to a normal frame.

## Version 0.6.1: compared with ZBrush 2024.0.2

Same PC, a sphere with 23.6M faces. ZBrush was timed from a ZScript (its clock has steps of about 1 ms),
NativeSculpt with `sh scripts/blender.sh tests/bench_like_zbrush.py` (`-- n=62` for 94M). Times in ms, including
drawing the result. A stroke is 80 mouse positions; ours redraws the whole Blender window after each one, `engine` is
the calculation alone. Other programs kept the graphics card at about 99% during our runs, so the drawn times
are higher than on a quiet PC.

```
                                 ZBrush 23.6M    0.6.1 23.6M   engine      0.6.1 94M   engine
Standard stroke, small              143 - 220            256       38            353       56
Standard stroke, large              347 - 425            273       33            338       98
Clay Buildup stroke, small          300 - 419            248       28            177       46
Clay Buildup stroke, large        1235 - 2001            261       26            190       58
layer strength, whole mesh         621 - 1234            129                     319
morph switch and slider             729 - 817        71 - 80               233 - 294
level down after a whole edit             634      458 - 550                    1403
level down again                          750              4                       4
level up, to the top              1713 - 2231         5 - 30                  4 - 82
mask everything                           234             30                     107
mask invert                                88             57                     152
groups, one per part                      733            488                    1211
divide to the top level            732 - 1475    838 - 1101                    3092
move or inflate the whole mesh      820 - 918      124 - 206               377 - 656
```

Limits of the comparison: a scripted ZBrush stroke may not redraw after every point. `level down after a whole
edit` includes about 250 ms at 23.6M for the first time a level is drawn; later ones take 110 to 240 ms. ZBrush at 94M was only
tried roughly, in a smaller document: Standard about 80 small and 218 large, Clay Buildup 246 - 511 small and
1723 - 1888 large, divide to the top 2754.

What changed since 0.6.0, engine only, 94M:

```
                                              0.6.0        0.6.1
one small dab                               1.11 ms      0.25 ms
finding the surface under the pointer       0.48 ms      0.06 ms
ending a whole-mesh stroke, repeated        3819 ms        37 ms
ending a whole-mesh stroke in a layer       9901 ms       196 ms
triangles drawn, whole sphere in view         9.4M         7.0M
```

Undo steps and layers now keep their blocks in slabs that are used again: Windows took seconds to take back tens of
thousands of blocks. Up to 2 GB of emptied slabs stay reserved until the session ends.

## Version 0.7: DynaMesh

`sh scripts/blender.sh tests/bench_remesh.py`: a sphere with fine waves, remeshed by Blender's Voxel Remesh (with
Preserve Volume) and by DynaMesh. `kept` is how much of the height of the waves is left. Redraw comes on top.

```
faces before   after    Blender   DynaMesh   kept (both)   again after a stroke
1.57M          0.2M     1203 ms     162 ms        99%              21 ms
1.57M          0.9M     1800 ms     220 ms    99-100%         87 - 90 ms
6.29M          2.1M     6545 ms     795 ms       100%       198 - 249 ms
```

In the engine alone, a sculpt remeshed to 4.4M faces took 0.87 s and to 9.5M 1.8 s; after a stroke 0.47 and 1.0 s. The
time after a stroke hardly depends on its size: most of it goes into numbering all faces again. ZBrush was not timed.

Made faster on 2026-12-24, engine only, on the same machine. The same faces come out; points differ only where two
places on the old surface are equally near.

```
faces before   after     full remesh          again after a stroke
6.3M            0.9M      509 ->  316 ms        83 ->   48 ms
6.3M            2.3M      618 ->  441 ms       201 ->  107 ms
25.2M          10.7M     2644 -> 1766 ms       941 ->  510 ms
25.2M          42.6M     6201 -> 4398 ms      3890 -> 1993 ms
```

After a stroke only chunks and columns of the lattice near it are looked at. What is left goes mostly into making the
new mesh as a whole: its faces, numbers and neighbors.

### In place (2026-12-24)

After a stroke the new faces now go where the old ones were, and the rest of the mesh is not touched, also on the graphics
card. `sh scripts/blender.sh tests/bench_local.py`, OpenGL, vsync off, medians of 7 strokes; the redraw is the first one after it.

```
                      stroke of 10 px      30 px           75 px        whole sculpt
faces                 remesh  redraw   remesh  redraw   remesh  redraw   remesh  redraw
1.2M                    2 ms    2 ms     4 ms    2 ms     8 ms    3 ms    110 ms   17 ms
4.7M                    3 ms    6 ms     8 ms    7 ms    21 ms    8 ms    405 ms   60 ms
18.8M                   8 ms    7 ms    17 ms    8 ms    69 ms   11 ms   1603 ms  237 ms
```

A redraw without changes takes 1.4, 5.1 and 5.5 ms. The same pixel size covers more faces on a denser sculpt. Undo and redo take
0.3 to 3.5 ms at up to 11M, engine only. The write to Blender while idle is still one of the whole mesh.

### Carve (2026-12-25)

Engine only, 4.6M faces, a wall dug through and the hole then widened, 400 samples 4 ms apart. The remesh runs when the brush comes
through and takes at most about a third of the time after that.

```
brush radius   per sample, off   on     longest pause   samples over 16 ms
15 px              0.3 ms      0.9 ms        31 ms             7
40 px              0.9 ms      1.2 ms        82 ms             5
90 px              1.8 ms      2.0 ms       239 ms             3
```

Before the far side is reached, a sample at 17M faces takes 0.25 instead of 0.17 ms (30 px) and 1.2 instead of 0.6 ms (75 px).

Cut Through takes 0.02 ms per sample at any density, as the view only leaves out what is under the brush. The cut comes when the
button is released, and takes as long as there is new wall to make, about 4 million points a second. Engine only, for a
stroke along a third of the view with brushes of 15 to 90 px, through a flat slab, and through a ball of the same width:

```
faces     slab                 ball
2M        120 -  170 ms        230 -  310 ms
14 - 18M  800 - 1700 ms       1400 - 1900 ms
27M                           2700 - 3800 ms
```

## Blur and Polish by history (2026-12-25)

Engine only, 8M faces, one stroke, then DynaMesh, ms. In place, when at most a quarter of the points are to be smoothed.

```
no smoothing                              31-35
Blur 20, History 10                       69-79 (first 106)
Polish, History 10                      113-123 (first 218)
both                                    145-162 (first 175)
Blur 20, History 0, the first time         2675 (smooths everything)
```

## Stutters (2026-12-24)

OpenGL, vsync off. The worst one was the regular write into the real mesh, which now goes straight to Blender's memory and waits
until mouse and keyboard are still. The first write after dividing or remeshing makes the whole mesh; later ones only move points.

```
regular write to Blender              before      after
10M, first after dividing             455 ms     150 ms
41M                                  1556 ms   540-610 ms
100M                                 4162 ms    1360 ms
10M, later ones                        47 ms      50 ms
41M, later ones                       210 ms     210 ms
0.9M, after each DynaMesh             220 ms      19 ms
4.5M                                 1129 ms      66 ms
9.7M                                 2493 ms     131 ms
```

At 100M the first turns after opening had frames up to 64 ms, because the driver prepares each buffer when it is first used. That
now happens in the first draw, which takes about 0.1 s longer: up to 12 ms, 0.4-1% of frames late at 165 Hz. After that at most
0.1% were late, face sets included (longest frame 6 ms).

`tests/bench_work.py` makes 15 strokes, each followed at once by turning the view. Three runs at 41M: strokes up to 11 ms; turning
up to 13, 14 and 28 ms. Other runs were slower while other programs worked: one at 41M had 35 stroke frames over 20 ms, up to
443 ms, and one at 100M had 8. An earlier 100M run on a quiet PC had none.

### After an undo, with a boolean waiting (2026-12-27)

Blender reports every object as changed after an undo, so the preview made all cutters again, and the distances to the whole
sculpt. Now a cutter is only made again when its mesh differs, the sculpt is only looked at around what changed, and both wait
for a pause of 0.4 s, as after a stroke. `tests/bench_undo.py`, 10M sculpt, cutter with 4.4M points, longest stall after each undo or redo:

```
before        1468 - 1908 ms
after           61 -   84 ms
```

The rest is the lattice (28-36 ms, of which 17 at any density), comparing the cutter (11 ms), its textures and the redraw. Without a
boolean nothing of ours runs after an undo. What is left then are the redraws of Blender's viewport anti-aliasing, 8 by default.
