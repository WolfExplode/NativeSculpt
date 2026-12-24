"""How even the frames are while the view is turned, moved and zoomed with the mouse, with Blender's own operators.

scripts/blender.sh tests/bench_navigate.py [--gpu-backend vulkan] -- [n=41] [levels=5] [aa=8] [hz=165] [blender]
Mouse positions come every 2 ms. `blender`: the same without a session, on an empty stand-in. hz: refresh rate to count
missed frames for (vsync is off, so the intervals are what a frame costs). worst=5: lists that many slow frames of each row,
with what we know happened in them."""
import gc, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *

arg = lambda k, d: next((a.split('=')[1] for a in ARGS if a.startswith(k + '=')), d)
N, LEVELS, AA, HZ = int(arg('n', 41)), int(arg('levels', 5)), arg('aa', '8'), float(arg('hz', 165))
FRAMES, OURS, NOTES = [], [], []
WORST = int(arg('worst', 0))


def report(name):
    t = np.diff(np.array(FRAMES)) * 1e3; o = np.array(OURS[1:]) * 1e3
    if len(t) < 10: return print(f'{name:26s} only {len(t)} frames', flush=True)
    late = t > 1e3 / HZ
    print(f'{name:26s} median {np.median(t):6.2f}  p95 {np.percentile(t, 95):6.2f}  p99 {np.percentile(t, 99):6.2f}  max {t.max():7.2f} ms  '
          f'missed at {HZ:.0f} Hz {late.mean():5.1%}  ours median {np.median(o):5.2f} p99 {np.percentile(o, 99):6.2f} ms  n={len(t)}', flush=True)
    for i in np.argsort(-t)[:WORST]: print(f'    frame {i + 1:4d}: {t[i]:7.2f} ms, ours {o[i]:6.2f}, {NOTES[i + 1]}', flush=True)


def main():
    ns = enable(); S = ns.session; bpy.context.preferences.system.viewport_aa = AA
    clear(); o = cube_sphere(N if 'blender' not in ARGS else 1)
    if 'blender' in ARGS: bpy.context.scene.native_sculpt.enabled = False; bpy.ops.object.mode_set(mode='SCULPT')
    else:
        s = S.start(o); e = s.eng
        for _ in range(LEVELS): e.divide()
        s.renderer.drop_level(0); s.touched(); o.native_sculpt_write_level = 4
        draw = s.renderer.draw
        def timed(*a): q = time.perf_counter(); draw(*a); T[0] += time.perf_counter() - q
        s.renderer.draw = timed
        print(f"mesh {e.info['verts']} verts, {e.info['chunks']} chunks", flush=True)
    T, G = [0.0], [0.0, 0.0, 0.0]  # garbage collection: since when, how long; our timer
    def collected(phase, info):
        if phase == 'start': G[0] = time.perf_counter()
        else: G[1] += time.perf_counter() - G[0]
    gc.callbacks.append(collected)
    if 'blender' not in ARGS:
        tick = S.tick
        def timed_tick(): q = time.perf_counter(); r = tick(); G[2] += time.perf_counter() - q; return r
        bpy.app.timers.unregister(tick); bpy.app.timers.register(timed_tick, first_interval=.1, persistent=True)
    def post():
        FRAMES.append(time.perf_counter()); OURS.append(T[0])
        NOTES.append(f'gc {G[1] * 1e3:.1f}, timer {G[2] * 1e3:.1f}' + ('' if 'blender' in ARGS else f', uploaded {s.renderer.uploaded}, waiting {s.renderer.waiting}')); T[0] = G[1] = G[2] = 0.0
    bpy.types.SpaceView3D.draw_handler_add(post, (), 'WINDOW', 'POST_PIXEL')
    front_view(2.6); ui = UI(); w, h = view3d()['region'].width, view3d()['region'].height; cx, cy = w / 2, h / 2
    def go(name, **mods):
        FRAMES.clear(); OURS.clear(); NOTES.clear(); gc.collect(); ui.move(cx, cy); yield
        ui.ev('MIDDLEMOUSE', 'PRESS', **mods); yield
        for k in range(700): a = k / 700 * 2 * np.pi; ui.move(cx + 260 * np.sin(a), cy + 160 * np.sin(2 * a), **mods); yield
        ui.ev('MIDDLEMOUSE', 'RELEASE', **mods); yield
        report(name); front_view(2.6); yield
    yield from go('orbit, just opened')
    for _ in range(300): redraw() if _ % 3 == 0 else None; yield
    yield from go('orbit'); yield from go('pan', shift=True); yield from go('zoom', ctrl=True)
    if 'blender' not in ARGS:
        sculpt_view(e, o); e.stroke_begin('DRAW', size=200, strength=.5); [e.stroke_sample(cx - 200 + 10 * k, cy) for k in range(40)]; e.stroke_end(); s.touched()
        yield from go('orbit after a stroke')
        e.mask_shape([(cx, 0), (w, 0), (w, h), (cx, h)]); e.group_new(); s.touched(); yield from go('orbit with face sets')
        for _ in range(900): yield
        yield from go('the same, after a pause')


run(main(), gap=.002)
