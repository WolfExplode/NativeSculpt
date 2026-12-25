"""Gizmo Plus on a sculpt of ours, and on Blender's own: scripts/blender.sh tests/test_gizmo.py. Needs the BlenderPlugins
repository next to this one, or GIZMO_PLUS with the path of gizmo_plus.py."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *
from bpy_extras.view3d_utils import location_3d_to_region_2d

NS = enable(); mod = lambda n: sys.modules[f'{NS.__name__}.{n}']; S = lambda: mod('session'); cur = lambda: S().current; note_errors(S())
PATH = os.environ.get('GIZMO_PLUS') or os.path.join(ROOT, '..', 'BlenderPlugins', 'gizmo_plus', 'gizmo_plus.py')
sys.path.insert(0, os.path.dirname(os.path.abspath(PATH)))
import gizmo_plus as G
G.register()
C = bpy.context
pos = lambda: cur().eng.positions().copy()
tool = lambda: C.workspace.tools.from_space_view3d_mode('SCULPT', create=False).idname
at = lambda: C.scene.cursor.location.copy()
center = lambda: (view3d()['region'].width / 2, view3d()['region'].height / 2)


def px(co): v = view3d(); return location_3d_to_region_2d(v['region'], v['region_data'], co)


def undo(name='undo'):
    with C.temp_override(**view3d()): getattr(bpy.ops.ed, name)()
    for _ in range(4):
        g = S().chained
        if not (g and bpy.app.timers.is_registered(g)): return
        bpy.app.timers.unregister(g); g()


def fresh(keys='BBRUSH', native=True, levels=3, n=12):
    if cur(): S().leave()
    elif C.mode != 'OBJECT': bpy.ops.object.mode_set(mode='OBJECT')
    S().prefs().keys = keys; C.scene.native_sculpt.enabled = native; clear(); G.placed = None; C.scene.cursor.location = (5, 5, 5)
    o = cube_sphere(n); C.scene.tool_settings.use_snap = False
    if native:
        with C.temp_override(**view3d()):
            assert bpy.ops.native_sculpt.start() == {'FINISHED'}
            for _ in range(levels): bpy.ops.native_sculpt.divide()
    else: bpy.ops.object.mode_set(mode='SCULPT'); bpy.ops.ed.undo_push(message='start')
    with C.temp_override(**view3d()): bpy.ops.wm.tool_set_by_id(name='builtin.brush')
    v = view3d()['space_data']; v.show_region_toolbar = v.show_region_ui = False
    try: v.show_region_asset_shelf = False
    except AttributeError: pass  # the tool has none
    front_view(); return o


def toggle(ui):
    ui.ev('LEFT_CTRL', 'PRESS', ctrl=True); yield; yield; ui.key('T', ctrl=True); yield; yield; ui.ev('LEFT_CTRL', 'RELEASE'); yield; yield; redraw(); yield


def grab(ui, start, end):
    """Drag a handle of the gizmo."""
    ui.move(*start); yield; yield; ui.move(start[0] + 1, start[1]); yield; yield
    ui.ev('LEFTMOUSE', 'PRESS'); yield; yield
    for k in range(1, 7): ui.move(start[0] + (end[0] - start[0]) * k / 6, start[1] + (end[1] - start[1]) * k / 6); yield
    yield; ui.ev('LEFTMOUSE', 'RELEASE'); yield; yield; redraw()


def test_ctrl_t():
    for keys in ('BBRUSH', 'BLENDER', 'ZBRUSH'):
        for native in (True, False):
            fresh(keys, native); ui = UI(); ui.move(*center()); yield
            yield from toggle(ui); assert tool() == G.SCULPT_TOOL, (keys, native, tool()); assert at().length < 1e-4, 'in the middle the first time'
            C.scene.cursor.location = (.3, 0, 0); yield from toggle(ui); assert tool() == 'builtin.brush', tool()
            yield from toggle(ui); assert tool() == G.SCULPT_TOOL and abs(at().x - .3) < 1e-6, 'and then where it was'


def test_drag_out_and_move():
    """On our sculpt, with every set of shortcuts, with and without Alt."""
    for keys in ('BBRUSH', 'BLENDER', 'ZBRUSH'):
        for m in ({}, {'alt': True}):
            fresh(keys); ui = UI(); x, y = center(); ui.move(x, y); yield; yield from toggle(ui); p = pos()
            if m: ui.ev('LEFT_ALT', 'PRESS', alt=True); yield
            yield from ui.drag([(x + 150, y + 90), (x + 170, y + 90), (x + 200, y + 90), (x + 230, y + 90)], **m); yield; yield
            if m: ui.ev('LEFT_ALT', 'RELEASE'); yield
            assert (pos() == p).all() and tool() == G.SCULPT_TOOL; f = C.scene.cursor.matrix.to_3x3(); c = at()
            assert abs(c.length - 1) < .02 and (px(c) - Vector((x + 150, y + 90))).length < 3, (keys, m, c)
            end = cast(x + 230, y + 90); assert f.col[0].dot((end - c).normalized()) > .99 and f.col[2].dot(c.normalized()) > .9, 'X along the drag, Z out of the surface'
            if m: continue
            a = px(c); b = px(c + f.col[0] * .3); d = (b - a).normalized()
            size = (px_size(c)); tip = a + d * size * 1.4 * f.col[0].normalized().cross(view_dir()).length; redraw(); shot('gizmo_' + keys.lower())
            yield from grab(ui, tip, tip + d * 60); q = pos(); by = q - p; assert np.abs(by).max() > .05, (keys, 'the arrow moves it'); assert np.allclose(by, by[0], atol=1e-5) and Vector(by[0].tolist()).normalized().dot(f.col[0]) > .999
            assert ((at() - c) - Vector(by[0].tolist())).length < 1e-4, 'the gizmo goes along'
            undo(); assert (pos() == p).all() and (at() - c).length < 1e-5 and cur(), 'one step, and the gizmo is back too'; undo('redo'); assert (pos() == q).all() and (at() - c).length > .05


def view_dir(): return view3d()['region_data'].view_rotation @ Vector((0, 0, -1))
def cast(x, y): return mod('gizmo').Picker(ctx()).cast((x, y))[0]
def px_size(c): return C.preferences.view.gizmo_size * C.preferences.system.ui_scale


class ctx:
    def __init__(self): v = view3d(); self.region, self.region_data = v['region'], v['region_data']


def test_masking_with_the_gizmo():
    """Ctrl masks as always while the gizmo is there, and what is masked or hidden stays."""
    o = fresh(); ui = UI(); x, y = center(); e = cur().eng; ui.move(x, y); yield; yield from toggle(ui)
    C.scene.native_sculpt.mask_tool = 'RECT'; ui.ev('LEFT_CTRL', 'PRESS', ctrl=True); yield; yield
    yield from ui.drag([(x, 30), (x + 100, y), (x + 500, 2 * y - 30)], ctrl=True); ui.ev('LEFT_CTRL', 'RELEASE'); yield; yield; redraw(); yield
    assert e.has_mask() and tool() == G.SCULPT_TOOL, tool(); k = e.mask_values().copy(); p = pos(); assert .3 < (k > .5).mean() < .7
    with C.temp_override(**view3d()): assert bpy.ops.gizmo_plus.sculpt_center() == {'FINISHED'}
    redraw(); assert at().x < -.4; a = px(at()); shot('gizmo_masked'); yield from grab(ui, (a.x, a.y + px_size(0) * 1.4), (a.x, a.y + px_size(0) * 1.4 + 70)); q = pos()
    assert (q[k == 1] == p[k == 1]).all() and np.allclose((q - p)[k == 0], (q - p)[k == 0][0], atol=1e-5) and (q - p)[k == 0][0][2] > .05; shot('gizmo_masked_moved')
    undo(); assert (pos() == p).all(); e.mask('CLEAR'); e.hide_shape([(x, 0), (x + 900, 0), (x + 900, 2000), (x, 2000)], False); cur().touched(); redraw(); yield; hid = p[:, 0] > .1
    yield from grab(ui, (a.x, a.y + px_size(0) * 1.4), (a.x, a.y + px_size(0) * 1.4 + 70)); q = pos(); assert (q[hid] == p[hid]).all() and np.abs(q - p).max() > .05
    e.show_all(); cur().touched()
    # Cancel, scale and symmetry, through the same operator.
    p = pos(); o = cur().obj; o.data.use_mirror_x = True; T = mod('gizmo').Transform; t = T(C, Vector((-.5, 0, 0))); t.apply(Matrix.Translation((0, 0, .3)) @ Matrix.Rotation(.4, 4, 'Z')); assert np.abs(pos() - p).max() > .1 and cur().stroking; t.end(True); assert (pos() == p).all() and not cur().stroking
    o.matrix_world = Matrix.Translation((1, 2, 3)) @ Matrix.Diagonal((2, 1, 1, 1)); C.view_layer.update(); o.data.use_mirror_x = False; t = T(C, Vector((1, 2, 3))); t.apply(Matrix.Translation((.5, 0, 0))); t.end(); assert np.allclose(pos() - p, (.25, 0, 0), atol=1e-5), 'the object is stretched'
    e.mask('FILL'); assert not T(C, Vector()).any and not cur().stroking


def test_survives_the_end_of_the_session():
    fresh(); p = pos(); t = mod('gizmo').Transform(C, Vector()); t.apply(Matrix.Translation((0, 0, .5))); S().leave(); t.apply(Matrix.Translation((0, 0, 9))); t.end(); a = coords(C.active_object)
    assert abs(a[:, 2].max() - p[:, 2].max() - .5) < 1e-4; yield


def test_blenders_own_sculpt():
    """Without NativeSculpt it works as before."""
    o = fresh(native=False, n=24); ui = UI(); x, y = center(); ui.move(x, y); yield; yield from toggle(ui); p = coords(o); assert cur() is None
    a = px(at()); yield from grab(ui, (a.x, a.y + px_size(0) * 1.4), (a.x, a.y + px_size(0) * 1.4 + 70)); o = C.active_object; q = coords(o); assert np.allclose(q - p, (q - p)[0], atol=1e-5) and (q - p)[0][2] > .05, (q - p)[0]
    undo(); assert np.allclose(coords(C.active_object), p, atol=1e-6) and at().length < 1e-4
    yield from ui.drag([(x + 150, y + 90), (x + 170, y + 90), (x + 200, y + 90), (x + 230, y + 90)]); yield; yield; assert abs(at().length - 1) < .02, at()


run(run_tests([v for k, v in list(globals().items()) if k.startswith('test_') and callable(v)]))
