"""Engine-only timings at about 10M vertices (no Blender, no GPU)."""
import time, sys
import numpy as np
import test_engine as T

def t(name, f, n=1):
    r = []
    for _ in range(n):
        a = time.perf_counter(); f(); r.append((time.perf_counter() - a) * 1e3)
    r.sort(); print(f'{name:34s} median {r[len(r)//2]:8.2f} ms  max {r[-1]:8.2f} ms'); return r[len(r)//2]

co, q = T.cube_sphere(41)
e = T.make(co, q)
for i in range(5): t(f'divide to level {i+1}', e.divide)
print(e.info)
e.set_view(T.MVP, 1080, 1080); n = e.info['chunks']; e.update_draw(n)
e.morph_store()
for b in T.E.BRUSHES:
    for size in (20, 75):
        e.stroke_begin(b, size=size, strength=.5); pts = np.linspace(400, 700, 60); r = []; c = []
        for x in pts:
            a = time.perf_counter(); e.stroke_sample(x, 540); u = e.update_draw(n); r.append((time.perf_counter() - a) * 1e3); c.append(len(u))
        a = time.perf_counter(); e.stroke_end(); end = (time.perf_counter() - a) * 1e3
        p = e.info
        print(f'{b:8s} size {size:3d}: sample median {np.median(r):6.2f} p95 {np.percentile(r,95):6.2f} max {max(r):6.2f} ms, chunks {np.median(c):.0f}, end {end:.1f}')
t('undo', e.undo); t('redo', e.redo)
t('down 5->4 after edits', lambda: e.set_level(4)); t('up unchanged', lambda: e.set_level(5))
e.set_level(4); e.set_view(T.MVP, 1080, 1080); T.stroke(e, 'MOVE', ((500, 540), (560, 540)), size=100)
t('up after low edit', lambda: e.set_level(5))
a = e.layer_add('full'); e.set_view(T.MVP, 1080, 1080)
e.stroke_begin('MOVE', size=2000, strength=1, falloff='SPHERE'); e.stroke_sample(540, 540); e.stroke_sample(560, 560); e.stroke_end(); e.update_draw(n); e.layer_record(a, False)
k = [0]
def st(): k[0] += .1; e.layer_strength(a, k[0]); e.update_draw(n)
t('full layer strength + normals', st, 7)
v = e.chunk_sizes(); off = np.concatenate([[0], np.cumsum(v)]).astype(np.int64); buf = np.empty((off[-1], 4), np.float32); al = np.arange(n, dtype=np.int32)
t('fill all vertices', lambda: e.fill_verts(al, off, buf), 5)
t('down with full layer', lambda: e.set_level(4))
b = np.empty(e.serialized_size(), np.uint8); t('serialize', lambda: e.serialize(b)); print(len(b) / 1e6, 'MB')
t('deserialize', lambda: T.E.Engine.deserialize(b, len(b)))
