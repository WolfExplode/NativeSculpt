"""Shared helpers for tests that run inside Blender. See scripts/test.ps1."""
import os, sys, time, traceback
import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'tests', 'out', os.environ.get('NS_OUT', ''))  # set NS_OUT and NS_PROFILE to run parts at once
os.makedirs(OUT, exist_ok=True)
sys.path[:0] = [ROOT, os.path.join(ROOT, 'tests')]
ARGS = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []


ERRORS = []  # that drawing and the timer caught during a test


def note_errors(session):
    class Noted:
        def print_exc(self): ERRORS.append(repr(sys.exc_info()[1])); len(ERRORS) < 3 and traceback.print_exc()
    session.traceback = Noted()


def enable():
    for m in ('native_sculpt', 'bl_ext.user_default.native_sculpt'):
        if m in bpy.context.preferences.addons and m in sys.modules:
            return sys.modules[m]
    if os.environ.get('NS_INSTALLED'):
        raise RuntimeError('the installed extension is not enabled')
    bpy.ops.preferences.addon_enable(module='native_sculpt')
    return sys.modules['native_sculpt']


def cube_sphere(n, name='Sphere'):
    import test_engine
    co, q = test_engine.cube_sphere(n)
    me = bpy.data.meshes.new(name)
    me.vertices.add(len(co)); me.loops.add(q.size); me.polygons.add(len(q))
    me.vertices.foreach_set('co', co.ravel()); me.loops.foreach_set('vertex_index', q.ravel())
    me.polygons.foreach_set('loop_start', np.arange(0, q.size, 4, dtype=np.int32))
    me.update(calc_edges=True); assert not me.validate()
    return link(me, name)


def link(me, name):
    o = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(o)
    bpy.context.view_layer.update()
    for x in bpy.context.view_layer.objects: x.select_set(False)
    bpy.context.view_layer.objects.active = o; o.select_set(True)
    return o


def coords(o):
    me = mesh(o); a = np.empty(len(me.vertices) * 3, np.float32); me.vertices.foreach_get('co', a)
    return a.reshape(-1, 3)


class Ref:
    """An object by its name: an undo step may replace the object itself."""
    def __init__(self, o): object.__setattr__(self, 'key', o.name)
    def __getattr__(self, k): return getattr(bpy.data.objects[self.key], k)
    def __setattr__(self, k, v): setattr(bpy.data.objects[self.key], k, v)
    def __eq__(self, o): return bpy.data.objects.get(self.key) == (o.it if isinstance(o, Ref) else o)
    __hash__ = None
    it = property(lambda self: bpy.data.objects[self.key])


def mesh(o):
    """The object's own mesh, also while a session has put a stand-in there."""
    return getattr(o.data, 'native_sculpt', None) and o.data.native_sculpt.real or o.data


def clear():
    for o in list(bpy.data.objects): bpy.data.objects.remove(o)


def view3d():
    w = bpy.context.window_manager.windows[0]
    a = max((a for a in w.screen.areas if a.type == 'VIEW_3D'), key=lambda a: a.width * a.height)
    r = next(r for r in a.regions if r.type == 'WINDOW')
    return dict(window=w, screen=w.screen, area=a, region=r, space_data=a.spaces.active, region_data=a.spaces.active.region_3d)


WIDTH = None  # of the 3D view that the tests were written for: in another one things still get the same size in pixels


def front_view(dist=3.2, rot=(0.7071068, 0.7071068, 0, 0), ortho=False):
    v = view3d(); r = v['region_data']
    r.view_perspective = 'ORTHO' if ortho else 'PERSP'
    w = max(v['region'].width, v['region'].height)
    r.view_rotation = Quaternion(rot); r.view_location = (0, 0, 0); r.view_distance = dist * (WIDTH / w if WIDTH else 1)
    r.update(); redraw()


def redraw(n=1):
    v = view3d()
    v['region'].tag_redraw()
    with bpy.context.temp_override(window=v['window'], area=v['area'], region=v['region']):
        bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=n)


def shot(name):
    redraw(); p = os.path.join(OUT, name + '.png')
    v = view3d()
    with bpy.context.temp_override(window=v['window']): bpy.ops.screen.screenshot(filepath=p)
    return p


def sculpt_view(eng, o):
    v = view3d(); r = v['region']
    eng.set_view(np.array(v['region_data'].perspective_matrix @ o.matrix_world), r.width, r.height)
    return r.width, r.height


class UI:
    """Simulated user input. Each call queues events; yield afterwards to let Blender handle them."""
    def __init__(self):
        self.v = view3d(); self.w = self.v['window']; self.x = self.y = 0
    def at(self, x, y):
        r = self.v['region']; self.x, self.y = int(r.x + x), int(r.y + y)
    def ev(self, type, value, **m):
        self.w.event_simulate(type=type, value=value, x=self.x, y=self.y, **m)
    def move(self, x, y, **m):
        self.at(x, y); self.ev('MOUSEMOVE', 'NOTHING', **m)
    def key(self, k, **m):
        self.ev(k, 'PRESS', **m); self.ev(k, 'RELEASE', **m)
    def drag(self, pts, **m):
        self.move(*pts[0], **m); yield
        self.ev('LEFTMOUSE', 'PRESS', **m); yield
        for p in pts[1:]: self.move(*p, **m); yield
        self.ev('LEFTMOUSE', 'RELEASE', **m); yield


def run(gen, delay=1.0, gap=0.02):
    """Drive a generator from Blender's event loop, then quit with an exit code."""
    def step():
        try:
            next(gen); return gap
        except StopIteration: code = 0
        except BaseException: traceback.print_exc(); code = 1
        sys.stdout.flush(); sys.stderr.flush()
        print('EXIT', code, flush=True)
        os._exit(code)
    bpy.context.preferences.view.show_splash = False
    def splash():  # the startup splash would swallow the first click
        if not bpy.app.background: UI().key('ESC')
    bpy.app.timers.register(splash, first_interval=delay / 2)
    bpy.app.timers.register(step, first_interval=delay, persistent=True)


def run_tests(tests, before=None):
    def g():
        bad = 0; pick = [a for a in ARGS if a.startswith('test_')]
        part = next((a[5:].split('/') for a in ARGS if a.startswith('part=')), None)  # part=1/3: every third test
        mine = tests[int(part[0]) - 1::int(part[1])] if part else tests
        for t in mine:
            if pick and t.__name__ not in pick: continue
            if before: yield from before()
            a = time.perf_counter(); ERRORS.clear()
            try:
                r = t()
                if hasattr(r, '__next__'): yield from r
                assert not ERRORS, f'{len(ERRORS)} errors in the background, first: {ERRORS[0]}'
                print(f'PASS {t.__name__} {time.perf_counter() - a:.2f}s', flush=True)
            except Exception: bad += 1; print(f'FAIL {t.__name__}', flush=True); traceback.print_exc()
            yield
        print('BLENDER TESTS:', f'FAILED {bad}' if bad else 'all passed', flush=True)
        if bad: raise SystemExit(1)
    return g()
