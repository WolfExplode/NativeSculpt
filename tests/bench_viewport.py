"""Speed targets, measured with scripted strokes in the real viewport.

Each frame applies one input sample (at least one dab) through the engine, then makes Blender
redraw and swap the whole window. Frames without a dab are left out. VSync is off (it would round every frame up to the monitor interval).
"""
import gc, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *

RESULTS = []
N = int(next((a.split('=')[1] for a in ARGS if a.startswith('n=')), 41))
LEVELS = int(next((a.split('=')[1] for a in ARGS if a.startswith('levels=')), 5))
FLAT = 'flat' in ARGS
LIMIT = int(next((a.split('=')[1] for a in ARGS if a.startswith('limit=')), 0))  # Blender Level
NOSTACK = 'nostack' in ARGS  # leave out Cage, Del Lower and Reconstruct, which hold every level twice


def ms(f):
    a = time.perf_counter(); f(); return (time.perf_counter() - a) * 1e3


def stats(name, r, p95=None, mx=None):
    r = np.array(r); q, m = np.percentile(r, 95), r.max()
    ok = '' if p95 is None else ('PASS' if q <= p95 and m <= mx else 'FAIL')
    print(f'{name:44s} median {np.median(r):7.2f}  p95 {q:7.2f}  max {m:7.2f} ms  n={len(r):4d}  {ok}', flush=True)
    RESULTS.append((name, float(np.median(r)), float(q), float(m), ok))


def single(name, r, limit):
    r = np.array(r); m = r.max()
    print(f'{name:44s} median {np.median(r):7.2f}  max {m:7.2f} ms  target {limit}  {"PASS" if m <= limit else "FAIL"}', flush=True)
    RESULTS.append((name, float(np.median(r)), None, float(m), 'PASS' if m <= limit else 'FAIL'))


def verts_in(eng, x, y, size):
    h = eng.raycast(x, y)
    if h is None: return 0
    r = sys.modules[enable().__name__ + '.engine'].lib().ns_radius_at(eng.h, *map(float, h[:3]), size)
    p = eng.positions(); return int(((p - h[:3]) ** 2).sum(1).__lt__(r * r).sum())


def size_for(eng, x, y, target):
    h = eng.raycast(x, y)
    px = sys.modules[enable().__name__ + '.engine'].lib().ns_radius_at(eng.h, *map(float, h[:3]), 1.0)
    d = ((eng.positions() - h[:3]) ** 2).sum(1)
    return min(600.0, float(np.sqrt(np.partition(d, target)[target])) / px)


def wait_gpu():
    """Finish queued GPU work so one test does not pay for the previous one."""
    import gpu
    f = gpu.types.GPUOffScreen(8, 8)
    with f.bind(): gpu.state.active_framebuffer_get().read_color(0, 0, 1, 1, 4, 0, 'FLOAT')
    f.free()


def main():
    ns = enable(); S = ns.session
    import gpu
    p = bpy.context.preferences.view; p.show_splash = False
    clear(); o = cube_sphere(N)
    v = view3d()
    with bpy.context.temp_override(**v): bpy.ops.screen.screen_full_area(use_hide_panels=True)
    yield; yield
    v = view3d(); w, h = v['region'].width, v['region'].height
    print(f'BENCH backend {gpu.platform.backend_type_get()} {gpu.platform.renderer_get()}  region {w}x{h}', flush=True)
    s = S.start(o); e = s.eng
    for _ in range(LEVELS): e.divide()
    s.renderer.drop_level(0); s.touched(); o.native_sculpt_write_level = LIMIT
    if FLAT:  # the same surface as one imported level, without subdivision data
        s.flush(); S.end(); d = o.data.native_sculpt; d.blob = None; d.level = 0; d.base = None
        a = time.perf_counter(); s = S.start(o); e = s.eng; print(f'start on flat mesh: {time.perf_counter() - a:.2f} s')
    i = e.info; print(f"mesh {i['verts']} verts, {i['faces']} faces, {i['chunks']} chunks, {i['levels']} levels", flush=True)
    front_view(2.6); yield
    print(f'first draw incl. index buffers: {ms(redraw):.0f} ms'); yield
    for _ in range(10): redraw()
    wait_gpu()
    stats('idle redraw', [ms(redraw) for _ in range(60)])
    stats('idle redraw, GPU finished too', [ms(lambda: (redraw(), wait_gpu())) for _ in range(30)])
    r3 = v['region_data']; q0 = r3.view_rotation.copy(); r = []
    for k in range(60):
        r3.view_rotation = q0 @ Quaternion((0, 1, 0), k * .05); r3.update(); r.append(ms(redraw))
    r3.view_rotation = q0; r3.update(); redraw()
    stats('orbit', r)
    yield

    sculpt_view(e, o); cx, cy = w / 2, h / 2
    big, small = size_for(e, cx, cy, 200000), size_for(e, cx, cy, 20000)
    dabs = {'200k': verts_in(e, cx, cy, big), '20k': verts_in(e, cx, cy, small)}
    allf, T = [], {}
    for nm in ('upload', 'draw'):
        def timed(*a, _f=getattr(s.renderer, nm), _n=nm):
            q = time.perf_counter(); x = _f(*a); T[_n] = (time.perf_counter() - q) * 1e3; return x
        setattr(s.renderer, nm, timed)
    e.morph_store()  # the morph brush takes back what the other brushes did
    gc.collect()
    for label, size in (('200k', big), ('20k', small)):
        print(f'-- dab {label}: radius {size:.0f} px, {dabs[label]} vertices on the untouched surface', flush=True)
        for b in ('DRAW', 'CLAY', 'SMOOTH', 'MOVE', 'INFLATE', 'CREASE', 'MASK', 'MORPH'):
            r, d = [], 0
            for st in range(3):
                sculpt_view(e, o); gc.collect()
                # Spacing of 5 pixels: at least one dab in every frame.
                e.stroke_begin(b, size=size, strength=.1 if b != 'MOVE' else .4, sym_x=st == 1, spacing=2.5 / size)
                y = cy - 120 + 120 * st
                for k in range(80):
                    t = k / 79; T.clear(); a = time.perf_counter()
                    q = e.stroke_sample(cx - 220 + 440 * t, y + 40 * np.sin(6 * t)); d += q
                    m = time.perf_counter(); redraw(); z = time.perf_counter(); q and r.append((z - a) * 1e3)
                    if z - a > .02:
                        print(f'   slow frame {b} {label} stroke {st} frame {k}: engine {(m - a) * 1e3:.1f}, our drawing {T.get("draw", 0):.1f} (upload {T.get("upload", 0):.1f}), rest of Blender {(z - m) * 1e3 - T.get("draw", 0):.1f} ms', flush=True)
                e.stroke_end(); redraw(); yield
            stats(f'{b} {label} ({d} dabs)', r, 16, 33); allf += r
            if b == 'MASK': e.mask('CLEAR'); redraw()
    stats('ALL STROKE FRAMES', allf, 16, 33)
    shot('bench')
    yield

    r = []
    for _ in range(8):
        r.append(ms(lambda: (e.undo(), redraw())))
    single('stroke undo (to finished frame)', r, 50)
    r = []
    for _ in range(8): r.append(ms(lambda: (e.redo(), redraw())))
    single('stroke redo (to finished frame)', r, 50)
    yield

    r = [ms(lambda: (e.morph_switch(), redraw())) for _ in range(4)]
    single('morph switch', r, 100)
    r = [ms(lambda: (e.morph_by(.1 * k, 1), redraw())) for k in range(1, 9)]
    single('morph slider', r, 100)
    e.morph_delete(); redraw(); wait_gpu(); yield

    uid = e.layer_add('Everything')
    sculpt_view(e, o); e.stroke_begin('MOVE', size=5000, strength=1, falloff='SPHERE')
    e.stroke_sample(cx, cy); e.stroke_sample(cx + 30, cy + 30); e.stroke_end(); e.layer_record(uid, False); redraw()
    d = e.positions().copy(); e.layer_strength(uid, 0); cov = (np.abs(e.positions() - d).max(1) > 0).mean(); redraw(); wait_gpu(); yield
    r = []
    for k in range(12): r.append(ms(lambda: (e.layer_strength(uid, .1 + .05 * k), redraw())))
    single(f'layer strength, {cov:.0%} of mesh in layer', r, 100); r = []
    e.layer_delete(uid); redraw()
    uid = e.layer_add('Local'); sculpt_view(e, o)
    e.stroke_begin('CLAY', size=big, strength=.5); [e.stroke_sample(cx - 200 + 10 * k, cy) for k in range(40)]; e.stroke_end()
    e.layer_record(uid, False); redraw()
    for k in range(12): r.append(ms(lambda: (e.layer_strength(uid, .1 + .05 * k), redraw())))
    single('layer strength, one-stroke layer', r, 100)
    yield

    if e.info['levels'] > 1:
        top = e.info['levels'] - 1; dn, up = [], []
        for k in range(4):
            sculpt_view(e, o); e.stroke_begin('DRAW', size=big, strength=.4); [e.stroke_sample(cx - 100 + 10 * j, cy + 50 * k) for j in range(20)]; e.stroke_end(); redraw(); wait_gpu()
            dn.append(ms(lambda: (e.set_level(top - 1), redraw())))
            sculpt_view(e, o); e.stroke_begin('MOVE', size=big, strength=1); e.stroke_sample(cx, cy); e.stroke_sample(cx + 20, cy + 20); e.stroke_end(); redraw(); wait_gpu()
            up.append(ms(lambda: (e.set_level(top), redraw()))); yield
        single(f'level {top + 1} -> {top} after edits', dn, 500)
        single(f'level {top} -> {top + 1} after edits', up, 500)
        single(f'level 1 -> {top + 1}', [ms(lambda: (e.set_level(0), redraw())) and ms(lambda: (e.set_level(top), redraw())) for _ in range(3)], 500)

    if e.info['levels'] > 1 and not NOSTACK:  # no targets: rare, one-time operations
        e.set_level(top - 1); print(f'cage on level {top}: {ms(lambda: (e.cage(), redraw())):.0f} ms'); e.undo()
        e.set_level(0); print(f'cage on level 1: {ms(lambda: (e.cage(), redraw())):.0f} ms'); e.undo(); e.set_level(top); yield
        e.set_level(top - 1); print(f'delete lower on level {top}: {ms(lambda: (s.delete_lower(), redraw())):.0f} ms')
        print(f'reconstruct below 2.6M faces: {ms(lambda: (s.reconstruct(), redraw())):.0f} ms'); e.undo(); e.undo(); e.set_level(top); redraw(); yield

    first = ms(lambda: s.flush(force=True))
    print(f'first write back, new topology at this level: {first:.0f} ms', flush=True)
    RESULTS.append(('write back, first time after dividing', first, None, first, 'PASS' if first <= 1000 else 'FAIL'))
    r = []
    for k in range(4):
        sculpt_view(e, o); e.stroke_begin('DRAW', size=big, strength=.4); [e.stroke_sample(cx - 100 + 10 * j, cy + 50 * k) for j in range(20)]; e.stroke_end()
        r.append(ms(lambda: s.flush()))
    single('write back (positions, levels, layers)', r, 1000)
    assert LIMIT or np.abs(coords(o) - (lambda a: (e.get_positions(a), a)[1])(np.empty((e.info['verts'], 3), np.float32))).max() == 0
    r = []
    redraw(); a = time.perf_counter(); S.end(); print(f'finish session: {(time.perf_counter() - a) * 1e3:.0f} ms')
    bad = [x[0] for x in RESULTS if x[4] == 'FAIL']
    print('BENCH RESULT:', 'all targets met' if not bad else 'MISSED: ' + '; '.join(bad), flush=True)


run(main())
