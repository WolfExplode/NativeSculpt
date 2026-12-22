"""Hiding and cutting in the viewport: scripts/blender.sh tests/bench_cut.py [-- levels=5]"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *

NS = enable(); S = sys.modules[f'{NS.__name__}.session']
LV = next((int(a[7:]) for a in ARGS if a.startswith('levels=')), 5)


def main():
    def T(name, f, n=1):
        r = []
        for _ in range(n): a = time.perf_counter(); f(); redraw(); r.append((time.perf_counter() - a) * 1e3)
        print(f'{name:44s} median {np.median(r):8.2f}  max {max(r):8.2f} ms', flush=True)
    clear(); o = cube_sphere(41); front_view()
    with bpy.context.temp_override(**view3d()): bpy.ops.native_sculpt.start()
    s = S.current; e = s.eng
    for _ in range(LV): e.divide()
    s.delete_lower(); redraw(20); yield
    w, h = sculpt_view(e, o); x, y = w / 2, h / 2; rect = [(x - 150, y - 100), (x + 150, y - 100), (x + 150, y + 100), (x - 150, y + 100)]
    print(f"{e.info['verts']} vertices, single level")
    T('isolate a rectangle', lambda: e.hide_shape(rect)); T('invert', e.hide_invert, 4)
    e.stroke_begin('DRAW', size=100, strength=.1, spacing=.02); r = iter(range(200)); q = lambda: e.stroke_sample(x + 200 + next(r), y)
    T('Draw stroke frame, partly hidden', q, 80); e.stroke_end(); T('show all', e.show_all)
    T('trim curve', lambda: s.cut([(x - 400, y), (x + 400, y + 9)], 'KEEP', False)); T('undo', e.undo); yield
    T('trim rectangle, mirrored', lambda: s.cut(rect, 'REMOVE', True)); print(f"{e.info['verts']} vertices"); T('undo', e.undo); yield
    T('slice', lambda: s.cut([(x - 400, y), (x + 400, y + 9)], 'SLICE', False)); T('isolate a part by clicking', lambda: e.hide_click(x, y + 80))
    T('delete hidden', s.delete_hidden); T('write back, new topology', lambda: s.flush(force=True))


run(main())
