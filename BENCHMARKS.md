# Benchmarks

Ryzen 9 7900X, RTX 3090, 1920x1080, Blender 5.2.5, OpenGL backend, VSync off.
Run: `sh scripts/blender.sh tests/bench_viewport.py`

## Latest run

```
BENCH backend OPENGL NVIDIA GeForce RTX 3090/PCIe/SSE2  region 1920x1080
mesh 10328066 verts, 10328064 faces, 2048 chunks, 6 levels
first draw incl. index buffers: 6 ms
idle redraw                                  median    5.36  p95    7.29  max    8.31 ms  n=  60  
orbit                                        median    8.59  p95   10.91  max   11.88 ms  n=  60  
-- dab 200k: radius 304 px, 199959 vertices at centre
DRAW 200k (24 dabs)                          median    3.81  p95    7.93  max   10.91 ms  n= 240  PASS
CLAY 200k (24 dabs)                          median    2.52  p95    6.87  max    9.73 ms  n= 240  PASS
SMOOTH 200k (24 dabs)                        median    2.70  p95    6.10  max   10.22 ms  n= 240  PASS
MOVE 200k (240 dabs)                         median    5.11  p95    7.55  max   26.79 ms  n= 240  PASS
INFLATE 200k (24 dabs)                       median    3.13  p95    5.68  max   12.38 ms  n= 240  PASS
CREASE 200k (24 dabs)                        median    3.17  p95    5.78  max    9.41 ms  n= 240  PASS
MASK 200k (24 dabs)                          median    3.09  p95    6.25  max   14.51 ms  n= 240  PASS
-- dab 20k: radius 101 px, 7234 vertices at centre
DRAW 20k (72 dabs)                           median    3.19  p95    5.07  max    7.61 ms  n= 240  PASS
CLAY 20k (72 dabs)                           median    3.24  p95    7.40  max    9.13 ms  n= 240  PASS
SMOOTH 20k (72 dabs)                         median    3.25  p95    6.43  max   11.74 ms  n= 240  PASS
MOVE 20k (240 dabs)                          median    3.66  p95    6.09  max   10.07 ms  n= 240  PASS
INFLATE 20k (72 dabs)                        median    3.11  p95    6.17  max    9.13 ms  n= 240  PASS
CREASE 20k (72 dabs)                         median    3.14  p95    5.78  max    8.36 ms  n= 240  PASS
MASK 20k (72 dabs)                           median    3.26  p95    7.00  max   10.53 ms  n= 240  PASS
ALL STROKE FRAMES                            median    3.24  p95    6.77  max   26.79 ms  n=3360  PASS
stroke undo (to finished frame)              median    5.32  max   33.57 ms  target 50  PASS
stroke redo (to finished frame)              median    3.27  max   32.80 ms  target 50  PASS
layer strength, 100% of mesh in layer        median   48.12  max   51.85 ms  target 100  PASS
layer strength, one-stroke layer             median    7.58  max    9.61 ms  target 100  PASS
level 6 -> 5 after edits                     median   81.36  max  166.78 ms  target 500  PASS
level 5 -> 6 after edits                     median   93.28  max   95.10 ms  target 500  PASS
level 1 -> 6                                 median    5.49  max    6.39 ms  target 500  PASS
first write back, new topology at this level: 499 ms
write back (positions, levels, layers)       median   20.49  max   21.40 ms  target 1000  PASS
finish session: 144 ms
BENCH RESULT: all targets met
EXIT 0
```

## Optimization history (Draw brush frames with uploads, OpenGL)

1. New vertex buffer per changed chunk, all triangles drawn: median 17.8 ms, spikes to 70 ms.
2. Backface-cone culling, sub-pixel level of detail, visible-only uploads, and in-place
   updates through a mapped ring buffer: median 6.5 ms, worst 13.9 ms.

## Open

- Vulkan backend: frames with uploads take about 42 ms (idle 3 ms). A tiny warm-up pass did not
  help. In isolation the same uploads took about 1 ms, so the cost comes from the interaction
  with the viewport redraw. Not solved yet.
- Blender's own Draw brush has not been benchmarked for comparison.
