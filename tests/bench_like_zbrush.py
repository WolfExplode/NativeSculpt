"""The operations timed in ZBrush with a ZScript, on a sphere of the same density (see BENCHMARKS.md).

Args: n=31 levels=6 gives 23.6M faces. A stroke is 80 mouse positions, 300 pixels long, on a sphere with a radius of
262 pixels. 'drawn' redraws the window after every position, 'engine' only calculates.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *

arg = lambda k, d: int(next((a.split('=')[1] for a in ARGS if a.startswith(k + '=')), d))


def ms(f):
    a = time.perf_counter(); f(); return (time.perf_counter() - a) * 1e3


def main():
    S = enable().session
    clear(); o = cube_sphere(arg('n', 31)); v = view3d()
    with bpy.context.temp_override(**v): bpy.ops.screen.screen_full_area(use_hide_panels=True)
    yield; yield
    s = S.start(o); e = s.eng
    for k in range(arg('levels', 6)): print(f'divide to {k + 2:2d} {ms(e.divide):32.0f} ms')
    top = e.info['level']; print(f"{e.info['faces'] / 1e6:.1f}M faces, engine memory {e.info['memory'] / 1e9:.1f} GB", flush=True)
    e_px = lambda: 1 / sys.modules[enable().__name__ + '.engine'].lib().ns_radius_at(e.h, 0, 0, 0, 1.0)
    front_view(3, ortho=True); w, h = sculpt_view(e, o)
    r3 = view3d()['region_data']; r3.view_distance *= e_px() / 262; r3.update(); redraw(3); w, h = sculpt_view(e, o)
    print(f'sphere radius {e_px():.0f} px'); yield

    def show(name, r): print(f'{name:40s} median {np.median(r):8.1f}   worst {max(r):8.1f} ms', flush=True)
    for b in ('DRAW', 'BUILDUP', 'SMOOTH', 'MOVE'):
        for size in (20, 75):
            for drawn in (False, True):
                r = []
                for k in range(3):
                    def stroke():
                        e.stroke_begin(b, size=size, strength=.3)
                        for t in range(80):
                            e.stroke_sample(w / 2 - 150 + 300 * t / 79, h / 2 - 60 + 60 * k + 15 * np.sin(6 * t / 79))
                            redraw() if drawn else e.refresh()
                        e.stroke_end()
                    r.append(ms(stroke)); redraw()
                show(f"{b} radius {size}, {'drawn' if drawn else 'engine'}, per stroke", r); yield

    act = lambda name, *fs: show(name, [ms(lambda: (f(), redraw())) for f in fs])
    act('store morph', e.morph_store); u = e.layer_add('L')
    def inflate():
        e.stroke_begin('MOVE', size=5000, strength=1, falloff='SPHERE'); e.stroke_sample(w / 2, h / 2); e.stroke_sample(w / 2 + 20, h / 2 + 20); e.stroke_end()
    act('edit whole mesh, in layer', inflate); e.layer_record(u, False)
    act('layer strength', *[lambda x=x: e.layer_strength(u, x) for x in (.9, .8, .7, .6, .5)]); yield
    act('morph switch', e.morph_switch, e.morph_switch)
    act('morph slider', *[lambda x=x: e.morph_by(x, 1) for x in (.1, .2, .3)]); yield
    act('edit whole mesh', inflate)
    act('level down after whole edit', lambda: e.set_level(top - 1)); act('level up', lambda: e.set_level(top))
    act('level down again', lambda: e.set_level(top - 1)); act('level up again', lambda: e.set_level(top)); yield
    act('to level 1', lambda: e.set_level(0)); act('to top', lambda: e.set_level(top))
    act('mask all', lambda: e.mask('FILL')); act('mask invert', lambda: e.mask('INVERT')); act('mask clear', lambda: e.mask('CLEAR'))
    act('auto groups', e.group_parts); act('undo', e.undo)
    print(f"engine memory {e.info['memory'] / 1e9:.1f} GB, undo {e.info['undo_memory'] / 1e9:.1f} GB")


run(main())
