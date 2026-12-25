"""Times masking and polygroups on a dense mesh, engine only: bench_tools.py [n] [levels]. 41 6: 41M, 64 6: 100M points."""
import sys, time
import numpy as np
n, levels = (int(a) for a in (sys.argv[1:3] if len(sys.argv) > 2 else (41, 5)))
sys.argv = sys.argv[:1]
import test_engine as T

e = T.make(*T.cube_sphere(n))
for _ in range(levels): e.divide()
e.set_view(T.MVP, 1080, 1080); e.refresh()
print(f"mesh {e.info['verts']} verts, engine memory {e.info['memory'] / 1e9:.1f} GB")


def t(name, f):
    a = time.perf_counter(); r = f(); b = time.perf_counter(); e.refresh()
    print(f'{name:36s} {(b - a) * 1e3:8.0f} ms', flush=True); return r


box = [(540, 100), (900, 100), (900, 900), (540, 900)]
t('mask rectangle', lambda: e.mask_shape(box))
for op in ('GROW', 'SHRINK', 'BLUR', 'SHARPEN', 'INVERT'): t('mask ' + op.lower(), lambda: e.mask(op))
t('group from mask', e.group_new)
t('isolate a polygroup by clicking', lambda: e.hide_click(700, 540)); t('show all', e.show_all)
t('auto groups', e.group_parts); t('undo of that', e.undo)
t('group by normals', e.group_normals); t('undo of that', e.undo)
for name, mask in (('all', False), ('half masked', True)):
    if mask: e.mask_shape(box)
    t(f'gizmo begins, {name}', lambda: e.transform_begin((0, 0, 0)))
    r = []
    for a in np.linspace(1, 30, 10):
        m = T.turn(a); x = time.perf_counter(); e.transform_to(m); y = time.perf_counter(); e.refresh(); r.append(((y - x) * 1e3, (time.perf_counter() - y) * 1e3))
    print('gizmo per frame: points %.0f ms, normals %.0f ms' % tuple(np.median(r, 0)), flush=True)
    t(f'gizmo ends, {name}', e.stroke_end); t('undo of that', e.undo)
for b in T.E.BRUSHES[8:]:
    r = []; e.stroke_begin(b, size=40, strength=.4)
    for x in np.linspace(440, 700, 60): a = time.perf_counter(); e.stroke_sample(x, 540); e.refresh(); r.append((time.perf_counter() - a) * 1e3)
    e.stroke_end(); print(f'{b:10s} per frame: median {np.median(r):6.2f}  worst {max(r):6.2f} ms', flush=True)
