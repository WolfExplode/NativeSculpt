"""Remeshing again after a stroke, with the redraw that shows it: the time should follow from the stroke, not from the sculpt.
sh scripts/blender.sh tests/bench_local.py [-- res=1000,2000]"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *

RES = next(([int(x) for x in a[4:].split(',')] for a in ARGS if a.startswith('res=')), [500, 1000, 2000])


def ms(f): a = time.perf_counter(); r = f(); return r, (time.perf_counter() - a) * 1e3


def main():
    S = enable().session; v = view3d()
    with bpy.context.temp_override(**v): bpy.ops.screen.screen_full_area(use_hide_panels=True)
    yield; yield
    for res in RES:
        clear(); o = cube_sphere(48); s = S.start(o); e = s.eng; front_view(3, ortho=True); redraw(2)
        _, t = ms(lambda: e.remesh(res)); _, d = ms(redraw); redraw(30); base = np.median([ms(redraw)[1] for _ in range(9)])
        print(f'{e.info["faces"] / 1e6:5.1f}M faces: whole {t:5.0f} ms, redraw {d:4.0f} ms, a redraw without changes {base:.1f} ms', flush=True)
        for size in (10, 30, 75):
            r = []
            for k in range(7):
                w, h = sculpt_view(e, o); e.stroke_begin('DRAW', size=size, strength=1, invert=k % 2 == 0)
                for i in range(20): e.stroke_sample(w / 2 - 200 + 60 * k + 2 * i, h / 2 + 2 * i)
                e.stroke_end(); redraw(); n, a = ms(lambda: e.remesh(res)); assert n == 2; r.append((a, ms(redraw)[1], ms(redraw)[1]))
            r = np.array(r); print(f'{"":14s}stroke of {size:2d} px: remesh {np.median(r[:, 0]):5.1f} ms, most {r[:, 0].max():5.1f}; first redraw {np.median(r[:, 1]):5.1f}, most {r[:, 1].max():5.1f}; next {np.median(r[:, 2]):.1f}', flush=True)
        yield; S.end(); yield


run(main())
