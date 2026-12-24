"""What the wireframe costs per redraw, with the graphics card's work, near and far. -- levels=5 (10M), 6 (41M); n=62 levels=6 (94M)"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *

LEVELS = int(next((a.split('=')[1] for a in ARGS if a.startswith('levels=')), 5))
N = int(next((a.split('=')[1] for a in ARGS if a.startswith('n=')), 41))


def main():
    import gpu
    S = enable().session; clear(); o = cube_sphere(N); s = S.start(o); e, r = s.eng, s.renderer; O = view3d()['space_data'].overlay
    for _ in range(LEVELS): e.divide()
    s.touched('Divide'); f = gpu.types.GPUOffScreen(8, 8); reg = view3d()['region']
    def ms(g, n=30):
        t = []
        for i in range(n):
            a = time.perf_counter(); g(i)
            with f.bind(): gpu.state.active_framebuffer_get().read_color(0, 0, 1, 1, 4, 0, 'FLOAT')
            t.append((time.perf_counter() - a) * 1e3)
        return f'{np.median(t):6.2f} / {max(t):6.2f}'
    print(f"{e.info['verts'] / 1e6:.1f}M vertices, region {reg.width} x {reg.height}; ms: median / max", flush=True)
    front_view(2.6)
    for _ in range(300):
        redraw()
        if not r.waiting: break
    for dist in (40, 8, 2.6, 1.3, 1.05, 1.01):
        rest = []
        for on in (False, True):
            O.show_wireframes = on; front_view(dist); q = view3d()['region_data'].view_rotation.copy(); redraw(3)
            still = ms(lambda i: redraw())
            def turn(i): view3d()['region_data'].view_rotation = q @ Quaternion((0, 0, 1), .01 * i); redraw()
            rest.append((still, ms(turn))); view3d()['region_data'].view_rotation = q; redraw()
        print(f'distance {dist:5} still {rest[0][0]} -> {rest[1][0]}   turning {rest[0][1]} -> {rest[1][1]}   {r.lines} lines', flush=True)
        if 'levels' in ARGS:
            R = view3d()['region_data']; m = R.perspective_matrix @ s.world; c, k, w = e.wire(m, (*(R.view_matrix @ s.world).inverted().translation, 1), reg.width, reg.height, e.info['chunks'])
            print('   levels', np.bincount(k), 'parts', {len(e.wire_lines(int(x), int(y))) for x, y in zip(c[:50], k[:50])})
        shot(f'bench_wire_{dist}'); yield
        w, h = sculpt_view(e, s.obj)
        if dist == 2.6:
            for on in (False, True):
                O.show_wireframes = on; redraw(2); e.stroke_begin('DRAW', size=60, strength=.3); print('  stroke, wire', on, ms(lambda i: (e.stroke_sample(w / 2 - 150 + 8 * i, h / 2), redraw())), flush=True); e.stroke_end(); s.touched()


run(main())
