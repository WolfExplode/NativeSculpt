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

## Vulkan: not on target

Typical frames are as fast as on OpenGL, but some take 50-130 ms.

```
BENCH backend VULKAN NVIDIA GeForce RTX 3090  region 1920x1080
mesh 10328066 verts, 10328064 faces, 2048 chunks, 6 levels
idle redraw                                  median    1.30  p95    5.84  max    6.00 ms  n=  60  
ALL STROKE FRAMES                            median    1.72  p95    7.14  max  135.18 ms  n=3360  FAIL
stroke undo (to finished frame)              median    1.91  max   71.99 ms  target 50  FAIL
stroke redo (to finished frame)              median    1.57  max   78.67 ms  target 50  FAIL
layer strength, 60% of mesh in layer         median   52.37  max   63.22 ms  target 100  PASS
layer strength, one-stroke layer             median    1.87  max    9.72 ms  target 100  PASS
level 6 -> 5 after edits                     median   90.88  max  238.80 ms  target 500  PASS
level 5 -> 6 after edits                     median  105.98  max  111.97 ms  target 500  PASS
level 1 -> 6                                 median    3.19  max   10.63 ms  target 500  PASS
first write back, new topology at this level: 527 ms
write back (positions, levels, layers)       median   18.93  max   18.99 ms  target 1000  PASS
```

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

Vulkan, frames with uploads. Blender's Python API can only create vertex buffers, and the time is
lost while its Vulkan backend allocates memory for them:

1. Create buffers while drawing: about 40 ms for occasional dabs.
2. First use in a tiny separate pass: no change.
3. Upload before the redraw instead of during it: spikes stay.
4. Tiny or chunk-sized buffer cycled per redraw: 50 ms for occasional dabs.
5. 5 MB buffer cycled per redraw, 3 kept: 2.8 ms, spikes to 120 ms. With 12 kept: fewer spikes (used now).
6. Larger (19 MB, 38 MB) buffers: 65-110 ms every frame.
7. Growing the memory pool once at session start, 5 variants: spikes stay.
