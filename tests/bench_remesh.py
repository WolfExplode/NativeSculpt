"""DynaMesh against Blender's Voxel Remesh on the same shapes: a sphere with fine waves of 1% of its radius.
sh scripts/blender.sh tests/bench_remesh.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *

wave = lambda d: .01 * np.sin(60 * d).prod(1)


def ms(f): a = time.perf_counter(); r = f(); return r, (time.perf_counter() - a) * 1e3


def kept(p):  # how much of the height of the waves is left
    p = p.astype(float); r = np.linalg.norm(p, axis=1); w = wave(p / r[:, None]); return 100 * ((r - 1) * w).sum() / (w * w).sum()


def shape(n, levels):
    clear(); o = cube_sphere(n); m = o.modifiers.new('s', 'SUBSURF'); m.levels = levels; bpy.context.view_layer.objects.active = o; bpy.ops.object.modifier_apply(modifier='s')
    d = coords(o).astype(float); d /= np.linalg.norm(d, axis=1)[:, None]; o.data.vertices.foreach_set('co', (d * (1 + wave(d))[:, None]).astype(np.float32).ravel()); o.data.update(); return o


def main():
    S = enable().session; v = view3d()
    with bpy.context.temp_override(**v): bpy.ops.screen.screen_full_area(use_hide_panels=True)
    yield; yield
    for n, levels, res in ((8, 6, 200), (8, 6, 440), (8, 7, 660)):
        o = shape(n, levels); a = len(o.data.polygons); me = o.data; me.remesh_voxel_size = 2.02 / res; me.use_remesh_fix_poles = False; me.use_remesh_preserve_volume = True
        with bpy.context.temp_override(**view3d()): _, t = ms(bpy.ops.object.voxel_remesh)
        print(f'{a / 1e6:.2f}M faces  Blender {t:6.0f} ms  {len(o.data.polygons) / 1e6:.2f}M, {kept(coords(o)):3.0f}% kept', flush=True)
        o = shape(n, levels); s = S.start(o); e = s.eng; front_view(3, ortho=True); redraw(2)
        _, t = ms(lambda: e.remesh(res)); _, d = ms(redraw)
        print(f'{"":12s}  DynaMesh {t:5.0f} ms  {e.info["faces"] / 1e6:.2f}M, {kept(e.positions()):3.0f}% kept, first redraw {d:.0f} ms', flush=True)
        for size in (20, 75):
            r = []
            for k in range(3):
                w, h = sculpt_view(e, o); e.stroke_begin('HOOK', size=size, strength=1)
                for i in range(20): e.stroke_sample(w / 2 - 100 + 100 * k + 4 * i, h / 2 + 4 * i)
                e.stroke_end(); redraw(); r.append((ms(lambda: e.remesh(res))[1], ms(redraw)[1]))
            print(f'{"":14s}again after a stroke of {size} px: {np.median([x[0] for x in r]):.0f} ms, redraw {np.median([x[1] for x in r]):.0f} ms', flush=True)
        yield; S.end(); yield


run(main())
