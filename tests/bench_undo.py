"""What holds Blender up after Ctrl+Z: every stall of the main thread for a second and a half after each undo and redo.

scripts/blender.sh tests/bench_undo.py -- [n=41] [levels=5] [strokes=6] [size=60] [write] [boolean] [cutter=12] [aa=8] [blender] [min=8]
write: the sculpt was written to its mesh halfway through the strokes. boolean: a sculpt boolean waits on the object. cutter: its density, 860 is 4.4M.
aa: samples of Blender's viewport anti-aliasing, 0 is off. blender: no session, moves of an object instead. min: shortest stall to list, in ms. Vsync is off."""
import gc, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *

arg = lambda k, d: int(next((a.split('=')[1] for a in ARGS if a.startswith(k + '=')), d))
DID = []  # (start, seconds, what)


def watch(owner, name, label=None):
    f = getattr(owner, name)
    def g(*a, **k):
        q = time.perf_counter()
        try: return f(*a, **k)
        finally: DID.append((q, time.perf_counter() - q, label or name))
    setattr(owner, name, g)


def after(name, act, ui):
    """Do it, and list the stalls that follow."""
    DID.clear(); DRAWS.clear(); start = last = time.perf_counter(); act(); stalls = []
    while last - start < 1.5:
        yield
        t = time.perf_counter()
        if (t - last) * 1e3 > arg('min', 8): stalls.append((last, t))
        last = t
    d = np.diff([start] + DRAWS) * 1e3
    print(f"{name}: {len(DRAWS)} redraws, done after {(DRAWS[-1] - start) * 1e3 if DRAWS else 0:.0f} ms. ms each: {' '.join(f'{x:.1f}' for x in d)}", flush=True)
    for a, b in stalls:
        what = ', '.join(f'{x} {d * 1e3:.1f}' for q, d, x in DID if a <= q < b and d > 5e-4)
        if what or 'all' in ARGS: print(f'    at {(a - start) * 1e3:6.0f} ms: {(b - a) * 1e3:7.1f} ms, {sum(a <= d < b for d in DRAWS)} redraws. {what}', flush=True)


def nudge(): view3d()['region_data'].view_rotation @= Quaternion((0, 0, 1), .01)


DRAWS = []


def plain(S, o):
    bpy.context.scene.native_sculpt.enabled = False
    bpy.types.SpaceView3D.draw_handler_add(lambda: DRAWS.append(time.perf_counter()), (), 'WINDOW', 'POST_PIXEL')
    front_view(2.6); ui = UI(); ui.move(400, 400); yield
    for k in range(5): bpy.data.objects['Sphere'].location.x += .1; bpy.ops.ed.undo_push(message='Move'); yield
    q = time.perf_counter()
    while time.perf_counter() - q < 5: yield
    for k in range(3): yield from after('turn a bit', nudge, ui)
    for k in range(4): yield from after('undo', lambda: ui.key('Z', ctrl=True), ui)


def main():
    ns = enable(); S = ns.session; clear(); o = cube_sphere(arg('n', 41))
    aa = arg('aa', 8); bpy.context.preferences.system.viewport_aa = str(aa) if aa else 'OFF'
    if 'boolean' in ARGS:
        cutter = cube_sphere(arg('cutter', 12), 'Cutter'); cutter.location = (1, 0, 0); cutter.scale = (.4,) * 3
        bpy.context.view_layer.objects.active = o
    if 'blender' in ARGS: yield from plain(S, o); return
    s = S.start(o); e = s.eng
    for _ in range(arg('levels', 5)): e.divide()
    s.renderer.drop_level(0); s.touched('Divide')
    if 'boolean' in ARGS:
        b = s.obj.native_sculpt_booleans.add(); b.object = bpy.data.objects['Cutter']; s.push('Boolean')
    print(f"mesh {e.info['verts']} verts, {e.info['chunks']} chunks", flush=True)
    for x in ('push', 'flush', 'goto', 'fit', 'hide', 'unlink'): watch(s, x)
    for x in ('follow', 'sync_layers', 'refresh', 'settle_mode', 'on_undo_pre'): watch(S, x)
    watch(s.renderer, 'draw'); watch(s.preview, 'update', 'preview'); watch(e, 'field'); watch(S.preview, 'content'); watch(S.preview, 'texture'); watch(S.preview, 'Cutter'); watch(e, 'undo', 'engine undo'); watch(e, 'redo', 'engine redo')
    def collected(phase, info, q=[0]):
        if phase == 'start': q[0] = time.perf_counter()
        else: DID.append((q[0], time.perf_counter() - q[0], 'gc'))
    gc.callbacks.append(collected)
    bpy.types.SpaceView3D.draw_handler_add(lambda: DRAWS.append(time.perf_counter()), (), 'WINDOW', 'POST_PIXEL')
    front_view(2.6); ui = UI(); w, h = view3d()['region'].width, view3d()['region'].height
    ui.move(w / 2, h / 2); yield
    q = time.perf_counter()
    while time.perf_counter() - q < 6: yield
    n = arg('strokes', 6)
    for k in range(n):
        sculpt_view(e, s.obj); e.stroke_begin('DRAW', size=arg('size', 60), strength=.4)
        for i in range(12): e.stroke_sample(w / 2 + 8 * i, h / 2 + 30 * k - 80)
        e.stroke_end(); s.touched('Draw'); redraw()
        if 'write' in ARGS and k == n // 2: s.flush(); s.push('Write Sculpt')
        q = time.perf_counter()
        while time.perf_counter() - q < .5: yield
    for k in range(3): yield from after('turn a bit', nudge, ui)
    for name, mods in ('undo', {}), ('redo', dict(shift=True)):
        for k in range(n - 1):
            before = e.info['state']; ui.move(w / 2 + k, h / 2); yield
            yield from after(name, lambda: ui.key('Z', ctrl=True, **mods), ui)
            assert e.info['state'] != before


run(main(), gap=.001)
