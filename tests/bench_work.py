"""Slow frames in real work: strokes with the mouse, each followed at once by turning the view, then the timed write to Blender.

scripts/blender.sh tests/bench_work.py -- [n=41] [levels=5] [write=0] [rounds=15] [worst=6]
Lists the slowest frames and what of ours ran in them. write: Blender Level, 0 as by default. Vsync is off."""
import gc, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *

arg = lambda k, d: int(next((a.split('=')[1] for a in ARGS if a.startswith(k + '=')), d))
DID, FRAMES, TOTAL = {}, [], {}  # milliseconds since the last frame, by what; (phase, ms, what); all calls


def watch(owner, name, label=None):
    f = getattr(owner, name); label = label or name
    def g(*a, **k):
        q = time.perf_counter()
        try: return f(*a, **k)
        finally: t = (time.perf_counter() - q) * 1e3; DID[label] = DID.get(label, 0) + t; TOTAL.setdefault(label, []).append(t)
    setattr(owner, name, g)


def main():
    ns = enable(); S = ns.session; clear(); o = cube_sphere(arg('n', 41)); s = S.start(o); e = s.eng
    for _ in range(arg('levels', 5)): e.divide()
    s.renderer.drop_level(0); s.touched(); o.native_sculpt_write_level = arg('write', 0)
    print(f"mesh {e.info['verts']} verts, {e.info['chunks']} chunks", flush=True); s.last_flush = time.monotonic()
    for x, n in ((s, 'push'), (s, 'flush'), (s, 'clean'), (s, 'fit'), (s.renderer, 'draw'), (e, 'stroke_begin'), (e, 'stroke_sample'), (e, 'stroke_end'), (e, 'raycast')): watch(x, n)
    def collected(phase, info, q=[0]):
        if phase == 'start': q[0] = time.perf_counter()
        else: t = (time.perf_counter() - q[0]) * 1e3; DID['gc'] = DID.get('gc', 0) + t; TOTAL.setdefault('gc', []).append(t)
    gc.callbacks.append(collected); last, phase = [None], ['']
    def post():
        t = time.perf_counter()
        if last[0] and phase[0]: FRAMES.append((phase[0], (t - last[0]) * 1e3, {k: round(v, 1) for k, v in DID.items() if v > .3}, s.renderer.uploaded, s.renderer.waiting))
        last[0] = t; DID.clear()
    bpy.types.SpaceView3D.draw_handler_add(post, (), 'WINDOW', 'POST_PIXEL')
    front_view(2.6); ui = UI(); w, h = view3d()['region'].width, view3d()['region'].height; cx, cy = w / 2, h / 2
    for _ in range(1200 if s.renderer.waiting else 1):
        if not s.renderer.waiting: break
        yield
    def turn(k, n=100):
        ui.move(cx, cy); ui.ev('MIDDLEMOUSE', 'PRESS'); yield
        for i in range(n): a = i / n * 2 * np.pi; ui.move(cx + 200 * np.sin(a + k), cy + 90 * np.sin(2 * a)); yield
        ui.ev('MIDDLEMOUSE', 'RELEASE'); yield
    r = np.random.default_rng(1); undo = e.info['undo']
    for k in range(arg('rounds', 15)):
        x, y = cx + r.uniform(-120, 120), cy + r.uniform(-100, 100); phase[0] = 'stroke'; last[0] = None
        ui.move(x, y); yield
        ui.ev('LEFTMOUSE', 'PRESS'); yield
        for i in range(50): ui.move(x + 3 * i, y + 40 * np.sin(i / 8)); yield
        ui.ev('LEFTMOUSE', 'RELEASE'); phase[0] = 'turn'  # the end of the stroke counts here: it delays the first of these
        yield from turn(k)
    print(f"{e.info['undo'] - undo} strokes made", flush=True)
    S.hands_off = lambda: 99
    def flush(*a, f=s.flush, **k): last[0] = time.perf_counter(); return f(*a, **k)  # it waits for a pause first, which is no slow frame
    s.flush = flush
    phase[0] = 'after a write'; s.last_flush = -1e9; n = s.writes; q = time.perf_counter()
    while s.writes == n and time.perf_counter() - q < 12: yield
    yield from turn(0)
    for p in ('stroke', 'turn', 'after a write'):
        t = np.array([f[1] for f in FRAMES if f[0] == p])
        if len(t): print(f'{p:14s} median {np.median(t):6.2f}  p99 {np.percentile(t, 99):7.2f}  max {t.max():8.2f} ms  over 6 ms {(t > 6.06).sum():3d}, over 20 ms {(t > 20).sum():3d} of {len(t)}')
        for f in sorted((f for f in FRAMES if f[0] == p), key=lambda f: -f[1])[:arg('worst', 6)]: print(f'    {f[1]:8.2f} ms: {f[2]} uploaded {f[3]}, waiting {f[4]}')
    print('calls:', ', '.join(f'{k} {len(v)}x median {np.median(v):.1f} max {max(v):.1f}' for k, v in TOTAL.items()), flush=True)


run(main(), gap=.002)
