"""Safety and control tests in a real Blender window: scripts/blender.sh tests/test_blender.py [-- test_name ...]"""
import os, sys
import bmesh
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *

import bl_common
bl_common.WIDTH = 1574
NS = enable()
PKG = NS.__name__
mod = lambda n: sys.modules[f'{PKG}.{n}']
BLEND = os.path.join(OUT, 'test.blend')
S = lambda: mod('session')
note_errors(S())
cur = lambda: S().current
prefs = lambda: S().prefs()


class Settings:
    """Blender's own brush settings under the names the tests use, and those of the add-on."""
    B = property(lambda s: bpy.context.tool_settings.sculpt.brush)
    U = property(lambda s: bpy.context.tool_settings.sculpt.unified_paint_settings)
    def _brush(self, b):
        with bpy.context.temp_override(**view3d()): assert bpy.ops.native_sculpt.brush(brush=b) == {'FINISHED'}
    brush = property(lambda s: mod('brush').kind(s.B), _brush)
    size = property(lambda s: s.U.size / 2, lambda s, v: setattr(s.U, 'size', 2 * v))
    strength = property(lambda s: s.U.strength, lambda s, v: setattr(s.U, 'strength', v))
    symmetry_x = property(lambda s: cur().obj.data.use_mirror_x, lambda s, v: setattr(cur().obj.data, 'use_mirror_x', v))
    def _lazy(self, v): self.B.use_smooth_stroke = v > 0; self.B.smooth_stroke_radius = max(v, 10)
    lazy = property(None, _lazy)
    show_groups = property(None, lambda s, v: setattr(view3d()['space_data'].overlay, 'show_sculpt_face_sets', v))
    def __getattr__(self, k): return getattr(bpy.context.scene.native_sculpt, k)
    def __setattr__(self, k, v):
        if isinstance(getattr(type(self), k, None), property): object.__setattr__(self, k, v)
        else: setattr(bpy.context.scene.native_sculpt, k, v)


st = Settings


def follow_up():
    """Runs the undo or redo that the add-on chains to one that would show nothing."""
    for _ in range(4):
        g = S().chained
        if not (g and bpy.app.timers.is_registered(g)): return
        bpy.app.timers.unregister(g); g()


def op(name, **k):
    if name in ('undo', 'redo'):
        with bpy.context.temp_override(**view3d()): getattr(bpy.ops.ed, name)()
        return follow_up()
    with bpy.context.temp_override(**view3d()):
        return eval('bpy.ops.native_sculpt.' + name)(**k)


def fresh(n=12, levels=3, obj=None, keys='ZBRUSH'):
    if cur(): S().leave()
    elif bpy.context.mode != 'OBJECT': bpy.ops.object.mode_set(mode='OBJECT')
    if prefs().keys != keys: prefs().keys = keys
    clear()
    o = obj() if obj else cube_sphere(n)
    assert op('start') == {'FINISHED'}
    for _ in range(levels): op('divide')
    with bpy.context.temp_override(**view3d()): bpy.ops.wm.tool_set_by_id(name='builtin.brush')
    u = st().U; u.use_unified_size = u.use_unified_strength = True; u.use_locked_size = 'VIEW'
    front_view(); st().symmetry_x = False; st().brush = 'DRAW'; st().B.use_smooth_stroke = False; st().size = 60; st().strength = .6
    return Ref(o)


def stroke(brush='DRAW', dx=0, dy=0, **k):
    cur().settle(); e = cur().eng; o = cur().obj; redraw()
    w, h = sculpt_view(e, o); k.setdefault('size', 60); k.setdefault('strength', .6)
    e.stroke_begin(brush, **k)
    for i in range(10): e.stroke_sample(w / 2 + dx + 8 * i, h / 2 + dy)
    assert e.stroke_end() > 0; cur().touched(); redraw()


def reopen(): bpy.ops.wm.open_mainfile(filepath=BLEND); S().hold = True  # it would go on by itself
def activate(o): bpy.context.view_layer.objects.active = o.it if isinstance(o, Ref) else o
pos = lambda: cur().eng.positions().copy()
def close(a, b, tol=2e-6): assert a.shape == b.shape, (a.shape, b.shape); d = np.abs(a - b).max(); assert d <= tol, d
def center(): r = view3d()['region']; return r.width / 2, r.height / 2
def line(dx=0, dy=0, n=10): x, y = center(); return [(x + dx + 8 * i, y + dy) for i in range(n)]
def valid(me): assert not me.validate(verbose=True)


# ---------------------------------------------------------------- data safety

def test_write_back_every_level():
    o = fresh(12, 3); stroke('CLAY')
    for l in (3, 1, 0, 2, 3):
        cur().eng.set_level(l); cur().flush()
        assert len(mesh(o).vertices) == cur().eng.info['verts'] and len(mesh(o).polygons) == cur().eng.info['faces']
        a = np.empty((len(mesh(o).vertices), 3), np.float32); cur().eng.get_positions(a); close(coords(o), a, 0); valid(mesh(o))
    assert cur().attached() and len(o.data.polygons) == 1 and o.mode == 'SCULPT'; S().end(); assert o.data.native_sculpt.real is None and o.mode == 'SCULPT'
    # Shading normals Blender computes must be those of the new shape.
    n = np.empty(len(mesh(o).vertices) * 3, np.float32); mesh(o).vertex_normals.foreach_get('vector', n)
    assert ((n.reshape(-1, 3) * coords(o)).sum(1) > 0).mean() > .99


def test_reopen_keeps_levels_and_layers():
    o = fresh(12, 3); base = pos(); op('layer', op='ADD'); stroke('CLAY'); full = pos()
    S().end(); op('start'); i = cur().eng.info
    assert i['levels'] == 4 and i['level'] == 3 and i['layers'] == 1; close(pos(), full)
    cur().eng.layer_visible(cur().eng.layers()[0][0], False); close(pos(), base)


def test_save_reload():
    o = fresh(12, 3); op('layer', op='ADD'); stroke('CLAY'); full = pos(); stroke('MASK', dy=80); m = cur().eng.mask_values().copy()
    bpy.ops.wm.save_as_mainfile(filepath=BLEND)
    assert cur() is not None and cur().attached() and o.mode == 'SCULPT'      # session goes on
    stroke('DRAW', dy=-80)                                 # not saved
    assert bpy.data.is_dirty, 'Blender would not warn about unsaved work'
    reopen(); yield
    assert cur() is None
    o = bpy.data.objects['Sphere']; assert o.data.native_sculpt.real is None and o.mode == 'SCULPT'; close(coords(o), full)
    activate(o); op('start'); close(pos(), full); close(cur().eng.mask_values(), m, 0)
    assert cur().eng.info['layers'] == 1 and cur().eng.info['levels'] == 4


def test_save_compressed_at_low_level():
    o = fresh(12, 3); stroke('CLAY'); full = pos(); cur().eng.set_level(1)
    bpy.ops.wm.save_as_mainfile(filepath=BLEND, compress=True); reopen(); yield
    activate(bpy.data.objects['Sphere']); op('start'); assert cur().eng.info['level'] == 1
    cur().eng.set_level(3); close(pos(), full)


def test_load_new_file_mid_session():
    fresh(); stroke(); bpy.ops.wm.read_homefile(use_empty=False); yield; redraw(); assert cur() is None
    yield


def test_stand_in_repaired_after_crash():
    o = fresh(); stroke(); cur().flush()
    # Autosave writes the file without save handlers, with the stand-in.
    bpy.app.handlers.save_pre.remove(S().on_save_pre)
    try: bpy.ops.wm.save_as_mainfile(filepath=BLEND)
    finally: bpy.app.handlers.save_pre.append(S().on_save_pre)
    want = pos(); bpy.ops.wm.open_mainfile(filepath=BLEND); assert cur() is None
    o = bpy.data.objects['Sphere']; assert o.data.native_sculpt.real is None and len(o.data.vertices) == len(want); close(coords(o), want)
    for _ in range(15): yield
    assert cur() and o.mode == 'SCULPT', 'the file opens in Sculpt Mode and goes on'; close(pos(), want)


def test_mode_switch_mid_session():
    for mode in ('EDIT', 'OBJECT', 'VERTEX_PAINT'):
        o = fresh(); stroke(); want = pos(); bpy.ops.object.mode_set(mode=mode)  # as the mode menu does
        for _ in range(15): yield
        assert cur() is None and o.mode == mode and o.data.native_sculpt.real is None, (cur(), o.mode)
        bpy.ops.object.mode_set(mode='OBJECT'); close(coords(o), want)
        o = fresh(); stroke(); want = pos(); op('stop', mode=mode); assert o.mode == mode and cur() is None
        bpy.ops.object.mode_set(mode='OBJECT'); close(coords(o), want)


def test_starts_with_sculpt_mode():
    if cur(): S().leave()
    clear(); prefs().keys = 'BLENDER'; o = cube_sphere(12); bpy.ops.object.mode_set(mode='SCULPT')
    for _ in range(15): yield
    assert cur() and cur().obj == o and cur().attached()
    st().enabled = False; assert cur() is None and o.mode == 'SCULPT' and o.data.native_sculpt.real is None
    for _ in range(15): yield
    assert cur() is None, 'turned off'; st().enabled = True
    for _ in range(15): yield
    assert cur()
    o.hide_set(True); redraw(); o.hide_set(False)
    # What the engine cannot do stays with Blender.
    S().leave(); o.shape_key_add(name='Basis'); bpy.ops.object.mode_set(mode='SCULPT')
    for _ in range(15): yield
    assert cur() is None and o.mode == 'SCULPT'; redraw(); bpy.ops.object.mode_set(mode='OBJECT')


def test_disable_addon_mid_session():
    o = fresh(12, 2); op('layer', op='ADD'); stroke(); want = pos()

    for _ in range(2):
        bpy.ops.preferences.addon_disable(module=PKG); yield; redraw()
        assert len(o.data.vertices) == len(want); close(coords(o), want)
        bpy.ops.preferences.addon_enable(module=PKG); yield
        activate(o); op('start'); close(pos(), want); assert cur().eng.info['layers'] == 1
        assert [l.name for l in bpy.context.preferences.filepaths.asset_libraries].count('NativeSculpt') == 1


def test_delete_object_then_undo():
    o = fresh(12, 2); bpy.ops.ed.undo_push(message='start'); stroke(); want = pos()
    bpy.data.objects.remove(o.it); bpy.ops.ed.undo_push(message='delete')
    for _ in range(25): yield
    assert cur().orphan; redraw()
    bpy.ops.ed.undo(); yield; redraw()
    assert not cur().orphan and cur().obj is not None; close(pos(), want)
    o = Ref(cur().obj); S().end(); close(coords(o), want)


def test_delete_object_then_recover():
    for lv in (0, 2):
        o = fresh(12, lv); stroke(); want = pos(); buf = np.empty_like(want); cur().eng.get_positions(buf)
        me = mesh(o); bpy.data.objects.remove(o.it); bpy.data.meshes.remove(me)
        for _ in range(25): yield
        assert cur().orphan; redraw(); op('recover'); assert not cur().orphan; close(pos(), want)
        o = Ref(cur().obj); stroke(dy=50); want = np.empty_like(want); cur().eng.get_positions(want); S().end(); close(coords(o), want, 0); valid(mesh(o))


def test_disable_while_object_deleted():

    o = fresh(12, 1); stroke(); want = pos(); bpy.data.objects.remove(o.it)
    bpy.ops.preferences.addon_disable(module=PKG); yield
    o = bpy.context.scene.objects[0]; close(coords(o), want); bpy.ops.preferences.addon_enable(module=PKG); yield


def test_blender_undo_history_intact():
    """Raw writes must not leak into stored undo steps."""
    fresh(12, 0); S().end(); o = bpy.context.active_object; a = coords(o); bpy.ops.ed.undo_push(message='A')
    op('start'); stroke(); b = np.empty_like(a); cur().eng.get_positions(b); op('stop'); bpy.ops.ed.undo_push(message='B')
    o = bpy.context.scene.objects[0]; close(coords(o), b, 0)
    op('start'); stroke(dy=80); c = np.empty_like(a); cur().eng.get_positions(c); op('stop'); bpy.ops.ed.undo_push(message='C')
    seen = []
    for _ in range(12):
        if bpy.ops.ed.undo.poll():
            try: op('undo')
            except RuntimeError: break
        if not bpy.context.scene.objects: break
        o = bpy.context.scene.objects[0]; redraw(); follow_up(); cur() and cur().flush()
        k = [n for n, w in (('A', a), ('B', b), ('C', c)) if (coords(o) == w).all()]; assert k, 'mixed state'; seen.append(k[0])
        if k == ['A']: break
    assert 'B' in seen and seen[-1] == 'A', seen
    for _ in range(12):
        try: op('redo')
        except RuntimeError: break
    cur() and cur().flush()
    assert (coords(bpy.context.scene.objects[0]) == c).all()


def test_blender_undo_mid_session():
    """One history: strokes, writing back and other changes, in the order they were made."""
    fresh(12, 2); a = pos(); stroke(); b = pos(); cur().flush(); cur().push('Write'); stroke(dy=60); c = pos()
    op('undo'); assert (pos() == b).all(); op('undo'); assert (pos() == a).all(), 'writing back is no step of its own'
    op('redo'); op('redo'); assert (pos() == c).all(); redraw(); o = Ref(cur().obj); assert cur().attached(); stroke(dy=-60); want = pos(); S().end(); close(coords(o), want); yield


def test_undo_after_leaving():
    o = fresh(12, 2); a = pos(); stroke(); b = pos(); stroke(dy=60); c = pos(); bpy.ops.object.mode_set(mode='OBJECT')
    for _ in range(15): yield
    assert cur() is None and o.mode == 'OBJECT'; close(coords(o), c)
    op('undo'); o = bpy.data.objects['Sphere']; assert cur() and o.mode == 'SCULPT' and (pos() == c).all(); op('undo'); assert (pos() == b).all(); op('undo'); assert (pos() == a).all(); redraw()
    op('redo'); op('redo'); assert (pos() == c).all(); op('redo'); assert cur() is None and bpy.context.mode == 'OBJECT'; close(coords(bpy.data.objects['Sphere']), c)
    # Back in: the levels and the history go on. Moving the object in between changes nothing.
    o = bpy.data.objects['Sphere']; o.location.x = 1; bpy.ops.ed.undo_push(message='Move'); e = S().asleep[-1].eng; bpy.ops.object.mode_set(mode='SCULPT')
    for _ in range(15): yield
    assert cur().eng is e, 'the same engine'; stroke(dy=-60)
    for _ in range(2): op('undo')
    assert cur() is None and bpy.data.objects['Sphere'].location.x == 1; op('undo'); assert bpy.data.objects['Sphere'].location.x == 0; op('undo'); assert (pos() == c).all(); op('undo'); assert (pos() == b).all()


def test_undo_to_before_the_session():
    if cur(): S().leave()
    clear(); prefs().keys = 'BLENDER'; o = cube_sphere(12); bpy.ops.ed.undo_push(message='made'); a = coords(o).copy(); bpy.ops.object.mode_set(mode='SCULPT'); bpy.ops.ed.undo_push(message='Sculpt Mode')
    for _ in range(15): yield
    front_view(); stroke(size=60); b = pos(); cur().flush(); cur().push('Write'); op('undo'); assert cur() and np.abs(pos() - b).max() > .001; op('undo')
    for _ in range(15): yield
    o = bpy.data.objects['Sphere']; assert cur() is None and o.mode == 'OBJECT'; close(coords(o), a, 0)
    op('redo'); op('redo'); op('redo'); assert cur() and (pos() == b).all(), 'redo is not lost'
    for _ in range(15): yield
    assert (pos() == b).all()


def test_render_and_export_get_the_sculpt():
    o = fresh(12, 2); stroke('CLAY'); want = pos(); seen = []; sc = bpy.context.scene; sc.render.engine = 'BLENDER_WORKBENCH'; sc.render.resolution_x = sc.render.resolution_y = 64
    f = lambda *_: seen.append(len(bpy.data.objects['Sphere'].data.vertices)); bpy.app.handlers.render_pre.append(f)
    if not sc.camera: c = bpy.data.objects.new('Cam', bpy.data.cameras.new('Cam')); sc.collection.objects.link(c); c.location = (0, -5, 0); c.rotation_euler = (np.pi / 2, 0, 0); sc.camera = c
    sc.render.filepath = os.path.join(OUT, 'render.png'); bpy.ops.render.render(write_still=True); assert seen == [len(want)], seen
    i = bpy.data.images.load(sc.render.filepath); x = np.array(i.pixels[:]); assert x.std() > .05, 'the render shows it'
    for _ in range(15): yield
    assert cur().attached() and (pos() == want).all(), (cur().attached(), cur().parked, cur().stroking, (pos() == want).all(), S().exporting(), S()._wanted, bpy.app.is_job_running('RENDER'), bpy.app.timers.is_registered(S().tick)); redraw()
    # As from the menu, in the background.
    with bpy.context.temp_override(**view3d()): bpy.ops.render.render('INVOKE_DEFAULT')
    for _ in range(100):
        yield
        if len(seen) > 1 and not bpy.app.is_job_running('RENDER'): break
    for _ in range(20): yield
    bpy.app.handlers.render_pre.remove(f); assert seen == [len(want)] * 2 and cur().attached(), seen
    for w in list(bpy.context.window_manager.windows)[1:]:
        with bpy.context.temp_override(window=w): bpy.ops.wm.window_close()
    yield
    # While the file browser of an exporter is open.
    with bpy.context.temp_override(**view3d()): bpy.ops.wm.obj_export('INVOKE_DEFAULT', filepath=os.path.join(OUT, 'x.obj'))
    for _ in range(25): yield
    assert cur().parked and len(bpy.data.objects['Sphere'].data.vertices) == len(want); close(coords(o), want)
    for w in list(bpy.context.window_manager.windows)[1:]:
        with bpy.context.temp_override(window=w): bpy.ops.wm.window_close()
    for w in bpy.context.window_manager.windows:
        for a in w.screen.areas:
            if a.type == 'FILE_BROWSER':
                with bpy.context.temp_override(window=w, area=a, region=a.regions[-1]): bpy.ops.file.cancel()
    for _ in range(25): yield
    assert cur().attached() and not cur().parked and (pos() == want).all()


def test_mesh_settings_kept():
    def make(): o = cube_sphere(12); [o.data.materials.append(bpy.data.materials.new(n)) for n in 'ab']; o.data.use_mirror_y = True; return o
    o = fresh(12, 1, obj=make); assert o.data.use_mirror_y and len(o.material_slots) == 2; o.data.materials.append(bpy.data.materials.new('c')); o.material_slots[0].material = bpy.data.materials.new('d'); o.data.use_mirror_z = True
    stroke(); S().leave(); assert [m.name[0] for m in o.data.materials] == ['d', 'b', 'c'] and o.data.use_mirror_y and o.data.use_mirror_z; valid(o.data)


def test_outside_edits_are_kept():
    o = fresh(12, 2); stroke(); S().end()
    a = coords(o).copy(); a[:50] += .1; mesh(o).vertices.foreach_set('co', a.ravel()); mesh(o).update()
    op('start'); assert cur().eng.info['levels'] == 3; close(pos(), a); S().end()
    # Changed topology: levels cannot be kept, the mesh itself must be.
    bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='SELECT'); bpy.ops.mesh.subdivide(); bpy.ops.object.mode_set(mode='OBJECT')
    a = coords(o).copy(); old = mesh(o).native_sculpt.blob
    op('start'); assert cur().note and cur().eng.info['levels'] == 1; S().end(); close(coords(o), a, 0); assert old.use_fake_user


def test_duplicate_has_own_data():
    o = fresh(12, 2); op('layer', op='ADD'); stroke(); want = pos(); S().end()
    d = o.copy(); d.data = o.data.copy(); bpy.context.scene.collection.objects.link(d); activate(d)
    op('start'); stroke(dy=70); dw = pos(); S().end()
    activate(o); op('start'); close(pos(), want); assert cur().eng.info['layers'] == 1; S().end()
    activate(d); op('start'); close(pos(), dw)


def test_uv_materials_and_base_kept():
    def make():
        o = cube_sphere(6); me = mesh(o); uv = me.uv_layers.new(name='UVMap'); r = np.random.default_rng(0).random(len(me.loops) * 2).astype(np.float32)
        uv.uv.foreach_set('vector', r); [me.materials.append(bpy.data.materials.new(f'M{k}')) for k in range(2)]
        me.polygons.foreach_set('material_index', np.arange(len(me.polygons)) % 2); o.vertex_groups.new(name='G').add([1, 2], .5, 'ADD'); return o
    o = fresh(obj=make, levels=2); base = mesh(o); r = np.empty(len(base.loops) * 2, np.float32); base.uv_layers[0].uv.foreach_get('vector', r)
    stroke(); S().end(); me = mesh(o); assert me is not base and len(me.materials) == 2 and me.uv_layers[0].name == 'UVMap'
    mi = np.empty(len(me.polygons), int); me.polygons.foreach_get('material_index', mi); assert np.bincount(mi).tolist() == [len(mi) // 2] * 2
    u = np.empty(len(me.loops) * 2, np.float32); me.uv_layers[0].uv.foreach_get('vector', u); assert u.min() >= 0 and u.max() <= 1
    close(np.array([u[::2].mean()]), np.array([r[::2].mean()]), 1e-2)
    op('start'); cur().eng.set_level(0); S().end(); assert mesh(o) == base and base.uv_layers and o.vertex_groups[0].weight(1) == .5; valid(base)


def test_odd_meshes():
    def ngons():
        me = bpy.data.meshes.new('N'); import bmesh; bm = bmesh.new(); bmesh.ops.create_cone(bm, cap_ends=True, segments=9, radius1=1, radius2=.4, depth=1.5)
        bm.verts.new((3, 3, 3)); bm.to_mesh(me); bm.free(); return link(me, 'N')
    for lv in (0, 2):
        o = fresh(obj=ngons, levels=lv); stroke('MOVE', size=600); redraw(); S().end(); valid(mesh(o)); op('start'); redraw(); S().end()


def test_refuses_unsupported():
    if cur(): S().end()
    clear(); o = cube_sphere(4); o.shape_key_add(name='Basis'); assert not bpy.ops.native_sculpt.start.poll()
    clear(); o = cube_sphere(4); o.modifiers.new('M', 'MULTIRES'); assert not bpy.ops.native_sculpt.start.poll()
    clear(); assert not bpy.ops.native_sculpt.start.poll(); redraw()
    o = link(bpy.data.meshes.new('E'), 'E'); assert not bpy.ops.native_sculpt.start.poll()


def test_transformed_object():
    o = fresh(12, 2); S().end(); o.location = (.4, .2, .3); o.rotation_euler = (.5, .3, 1); o.scale = (1.5, .7, 1); bpy.context.view_layer.update(); op('start')
    front_view(5); r = view3d(); from bpy_extras.view3d_utils import location_3d_to_region_2d as f
    p = f(r['region'], r['region_data'], o.matrix_world.translation); sculpt_view(cur().eng, o); h = cur().eng.raycast(p.x, p.y); assert h is not None
    w = o.matrix_world @ Vector(h[:3]); q = f(r['region'], r['region_data'], w); assert (q - p).length < .5


# ---------------------------------------------------------------- controls, by simulated input

def test_modifier_strokes():
    fresh(12, 3); ui = UI(); e = cur().eng; p = pos()
    yield from ui.drag(line()); a = pos(); n = np.linalg.norm; assert (n(a, axis=1) - n(p, axis=1)).max() > .005, 'draw'
    yield from ui.drag(line(dy=-120), alt=True); b = pos(); assert (n(b, axis=1) - n(a, axis=1)).min() < -.005, 'alt'
    yield from ui.drag(line(), shift=True); c = pos(); assert (c != b).any() and n(c, axis=1).max() < n(b, axis=1).max(), 'shift'
    assert e.mask_values().max() == 0
    yield from ui.drag(line(dy=100), ctrl=True); m = e.mask_values().copy(); assert m.max() == 1 and (pos() == c).all(), 'ctrl'
    yield from ui.drag(line(dy=100), ctrl=True, alt=True); assert e.mask_values().sum() < m.sum() * .5, 'ctrl alt'
    assert st().brush == 'DRAW'


def test_empty_space_gestures():
    fresh(12, 2); front_view(6); ui = UI(); e = cur().eng; c = center(); yield from ui.drag(line(), ctrl=True); m = e.mask_values().copy(); assert m.max() == 1
    yield from ui.drag([(60, 60), (60, 60)], ctrl=True); close(e.mask_values(), 1 - m, 1e-5)
    yield from ui.drag([(60, 60), (90, 90), (160, 160)], ctrl=True); assert e.mask_values().max() == 0
    r = view3d()['region_data']; q = r.view_rotation.copy(); p = pos(); yield from ui.drag([(60, 60), (90, 60), (200, 90), (260, 120)]); yield
    assert (q - r.view_rotation).magnitude > .01 and (pos() == p).all()


def test_cancel_stroke():
    fresh(12, 2); ui = UI(); p = pos(); ui.move(*line()[0]); yield; ui.ev('LEFTMOUSE', 'PRESS'); yield; ui.move(*line()[5]); yield
    assert (pos() != p).any(); ui.key('ESC'); yield; ui.ev('LEFTMOUSE', 'RELEASE'); yield; assert (pos() == p).all() and not cur().stroking
    yield from ui.drag(line()); assert (pos() != p).any()


def test_shortcuts():
    fresh(12, 3); ui = UI(); e = cur().eng; ui.move(*center()); yield; p = pos()
    yield from ui.drag(line()); a = pos()
    ui.key('Z', ctrl=True); yield; yield; assert (pos() == p).all(), 'undo'
    ui.key('Z', ctrl=True, shift=True); yield; yield; assert (pos() == a).all(), 'redo'
    ui.key('D', shift=True); yield; yield; assert e.info['level'] == 2
    ui.key('D'); yield; yield; assert e.info['level'] == 3 and len(bpy.data.objects) == 1
    ui.key('D', ctrl=True); yield; yield; assert e.info['levels'] == 5
    ui.key('X'); yield; yield; assert st().symmetry_x and len(bpy.data.objects) == 1
    for k, b in zip(('ONE', 'TWO', 'THREE', 'FOUR', 'FIVE', 'SIX', 'SEVEN'), ('CLAY', 'DRAW', 'MOVE', 'INFLATE', 'CREASE', 'SMOOTH', 'MASK')):
        ui.key(k); yield; yield; assert st().brush == b, b
    for k, m, prop, d in (('S', {}, 'size', 40), ('F', {}, 'size', -30), ('U', {}, 'strength', 60), ('F', {'shift': True}, 'strength', -60)):
        ui.move(*center()); yield; old = getattr(st(), prop); ui.key(k, **m); yield; yield; x, y = center(); ui.move(x + d, y); yield; ui.ev('LEFTMOUSE', 'PRESS'); ui.ev('LEFTMOUSE', 'RELEASE'); yield; yield
        v = getattr(st(), prop); assert v != old and (prop == 'strength' or abs(v - old - d) <= 2), (k, old, v); ui.move(*center()); yield
    want = pos(); o = Ref(cur().obj); ui.key('TAB'); yield; yield; assert cur() is None and o.mode == 'EDIT', (cur(), o.mode)
    bpy.ops.object.mode_set(mode='OBJECT'); close(coords(o), want)


def test_shortcuts_free_without_session():
    if cur(): S().leave()
    clear(); o = cube_sphere(4); ui = UI(); ui.move(*center()); yield; x = o.location.x
    ui.key('S'); yield; yield; ui.move(center()[0] + 200, center()[1]); yield; ui.ev('LEFTMOUSE', 'PRESS'); ui.ev('LEFTMOUSE', 'RELEASE'); yield; yield
    assert o.scale.x != 1, 'S should scale again'
    ui.key('TAB'); yield; yield; assert o.mode == 'EDIT'; bpy.ops.object.mode_set(mode='OBJECT')


def test_toolbar_tools():
    """Blender's own tools of Sculpt Mode, and the two extra ones. Ctrl reverses them, or Alt with the ZBrush keys."""
    from bl_ui.space_toolsystem_common import ToolSelectPanelHelper as T
    names = lambda: [i.idname for i in T._tools_flatten(T._tool_class_from_space_type('VIEW_3D')._tools['SCULPT']) if i]
    active = lambda: bpy.context.workspace.tools.from_space_view3d_mode('SCULPT', create=False).idname
    ours = lambda: [n for n in names() if n.startswith('native_sculpt')]
    def tool(n):
        with bpy.context.temp_override(**view3d()): bpy.ops.wm.tool_set_by_id(name=n)
        assert active() == n
    if cur(): S().leave()
    assert not ours()
    for keys, back in (('BLENDER', {'ctrl': True}), ('ZBRUSH', {'alt': True})):
        fresh(12, 3, keys=keys); front_view(5); assert len(ours()) == 2 and active() == 'builtin.brush'
        ui = UI(); e = cur().eng; n = e.info['faces']; x, y = center(); p = pos(); M = lambda: e.mask_values().sum(); miss = [(150, 60), (170, 80), (200, 100)]
        tool('builtin.box_mask'); yield; yield from ui.drag(box(60, 60)); a = M(); assert a > 0 and (pos() == p).all(), keys; yield from ui.drag(miss); yield from ui.drag([(x, y), (x, y)]); assert M() == a, 'misses and clicks change nothing'
        yield from ui.drag(box(200, 200), **back); assert M() == 0, (M(), keys, active())
        tool('builtin.box_hide'); yield; yield from ui.drag(box(60, 60)); a = e.info['hidden']; assert 0 < a < n / 2, 'hides the inside'; yield from ui.drag(miss); assert e.info['hidden'] == a; op('hide', op='SHOW')
        yield from ui.drag(box(60, 60), **back); assert n / 2 < e.info['hidden'] <= n - a, 'keeps what the box touches'; op('hide', op='SHOW')
        op('single_level'); tool('builtin.box_trim'); yield; yield from ui.drag([(x + 40, y - 280), (x + 100, y), (x + 400, y + 300)]); assert pos()[:, 0].max() < .6, 'cuts the inside away'; op('undo')
        p = pos(); tool('builtin.mesh_filter'); yield; yield from ui.drag(line()); assert (pos() == p).all() and len(cur().obj.data.vertices) == 11, 'says that it is missing'
    ui.key('TWO'); yield; yield; assert active() == 'builtin.brush' and st().brush == 'DRAW', 'choosing a brush brings the brush tool'
    ui.move(x, y); yield; ui.key('RIGHTMOUSE'); yield; redraw(); shot('context_menu'); ui.key('ESC'); yield
    # No tool is left behind, whichever way a session ends.
    tool('native_sculpt.line_slice'); op('stop'); assert not ours() and active() == 'builtin.brush'
    fresh(12, 1); tool('native_sculpt.ellipse_hide'); bpy.ops.object.mode_set(mode='EDIT')
    for _ in range(15): yield
    assert cur() is None and not ours(); bpy.ops.object.mode_set(mode='OBJECT'); assert active() == 'builtin.brush'
    fresh(12, 1); tool('native_sculpt.line_slice'); bpy.ops.wm.save_as_mainfile(filepath=BLEND); bpy.ops.wm.open_mainfile(filepath=BLEND, load_ui=True); S().hold = True; yield; assert cur() is None and not ours() and active() == 'builtin.brush', active()
    bpy.ops.object.mode_set(mode='OBJECT')


def test_blender_keys():
    fresh(12, 3, keys='BLENDER'); ui = UI(); e = cur().eng; p = pos(); n = np.linalg.norm; brush = lambda: st().B.name; ui.move(*center()); yield
    yield from ui.drag(line()); a = pos(); assert (n(a, axis=1) - n(p, axis=1)).max() > .005; yield from ui.drag(line(dy=-120), ctrl=True); b = pos(); assert (n(b, axis=1) - n(a, axis=1)).min() < -.005, 'Ctrl inverts'
    yield from ui.drag(line(), shift=True); c = pos(); assert n(c, axis=1).max() < n(b, axis=1).max(), 'Shift smooths'
    yield from ui.drag(line(dy=100), alt=True); m = e.mask_values().copy(); assert m.max() > .9 and (pos() == c).all(), 'Alt masks'; yield from ui.drag(line(dy=100), alt=True, ctrl=True); assert e.mask_values().sum() < m.sum() * .5
    ui.move(*center()); yield; ui.key('I', ctrl=True); yield; yield; assert e.mask_values().mean() > .5; ui.key('M', alt=True); yield; yield; assert not e.has_mask()
    for k, want in (('G', 'Grab'), ('C', 'Clay Strips'), ('S', 'Smooth'), ('P', 'Pinch/Magnify'), ('V', 'Draw')): ui.key(k); yield; yield; assert brush() == want, (k, brush())
    old = st().U.size; ui.key('RIGHT_BRACKET'); yield; yield; assert st().U.size > old; ui.key('LEFT_BRACKET'); yield; yield
    ui.key('ONE', ctrl=True); yield; yield; assert e.info['level'] == 1; ui.key('TWO', alt=True); yield; yield; assert e.info['level'] == 2; ui.key('ONE', alt=True); yield; yield; assert e.info['level'] == 1; ui.key('THREE', ctrl=True); yield; yield; assert e.info['level'] == 3
    ui.key('B'); yield; yield; assert cur().gesture; yield from ui.drag(box(60, 60)); assert e.has_mask() and not cur().gesture; ui.key('M', alt=True); yield; yield
    ui.move(*center()); yield; ui.key('H'); yield; yield; assert e.info['hidden'] == e.info['faces'] or e.info['hidden'] == 0; ui.key('H', alt=True); yield; yield; assert e.info['hidden'] == 0
    q = pos(); r3 = view3d()['region_data'].view_rotation.copy()
    for k, mods in (('A', {'shift': True}), ('W', {'shift': True}), ('X', {'ctrl': True}), ('PAGE_UP', {})): ui.key(k, **mods); yield; yield
    assert (pos() == q).all() and len(cur().obj.data.vertices) == 11 and not bpy.context.window.modal_operators[:]
    # A stroke may start beside the sculpt, and does nothing when it never gets there.
    front_view(5); k = e.info['undo']; yield from ui.drag([(60, 60), (90, 70), (120, 90)]); assert e.info['undo'] == k and not cur().stroking and (view3d()['region_data'].view_rotation - r3).magnitude < .01
    x, y = center(); yield from ui.drag([(60, y), *[(x + 10 * i, y) for i in range(-30, 0)]]); assert e.info['undo'] == k + 1, (e.info['undo'], k, cur().stroking)
    ui.key('Z', ctrl=True); yield; yield; yield; assert (pos() == q).all()
    ui.key('TAB'); yield; yield; yield; o = bpy.context.active_object; assert cur() is None and o.mode == 'EDIT'; bpy.ops.object.mode_set(mode='OBJECT'); close(coords(o), q)


def test_bbrush_keys():
    """Blender's keys as the user has them, with those of the BBrush add-on."""
    # Keys of the user that differ from Blender's.
    km = bpy.context.window_manager.keyconfigs.addon.keymaps.new('Sculpt', space_type='EMPTY'); own = []
    def mine(idname, k, props=None, **m):
        i = km.keymap_items.new(idname, k, 'PRESS', **m); own.append(i)
        for a, v in (props or {}).items(): setattr(i.properties, a, v)
    mine('sculpt.mask_filter', 'EQUAL', {'filter_type': 'SMOOTH'}, ctrl=True, shift=True); mine('sculpt.face_set_change_visibility', 'J', {'mode': 'TOGGLE'}, alt=True); mine('object.voxel_remesh', 'J'); bpy.context.window_manager.keyconfigs.update()
    fresh(12, 3, keys='BBRUSH'); ui = UI(); e = cur().eng; p = pos(); n = np.linalg.norm; far = lambda a: n(a, axis=1); c = center(); M = lambda: e.mask_values().copy(); tool = lambda: mod('brush').tool(bpy.context)
    def press(k, **m): ui.key(k, **m); yield; yield
    yield from ui.drag(line()); a = pos(); assert (far(a) - far(p)).max() > .005; yield from ui.drag(line(dy=-120), alt=True); b = pos(); assert (far(b) - far(a)).min() < -.005, 'Alt inverts'
    yield from ui.drag(line(), shift=True); q = pos(); assert far(q).max() < far(b).max(), 'Shift smooths'; yield from ui.drag(line(dy=60), shift=True, alt=True); assert (far(pos()) - far(q)).min() < -.005 and st().B.name == 'Draw', 'Alt with Shift inverts the brush'
    q = pos(); yield from ui.drag(line(dy=100), ctrl=True); m = M(); assert m.max() > .9 and (pos() == q).all(), 'Ctrl masks'; yield from ui.drag(line(dy=100), ctrl=True, alt=True); assert M().sum() < m.sum() * .5; op('mask', op='CLEAR'); ui.ev('LEFT_CTRL', 'RELEASE'); yield; yield; assert tool() == 'builtin.brush'
    # Beside the sculpt: nothing without a key, and the view stays.
    front_view(5); r3 = view3d()['region_data']; v = r3.view_rotation.copy(); k = e.info['undo']
    for keys in ({}, {'shift': True}): yield from ui.drag([(60, 60), (90, 70), (120, 90)], **keys)
    assert e.info['undo'] == k and (r3.view_rotation - v).magnitude < 1e-4 and not cur().stroking
    x, y = c; yield from ui.drag([(40, 40), (x * .6, y * .6), (x, y)], ctrl=True); m = M(); assert 0 < m.sum() < len(m) and set(np.unique(m)) == {0, 1}; yield from ui.drag([(20, 20), (20, 20)], ctrl=True); close(M(), 1 - m); yield from ui.drag([(20, 20), (40, 40), (60, 60)], ctrl=True); assert not e.has_mask()
    yield from ui.drag([(20, 20), (40, 40), (60, 60)], ctrl=True, alt=True); assert M().min() == 1; op('mask', op='CLEAR')
    # The toolbar follows the keys, and remembers the tool for each.
    ui.ev('LEFT_CTRL', 'RELEASE'); yield; yield
    ids = lambda: [i.idname for i in mod('tools')._bar()['SCULPT'] if getattr(i, 'idname', None)]; view3d()['space_data'].show_region_toolbar = True; normal = ids(); ui.move(*c); yield
    ui.ev('LEFT_CTRL', 'PRESS', ctrl=True); yield; yield; assert tool() == 'native_sculpt.held_brush' and 'native_sculpt.held_lasso' in ids(); redraw(); shot('bbrush_mask')
    with bpy.context.temp_override(**view3d()): bpy.ops.wm.tool_set_by_id(name='native_sculpt.held_circle')
    redraw(); yield; yield; yield; assert st().mask_tool == 'CIRCLE', 'clicked'; ui.ev('LEFT_SHIFT', 'PRESS', ctrl=True, shift=True); yield; yield; assert tool() == 'native_sculpt.held_select_rect'; redraw(); shot('bbrush_hide')
    ui.ev('LEFT_SHIFT', 'RELEASE', ctrl=True); yield; yield; assert tool() == 'native_sculpt.held_circle'; ui.ev('LEFT_CTRL', 'RELEASE'); yield; yield; assert tool() == 'builtin.brush' and ids() == normal and st().B.name == 'Draw'; yield from uncover()
    yield from ui.drag([(x, y), (x + 30, y), (x + 50, y + 10)], ctrl=True); m = M(); close(e.mask_values(), m); assert 0 < m.sum() < len(m) / 4; op('mask', op='CLEAR')
    for t in ('LINE', 'ELLIPSE', 'LASSO'): st().mask_tool = t; yield from ui.drag([(x - 60, y - 60), (x + 60, y - 60), (x + 60, y + 60), (x - 40, y + 60)], ctrl=True); assert 0 < M().sum() < len(m), t; op('mask', op='CLEAR')
    st().mask_tool = 'BRUSH'
    for t in ('SELECT_RECT', 'SELECT_LINE', 'SELECT_CIRCLE', 'SELECT_ELLIPSE'):
        st().cut_tool = t; yield from ui.drag([(x, y), (x + 20, y + 60), (x + 40, y + 80)], **HELD); assert 0 < e.info['hidden'] < e.info['faces'], t; yield from ui.drag([(20, 20), (20, 20)], **HELD); assert e.info['hidden'] == 0
    # Growing: the mask beside the sculpt, the polygroup on it.
    yield from ui.drag([(40, 40), (x * .6, y * .6), (x, y)], ctrl=True); m = M().sum(); ui.move(30, 30); yield; yield from press('EQUAL', ctrl=True); assert M().sum() > m; ui.move(*c); yield; yield from press('W', ctrl=True); assert e.info['grouped'] and not e.has_mask()
    new = e.groups().max(); g = (e.groups() == new).sum(); ui.move(x - 60, y - 60); yield; yield from press('EQUAL', ctrl=True); assert (e.groups() == new).sum() > g; yield from press('MINUS', ctrl=True); yield from press('NUMPAD_MINUS', ctrl=True); assert (e.groups() == new).sum() < g and not e.has_mask()
    # The wheel, and the menu of the right button, which must not draw a lasso.
    ui.move(*c); yield; ui.ev('WHEELUPMOUSE', 'PRESS', shift=True); yield; yield; ui.ev('WHEELDOWNMOUSE', 'PRESS', ctrl=True); yield; yield; assert st().size == 60 and st().shift_size == st().mask_size == 0, 'up and down again, for all brushes'; ui.ev('LEFT_CTRL', 'RELEASE'); yield; yield
    for keys in ({}, {'ctrl': True}): ui.move(*c, **keys); yield; ui.key('RIGHTMOUSE', **keys); yield; yield; assert not cur().gesture; redraw(); shot('bbrush_menu'); ui.move(20, 20); yield; ui.key('ESC'); yield; yield
    # The user's own keys.
    yield from ui.drag([(40, 40), (x * .6, y * .6), (x, y)], ctrl=True); ui.move(*c); yield; yield from press('EQUAL', ctrl=True, shift=True); m = M(); assert ((m > 0) & (m < 1)).any(); yield from press('I', ctrl=True); close(M(), 1 - m, 1e-5); yield from press('M', alt=True); assert not e.has_mask()
    yield from press('J', alt=True); assert 0 < e.info['hidden'] < e.info['faces']; yield from press('J', alt=True); assert e.info['hidden'] == 0; yield from press('ONE', alt=True); assert e.info['level'] == 2; yield from press('THREE', ctrl=True); assert e.info['level'] == 3
    k = len(pos()); yield from press('Z', ctrl=True); yield from press('Z', ctrl=True, shift=True); assert len(pos()) == k
    op('single_level'); st().cut_tool = 'TRIM_RECT'; yield from ui.drag([(x + 40, y - 280), (x + 100, y), (x + 400, y + 300)], **HELD); assert pos()[:, 0].max() < .6, 'cuts the inside away'; st().cut_tool = 'SELECT_RECT'
    st().remesh_res = 40; k = len(pos()); ui.move(*c); yield; yield from press('J'); assert len(pos()) != k, 'remeshed'
    q = pos(); o = Ref(cur().obj); yield from press('TAB')
    for k in range(100):  # up to 2 s: it takes longer when the PC is busy
        if cur() is None and o.mode == 'EDIT': break
        yield
    print('Tab took', k, 'steps'); assert cur() is None and o.mode == 'EDIT'; bpy.ops.object.mode_set(mode='OBJECT'); close(coords(o), q); [km.keymap_items.remove(i) for i in own]


def test_bbrush_held_brush():
    """The brush of the held keys is Blender's active one before the click too: in the shelf, the header and the cursor."""
    fresh(12, 3, keys='BBRUSH'); ui = UI(); e = cur().eng; C = bpy.context; c = center(); tool = lambda: mod('brush').tool(C); name = lambda: st().B.name; v = view3d()['space_data']; v.show_region_asset_shelf = v.show_region_toolbar = True
    for _ in range(40): redraw(); yield
    def key(k, *what, **m): ui.ev('LEFT_' + k, *what, **m); yield; yield
    ui.move(*c); yield; a = time.perf_counter(); st().U.use_unified_size = False; draw = st().B.size; k = e.info['undo']
    for t, m, want, tl in (('SHIFT', {'shift': True}, 'Smooth', 'builtin.brush'), ('CTRL', {'ctrl': True}, 'Mask', 'native_sculpt.held_brush')):
        yield from key(t, 'PRESS', **m); assert (name(), tool()) == (want, tl), (name(), tool()); old = st().B.size
        for w, n in (('WHEELUPMOUSE', 10), ('WHEELDOWNMOUSE', 0)): ui.ev(w, 'PRESS', **m); yield; yield; assert st().B.size == old + n, 'the size of that brush'
        for _ in range(10): redraw(); yield
        shot('held_shelf_' + t.lower()); yield from key(t, 'RELEASE'); assert (name(), tool(), st().B.size) == ('Draw', 'builtin.brush', draw), (name(), tool(), st().B.size)
    st().U.use_unified_size = True; assert e.info['undo'] == k
    # Undo has Ctrl held.
    p = pos(); yield from ui.drag(line()); q = pos(); assert (p != q).any(); yield from key('CTRL', 'PRESS', ctrl=True); ui.key('Z', ctrl=True); yield; yield; yield; assert (pos() == p).all() and name() == 'Mask'; yield from key('CTRL', 'RELEASE'); assert name() == 'Draw' and tool() == 'builtin.brush'
    yield from key('CTRL', 'PRESS', ctrl=True); yield from key('SHIFT', 'PRESS', ctrl=True, shift=True); assert name() == 'Draw' and tool() == 'native_sculpt.held_' + st().cut_tool.lower(), (name(), tool()); ui.key('Z', ctrl=True, shift=True); yield; yield; yield; assert (pos() == q).all(); yield from key('CTRL', 'RELEASE', shift=True); assert name() == 'Smooth'; yield from key('SHIFT', 'RELEASE'); assert name() == 'Draw'
    # F does size and strength of the chosen brush, Shift+F those of the Shift brush. Shift may be let go meanwhile.
    U = st().U; U.use_unified_size = U.use_unified_strength = False; sc = C.tool_settings.sculpt; draw = st().B; draw.strength = .5; undo = e.info['undo']; q = pos(); held = lambda: mod('held').current(C)
    yield from key('SHIFT', 'PRESS', shift=True); smooth = st().B; assert name() == 'Smooth'; smooth.strength = .5; yield from key('SHIFT', 'RELEASE'); both = lambda: (draw.size, round(draw.strength, 3), smooth.size, round(smooth.strength, 3))
    for shift in (False, True):
        m = {'shift': True} if shift else {}; b = smooth if shift else draw
        for dx, dy, end in ((50, 20, 'LEFTMOUSE'), (-20, 60, 'RET'), (10, -60, 'LEFTMOUSE'), (60, 0, 'ESC'), (0, 60, 'RIGHTMOUSE'), (3, 3, 'LEFTMOUSE')):
            ui.move(*c); yield; was = both(); size, strength = b.size, b.strength
            if shift: yield from key('SHIFT', 'PRESS', **m)
            ui.key('F', **m); yield; yield; assert not sc.show_brush and name() == ('Smooth' if shift else 'Draw'), (name(), shift)
            if shift and end == 'RET': yield from key('SHIFT', 'RELEASE'); m = {}; assert name() == 'Smooth', 'until the end'
            ui.move(c[0] + dx, c[1] + dy, **m); yield; ui.move(c[0] + dx, c[1] + dy, **m); yield
            if (dx, end) in ((50, 'LEFTMOUSE'), (-20, 'RET')): redraw(); shot(f'adjust_{"shift" if shift else "main"}_{"size" if dx == 50 else "strength"}')
            ui.key(end, **m); yield; yield
            if m: yield from key('SHIFT', 'RELEASE')
            m = {'shift': True} if shift else {}; yield
            assert sc.show_brush and name() == 'Draw' and held() == '' and not C.window.modal_operators[:]; now = both(); i = 2 * shift
            assert now[2 - i:4 - i] == was[2 - i:4 - i], 'the other brush stays'
            if end in ('ESC', 'RIGHTMOUSE') or dx == 3: assert now == was, (now, was)
            elif abs(dx) > abs(dy): assert abs(b.size - size - 2 * (dx - 6)) <= 3 and abs(b.strength - strength) < 1e-6, (b.size, size)
            else: assert b.size == size and (b.strength - strength) * dy > 0 and abs(b.strength - strength) > .2, (b.strength, strength)
    assert e.info['undo'] == undo and (pos() == q).all(); ui.move(*c); yield
    # Ctrl+F: those of the mask brush.
    yield from key('CTRL', 'PRESS', ctrl=True); mb = st().B; assert name() == 'Mask'; was = both(); size, strength = mb.size, mb.strength = 80, .5; ui.key('F', ctrl=True); yield; yield; assert name() == 'Mask' and not sc.show_brush
    for _ in range(2): ui.move(c[0] + 50, c[1], ctrl=True); yield
    ui.key('LEFTMOUSE', ctrl=True); yield; yield; assert abs(mb.size - size - 88) <= 3 and abs(mb.strength - strength) < 1e-6, mb.size; ui.move(*c, ctrl=True); yield; ui.key('F', ctrl=True); yield; yield
    for _ in range(2): ui.move(c[0], c[1] - 60, ctrl=True); yield
    redraw(); shot('adjust_mask'); ui.key('LEFTMOUSE', ctrl=True); yield; yield; assert mb.strength < strength - .2 and both() == was; yield from key('CTRL', 'RELEASE'); assert name() == 'Draw' and tool() == 'builtin.brush' and sc.show_brush and not e.has_mask() and e.info['undo'] == undo; ui.move(*c); yield
    # Ctrl snaps, also when it was held for the mask brush, but then only once it is pressed again.
    def go(dx, dy, **m):
        for _ in range(2): ui.move(c[0] + dx, c[1] + dy, **m); yield
    def end(k='RET', **m): ui.key(k, **m); yield; yield; ui.move(*c); yield; assert sc.show_brush and not C.window.modal_operators[:]
    draw.size, draw.strength = 83, .43; ui.key('F'); yield; yield; yield from go(30, 0); free = draw.size; yield from key('CTRL', 'PRESS', ctrl=True); assert free % 10 and draw.size % 10 == 0 and abs(draw.size - free) <= 5, (free, draw.size)
    yield from key('CTRL', 'RELEASE'); assert draw.size == free; yield from end()
    ui.key('F'); yield; yield; yield from key('CTRL', 'PRESS', ctrl=True); yield from go(0, 40, ctrl=True); assert abs(draw.strength - .6) < 1e-6, draw.strength; yield from key('CTRL', 'RELEASE'); assert .55 < draw.strength < .65 and draw.strength != .6, draw.strength; kept = draw.strength; redraw(); shot('adjust_strength'); yield from end()
    yield from key('CTRL', 'PRESS', ctrl=True); mb.size = 83; ui.key('F', ctrl=True); yield; yield; yield from go(30, 0, ctrl=True); assert mb.size % 10; yield from key('CTRL', 'RELEASE'); yield from key('CTRL', 'PRESS', ctrl=True); assert mb.size % 10 == 0; yield from key('CTRL', 'RELEASE'); yield from end(); assert name() == 'Draw'
    # Numbers: the size at once, the strength after moving up or down. The pointer does nothing meanwhile.
    def typing(*ks):
        for k in ks: ui.key(k); yield; yield
    lvl = e.info['level']; ui.key('F'); yield; yield; yield from typing('ONE', 'NUMPAD_2', 'FIVE'); assert draw.size == 125; yield from go(70, 0); assert draw.size == 125; yield from typing('BACK_SPACE'); assert draw.size == 12; yield from typing('BACK_SPACE', 'BACK_SPACE'); assert draw.size > 200, 'the pointer again'; yield from typing('NINE', 'ZERO'); yield from end(); assert draw.size == 90 and st().B.name == 'Draw'
    ui.key('F'); yield; yield; yield from go(0, 30); yield from typing('PERIOD', 'TWO', 'PERIOD', 'FIVE'); assert abs(draw.strength - .25) < 1e-6 and draw.size == 90; yield from typing('BACK_SPACE', 'BACK_SPACE', 'BACK_SPACE', 'SEVEN'); assert draw.strength == 1, 'the most'; yield from end('ESC'); assert draw.strength == kept and e.info['level'] == lvl
    # A size in the scene.
    draw.use_locked_size = 'SCENE'; draw.unprojected_size = .3; old = draw.unprojected_size; ui.key('F'); yield; yield; ui.move(c[0] + 40, c[1]); yield; ui.key('RET'); yield; yield; assert old * 1.2 < draw.unprojected_size < old * 2, draw.unprojected_size; ui.key('F'); yield; yield; yield from typing('PERIOD', 'FOUR'); yield from end(); assert abs(draw.unprojected_size - .4) < 1e-4, draw.unprojected_size; draw.use_locked_size = 'VIEW'; ui.move(*c); yield
    yield from key('SHIFT', 'PRESS', shift=True); assert name() == 'Smooth', 'the next time'
    # Another brush picked with Shift held stays for Shift.
    with C.temp_override(**view3d()): mod('brush').activate('PINCH')
    yield from key('SHIFT', 'RELEASE'); assert name() == 'Draw' and st().shift_brush == 'PINCH'; yield from key('SHIFT', 'PRESS', shift=True); assert name() == 'Pinch/Magnify'; yield from key('SHIFT', 'RELEASE'); st().shift_brush = 'SMOOTH'; assert not st().shift_asset
    # A key let go outside the mode, and saving with Ctrl held.
    yield from key('CTRL', 'PRESS', ctrl=True); bpy.ops.wm.save_as_mainfile(filepath=BLEND); assert name() == 'Draw' and tool() == 'builtin.brush'; yield from key('CTRL', 'RELEASE')
    yield from key('CTRL', 'PRESS', ctrl=True); assert name() == 'Mask'; bpy.ops.object.mode_set(mode='OBJECT')
    for _ in range(15): yield
    yield from key('CTRL', 'RELEASE'); assert cur() is None; bpy.ops.object.mode_set(mode='SCULPT')
    for _ in range(15): yield
    assert name() == 'Draw' and tool() == 'builtin.brush', (name(), tool()); yield from uncover()


def test_bbrush_click_switches_object():
    def two(): o = cube_sphere(6, 'Other'); o.location.x = 2.5; return cube_sphere(12)
    fresh(12, 2, obj=two, keys='BBRUSH'); front_view(9); ui = UI(); x, y = center(); from bpy_extras.view3d_utils import location_3d_to_region_2d as f
    q = f(view3d()['region'], view3d()['region_data'], Vector((2.5, 0, 0))); p = pos(); yield from ui.drag([(q.x, q.y), (q.x + 20, q.y), (q.x + 40, q.y)]); yield; assert cur().name == 'Sphere' and (pos() == p).all(), 'a drag stays'
    yield from ui.drag([(x, y), (x, y)]); yield; assert cur().name == 'Sphere'; yield from ui.drag([(20, 20), (20, 20)]); yield; assert cur().name == 'Sphere'
    p = pos(); yield from ui.drag([(q.x, q.y), (q.x, q.y)]); yield; yield; assert cur().name == 'Other' and bpy.context.mode == 'SCULPT'


def test_brush_settings():
    """Size, falloff, direction and symmetry come from Blender's brush."""
    from mathutils.kdtree import KDTree
    fresh(12, 3, keys='BLENDER'); ui = UI(); p = pos(); x, y = center(); b = st().B; kd = KDTree(len(p)); [kd.insert(v, i) for i, v in enumerate(p.tolist())]; kd.balance(); dab = [(x + 50, y + 40)] * 2; hit = lambda q=None: np.abs(pos() - p).max(1) > 1e-6; high = lambda: (np.linalg.norm(pos(), axis=1) - np.linalg.norm(p, axis=1))
    ui.move(*dab[0]); yield; yield from ui.drag(dab); one = hit().sum(); op('undo'); st().size = 30; yield from ui.drag(dab); assert hit().sum() < one / 2; op('undo'); st().size = 60
    me = cur().obj.data
    for mirror, k in (((1, 0, 0), 2), ((0, 0, 1), 2), ((1, 0, 1), 4), ((1, 1, 1), 8)):
        me.use_mirror_x, me.use_mirror_y, me.use_mirror_z = map(bool, mirror); yield from ui.drag(dab); assert abs(hit().sum() / one - k) < .15 * k, (mirror, hit().sum(), one)
        q = pos(); moved = np.nonzero(hit())[0]
        for a in range(3):
            if mirror[a]: f = np.ones(3); f[a] = -1; assert np.abs(q[[kd.find(v)[1] for v in p[moved] * f]] - q[moved] * f).max() < 1e-4, mirror
        op('undo'); me = cur().obj.data
    me.use_mirror_x = me.use_mirror_y = me.use_mirror_z = False; b = st().B
    sums = {}
    for f in ('POW4', 'SMOOTH', 'CONSTANT'): b.curve_distance_falloff_preset = f; yield from ui.drag(dab); sums[f] = high().sum(); op('undo'); b = st().B
    assert sums['POW4'] < sums['SMOOTH'] < sums['CONSTANT']; b.curve_distance_falloff_preset = 'CUSTOM'; c = b.curve_distance_falloff; [setattr(q, 'location', (q.location[0], 0)) for q in c.curves[0].points]; c.update(); yield from ui.drag(dab); assert abs(high().sum()) < sums['POW4'] / 10, (high().sum(), sums); st().B.curve_distance_falloff_preset = 'SMOOTH'
    print('  directions', {k: (st()._brush(k), st().B.direction, mod('brush').reverse(st().B))[1:] for k in ('DRAW', 'INFLATE', 'CREASE', 'FLATTEN', 'TRIM', 'PINCH', 'LAYER')})
    st().brush = 'DRAW'; st().B.direction = 'SUBTRACT'; yield from ui.drag(dab); assert high().min() < -.001; op('undo'); st().B.direction = 'ADD'
    st().U.use_locked_size = 'SCENE'; st().U.unprojected_size = .4; yield from ui.drag(dab); near = hit().sum(); op('undo'); front_view(6); yield; yield from ui.drag([(x, y)] * 2); far = hit().sum(); assert abs(near / far - 1) < .3, (near, far); op('undo'); st().U.use_locked_size = 'VIEW'
    with bpy.context.temp_override(**view3d()): bpy.ops.brush.asset_activate(asset_library_type='ESSENTIALS', relative_asset_identifier='brushes/essentials_brushes-mesh_sculpt.blend/Brush/Pose')
    yield from ui.drag([(x, y)] * 2); assert not hit().any() and not cur().stroking, 'a brush the engine lacks'


def test_menus_and_panels_draw():
    """Opens everything once: errors while drawing end up in the console only."""
    import io, contextlib
    fresh(12, 2); ui = UI(); mod('tools'); v = view3d(); v['space_data'].show_region_ui = True; redraw()
    next(r for r in v['area'].regions if r.type == 'UI').active_panel_category = 'Tool'; err = io.StringIO()
    with contextlib.redirect_stderr(err):
        for state in (lambda: None, lambda: op('morph', op='STORE'), lambda: op('group', op='NEW'), lambda: op('single_level'), lambda: op('layer', op='ADD')):
            state()
            for c in mod('ui').CLASSES + tuple(getattr(bpy.types, n) for n in ('VIEW3D_PT_overlay_sculpt', *mod('ui').INSTEAD) if n != 'VIEW3D_PT_sculpt_symmetry_for_topbar'):
                k = 'menu' if issubclass(c, bpy.types.Menu) else 'panel' if issubclass(c, bpy.types.Panel) else None
                if not k or getattr(c, 'bl_space_type', '') == 'PROPERTIES': continue  # see test_data_tab_panels
                ui.move(700, 300); yield  # low enough for the tallest: beside a popup, Esc would not close it
                with bpy.context.temp_override(**view3d()): getattr(bpy.ops.wm, 'call_' + k)(name=c.__name__)
                yield; redraw(); ui.key('ESC'); yield; ui.move(20, 300); yield
    v['space_data'].show_region_ui = False; assert not err.getvalue(), err.getvalue()


def test_data_tab_panels():
    """Subdivision and Sculpt Layers are in the Object Data tab, for the sculpted mesh only."""
    import io, contextlib
    fresh(12, 2); w = view3d()['window']; a = next(a for a in w.screen.areas if a.type == 'PROPERTIES'); sp = a.spaces.active; U = mod('ui'); drawn = []; err = io.StringIO()
    P = [U.NS_PT_levels, U.NS_PT_layers]; olds = [c.draw for c in P]
    def spy(c, old):
        def draw(self, context): drawn.append(c.__name__); old(self, context)
        c.draw = draw
    for c, old in zip(P, olds): spy(c, old)
    def look():
        for _ in range(3): yield
        drawn.clear(); a.tag_redraw()
        for _ in range(3): yield
    try:
        with contextlib.redirect_stderr(err):
            redraw(); yield; sp.context = 'DATA'; yield from look(); assert set(drawn) == {'NS_PT_levels', 'NS_PT_layers'}, drawn; shot('data_tab')
            for c in (lambda: op('layer', op='ADD'), lambda: op('level', delta=-1)):
                for _ in range(8): yield  # until nothing else redraws
                drawn.clear(); c()
                for _ in range(3): yield
                assert set(drawn) == {'NS_PT_levels', 'NS_PT_layers'}, 'the panels follow the sculpt'
            shot('data_tab_layer'); r = next(r for r in a.regions if r.type == 'WINDOW')
            with bpy.context.temp_override(window=w, area=a, region=r): n = cur().eng.info['levels']; assert op('divide') == {'FINISHED'} and cur().eng.info['levels'] == n + 1
            sp.pin_id = bpy.data.meshes.new('Other'); yield from look(); assert not drawn, 'pinned to another mesh'
            sp.use_pin_id = False; S().leave(); yield from look(); assert not drawn
    finally:
        sp.use_pin_id = False
        for c, old in zip(P, olds): c.draw = old
    assert not err.getvalue(), err.getvalue()


def test_mask_and_vertex_groups():
    def grid(): o = cube_sphere(12); g = o.vertex_groups.new(name='Right'); g.add([v.index for v in mesh(o).vertices if v.co.x > .1], 1, 'REPLACE'); return o
    o = fresh(12, 2, obj=grid); e = cur().eng; G = lambda **k: bpy.ops.native_sculpt.vertex_group(**k); cur().flush()
    assert not o.vertex_groups, 'the written level has none'; assert G(op='FROM', name='Right') == {'FINISHED'}; m, x = e.mask_values().copy(), pos()[:, 0]; assert m[x > .3].min() == 1 and m[x < 0].max() == 0
    op('undo'); assert not e.has_mask() and G(op='NEW') == {'CANCELLED'}; op('redo'); op('mask', op='INVERT'); assert G(op='NEW') == {'FINISHED'} and cur().group_names() == ['Right', 'Mask']
    op('mask', op='CLEAR'); G(op='FROM', name='Mask'); close(e.mask_values(), 1 - m, 2e-3); G(op='ADD', name='Right'); op('mask', op='CLEAR'); G(op='FROM', name='Right'); assert e.mask_values().min() > .99
    assert G(op='FROM', name='Nothing') == {'CANCELLED'}; op('mask', op='CLEAR'); assert op('single_level') == {'FINISHED'} and G(op='FROM', name='Right') == {'CANCELLED'}, 'levels have no groups'
    # Kept in the file, and after a remesh, which replaces the base mesh before it is written.
    o = fresh(12, 0, obj=grid); st().remesh_res = 40; assert op('remesh') == {'FINISHED'}; assert cur().group_names() == ['Right']; op('group', op='CLEAR'); G(op='FROM', name='Right'); assert cur().eng.mask_values()[pos()[:, 0] > .3].min() > .9; G(op='NEW')
    S().end(); assert [g.name for g in o.vertex_groups] == ['Right', 'Mask']; valid(mesh(o))
    bpy.ops.wm.save_as_mainfile(filepath=BLEND); reopen(); yield
    o = bpy.data.objects['Sphere']; assert [g.name for g in o.vertex_groups] == ['Right', 'Mask'] and max(g.weight for v in mesh(o).vertices for g in v.groups if g.group == 1) == 1


def test_line_and_ellipse_tools():
    fresh(12, 3); front_view(5); ui = UI(); e = cur().eng; x, y = center(); X = lambda: pos()[:, 0]; n = e.info['faces']
    def tool(t):
        with bpy.context.temp_override(**view3d()): bpy.ops.wm.tool_set_by_id(name={'mask_line': 'builtin.line_mask', 'select_line': 'builtin.line_hide', 'select_ellipse': 'native_sculpt.ellipse_hide', 'select_rect': 'builtin.box_hide'}[t])
    up = [(x, y - 300), (x, y), (x, y + 300)]  # its right side is +X
    tool('mask_line'); yield; yield from ui.drag(up); m = e.mask_values().copy(); assert m[X() > .05].min() == 1 and m[X() < -.05].max() == 0
    yield from ui.drag(up, alt=True); assert not e.has_mask(); assert e.info['hidden'] == 0
    tool('select_line'); yield; yield from ui.drag(up); a = e.info['hidden']; assert .4 * n < a < .55 * n; assert e.raycast(x + 60, y) is None and e.raycast(x - 60, y) is not None; op('hide', op='SHOW')
    yield from ui.drag(up, alt=True); redraw(); assert e.raycast(x - 60, y) is None and e.raycast(x + 60, y) is not None, 'Alt changes the side'; op('hide', op='SHOW')
    tool('select_ellipse'); yield; yield from ui.drag([(x - 80, y - 60), (x, y), (x + 80, y + 60)]); assert 0 < e.info['hidden'] < n / 2 and e.raycast(x, y) is None or e.info['hidden']; a = e.info['hidden']; op('hide', op='SHOW')
    tool('select_rect'); yield; yield from ui.drag([(x - 80, y - 60), (x, y), (x + 80, y + 60)]); assert a < e.info['hidden'], 'without the corners'; op('hide', op='SHOW')


def test_held_keys_header():
    fresh(12, 2); ui = UI(); H = mod('held'); C = bpy.context; now = lambda: H.current(C); ui.move(*center()); yield
    for key, m, want in (('LEFT_CTRL', {'ctrl': True}, 'MASK'), ('LEFT_SHIFT', {'ctrl': True, 'shift': True}, 'CUT')):
        ui.ev(key, 'PRESS', **m); yield; yield; assert now() == want; redraw(); shot('held_' + want.lower())
    ui.ev('LEFT_SHIFT', 'RELEASE', ctrl=True); yield; yield; assert now() == 'MASK'; ui.ev('LEFT_CTRL', 'RELEASE'); yield; yield; assert now() == ''
    # Let go during a drag: the drag has the event, and nothing may stay behind.
    for t, start in (('ctrl', line()[0]), ('shift', line()[0]), ('ctrl', (40, 40))):
        k = {t: True}; ui.move(*start, **k); yield; ui.ev('LEFT_' + t.upper(), 'PRESS', **k); yield; ui.ev('LEFTMOUSE', 'PRESS', **k); yield; ui.move(start[0] + 30, start[1] + 30, **k); yield
        ui.ev('LEFT_' + t.upper(), 'RELEASE'); yield; ui.ev('LEFTMOUSE', 'RELEASE'); yield; yield; assert now() == '', (t, start)
    # Over the header, which is another region.
    r = next(r for r in view3d()['area'].regions if r.type == 'TOOL_HEADER'); w = view3d()['region']; ui.ev('LEFT_CTRL', 'PRESS', ctrl=True); yield; ui.move(r.x - w.x + r.width / 2, r.y - w.y + 5, ctrl=True); yield; ui.ev('LEFT_CTRL', 'RELEASE'); yield; yield; assert now() == ''


def test_held_brush_is_blenders_active_brush():
    """During the stroke all of Blender shows the brush in use. Afterwards the chosen brush and tool are back."""
    tool = lambda: mod('brush').tool(bpy.context)
    def held(keys, start, brush, name, end='LEFTMOUSE', **k):
        ui = UI(); H = mod('held'); was = st().B.name, tool(); key = 'LEFT_' + next(iter(k)).upper(); x, y = start
        ui.move(x, y); yield; ui.ev(key, 'PRESS', **k); yield; yield; assert H.current(bpy.context) == brush and (st().B.name, tool()) == was; redraw(); shot(f'held_{keys}_{name}_before'.lower())
        ui.ev('LEFTMOUSE', 'PRESS', **k); yield; ui.move(x + 20, y, **k); yield; assert st().B.name == name, st().B.name; redraw(); shot(f'held_{keys}_{name}_stroke'.lower())
        ui.ev(key, 'RELEASE'); yield; ui.move(x + 40, y); yield; assert st().B.name == name and H.current(bpy.context) == brush, 'until the stroke ends'
        if end == 'ESC': ui.key('ESC'); yield
        ui.ev('LEFTMOUSE', 'RELEASE'); yield; yield; assert (st().B.name, tool()) == was and H.current(bpy.context) == '', (st().B.name, tool(), was)
    for keys, mask in (('BLENDER', {'alt': True}), ('ZBRUSH', {'ctrl': True})):
        fresh(12, 3, keys=keys); st().brush = 'CLAY'; view3d()['space_data'].show_region_asset_shelf = view3d()['space_data'].show_region_toolbar = True
        for _ in range(40): redraw(); yield
        yield from held(keys, center(), 'SHIFT', 'Smooth', shift=True); yield from held(keys, center(), 'SHIFT', 'Smooth', 'ESC', shift=True); yield from held(keys, center(), 'MASK', 'Mask', **mask)
        yield from uncover()
    with bpy.context.temp_override(**view3d()): bpy.ops.wm.tool_set_by_id(name='builtin.box_trim')
    yield from held('trim', center(), 'SHIFT', 'Smooth', shift=True); assert tool() == 'builtin.box_trim'
    # With Blender's shortcuts the keys belong to the tool there.
    prefs().keys = 'BLENDER'; ui = UI(); ui.ev('LEFT_SHIFT', 'PRESS', shift=True); yield; yield; assert mod('held').current(bpy.context) == ''; ui.ev('LEFT_SHIFT', 'RELEASE'); yield; yield


def test_silhouette_drag():
    fresh(12, 2); ui = UI(); p = pos(); st().silhouette = True; st().silhouette_corner = 'BL'; st().silhouette_size = 25; yield; redraw()
    def box_():
        with bpy.context.temp_override(**view3d()): return S().silhouette_box(bpy.context, st())
    a = box_(); mid = (a[0] + a[2] / 2, a[1] + a[3] / 2); yield from ui.drag([mid, (mid[0] + 50, mid[1] + 20), (mid[0] + 100, mid[1] + 40)]); b = box_(); assert b == (a[0] + 100, a[1] + 40, *a[2:]), (a, b)
    c = (b[0] + b[2] - 5, b[1] + b[3] - 5); yield from ui.drag([c, (c[0] + 40, c[1] + 20), (c[0] + 80, c[1] + 40)]); assert box_()[2] > b[2] + 30 and box_()[:2] == b[:2]; size = st().silhouette_size
    far = box_(); mid = (far[0] + far[2] / 2, far[1] + far[3] / 2); yield from ui.drag([mid, (mid[0] - 400, mid[1]), (mid[0] - 2000, mid[1] - 2000)]); assert box_()[:2] == (0, 0), 'stays in the view'
    ui.move(20, 20); yield; ui.ev('LEFTMOUSE', 'PRESS'); yield; ui.move(200, 200); yield; ui.key('ESC'); yield; ui.ev('LEFTMOUSE', 'RELEASE'); yield; assert box_()[:2] == (0, 0) and st().silhouette_size == size
    st().silhouette_corner = 'BR'; st().silhouette_corner = 'BL'; st().silhouette_size = 25; assert box_() == a and (pos() == p).all(), 'choosing a corner puts it back'; st().silhouette = False


def test_switch_object():
    def two(): o = cube_sphere(6, 'Other'); o.location.x = 2.5; return cube_sphere(12)
    o = fresh(12, 2, obj=two); front_view(9); ui = UI(); stroke(); want = pos(); x, y = center(); from bpy_extras.view3d_utils import location_3d_to_region_2d as f
    ui.move(x, y); yield; ui.key('Q', alt=True); yield; yield; assert cur().name == 'Sphere', 'the sculpt itself'
    q = f(view3d()['region'], view3d()['region_data'], Vector((2.5, 0, 0))); ui.move(q.x, q.y); yield; ui.key('Q', alt=True); yield; yield
    assert cur().name == 'Other' and o.mode == 'OBJECT' and o.data.native_sculpt.real is None; close(coords(o), want); assert bpy.context.mode == 'SCULPT'
    ui.move(x, y); yield; ui.key('Q', alt=True); yield; yield; assert cur().name == 'Sphere' and cur().eng.info['levels'] == 3; close(pos(), want)
    ui.move(40, 40); yield; ui.key('Q', alt=True); yield; yield; assert cur().name == 'Sphere', 'nothing there'


def test_layer_panel():
    fresh(12, 3); v = view3d(); v['space_data'].show_region_ui = True; yield
    r = next(r for r in v['area'].regions if r.type == 'UI')
    try: r.active_panel_category = 'Tool'
    except Exception as x: print('  category', x)
    L = bpy.context.window_manager.native_sculpt_layers; base = pos()
    op('layer', op='ADD'); stroke(); one = pos(); op('layer', op='ADD'); stroke('CLAY', dy=70); two = pos(); assert [l.name for l in L] == ['Layer 1', 'Layer 2']
    yield; shot('panel')
    L[1].visible = False; close(pos(), one); L[1].visible = True; L[0].strength = 0; L[1].strength = 0; close(pos(), base)
    L[0].strength = 1; L[1].strength = 1; close(pos(), two); L[0].name = 'Pores'; assert cur().eng.layers()[0][1] == 'Pores'
    W = bpy.context.window_manager; W.native_sculpt_layer_index = 0; op('layer', op='UP'); assert [l.name for l in L] == ['Layer 2', 'Pores']; close(pos(), two)
    W.native_sculpt_layer_index = 1; op('layer', op='MERGE'); assert len(L) == 1; close(pos(), two)
    op('layer', op='DELETE'); assert len(L) == 0; close(pos(), base, 4e-6); op('undo'); assert len(L) == 1; close(pos(), two, 4e-6)
    v['space_data'].show_region_ui = False  # it covers a part of the view that other tests draw in
    n = cur().eng.info['recording']; op('layer', op='RECORD'); assert cur().eng.info['recording'] != n
    cur().eng.set_level(1); op('delete_higher'); op('undo'); redraw(); assert cur().eng.info['level'] == 1; cur().eng.set_level(3); close(pos(), two, 4e-6)


def test_morph_panel_and_brush():
    o = fresh(12, 2); front_view(); ui = UI(); e = cur().eng; W = bpy.context.window_manager; p0 = pos(); st().brush = 'MORPH'
    yield from ui.drag(line()); assert (pos() == p0).all() and not cur().stroking  # nothing stored: a warning, no stroke
    op('morph', op='STORE'); st().brush = 'DRAW'; yield from ui.drag(line()); p1 = pos(); hit = np.abs(p1 - p0).max(1) > 0; assert hit.any()
    ui.key('EIGHT'); yield; yield; assert st().brush == 'MORPH'; st().strength = 1; st().size = 120
    yield from ui.drag(line(), alt=True); assert np.linalg.norm(pos() - p0, axis=1).max() > np.linalg.norm(p1 - p0, axis=1).max(), 'alt'; op('undo')
    n = e.info['undo']
    for _ in range(4): yield from ui.drag(line(-20, 0, 14))
    assert np.abs(pos() - p0).max() < np.abs(p1 - p0).max() * .02; [op('undo') for _ in range(e.info['undo'] - n)]; assert (pos() == p1).all()
    op('morph', op='SWITCH'); assert (pos() == p0).all(); op('morph', op='SWITCH'); assert (pos() == p1).all()
    n = e.info['undo']; assert W.native_sculpt_morph == 0
    for v in (10, 60, 50): W.native_sculpt_morph = v
    assert W.native_sculpt_morph == 50 and e.info['undo'] == n + 1; close(pos(), (p0 + p1) / 2, 1e-6)
    stroke(dy=90); assert W.native_sculpt_morph == 0; op('undo'); op('undo'); assert (pos() == p1).all()
    k = len(bpy.data.objects); op('morph', op='DIFF'); assert len(bpy.data.objects) == k + 1
    x = next(q for q in bpy.data.objects if o != q); valid(x.data); assert not x.visible_get() and len(x.data.polygons) > 10
    assert cur() and o == cur().obj; shot('morph_panel')
    S().end(); activate(o); op('start'); assert cur().morph_here(); op('morph', op='SWITCH'); close(pos(), p0, 4e-6)
    op('morph', op='DELETE'); assert cur().eng.info['morph_level'] == -1; redraw()


def test_morph_in_shelf():
    """Morph is an asset like Blender's brushes: in the shelf, with a picture, and chosen by clicking it."""
    fresh(12, 2); ui = UI(); v = view3d(); L = bpy.context.preferences.filepaths.asset_libraries; B = mod('brush')
    assert [l.name for l in L].count('NativeSculpt') == 1 and B.library().name == 'NativeSculpt'
    st().brush = 'MORPH'; b = st().B; assert b.name == 'Morph' and b.preview and b.preview.image_size[0] and b.asset_data.catalog_id == '650ad315-0880-451e-8f49-7339af60808a', b
    r = bpy.context.tool_settings.sculpt.brush_asset_reference; assert r.asset_library_type == 'CUSTOM' and r.asset_library_identifier == 'NativeSculpt'
    v['space_data'].show_region_asset_shelf = True
    for _ in range(100): redraw(); yield
    shot('morph_shelf'); st().brush = 'DRAW'; assert st().B.name == 'Draw'
    r = next(r for r in v['area'].regions if r.type == 'ASSET_SHELF')
    with bpy.context.temp_override(window=v['window'], area=v['area'], region=r): bpy.context.asset_shelf.search_filter = 'Morph'
    for _ in range(20): redraw(); yield
    ui.x, ui.y = r.x + 38, r.y + r.height // 2; ui.ev('MOUSEMOVE', 'NOTHING'); yield; shot('morph_search'); ui.key('LEFTMOUSE')
    for _ in range(5): yield
    assert st().B.name == 'Morph', 'clicked in the shelf'
    with bpy.context.temp_override(window=v['window'], area=v['area'], region=r): bpy.context.asset_shelf.search_filter = ''
    op('morph', op='STORE'); p0 = pos(); st().brush = 'DRAW'; stroke(); p1 = pos(); assert (p1 != p0).any(); st().brush = 'MORPH'; yield from uncover()
    st().strength = 1; st().size = 200; yield from ui.drag([center()] * 2); assert np.abs(pos() - p0).sum() < np.abs(p1 - p0).sum()
    bpy.ops.wm.save_as_mainfile(filepath=BLEND); reopen()
    for _ in range(200):
        b = st().B
        if b and b.name == 'Morph': break
        yield
    assert b and b.name == 'Morph', 'the brush is still chosen in a saved file'


def test_subdivision_panel():
    o = fresh(12, 0); W = bpy.context.window_manager; st().divide_smooth = False; op('divide'); st().divide_smooth = True; op('divide'); op('divide')
    assert W.native_sculpt_level == 4; W.native_sculpt_level = 2; redraw(); assert cur().eng.info['level'] == 1
    W.native_sculpt_level = 9; assert W.native_sculpt_level == 4; top = pos(); W.native_sculpt_level = 1; low = pos(); op('cage'); assert (pos() != low).any(); redraw()
    W.native_sculpt_level = 4; close(pos(), top, 6e-6); assert not bpy.ops.native_sculpt.cage.poll(); shot('levels_panel')


def textured(n=6):
    clear(); o = cube_sphere(n); me = mesh(o); uv = me.uv_layers.new(name='UVMap'); r = np.random.default_rng(3)
    uv.uv.foreach_set('vector', r.random(len(me.loops) * 2).astype(np.float32))
    for i in range(2): me.materials.append(bpy.data.materials.new(f'M{i}'))
    me.polygons.foreach_set('material_index', (np.arange(len(me.polygons)) % 2).astype(np.int32))
    g = o.vertex_groups.new(name='G'); g.add(list(range(0, len(me.vertices), 2)), .5, 'REPLACE'); return o


def uvs(me): a = np.empty(len(me.loops) * 2, np.float32); me.uv_layers[0].uv.foreach_get('vector', a); return a
def weight(me, group, v): t = bpy.data.objects.new('T', me); w = t.vertex_groups[group].weight(v); bpy.data.objects.remove(t); return w
def mats(me): a = np.empty(len(me.polygons), np.int32); me.polygons.foreach_get('material_index', a); return a


def test_delete_lower_keeps_mesh_data():
    o = fresh(obj=textured, levels=3); orig = len(mesh(o).vertices); cur().eng.set_level(2); stroke(); cur().flush(); u, m = uvs(mesh(o)), mats(mesh(o))
    cur().eng.set_level(3); stroke(dy=40); top = pos(); cur().eng.set_level(2); op('delete_lower'); i = cur().eng.info; assert i['levels'] == 2 and i['level'] == 0
    cur().flush(); valid(mesh(o)); assert (uvs(mesh(o)) == u).all() and (mats(mesh(o)) == m).all() and mesh(o).native_sculpt.level == 0; close(coords(o), pos(), 0)
    op('level', delta=1); redraw(); close(pos(), top, 6e-6); cur().flush(); valid(mesh(o)); assert len(mesh(o).materials) == 2 and mesh(o).uv_layers
    bpy.ops.wm.save_as_mainfile(filepath=BLEND); op('undo'); cur().flush(); valid(mesh(o)); assert cur().eng.info['levels'] == 4
    cur().eng.set_level(0); cur().flush(); assert len(mesh(o).vertices) < orig or orig == len(mesh(o).vertices); assert weight(mesh(o), 0, 0) == .5 and len(mesh(o).polygons) == 216
    op('redo'); redraw(); cur().flush(); close(coords(o), cur().eng.positions()[:] if cur().eng.info['level'] else pos(), 0); valid(mesh(o))
    reopen(); yield; o = bpy.data.objects['Sphere']; close(coords(o), top, 6e-6); activate(o)
    op('start'); assert cur().eng.info['levels'] == 2; op('level', delta=-1); S().end(); assert (uvs(mesh(o)) == u).all(); valid(mesh(o))


def test_reconstruct_keeps_mesh_data():
    def flat():
        o = textured(); op('start'); op('divide'); op('divide'); S().end(); d = mesh(o).native_sculpt; d.blob = d.base = None; d.level = 0
        g = o.vertex_groups.new(name='W'); g.add(list(range(len(mesh(o).vertices))), .25, 'REPLACE'); return o
    o = fresh(obj=flat, levels=0); want = coords(o); n = len(want); u = uvs(mesh(o))
    op('reconstruct'); op('reconstruct'); assert cur().eng.info['levels'] == 3
    try: r = op('reconstruct')
    except RuntimeError: r = {'CANCELLED'}
    assert r == {'CANCELLED'} or cur().eng.info['levels'] == 4
    while cur().eng.info['levels'] > 3: op('undo')
    stroke(); full = pos(); cur().flush(); valid(mesh(o)); assert len(mesh(o).vertices) == n and len(mesh(o).materials) == 2; close(coords(o), full, 0)
    cur().eng.set_level(0); S().end(); me = mesh(o); valid(me); assert len(me.polygons) == 216 and o.vertex_groups['W'].weight(5) == .25
    assert np.isin(np.round(uvs(me), 5), np.round(u, 5)).all() and np.bincount(mats(me)).tolist() == [108, 108]
    op('start'); cur().eng.set_level(2); close(pos(), full, 6e-6); S().end(); valid(mesh(o))
    # Undoing it all gives back the flat mesh with its own data.
    o = fresh(obj=flat, levels=0); u = uvs(mesh(o)); want = coords(o); op('reconstruct'); stroke(); cur().flush(); op('undo'); op('undo'); assert cur().eng.info['levels'] == 1
    S().end(); valid(mesh(o)); close(coords(o), want, 0); assert (uvs(mesh(o)) == u).all() and o.vertex_groups['W'].weight(5) == .25


def test_blender_undo_across_reconstruct():
    def flat():
        clear(); o = cube_sphere(6); op('start'); op('divide'); S().end(); d = mesh(o).native_sculpt; d.blob = d.base = None; d.level = 0; return o
    o = fresh(obj=flat, levels=0); bpy.ops.ed.undo_push(message='a'); op('reconstruct'); stroke(); cur().flush(); bpy.ops.ed.undo_push(message='b'); want = pos()
    bpy.ops.ed.undo(); yield; close(pos(), want); cur().flush(); o = Ref(cur().obj); valid(mesh(o)); close(coords(o), want, 0)
    op('level', delta=-1); op('delete_higher'); cur().flush(); valid(mesh(o)); S().end(); assert len(mesh(o).polygons) == 216


def test_blender_level_limit():
    o = fresh(obj=textured, levels=3); o.native_sculpt_write_level = 2; stroke('CLAY'); full = pos(); n = cur().eng.info['undo']; cur().flush()
    assert cur().eng.info['level'] == 3 and (pos() == full).all() and cur().eng.info['undo'] == n
    valid(mesh(o)); assert len(mesh(o).polygons) == 216 * 4 and len(mesh(o).materials) == 2 and np.bincount(mats(mesh(o))).tolist() == [432, 432]
    v = cur().eng.info['version']; assert not cur().flush() and cur().eng.info['version'] == v  # nothing left to write
    W = bpy.context.window_manager; op('morph', op='STORE'); stroke(dy=60); W.native_sculpt_morph = 40; cur().flush(); assert W.native_sculpt_morph == 40
    W.native_sculpt_morph = 0; op('undo'); full = pos()
    bpy.ops.wm.save_as_mainfile(filepath=BLEND); reopen(); yield
    o = bpy.data.objects['Sphere']; activate(o); assert len(mesh(o).polygons) == 216 * 4
    # The sculpt opens on its own level; a move of the written mesh carries the detail along.
    op('start'); assert cur().eng.info['level'] == 3; close(pos(), full, 6e-6); S().end()
    for x in mesh(o).vertices: x.co.z += .5
    mesh(o).update(); op('start'); assert not cur().note and cur().eng.info['level'] == 3; d = pos() - full; assert abs(d[:, 2] - .5).max() < 2e-3 and abs(d[:, :2]).max() < 2e-3
    # Levels are renumbered: level 2 becomes level 1 when level 1 goes, and back.
    op('level', delta=-1); op('level', delta=-1); op('delete_lower'); assert o.native_sculpt_write_level == 1; op('level', delta=1); cur().flush(); valid(mesh(o))
    assert len(mesh(o).polygons) == 216 * 4 and cur().eng.info['level'] == 1; op('level', delta=-1); op('reconstruct'); assert o.native_sculpt_write_level == 2
    o.native_sculpt_write_level = 0; cur().eng.set_level(3); S().end(); assert len(mesh(o).polygons) == 216 * 64; valid(mesh(o))
    # Limit 1 writes the original mesh.
    yield from brushes_loaded(); o = fresh(12, 2); n = len(mesh(o).vertices); o.native_sculpt_write_level = 1; stroke(); S().end(); assert mesh(o).native_sculpt.level == 0 and len(mesh(o).polygons) == 864; valid(mesh(o))


def test_engine_drawing_matches_python_drawing():
    def image():
        redraw(2); p = shot('draw_cmp'); i = bpy.data.images.load(p, check_existing=False); a = np.empty(len(i.pixels), np.float32); i.pixels.foreach_get(a); bpy.data.images.remove(i); return a
    fresh(24, 4); stroke('CLAY'); stroke('MASK', dy=70); r = cur().renderer
    if not r.native: return
    for dist in (1.6, 4, 14):  # near, whole object, coarse index buffers
        front_view(dist); redraw(); a = image(); assert r.native; r.native = False; redraw(); b = image(); r.native = True
        assert a.std() > .01 and np.abs(a - b).max() < .02, (dist, np.argwhere(np.abs(a - b).reshape(-1, 1920, 4).max(2) > .02)[[0, -1]].tolist(), int((np.abs(a - b) > .02).sum()))
        yield
    # Undo, level changes and new levels all reach the buffers.
    for f in (lambda: op('undo'), lambda: op('level', delta=-1), lambda: op('delete_higher'), lambda: op('divide'), lambda: stroke()):
        f(); front_view(2.6); redraw(); a = image(); r.native = False; r.levels = {}; b = image(); r.native = True; assert np.abs(a - b).max() < .02
        yield


def test_draws_in_every_shading_and_ortho():
    fresh(12, 3); stroke(); v = view3d()
    bpy.context.scene.render.engine = 'BLENDER_EEVEE'  # Workbench, left by another test, has no MATERIAL
    for sh in ('WIREFRAME', 'SOLID', 'MATERIAL', 'SOLID'): v['space_data'].shading.type = sh; redraw(3); yield
    front_view(ortho=True); yield from UI().drag(line(dy=40)); redraw(); assert cur().eng.info['undo'] == 5; shot('ortho')


def test_wireframe():
    """Blender's own wireframe overlay, drawn with as many lines as the screen has room for."""
    fresh(12, 5); stroke('CLAY'); r = cur().renderer; O = view3d()['space_data'].overlay; ui = UI(); ui.move(20, 20); yield; reg = view3d()['region']
    def middle(n): a = pixels(n); x, y = int(reg.x + reg.width / 2), int(reg.y + reg.height / 2); return a[y - 200:y + 200, x - 200:x + 200]
    try:
        for native in ((True, False) if r.native else (False,)):
            for ortho in (False, True):
                r.native = native; counts = []
                for dist in (40, 8, 2.6, 1.3, 1.1):
                    O.show_wireframes = False; front_view(dist, ortho=ortho); assert r.lines == 0; plain = middle('wire_off'); O.show_wireframes = True; O.wireframe_opacity = 1; redraw(); counts.append(r.lines)
                    a = middle(f'wire_{"native" if native else "python"}_{"ortho" if ortho else "persp"}_{dist}')
                    if dist < 8: d = (np.abs(a - plain).max(2) > .1).mean(); assert .015 < d < .7, (native, ortho, dist, d)
                assert max(counts) < 700000 and counts[2] > 1000, counts; print('  lines', native, ortho, counts); yield
            front_view(2.6); redraw(); n = r.lines; O.wireframe_opacity = 0; redraw(); assert r.lines == 0; O.wireframe_opacity = 1
            O.show_overlays = False; redraw(); assert r.lines == 0; O.show_overlays = True; O.show_wireframes = False; cur().obj.show_wire = True; redraw(); assert r.lines == n; cur().obj.show_wire = False
            O.show_wireframes = True; op('level', delta=-1); redraw(); assert r.lines > 0; op('level', delta=1); stroke('CLAY', dy=40); assert r.lines > 0; assert r.native == native
            cur().eng.hide_click(*center()); redraw(); cur().eng.show_all(); redraw(); yield
    finally: O.show_wireframes = False; O.show_overlays = True; O.wireframe_opacity = 1


# ---------------------------------------------------------------- hiding and cutting

HELD = dict(ctrl=True, shift=True)
def box(w, h, dx=0, dy=0): x, y = center(); x += dx; y += dy; return [(x - w, y - h), (x - w / 2, y), (x + w, y + h)]


def closed(me):
    e = np.zeros(len(me.edges), int); a = np.empty(len(me.loops), np.int32); me.loops.foreach_get('edge_index', a); np.add.at(e, a, 1); return (e == 2).all()


def test_hide_gestures():
    fresh(12, 3); front_view(5); ui = UI(); e = cur().eng; n = e.info['faces']; st().cut_tool = 'SELECT_RECT'; p = pos(); far = [(40, 40), (60, 60), (90, 90)]
    yield from ui.drag(box(60, 60), **HELD); k = e.info['hidden']; assert 0 < k < n and not cur().stroking and (pos() == p).all(), k; shot('hide_rect')
    yield from ui.drag(far, **HELD); assert e.info['hidden'] == n - k, 'drag on empty space inverts'
    yield from ui.drag([(40, 40), (41, 40)], **HELD); assert e.info['hidden'] == 0, 'click on empty space shows all'
    yield from ui.drag(box(60, 60), alt=True, **HELD); a = e.info['hidden']; assert 0 < a < n - k + 1, 'alt hides'; shot('hide_alt')
    ui.key('Z', ctrl=True); yield; yield; assert e.info['hidden'] == 0
    st().cut_tool = 'SELECT_LASSO'; x, y = center(); yield from ui.drag([(x + 70 * np.cos(t), y + 70 * np.sin(t)) for t in np.linspace(0, 6, 25)], **HELD); assert 0 < e.info['hidden'] < n; shot('hide_lasso')
    ui.key('I', **HELD); yield; yield; ui.key('A', **HELD); yield; yield; assert e.info['hidden'] == 0
    # Esc, and Space to move the shape.
    ui.move(x - 50, y - 50, **HELD); yield; ui.ev('LEFTMOUSE', 'PRESS', **HELD); yield; ui.move(x, y, **HELD); yield; shot('gesture'); ui.key('ESC'); yield; ui.ev('LEFTMOUSE', 'RELEASE'); yield
    assert e.info['hidden'] == 0 and not cur().stroking and not cur().gesture
    # Everything drawn the same way by both paths, also partly hidden chunks.
    st().cut_tool = 'SELECT_RECT'; yield from ui.drag(box(80, 50), **HELD); r = cur().renderer
    if r.native:
        def image(): q = shot('hide_cmp'); i = bpy.data.images.load(q, check_existing=False); a = np.empty(len(i.pixels), np.float32); i.pixels.foreach_get(a); bpy.data.images.remove(i); return a
        a = image(); r.native = False; b = image(); r.native = True; assert np.abs(a - b).max() < .02; e.show_all(); c = image(); assert np.abs(a - c).max() > .1
    S().end(); assert len(bpy.context.active_object.data.polygons) == n


def test_trim_gestures():
    o = fresh(12, 3); ui = UI(); e = cur().eng; n = e.info['faces']; st().cut_tool = 'TRIM_LINE'; x, y = center(); line_ = [(x - 200, y), (x, y + 5), (x + 200, y + 10)]
    yield from ui.drag(line_, **HELD); assert e.info['faces'] == n and e.info['levels'] == 4 and not cur().stroking, 'refused with levels'
    op('single_level'); assert e.info['levels'] == 1; ui.move(*line_[0], **HELD); yield; ui.ev('LEFTMOUSE', 'PRESS', **HELD); yield; ui.move(*line_[2], **HELD); yield; shot('trim_line'); ui.ev('LEFTMOUSE', 'RELEASE', **HELD); yield
    z = pos()[:, 2]; assert e.info['faces'] != n and z.min() > -.2 and z.max() > .9, (z.min(), z.max()); shot('trimmed'); cur().flush(); valid(mesh(o)); assert closed(mesh(o)); close(coords(o), pos(), 0)
    stroke('CLAY', dy=60); op('undo'); ui.key('Z', ctrl=True); yield; yield; assert e.info['faces'] == n; yield from ui.drag(line_, alt=True, **HELD); z = pos()[:, 2]; assert z.max() < .2 and z.min() < -.9
    op('undo'); st().cut_tool = 'TRIM_RECT'; yield from ui.drag(box(70, 50), **HELD); assert np.abs(pos()[:, [0, 2]]).max() < .7; cur().flush(); valid(mesh(o)); assert closed(mesh(o))
    op('divide'); stroke('CLAY', size=30); S().end(); valid(mesh(o)); assert closed(mesh(o)); op('start'); assert cur().eng.info['levels'] == 2
    fresh(12, 2); op('single_level'); e = cur().eng; st().cut_tool = 'SLICE_LINE'; yield from ui.drag(line_, **HELD); m = e.info['faces']; assert e.info['hidden'] == 0
    yield from ui.drag([(x, y + 60), (x, y + 60)], **HELD); assert 0 < e.info['hidden'] < m, 'a click isolates one part'; shot('sliced')
    op('hide', op='DELETE'); cur().flush(); valid(mesh(cur().obj)); assert closed(mesh(cur().obj)) and pos()[:, 2].min() > -.2
    bpy.ops.wm.save_as_mainfile(filepath=BLEND); op('undo'); op('undo'); op('undo'); cur().flush(); valid(mesh(cur().obj)); assert e.info['levels'] == 1
    reopen(); yield; o = bpy.data.objects['Sphere']; assert closed(mesh(o)); activate(o); op('start'); assert len(pos()) == len(mesh(o).vertices)


def test_cut_keeps_mesh_data():
    def smooth_uv():
        o = textured(); a = np.empty(len(mesh(o).loops), np.int32); mesh(o).loops.foreach_get('vertex_index', a); mesh(o).uv_layers[0].uv.foreach_set('vector', (coords(o)[a][:, [0, 2]] * .4 + .5).ravel()); return o
    o = fresh(obj=smooth_uv, levels=2); op('single_level'); cur().flush(); ui = UI(); x, y = center(); st().cut_tool = 'TRIM_LINE'
    yield from ui.drag([(x - 200, y), (x, y), (x + 200, y + 10)], **HELD); yield from ui.drag([(x + 20, y + 200), (x + 20, y), (x + 20, y - 200)], alt=True, **HELD); cur().flush(); me = mesh(o); valid(me)
    assert closed(me) and len(me.materials) == 2 and me.uv_layers and set(np.unique(mats(me))) == {0, 1}
    a = np.empty(len(me.loops), np.int32); me.loops.foreach_get('vertex_index', a); u = uvs(me).reshape(-1, 2); has = (u != 0).any(1)  # caps have none
    d = np.abs(u - (coords(o)[a][:, [0, 2]] * .4 + .5)).max(1)[has]; assert has.mean() > .3 and d.max() < .05, (has.mean(), d.max())
    op('undo'); op('undo'); cur().flush(); valid(mesh(o)); assert (mats(mesh(o)) >= 0).all() and mesh(o).uv_layers; op('redo'); cur().flush(); valid(mesh(o)); assert closed(mesh(o)) and len(mesh(o).materials) == 2
    # Without anything to carry over, the materials still stay.
    o = fresh(12, 1); o.data.materials.append(bpy.data.materials.new('One')); cur().flush(force=True); op('single_level'); yield from ui.drag([(x - 200, y), (x, y), (x + 200, y + 10)], **HELD); S().end(); valid(mesh(o)); assert closed(mesh(o)) and len(mesh(o).materials) == 1


# ---------------------------------------------------------------- 0.6: BBrush controls, mask shapes, polygroups

def pixels(name):
    q = shot(name); i = bpy.data.images.load(q, check_existing=False); a = np.empty(len(i.pixels), np.float32); i.pixels.foreach_get(a)
    w, h = i.size; bpy.data.images.remove(i); return a.reshape(h, w, 4)[..., :3]


def test_remesh_in_place_is_drawn():
    """After a remesh of only a part the view shows the same as with new buffers, also after undo and redo."""
    o = fresh(24, 1); e = cur().eng; assert e.remesh(220) == 1; front_view(); redraw(4); w, h = sculpt_view(e, o)
    def same(name):
        redraw(3); shot(name); a = pixels(name); mod('engine').lib().ns_gl_free(); cur().renderer.levels.clear(); redraw(3); shot(name); b = pixels(name); d = np.abs(a - b).max(-1); assert (d > .02).mean() < 2e-5, (name, (d > .02).sum(), d.max())
        return b
    first = same('local_0'); start = e.info['undo']
    for k, (brush, size) in enumerate((('DRAW', 60), ('HOOK', 40), ('CLAY', 90), ('MOVE', 120))):
        e.stroke_begin(brush, size=size, strength=1, invert=k == 0)
        for i in range(16): e.stroke_sample(w / 2 - 120 + 70 * k + 6 * i, h / 2 - 60 + 5 * i)
        e.stroke_end(); redraw(); assert e.remesh(220) == 2; e.check(); last = same(f'local_{k + 1}')
    assert np.abs(first - last).max() > .1
    while e.info['undo'] > start: assert e.undo()
    assert np.abs(same('local_undo') - first).max() < .02
    while e.redo(): pass
    assert np.abs(same('local_redo') - last).max() < .02; cur().touched('x'); cur().flush(); valid(mesh(o)); assert closed(mesh(o)); yield


def test_carve():
    """The checkbox, with real strokes: a hole on a DynaMesh, drawn right, one undo step, and stored. Otherwise the stroke stops."""
    def slab():
        o = cube_sphere(24); p = coords(o); mesh(o).vertices.foreach_set('co', (p * [1, .15, 1]).ravel().astype(np.float32)); return o
    def dig(ui, n=30): x, y = center(); yield from ui.drag([(x + 25 * np.sin(i * 2.4), y + 25 * np.cos(i * 2.4)) for i in range(n)], alt=True)
    def euler(me): return len(me.vertices) - len(me.edges) + len(me.polygons)
    o = fresh(24, 0, slab); ui = UI(); front_view(); yield; st().carve = True; st().size = 80; yield
    p = pos().copy(); yield from dig(ui); assert len(pos()) == len(p) and pos()[:, 1].max() < .152, 'held back'; op('undo'); assert np.abs(pos() - p).max() < 1e-6 and st().carve, 'the setting stays'
    st().remesh_res = 150; op('remesh'); n = cur().eng.info['undo']; yield from dig(ui); i = cur().eng.info; assert i['undo'] == n + 1, (i['undo'], n); redraw(3); shot('carve'); a = pixels('carve'); mod('engine').lib().ns_gl_free(); cur().renderer.levels.clear(); redraw(3); b = pixels('carve_new'); assert (np.abs(a - b).max(-1) > .02).mean() < 2e-5
    cur().touched('x'); cur().flush(); valid(mesh(o)); assert closed(mesh(o)) and euler(mesh(o)) == 0; op('undo'); cur().flush(); assert euler(mesh(o)) == 2; op('redo'); S().end(); assert euler(mesh(o)) == 0
    # Colors are carried over: the hole comes when the button is released.
    def colored(): o = slab(); me = mesh(o); c = me.color_attributes.new('Col', 'FLOAT_COLOR', 'POINT'); k = np.ones((len(me.vertices), 4), np.float32); k[:, 0] = coords(o)[:, 0] > 0; c.data.foreach_set('color', k.ravel()); return o
    o = fresh(24, 0, colored); front_view(); st().carve = True; st().size = 80; st().remesh_res = 100; op('remesh'); yield; n = cur().eng.info['undo']; yield from dig(ui); assert cur().eng.info['undo'] == n + 1; S().end(); me = mesh(o); valid(me); assert euler(me) == 0
    k = np.empty(len(me.vertices) * 4, np.float32); me.color_attributes['Col'].data.foreach_get('color', k); x = coords(o)[:, 0]; assert ((k[::4] > .5) == (x > 0))[np.abs(x) > .1].all()
    # Straight through: gone from the view while the button is down, and then for good.
    o = fresh(24, 0, slab); front_view(); st().carve = True; st().carve_mode = 'CUT'; st().size = 80; st().remesh_res = 150; x, y = center(); path = [(x - 100 + 10 * i, y + 30 * np.sin(i * .5)) for i in range(20)]
    ui.move(*path[0]); yield; ui.ev('LEFTMOUSE', 'PRESS', alt=True); yield
    for q in path[1:]: ui.move(*q, alt=True); yield
    ui.ev('LEFTMOUSE', 'RELEASE', alt=True); yield; assert cur().eng.carved() == 'HELD' and cur().eng.info['undo'] == 0; op('remesh'); redraw(2); n = cur().eng.info['faces']
    ui.move(*path[0]); yield; ui.ev('LEFTMOUSE', 'PRESS', alt=True); yield
    for q in path[1:]: ui.move(*q, alt=True); yield
    assert cur().stroking and cur().eng.info['faces'] == n and len(cur().eng.swath()); a = pixels('carve_cut'); ui.ev('LEFTMOUSE', 'RELEASE', alt=True); yield; yield; assert cur().eng.info['faces'] != n; b = pixels('carve_cut_done'); d = np.abs(a - b).max(-1); assert (d > .1).mean() < 3e-3, "only the rim"
    op('undo'); assert st().carve_mode == 'CUT' and cur().eng.info['faces'] == n; op('redo'); S().end(); valid(mesh(o)); assert closed(mesh(o)) and euler(mesh(o)) == 0
    # It cuts from beside the sculpt too, where only the edge of the brush gets to it. Dig and strokes that raise do not start there.
    fresh(24, 0, slab); front_view(); st().carve = True; st().carve_mode = 'CUT'; st().size = 80; st().remesh_res = 150; op('remesh'); redraw(2); e = cur().eng; sculpt_view(e, cur().obj); x, y = center(); right = x
    while e.raycast(right, y) is not None: right += 2
    beside = [(right + 40, y - 40 + 10 * i) for i in range(9)]; assert all(e.raycast(*q) is None for q in beside); n = e.info['undo']; old = pos().copy()
    st().carve_mode = 'DIG'; yield from ui.drag(beside, alt=True); front_view(); yield; assert e.info['undo'] == n
    st().carve_mode = 'CUT'; yield from ui.drag(beside); front_view(); yield; assert e.info['undo'] == n, 'without Alt it raises'
    yield from ui.drag(beside, alt=True); yield; assert e.info['undo'] == n + 1 and pos()[:, 0].max() < old[:, 0].max() - .01; op('undo'); assert np.abs(pos() - old).max() < 1e-6
    B = mod('brush'); o = B.owner(bpy.context, B.active(bpy.context), 'use_unified_size'); was = o.use_locked_size, o.unprojected_size  # a size in scene units, before anything was hit
    try:
        cur().last_hit = None; one = e.radius_at(np.zeros(3, np.float32), 1.0); o.use_locked_size = 'SCENE'; o.unprojected_size = 160 * one
        yield from ui.drag(beside, alt=True); yield; assert e.info['undo'] == n + 1; op('undo')
    finally: o.use_locked_size, o.unprojected_size = was
    yield from ui.drag([(right + 200, y), (right + 210, y)], alt=True); yield; assert e.info['undo'] == n, 'nothing under it'
    yield from ui.drag([(right + 200, y), (x, y)], alt=True); yield; assert e.info['undo'] == n + 1, 'into the sculpt'
    fresh(24, 0, slab); st().carve = False; st().carve_mode = 'DIG'; yield


def test_remesh():
    o = fresh(12, 2); ui = UI(); st().remesh_res = 90; st().remesh_drag = False; me = mesh(o); e = cur().eng
    front_view(6); redraw(); miss = [(12, 12), (30, 30), (60, 50)]
    yield from ui.drag(miss, ctrl=True); assert e.info['levels'] == 3, 'off: only the mask is cleared'
    assert op('remesh') == {'FINISHED'} and st().remesh_drag and e.info['levels'] == 1; n = e.info['undo']; assert op('remesh') == {'CANCELLED'} and e.info['undo'] == n
    front_view(); stroke('HOOK', size=70, strength=1); front_view(6); redraw(); a = e.info['stack']; sculpt_view(e, o); e.mask_shape([(0, 0), (2000, 0), (2000, 2000), (0, 2000)]); assert e.has_mask()
    yield from ui.drag(miss, ctrl=True); assert not e.has_mask() and e.info['stack'] == a, 'the first drag clears the mask'
    yield from ui.drag(miss, ctrl=True); assert e.info['stack'] != a; shot('remesh'); cur().flush(); valid(mesh(o)); assert closed(mesh(o)) and len(mesh(o).vertices) == e.info['verts']; close(coords(o), pos(), 0)
    ui.key('Z', ctrl=True); yield; yield; assert e.info['stack'] == a; ui.key('Z', ctrl=True, shift=True); yield; yield; assert e.info['stack'] != a
    op('divide'); stroke('CLAY'); yield from ui.drag(miss, ctrl=True); assert e.info['levels'] == 2, 'dividing ends it'; p = pos(); S().end(); assert closed(mesh(o)); op('start'); close(pos(), p); assert cur().eng.info['levels'] == 2


def test_remesh_history():
    """Blur only smooths what was sculpted last, unless History is 0."""
    fresh(12, 0); st().remesh_res = 90; st().remesh_history = 10; st().remesh_blur = 0; e = cur().eng; op('remesh'); st().remesh_blur = 50
    try:
        old = {tuple(x) for x in pos().tolist()}; assert op('remesh') == {'CANCELLED'}, 'nothing is recent'
        front_view(); stroke('DRAW', size=30, strength=1); n = e.info['undo']; assert op('remesh') == {'FINISHED'}; valid(mesh(bpy.context.object)); assert len(old & {tuple(x) for x in pos().tolist()}) > .7 * len(old)
        st().remesh_history = 0; assert op('remesh') == {'FINISHED'} and len(old & {tuple(x) for x in pos().tolist()}) < .1 * len(old)
    finally: st().remesh_blur = 0; st().remesh_history = 10


def coords_of(me): a = np.empty(len(me.vertices) * 3, np.float32); me.vertices.foreach_get('co', a); return a.reshape(-1, 3)


def test_base_mesh_is_as_blender_makes_it():
    """The base mesh is written straight into Blender's arrays. It has to be the same as one made the slow way."""
    io = mod('meshio'); r = np.random.default_rng(4); assert io.face_starts(bpy.data.meshes.new('none')) is None and io._raw_starts, 'the fast way works in this Blender'
    def mixed(bm): bmesh.ops.create_grid(bm, x_segments=9, y_segments=7, size=1); f = list(bm.faces); bmesh.ops.triangulate(bm, faces=f[:20]); bmesh.ops.dissolve_faces(bm, faces=f[40:42]); bmesh.ops.delete(bm, geom=f[50:53], context='FACES'); [bm.verts.new((3, k, 0)) for k in range(3)]
    def fins(bm): bmesh.ops.create_cube(bm, size=1); bm.edges.ensure_lookup_table(); e = bm.edges[0]; [bm.faces.new((e.verts[0], e.verts[1], bm.verts.new(r.normal(size=3)))) for _ in range(3)]
    def ball(bm): bmesh.ops.create_icosphere(bm, subdivisions=4, radius=1)
    for make in (mixed, fins, ball):
        a = bpy.data.meshes.new('a'); bm = bmesh.new(); make(bm); bm.to_mesh(a); bm.free(); e = io.create_engine(a); b, c = bpy.data.meshes.new('b'), bpy.data.meshes.new('c'); io.write_base_topology(e, b); io.write_positions(e, b)
        cv, off = e.base_topology(); c.from_pydata(coords_of(a).tolist(), [], [cv[off[i]:off[i + 1]].tolist() for i in range(len(off) - 1)])
        faces = lambda m: [tuple(p.vertices) for p in m.polygons]; edges = lambda m: sorted(tuple(sorted(x.vertices)) for x in m.edges)
        assert faces(b) == faces(c) == faces(a) and edges(b) == edges(c) and (coords_of(a) == coords_of(b)).all() and not b.validate(verbose=True), make.__name__
        assert all(set(b.edges[l.edge_index].vertices) == {l.vertex_index, b.loops[p.loop_start + (i + 1) % p.loop_total].vertex_index} for p in b.polygons for i in range(p.loop_total) for l in (b.loops[p.loop_start + i],)); e.free()


def test_timed_write_waits():
    """The regular write to Blender comes when nobody works, or when it is long overdue."""
    fresh(12, 2); stroke(); s = cur(); hands = S().hands_off; every = prefs().write_back_minutes * 60; now = time.monotonic
    def tried(away, late, edited=10): s.last_flush = now() - every - late; s.last_edit = now() - edited; s.moved = 0; s.flushed = -1; n = s.writes; S().hands_off = lambda: away; S().tick(); return s.writes > n
    try: assert not tried(0, 5) and not tried(3, 5) and tried(6, 5) and tried(0, 2 * every + 5) and not tried(6, 5, edited=1) and not tried(6, -5)
    finally: S().hands_off = hands
    assert 0 <= hands() < 1e7


def test_remesh_repairs_and_welds():
    """The ZBrush workflow: put parts next to each other, DynaMesh, and they are one closed skin."""
    def scene():
        bm = bmesh.new()
        for x in (-1.1, 1.1): bmesh.ops.create_uvsphere(bm, u_segments=32, v_segments=16, radius=1, matrix=Matrix.Translation((x, 0, 0)))
        bmesh.ops.split_edges(bm, edges=bm.edges[:]); bmesh.ops.delete(bm, geom=[f for f in bm.faces if f.calc_center_median().z > .9], context='FACES')
        me = bpy.data.meshes.new('Parts'); bm.to_mesh(me); bm.free(); return link(me, 'Parts')
    def parts(o):
        me = o.data; up = list(range(len(me.vertices)))
        def root(i):
            while up[i] != i: up[i] = up[up[i]]; i = up[i]
            return i
        for e in me.edges: up[root(e.vertices[0])] = root(e.vertices[1])
        return len({root(i) for i in up})
    for weld, count in ((False, 2), (True, 1)):
        o = fresh(levels=0, obj=scene); assert not closed(mesh(o)); st().remesh_res = 80; st().remesh_weld = weld; st().remesh_gap = 8
        view3d()['space_data'].show_region_ui = True; redraw(); next(r for r in view3d()['area'].regions if r.type == 'UI').active_panel_category = 'Tool'; redraw()
        assert op('remesh') == {'FINISHED'}; front_view(6); redraw(); shot(f'weld_{count}'); view3d()['space_data'].show_region_ui = False; S().end(); me = mesh(o); valid(me); assert closed(me) and parts(o) == count, parts(o)
    st().remesh_weld = False


def test_remesh_carries_data():
    def obj():
        o = cube_sphere(12); me = mesh(o)
        for name in ('a', 'b'): me.materials.append(bpy.data.materials.new(name))
        x = np.array([p.center.x for p in me.polygons]); me.polygons.foreach_set('material_index', (x > 0).astype(np.int32))
        c = me.color_attributes.new('Col', 'FLOAT_COLOR', 'POINT'); k = np.ones((len(me.vertices), 4), np.float32); k[:, 0] = coords(o)[:, 0] > 0; c.data.foreach_set('color', k.ravel())
        g = o.vertex_groups.new(name='right'); g.add([v.index for v in me.vertices if v.co.x > 0], 1.0, 'REPLACE'); return o
    for levels, blur in ((0, 0), (0, 20), (2, 0), (2, 20)):
        o = fresh(levels=levels, obj=obj); st().remesh_res = 70; st().remesh_blur = blur; st().remesh_polish = blur > 0; op('remesh'); st().remesh_blur = 0; st().remesh_polish = False; S().end(); me = mesh(o); valid(me); assert closed(me) and len(me.materials) == 2
        x = np.array([p.center.x for p in me.polygons]); m = np.array([p.material_index for p in me.polygons]); assert (m[x > .2] == 1).all() and (m[x < -.2] == 0).all()
        if levels: continue
        k = np.empty(len(me.vertices) * 4, np.float32); me.color_attributes['Col'].data.foreach_get('color', k); k = k.reshape(-1, 4)[:, 0]; x = coords(o)[:, 0]; assert k[x > .2].min() > .99 and k[x < -.2].max() < .01
        w = np.array([sum(g.weight for g in v.groups) for v in me.vertices]); assert w[x > .2].min() > .99 and w[x < -.2].max() < .01


def pick(*objs):
    """Select these, the last one active."""
    for x in bpy.context.view_layer.objects: x.select_set(False)
    for x in objs: (x.it if isinstance(x, Ref) else x).select_set(True)
    activate(objs[-1])


def settled(n=4):
    """Let the timer of the add-on run a few times."""
    for _ in range(n): follow_up(); S().tick()


def look():
    front_view(8); v = view3d()['region_data']; v.view_location = (1, 2, 3); v.update(); redraw()


def boolean_scene():
    c = cube_sphere(8, 'Cutter'); c.data.materials.append(bpy.data.materials.new('c')); m = c.modifiers.new('a', 'ARRAY'); m.count = 2; m.use_relative_offset = False; m.use_constant_offset = True; m.constant_offset_displace = (0, 0, 2)
    c.location = (3, 2, 2); c.scale = (.4, .4, .4); c.rotation_euler = (0, 0, 1); o = cube_sphere(12); o.data.materials.append(bpy.data.materials.new('a')); o.location = (1, 2, 3); o.scale = (2, 2, 2); return o


def test_boolean():
    o = fresh(levels=2, obj=boolean_scene); c = Ref(bpy.data.objects['Cutter']); look(); stroke('CLAY'); before = pos(); assert not bpy.ops.native_sculpt.boolean.poll(), 'only in Object Mode'
    S().leave(); assert cur() is None and mod('boolean').is_sculpt(o.it) and not mod('boolean').is_sculpt(c.it); world = lambda: coords(o) * 2 + np.array([1, 2, 3])
    pick(o); assert not bpy.ops.native_sculpt.boolean.poll(); pick(o, c); assert not bpy.ops.native_sculpt.boolean.poll(), 'left to Hard Ops'; o.native_sculpt_boolean_keys = False; pick(c, o); assert not bpy.ops.native_sculpt.boolean.poll(); o.native_sculpt_boolean_keys = True; bpy.ops.ed.undo_push(message='select')
    assert op('boolean', op='UNION') == {'FINISHED'}; s = cur(); assert s and not s.sculpting and s.attached() and o.mode == 'OBJECT' and len(o.data.vertices) == 11; close(pos(), before)
    assert c.display_type == 'WIRE' and c.hide_render and bpy.context.active_object == c.it and not o.select_get(); look(); shot('boolean_pending')
    assert op('boolean', op='SUBTRACT') == {'FINISHED'} and [b.op for b in o.native_sculpt_booleans] == ['SUBTRACT'], 'a cutter alone gets the other operation'; settled(); assert cur() is s
    # Moving the cutter is all Blender's. Both copies of its modifier count.
    c.location = (3, 2, 2.1); bpy.ops.ed.undo_push(message='move'); o.native_sculpt_boolean_res = 90; bpy.ops.ed.undo_push(message='res'); assert op('boolean_apply') == {'FINISHED'} and cur() is None and not len(o.native_sculpt_booleans) and c.hide_get() and c.display_type == 'TEXTURED' and not c.hide_render
    p = world(); assert o.data.native_sculpt.real is None; valid(o.data); assert closed(o.data)
    for z in (2.1, 2.9): assert np.linalg.norm(p - [3, 2, z], axis=1).min() > .37
    op('undo'); assert cur() and not cur().sculpting and len(o.native_sculpt_booleans) == 1 and cur().eng.info['levels'] == 3 and not c.hide_get(); close(pos(), before); settled(); assert cur()
    op('redo'); assert cur() is None; close(world(), p, 0); op('undo'); settled(); op('undo'); op('undo'); assert abs(c.location.z - 2) < 1e-6; op('undo'); assert o.native_sculpt_booleans[0].op == 'UNION'; op('undo'); settled(); assert cur() is None and not len(o.native_sculpt_booleans) and c.display_type == 'TEXTURED' and o.data.native_sculpt.real is None
    op('redo'); settled(); assert cur() and o.native_sculpt_booleans[0].op == 'UNION' and op('boolean_remove', index=0) == {'FINISHED'} and cur() is None and c.display_type == 'TEXTURED' and not c.hide_get()


def test_boolean_apply_again():
    """After the first one, booleans change only what is around the cut, also after the session ended. Undo works when old steps were given up for memory."""
    def scene():
        for i, at in enumerate(((1, 0, 0), (0, 1, 0), (0, 0, 1), (-.95, 0, .3))):
            c = cube_sphere(6, f'Cutter{i}'); c.location = at; c.scale = (.3 * (1 - 2 * (i == 1)), .3, .3)
        return cube_sphere(24)
    o = fresh(levels=2, obj=scene); S().leave(); S().forget(); C = [Ref(bpy.data.objects[f'Cutter{i}']) for i in range(4)]; bpy.ops.ed.undo_push(message='start'); start = coords(o).copy(); E = mod('engine').Engine; ways, real = [], E.boolean; states = []
    def spy(e, *a, **k): r = real(e, *a, **k); ways.append((e.info['undo_memory'], e.info['memory'])); return r
    def cut(*cs, kind='SUBTRACT'): pick(*cs, o); assert op('boolean', op=kind) == {'FINISHED'}; s = cur(); assert op('boolean_apply') == {'FINISHED'} and cur() is None; valid(o.data); assert closed(o.data); states.append(coords(o).copy()); return s
    E.boolean = spy
    try:
        s = cut(C[0]); assert S().asleep == [s] and s.res; k = ways[-1][0]; assert cut(C[1]) is s and ways[-1][0] - k < .3 * ways[-1][1], 'in place'
        old = {x.tobytes() for x in states[0]}; new = np.array([x.tobytes() not in old for x in states[1]]); assert 0 < new.sum() < .2 * len(new) and np.linalg.norm(states[1][new] - [0, 1, 0], axis=1).max() < .4
        assert cut(C[2], C[3]) is s, 'two at once'; p = states[2]; assert all(np.linalg.norm(p - at, axis=1).min() > .28 for at in ((1, 0, 0), (0, 1, 0), (0, 0, 1), (-.95, 0, .3)))
    finally: E.boolean = real
    for want in (states[1], states[0], start): op('undo'); settled(); assert cur() is s; op('undo'); settled(); assert cur() is None and len(o.data.vertices) == len(want); close(coords(o), want, 0)
    for want in states: op('redo'); settled(); op('redo'); settled(); assert cur() is None; close(coords(o), want, 0)
    # Too little memory: first the undo steps of the engine go, then the engine. Blender's own steps still have the mesh.
    keep, free = S().KEEP, S().free_memory; assert s in S().asleep and s.eng.info['undo']
    try:
        S().free_memory = lambda: 0; S().KEEP = s.eng.info['memory'] + 1; S().trim(1); assert s.eng.info['undo'], 'the last one is spared on request'
        S().trim(); assert S().asleep == [s] and not s.eng.info['undo'] and s.forgot; C[0].hide_set(False); bpy.ops.ed.undo_push(message='show'); assert cut(C[0], kind='UNION') is s, 'still has the lattice'
        for want in (states[2], states[1]): op('undo'); settled(); op('undo'); settled(); assert len(mesh(o).vertices) == len(want); close(coords(type('M', (), {'data': mesh(o)})), want, 0)
        op('redo'); settled(); op('redo'); settled(); close(coords(type('M', (), {'data': mesh(o)})), states[2], 0)
        S().KEEP = 0; S().trim(); assert not S().asleep
    finally: S().KEEP, S().free_memory = keep, free


def test_boolean_exact():
    """The surface of the cutter goes into the sculpt point by point, the rest of the sculpt stays, and the seam is sharp."""
    def scene():
        c = cube_sphere(40, 'Face'); c.scale = (.5, .5, .5); c.location = (.1, .2, 1); n = len(c.data.vertices) * 3; p = np.empty(n, np.float32); c.data.vertices.foreach_get('co', p); p = p.reshape(-1, 3); c.data.vertices.foreach_set('co', (p * (1 + .05 * np.sin(p[:, :1] * 20) * np.cos(p[:, 1:2] * 17))).ravel())
        bpy.ops.mesh.primitive_cube_add(size=1, location=(-1, -1, 0)); k = bpy.context.active_object; k.name = 'Flush'  # reaches from z -.5 to .5
        bpy.ops.mesh.primitive_cube_add(size=2); o = bpy.context.active_object; o.name = 'Block'; o.data.attributes.new('keep', 'FLOAT', 'POINT').data[0].value = 7; return o
    vol = lambda m: (lambda bm: (bm.from_mesh(m), bm.calc_volume(signed=True), bm.free())[1])(bmesh.new())
    o = fresh(levels=0, obj=scene); S().leave(); face, flush = Ref(bpy.data.objects['Face']), Ref(bpy.data.objects['Flush']); o.native_sculpt_boolean_method = 'EXACT'; bpy.ops.ed.undo_push(message='start'); uv0 = {tuple(np.round(o.data.vertices[l.vertex_index].co, 4)): None for l in o.data.loops}; before = coords(o).copy()
    pts = coords(face) * .5 + np.array([.1, .2, 1]); inside = pts[pts[:, 2] < .999]
    pick(face, o); assert op('boolean', op='SUBTRACT') == {'FINISHED'}; look(); settled(); assert cur().renderer.preview; assert op('boolean_apply') == {'FINISHED'} and cur() is None; valid(o.data); assert closed(o.data); p = coords(o)
    near = lambda q, p: np.array([np.abs(p - x).max(1).min() for x in q]); assert near(inside[::7], p).max() < 1e-6, 'all points of the face are there'; assert near(before, p).max() == 0, 'and the corners of the block'
    seam = np.empty(len(o.data.edges), bool); o.data.attributes['sharp_edge'].data.foreach_get('value', seam); e = np.empty(len(seam) * 2, np.int32); o.data.edges.foreach_get('vertices', e); q = p[e.reshape(-1, 2)[seam]].reshape(-1, 3); rim = np.abs(q[:, 2] - 1) < 1e-6; assert rim.sum() > 100
    assert o.data.uv_layers and o.data.attributes['keep'].data[0].value is not None; uv = np.empty(len(o.data.loops) * 2, np.float32); o.data.uv_layers.active.uv.foreach_get('vector', uv); uv = uv.reshape(-1, 2)
    top = [t for t in o.data.polygons if all(abs(o.data.vertices[v].co.z - 1) < 1e-6 for v in t.vertices)]; a = lambda t, x: abs(np.cross(x[t.loop_indices[1]] - x[t.loop_indices[0]], x[t.loop_indices[2]] - x[t.loop_indices[0]])) / 2; got = sum(a(t, np.c_[uv, uv[:, :1] * 0]) for t in top); assert abs(got[2] - .0625 * sum(t.area for t in top) / 4) < 1e-4, 'UVs are carried over to split faces'
    states = [vol(o.data)]; assert states[0] < 8
    # Again, and flush with nothing in between: a cube that shares no face, then exactly on the sides of the block.
    pick(flush, o); op('boolean', op='SUBTRACT'); op('boolean_apply'); assert abs(states[0] - vol(o.data) - .25) < 1e-5; assert closed(o.data); states.append(vol(o.data))
    for want in (states[0], 8): op('undo'); settled(); op('undo'); settled(); assert cur() is None and abs(vol(o.data) - want) < 1e-5
    for want in states: op('redo'); settled(); op('redo'); settled(); assert abs(vol(o.data) - want) < 1e-5
    # Slash and inset, and both cutters at once.
    for k in (face, flush): k.hide_set(False)
    for _ in range(4): op('undo'); settled()
    assert abs(vol(o.data) - 8) < 1e-5; names = set(bpy.data.objects.keys()); pick(flush, o); op('boolean', op='SLICE'); op('boolean_apply'); new = bpy.data.objects[(set(bpy.data.objects.keys()) - names).pop()]; assert abs(vol(o.data) - 7.75) < 1e-5 and abs(vol(new.data) - .25) < 1e-5 and closed(new.data)
    op('undo'); settled(); op('undo'); settled(); pick(flush, o); op('boolean', op='INSET'); o.native_sculpt_booleans[0].depth = .1; assert op('boolean_apply') == {'FINISHED'}; assert abs(8 - vol(o.data) - (.25 - .16)) < 1e-4, vol(o.data)
    op('undo'); settled(); op('undo'); settled(); face.hide_set(False); flush.hide_set(False); pick(face, flush, o); op('boolean', op='SUBTRACT'); op('boolean_apply'); assert abs(vol(o.data) - states[1]) < 1e-5
    # With levels they become one, sculpting goes on, and what cannot be done changes nothing.
    S().start(o.it); front_view(6); stroke('INFLATE', size=600); cur().eng.check(); S().leave(); n = len(o.data.polygons); assert closed(o.data), 'after sculpting'
    face.hide_set(False); face.location = (9, 9, 9); pick(face, o); op('boolean', op='SUBTRACT')
    assert op('boolean_apply') == {'CANCELLED'}, 'too far away'
    op('boolean_remove', index=0); assert len(o.data.polygons) == n, (len(o.data.polygons), n)
    o = fresh(levels=2, obj=lambda: (setattr(cube_sphere(12, 'Cutter'), 'location', (1, 0, 0)), cube_sphere(12))[1]); S().leave(); o.native_sculpt_boolean_method = 'EXACT'; n = len(o.data.vertices); pick(bpy.data.objects['Cutter'], o); op('boolean', op='UNION'); assert op('boolean_apply') == {'FINISHED'} and closed(o.data) and len(o.data.vertices) > n * .7; op('undo'); settled(); assert cur().eng.info['levels'] == 3


def test_boolean_operations():
    ball = 4 / 3 * np.pi
    def scene():
        for i, x in enumerate((1, -1)): c = cube_sphere(16, f'Cutter{i}'); c.location.x = x; c.scale = (.4 * (1 - 2 * i), .4, .4)  # the second one is mirrored
        return cube_sphere(24)
    def volume(o):
        bm = bmesh.new(); bm.from_mesh(o.data); v = bm.calc_volume(signed=True); bm.free(); return v
    o = fresh(levels=0, obj=scene); S().leave(); A, B = (Ref(bpy.data.objects[f'Cutter{i}']) for i in (0, 1)); whole = volume(o); o.native_sculpt_boolean_res = 100; bpy.ops.ed.undo_push(message='start'); part = {}
    for k in ('SUBTRACT', 'UNION', 'INTERSECT', 'SLICE', 'INSET'):
        n = set(bpy.data.objects.keys()); pick(A, o); assert op('boolean', op=k) == {'FINISHED'}; o.native_sculpt_booleans[0].depth = .1; bpy.ops.ed.undo_push(message='depth'); assert op('boolean_apply') == {'FINISHED'}, k; v = volume(o); valid(o.data); assert closed(o.data), k; part[k] = v
        new = set(bpy.data.objects.keys()) - n; assert len(new) == (k == 'SLICE')
        if new: x = bpy.data.objects[new.pop()]; assert closed(x.data) and abs(volume(x) + v - whole) < .03 and mod('boolean').is_sculpt(x)
        for _ in range(3): op('undo'); settled()
        assert cur() is None and abs(volume(o) - whole) < 1e-5 and set(bpy.data.objects.keys()) == n and not len(o.native_sculpt_booleans), k
    assert part['INTERSECT'] < part['SUBTRACT'] < part['INSET'] < whole < part['UNION'] and abs(part['SUBTRACT'] + part['INTERSECT'] - whole) < .03; assert whole - part['INSET'] < .1 * np.pi * .4 ** 2 * 1.3, 'an even depth'
    # Several at once, one left out.
    pick(A, B, o); op('boolean', op='SUBTRACT'); assert len(o.native_sculpt_booleans) == 2; [b for b in o.native_sculpt_booleans if b.object == B.it][0].show = False
    assert op('boolean_apply') == {'FINISHED'} and [b.object for b in o.native_sculpt_booleans] == [B.it] and cur() and cur().attached() and A.hide_get() and not B.hide_get(); assert abs(volume(type('M', (), {'data': mesh(o)})) - part['SUBTRACT']) < .01
    activate(o); assert op('boolean_apply') == {'CANCELLED'}, 'all are off'; assert op('boolean_apply', index=0) == {'FINISHED'} and cur() is None; assert abs(volume(o) - (2 * part['SUBTRACT'] - whole)) < .03
    # What cannot be done leaves everything as it was.
    A.hide_set(False); A.location.x = 30; pick(A, o); op('boolean', op='INTERSECT'); q = pos(); assert op('boolean_apply') == {'CANCELLED'} and len(o.native_sculpt_booleans) == 1; close(pos(), q, 0); op('boolean_remove', index=0)
    # As dense as the sculpt, when no resolution is set.
    o.native_sculpt_boolean_res = 0; A.location = (0, 0, 1); n = len(o.data.polygons); pick(A, o); op('boolean', op='SUBTRACT'); op('boolean_apply'); assert .8 < len(o.data.polygons) / n < 1.25, (len(o.data.polygons), n)


def test_boolean_preview():
    """What the view shows before applying is what it shows afterwards, and follows every change."""
    def scene():
        c = cube_sphere(12, 'Cutter'); c.location = (.5, -.75, .35); c.scale = (-.45, .45, .45); q = Quaternion((.9, .2, .3, .1)).normalized()
        bpy.ops.mesh.primitive_cube_add(size=.7, location=(-.45, -.8, -.2)); d = bpy.context.object; d.name = 'Box'; d.rotation_mode = 'QUATERNION'; d.rotation_quaternion = q
        o = cube_sphere(24); o.scale = (1.2, 1.2, 1.2); return o
    space = view3d()['space_data']; area = view3d()['area']; W = view3d()['region']
    def look(name): bpy.context.view_layer.update(); settled(); redraw(3); a = pixels(name); k = a.shape[1] / view3d()['window'].width; m = int(60 * k); return a[int(W.y * k) + m:int((W.y + W.height) * k) - m, int(W.x * k) + m:int((W.x + W.width) * k) - m]
    differ = lambda a, b: (np.abs(a - b).max(-1) > .12).mean()
    space.overlay.show_overlays = False
    try:
        o = fresh(levels=2, obj=scene); S().leave(); A, B = (Ref(bpy.data.objects[n]) for n in ('Cutter', 'Box')); front_view(3.6, (.62, .6, .3, .35)); [x.hide_set(True) for x in (A, B)]; whole = look('preview_whole'); [x.hide_set(False) for x in (A, B)]; o.native_sculpt_boolean_res = 300; bpy.ops.ed.undo_push(message='start')
        for k in ('UNION', 'SUBTRACT', 'INTERSECT', 'INSET', 'SLICE'):
            pick(A, B, o); op('boolean', op=k)
            for b in o.native_sculpt_booleans: b.depth = .12
            if k == 'INTERSECT': o.native_sculpt_booleans[0].show = False
            bpy.ops.ed.undo_push(message='set'); a = look(f'preview_{k}'); assert differ(a, whole) > .002, (k, differ(a, whole)); n = len(o.data.vertices); assert n == 11, 'nothing is worked out in the mesh'
            if k == 'SLICE': op('undo'); op('undo'); settled(); break  # shows the part to come off in another color
            assert op('boolean_apply') == {'FINISHED'}
            for x in (A, B): x.hide_set(True)
            b = look(f'preview_{k}_applied'); assert differ(a, b) < .012, (k, differ(a, b)); op('undo'); settled(); assert differ(look('preview_again'), a) < .001, 'undo shows it again'; op('undo'); op('undo'); settled(); assert cur() is None
        # One after the other: what is added first can be cut.
        pick(A, o); op('boolean', op='UNION'); pick(B, o); op('boolean', op='SUBTRACT'); one = look('preview_order'); B.location = A.location; two = look('preview_moved'); assert differ(one, two) > .01; op('boolean_apply'); [x.hide_set(True) for x in (A, B)]; assert differ(look('preview_moved_applied'), two) < .012; op('undo'); settled()
        # Another shape of a cutter: from a modifier, and in Edit Mode. Moving one works nothing out.
        B.location = A.location; P = cur().preview; a = look('preview_a'); f = P.known[B.session_uid]; B.location.x += .1; bpy.context.view_layer.update(); settled(); assert P.known[B.session_uid] is f and not P.due(); B.location.x -= .1
        m = B.it.modifiers.new('b', 'DISPLACE'); m.strength = -.25; bpy.context.view_layer.update(); assert P.due(); b = look('preview_modifier'); assert P.known[B.session_uid] is not f and differ(a, b) > .003
        o.native_sculpt_booleans[1].show = False; c = look('preview_off'); assert differ(a, c) > .01; o.native_sculpt_booleans[1].show = True
        # Undoing something else keeps the cutters as they are, undoing a change of one does not.
        bpy.ops.ed.undo_push(message='a'); settled(); k = P.known[B.session_uid]; o.location.z += .1; bpy.context.view_layer.update(); bpy.ops.ed.undo_push(message='b'); op('undo'); settled(); assert cur().preview is P and P.known[B.session_uid] is k and not P.maybe and not P.dirty
        q = look('preview_kept'); B.it.modifiers['b'].strength = .1; bpy.context.view_layer.update(); bpy.ops.ed.undo_push(message='c'); assert differ(look('preview_other'), q) > .003 and P.known[B.session_uid] is not k; op('undo'); settled(); assert P.known[B.session_uid].key == k.key and differ(look('preview_back'), q) < .001
        # In Sculpt Mode the preview stays, and follows the sculpt after a pause.
        activate(o); bpy.ops.object.mode_set(mode='SCULPT'); bpy.ops.ed.undo_push(message='Mode'); settled(); st().brush = 'DRAW'; seen = P.seen; assert differ(look('preview_sculpt'), whole) > .01; stroke('CLAY'); assert P.stale() and not P.due(); cur().last_edit -= 1; cur().moved -= 1; settled(); assert P.seen != seen and not P.stale(); S().leave()
        # Many cutters, and one without any volume, which is left out.
        for k in range(10): x = cube_sphere(3, f'C{k}'); x.scale = (.1, .1, .1); x.location = (np.cos(k) * .7, -.95, np.sin(k) * .7)
        flat = bpy.data.meshes.new('Flat'); flat.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)]); flat = link(flat, 'Flat'); front_view(3.6); pick(o); settled(); assert cur(); one = look('preview_few'); pick(*[bpy.data.objects[f'C{k}'] for k in range(10)], flat, o); assert op('boolean', op='SUBTRACT') == {'FINISHED'}; two = look('preview_many'); assert differ(one, two) > .005 and cur().preview.shown and {c.n for _, c in cur().preview.shown} == {64}
    finally: space.overlay.show_overlays = True
    while len(o.native_sculpt_booleans): activate(o); op('boolean_remove', index=0)


def test_boolean_cage():
    """A dense cutter shows a coarse cage, light ones their wires, and the cut keeps all detail. The cage can be clicked."""
    def scene(): c = cube_sphere(40, 'Cutter'); c.location = (1, 0, 0); c.scale = (.5, .5, .5); d = cube_sphere(4, 'Light'); d.location = (-1, 0, 0); d.scale = (.3, .3, .3); return cube_sphere(24)
    o = fresh(levels=1, obj=scene); S().leave(); C, L = (Ref(bpy.data.objects[n]) for n in ('Cutter', 'Light')); front_view(5); pick(C, L, o); op('boolean', op='SUBTRACT'); settled(); redraw(3); P = cur().preview; k = P.known[C.session_uid]
    assert C.display_type == 'BOUNDS' and L.display_type == 'WIRE' and k.dense and 100 < len(k.lines) / 2 < 1500 and P.known[L.session_uid].lines is None; assert len(k.field) == 128 and k.batch is not None
    box = mod('preview').cage; g = np.stack(np.mgrid[:64, :64, :64], -1) - 31.4; b, no = box((np.abs(g).max(-1) - 25.3).astype(np.float32)); assert ((b - 31.4) * no).sum(1).min() > 0; assert np.abs(np.abs(b - 31.4).max(1) - 25.3).max() < .3 and np.linalg.norm(np.abs(b - 31.4) - 25.3, axis=1).min() < .5, 'sharp corners'; assert ((b > 31.4 + 25).any(0) & (b < 31.4 - 25).any(0)).all(), 'all six sides'; assert box(np.full((64,) * 3, 1, np.float32)) is None
    r = np.linalg.norm(k.lines, axis=1); assert np.abs(r - 1).max() < .06, 'it lies on the cutter'; V = view3d(); shot('cage')
    ui = UI(); w, h = V['region'].width, V['region'].height; at = lambda p: (lambda q: ((q.x / q.w + 1) / 2 * w, (q.y / q.w + 1) / 2 * h))(V['region_data'].perspective_matrix @ Vector((*p, 1)))
    def click(p): ui.move(*p); yield; ui.key('LEFTMOUSE'); yield; yield; yield
    yield from click(center()); assert bpy.context.active_object == o.it and o.select_get() and not C.select_get()
    ends = k.lines.reshape(-1, 2, 3).mean(1) * .5 + [1, 0, 0]; p = at(ends[np.argmax(ends[:, 0] - np.abs(ends[:, 2]))]); yield from click(p); assert bpy.context.active_object == C.it and C.select_get() and not o.select_get(); redraw(2); shot('cage_selected')
    assert k.way == 1; me = C.it.data; me.flip_normals(); bpy.context.view_layer.update(); settled(); assert P.known[C.session_uid].way == -1; me.flip_normals(); bpy.context.view_layer.update(); settled(); assert P.known[C.session_uid].way == 1
    op('boolean', op='UNION'); assert not P.cages(); op('boolean', op='SUBTRACT'); assert len(P.cages()) == 1
    # It follows what a modifier makes of the cutter.
    m = L.it.modifiers.new('s', 'SUBSURF'); m.levels = 4; bpy.context.view_layer.update(); settled(); redraw(); assert L.display_type == 'BOUNDS' and len(P.cages()) == 2; L.it.modifiers.remove(m); bpy.context.view_layer.update(); settled(); assert L.display_type == 'WIRE'
    n = len(mesh(o).polygons); activate(o); assert op('boolean_apply') == {'FINISHED'} and C.display_type == L.display_type == 'TEXTURED'; valid(o.data); assert closed(o.data) and len(o.data.polygons) > n / 2


def test_boolean_modifiers_taken_over():
    o = fresh(levels=1, obj=boolean_scene); S().leave(); c = bpy.data.objects['Cutter']; m = o.modifiers.new('b', 'BOOLEAN'); m.object = c; m.operation = 'DIFFERENCE'; m.show_viewport = False; pick(o); assert op('boolean_import') == {'FINISHED'}
    assert not len(o.modifiers) and [(b.op, b.object, b.show) for b in o.native_sculpt_booleans] == [('SUBTRACT', c, False)] and cur(); op('boolean_remove', index=0)


def test_boolean_object_tools():
    """What Blender's tools do to the stand-in in Object Mode has to reach the sculpt, or be taken back."""
    def begin():
        o = fresh(levels=2, obj=boolean_scene); look(); stroke('CLAY'); S().leave(); pick(bpy.data.objects['Cutter'], o); assert op('boolean', op='SUBTRACT') == {'FINISHED'}; pick(o); bpy.ops.ed.undo_push(message='select'); settled(); return o
    at = lambda o: np.c_[coords(o), np.ones(len(coords(o)))] @ np.array(o.matrix_world).T[:, :3]
    o = begin(); p = at(o); bpy.ops.object.transform_apply(location=False, rotation=False, scale=True); bpy.ops.ed.undo_push(message='Apply Scale'); settled(); assert tuple(o.scale) == (1, 1, 1) and cur() and cur().attached(); close(at(o), p, 1e-5); assert abs(cur().eng.bounds()[3] - 2) < .1; op('undo'); settled(); assert tuple(o.scale) == (2, 2, 2); close(at(o), p, 1e-5); op('redo'); settled(); assert tuple(o.scale) == (1, 1, 1) and cur(); close(at(o), p, 1e-5)
    o = begin(); p = at(o); bpy.context.scene.cursor.location = (1, 2, 3.002); bpy.ops.object.origin_set(type='ORIGIN_CURSOR'); bpy.ops.ed.undo_push(message='Origin'); settled(); assert abs(o.location.z - 3.002) < 1e-6; close(at(o), p, 1e-5); bpy.context.scene.cursor.location = (0, 0, 0)
    for linked in (False, True):
        o = begin(); p = coords(o); bpy.ops.object.duplicate(linked=linked); bpy.ops.ed.undo_push(message='Duplicate'); settled(8); x = bpy.context.active_object; assert x != o.it; close(coords(x), p, 0); close(coords(o), p, 0); assert sum(y.type == 'MESH' and y.data.native_sculpt.real is not None for y in bpy.data.objects) <= 1 + linked
    o = begin(); p = coords(o); bpy.ops.object.delete(); bpy.ops.ed.undo_push(message='Delete'); settled(); assert cur() is None; op('undo'); settled(); assert cur() and cur().attached(); close(coords(o), p, 0)
    o = begin(); p = coords(o); pick(bpy.data.objects['Cutter'], o)
    with bpy.context.temp_override(**view3d()): bpy.ops.object.join()
    bpy.ops.ed.undo_push(message='Join'); settled(); assert 'Cutter' in bpy.data.objects and cur() and len(o.data.vertices) == 11; close(coords(o), p, 0)
    # Into Sculpt Mode and back, with an edit. The booleans wait.
    o = begin(); s = cur(); bpy.ops.object.mode_set(mode='SCULPT'); bpy.ops.ed.undo_push(message='Mode'); settled(); assert cur() is s and s.sculpting; stroke('CLAY', dy=40); p = pos(); bpy.ops.object.mode_set(mode='OBJECT'); bpy.ops.ed.undo_push(message='Mode'); settled(); assert cur() is s and not s.sculpting and s.attached(); a = np.empty((len(mesh(o).vertices), 3), np.float32); s.eng.get_positions(a); close(coords(o), a, 0)
    op('undo'); settled(); assert cur().sculpting; close(pos(), p, 0); op('redo'); settled(); assert not cur().sculpting; close(pos(), p, 0)
    # Another sculpt takes the session, and gives it back.
    c = Ref(bpy.data.objects['Cutter']); pick(c); bpy.ops.object.mode_set(mode='SCULPT'); bpy.ops.ed.undo_push(message='Mode'); settled(); assert cur().obj == c.it and o.data.native_sculpt.real is None and len(o.native_sculpt_booleans) == 1; S().leave(); pick(o); bpy.ops.ed.undo_push(message='select'); settled(); assert cur().obj == o.it and not cur().sculpting
    # Saved with the booleans still waiting.
    p = pos(); bpy.ops.wm.save_as_mainfile(filepath=BLEND); assert cur().attached(); bpy.ops.wm.open_mainfile(filepath=BLEND); o = Ref(bpy.data.objects[o.key]); assert o.data.native_sculpt.real is None and len(o.native_sculpt_booleans) == 1; settled(); assert cur() and not cur().sculpting; close(pos(), p, 1e-5); op('boolean_apply'); assert cur() is None


def test_boolean_keys():
    def scene():
        for i, x in enumerate((1, -1)): c = cube_sphere(6, f'Cutter{i}'); c.location.x = x; c.scale = (.3, .3, .3)
        return cube_sphere(12)
    o = fresh(levels=2, obj=scene); S().leave(); A, B = (Ref(bpy.data.objects[f'Cutter{i}']) for i in (0, 1)); km = bpy.context.window_manager.keyconfigs.addon.keymaps['Object Mode']; ui = UI(); ui.move(*center()); yield
    # Another add-on on the same keys, as Hard Ops: it goes on working on everything else.
    other = [km.keymap_items.new('object.select_all', 'MINUS', 'PRESS', ctrl=True)]; other[0].properties.action = 'DESELECT'; mod('ops').keys(); yield; yield
    def key(k, **m): ui.key(k, ctrl=True, **m); yield; yield; yield
    pick(A, B); yield from key('MINUS'); assert not B.select_get() and cur() is None, 'no sculpt: the other add-on'
    pick(A, o); yield from key('MINUS'); assert [b.op for b in o.native_sculpt_booleans] == ['SUBTRACT'] and cur()
    for k, m, want in (('EQUAL', {}, 'UNION'), ('EIGHT', {}, 'INTERSECT'), ('SLASH', {}, 'SLICE'), ('SLASH', {'shift': True}, 'INSET')): yield from key(k, **m); assert [b.op for b in o.native_sculpt_booleans] == [want], k
    # A click on the sculpt, which Blender cannot see, selects it. Beside it nothing changes for Blender.
    front_view(6); redraw(); ui.move(*center()); yield; ui.key('LEFTMOUSE'); yield; yield; yield; assert o.select_get() and bpy.context.active_object == o.it and not A.select_get(); shot('boolean_selected'); ui.move(30, 30); yield; ui.key('LEFTMOUSE'); yield; yield; yield; assert not o.select_get()
    # The keys follow those of Hard Ops.
    other.append(km.keymap_items.new('hops.bool_union_hotkey', 'F7', 'PRESS', ctrl=True)); bpy.context.window_manager.keyconfigs.update(); mod('ops').keys(); yield; pick(A); yield from key('F7'); assert o.native_sculpt_booleans[0].op == 'UNION'
    [km.keymap_items.remove(k) for k in other]; mod('ops').keys(); activate(o)
    w = view3d()['window']; a = next(a for a in w.screen.areas if a.type == 'PROPERTIES'); a.spaces.active.context = 'MODIFIER'; redraw(2); shot('boolean_panel'); activate(A); redraw(2); shot('boolean_panel_cutter'); activate(o); op('boolean_remove', index=0)
    assert not hasattr(bpy.types, 'NS_MT_boolean') and not any(k.idname == 'native_sculpt.boolean' for k in bpy.context.window_manager.keyconfigs.addon.keymaps['Sculpt'].keymap_items)


def test_objects_and_strokes_undone_in_order():
    def scene(): cube_sphere(4, 'Cutter').location = (3, 0, 0); return cube_sphere(12)
    fresh(levels=2, obj=scene); C = lambda: bpy.data.objects['Cutter']; ui = UI(); ui.move(*center()); yield; p = pos()
    def z(**m): ui.key('Z', ctrl=True, **m); yield; yield; yield
    yield from ui.drag(line()); a = pos(); C().location.x = 5; bpy.ops.ed.undo_push(message='move'); yield from ui.drag(line(dy=60)); b = pos()
    yield from z(); assert (pos() == a).all() and C().location.x == 5; yield from z(); assert (pos() == a).all() and C().location.x == 3; yield from z(); assert (pos() == p).all()
    for _ in range(3): yield from z(shift=True)
    assert (pos() == b).all() and C().location.x == 5
    S().end()


def test_mask_gestures():
    fresh(12, 3); front_view(5); ui = UI(); e = cur().eng; p = pos(); M = lambda: e.mask_values().copy()
    yield from ui.drag([(40, 40), *[(center()[0] * t, center()[1] * t) for t in (.3, .6, 1)]], ctrl=True); a = M(); assert 0 < a.sum() < len(a) and set(np.unique(a)) == {0, 1}, 'rectangle from empty space'
    n = e.info['undo']; yield from ui.drag([(20, 20), (30, 40), (60, 60)], ctrl=True); assert M().max() == 0, 'missing the sculpt clears'; ui.key('Z', ctrl=True); yield; yield; assert (M() == a).all() and e.info['undo'] == n
    yield from ui.drag([center(), center()], ctrl=True); b = M(); assert ((b > 0) & (b < 1)).any(), 'click blurs'
    yield from ui.drag([center(), center()], ctrl=True, alt=True); c = M(); mid = lambda m: ((m > .1) & (m < .9)).sum(); assert mid(c) < mid(b), 'alt click sharpens'
    op('mask', op='CLEAR'); st().mask_tool = 'LASSO'; x, y = center(); yield from ui.drag([(x + 60 * np.cos(t), y + 60 * np.sin(t)) for t in np.linspace(0, 6, 20)], ctrl=True); d = M(); assert 0 < d.sum() < len(d) / 2
    ui.key('EQUAL', ctrl=True); yield; yield; g = M(); assert g.sum() > d.sum(); ui.key('MINUS', ctrl=True); yield; yield; assert M().sum() < g.sum()
    yield from ui.drag(box(200, 200), ctrl=True, alt=True); assert M().sum() < d.sum(); st().mask_tool = 'BRUSH'; assert (pos() == p).all() and not cur().stroking


def test_delete_visible_key():
    """X with the BBrush shortcuts: isolate a polygroup, delete it, and the rest is there. One undo step."""
    fresh(12, 3, keys='BBRUSH'); front_view(5); ui = UI(); e = cur().eng; x, y = center(); click = [(x + 60, y), (x + 60, y)]
    def press(k, **m): ui.key(k, **m); yield; yield
    st().mask_tool = 'RECT'; st().cut_tool = 'SELECT_RECT'; ui.move(x, y); yield
    yield from ui.drag([(x + 10, 20), (x + 100, y), (2 * x - 20, 2 * y - 20)], ctrl=True); ui.move(x, y); yield; yield from press('W', ctrl=True); n = e.info['faces']
    k = e.info['undo']; yield from press('X'); assert e.info['faces'] == n and e.info['undo'] == k, 'nothing is hidden'
    yield from ui.drag(click, **HELD); a = e.info['hidden']; assert 0 < a < n; k = e.info['undo']
    yield from press('X'); assert e.info['faces'] == n and e.info['hidden'] == a and e.info['undo'] == k, 'not with levels'
    yield from ui.drag([(20, 20), (20, 20)], **HELD); op('single_level'); n = e.info['faces']; g = e.groups().copy(); p = pos().copy()
    yield from ui.drag(click, **HELD); a = e.info['hidden']; assert 0 < a < n
    yield from press('X'); left = e.groups(); assert e.info['faces'] == a and e.info['hidden'] == 0 and len(np.unique(left)) == 1 and (g == left[0]).sum() == a, 'the other polygroup is left'; shot('deleted_visible')
    yield from press('Z', ctrl=True); follow_up(); assert e.info['faces'] == n and e.info['hidden'] == a, 'one step, isolated as before'; close(pos(), p)
    yield from press('Z', ctrl=True, shift=True); follow_up(); assert e.info['faces'] == a and e.info['hidden'] == 0
    o = Ref(cur().obj); S().end(); valid(mesh(o)); assert len(mesh(o).polygons) == a; st().mask_tool = 'BRUSH'


def test_carve_delete_carve():
    """Cut a piece off, delete it with X, and cut on without a remesh. What Blender gets fits after undo too."""
    fresh(24, 0, keys='BBRUSH'); front_view(); ui = UI(); st().carve = True; st().carve_mode = 'CUT'; st().remesh_res = 120; op('remesh'); redraw(2); e = cur().eng; o = Ref(cur().obj); w, h = sculpt_view(e, cur().obj); x, y = w / 2, h / 2
    def fits(): cur().flush(); me = mesh(o); assert closed(me) and len(me.vertices) == e.info['verts']; valid(me); p = coords(o); q = p[[tuple(k.vertices) for k in me.polygons]]; assert np.linalg.norm(q - np.roll(q, 1, 1), axis=2).max() < .2, 'not scrambled'
    def cut(at):
        sculpt_view(e, cur().obj); a = lambda b: e.stroke_begin('DRAW', size=6, invert=True, carve=3) or [e.stroke_sample(at, b * i / 40) for i in range(41)]; a(h); text = cur().stroke_end(); cur().touched(); redraw(); return text
    right = x
    while e.raycast(right, y) is not None: right += 2
    r = right - x
    try:
        fits(); assert cut(x + .4 * r) == ''; fits(); n = e.info['faces']; ui.move(x + .7 * r, y); yield; yield; yield from ui.drag([(x + .7 * r, y)] * 2, **HELD); a = e.info['hidden']; assert n / 2 < a < n; fits(); u = e.info['stack']
        ui.key('X'); yield; yield; assert e.info['faces'] == a and not e.info['hidden']; fits(); redraw(2); shot('piece_deleted'); assert cut(x) == '', 'no remesh needed'; fits()
        op('undo'); follow_up(); op('undo'); follow_up(); assert e.info['faces'] == n and e.info['hidden'] == a and e.info['stack'] == u; fits(); op('redo'); follow_up(); assert e.info['faces'] == a; fits(); op('redo'); follow_up(); fits()
    finally: st().carve = False; st().carve_mode = 'DIG'


def test_polygroup_controls():
    o = fresh(12, 3); front_view(5); ui = UI(); e = cur().eng; x, y = center(); n = e.info['faces']; ui.move(x, y); yield; yield; r = view3d()['region']; shown = lambda n: pixels(n)[r.y + int(y) - 200:r.y + int(y) + 200, r.x + int(x) - 200:r.x + int(x) + 200]; plain = shown('groups_none')  # without the panels; the pointer is in the picture
    yield from ui.drag([(x + 10, 20), (x + 100, y), (2 * x - 20, 2 * y - 20)], ctrl=True); ui.move(x, y); yield; ui.key('W', ctrl=True); yield; yield; assert e.info['grouped'] and not e.has_mask(); g = e.groups().copy(); assert set(np.unique(g)) == {1, 2}
    colored = shown('groups_shown')
    assert np.abs(colored - plain).max() > .1; st().show_groups = False; redraw(); assert np.abs(shown('groups_off') - plain).max() < .02; st().show_groups = True
    yield from ui.drag([(x + 60, y), (x + 60, y)], **HELD); assert e.info['hidden'] == (g == 1).sum(), 'isolates the polygroup'; shot('groups_isolated')
    yield from ui.drag([(20, 20), (20, 20)], **HELD); assert e.info['hidden'] == 0
    op('divide'); redraw(); assert (e.groups() == np.repeat(g, 4)).all(); S().end(); activate(o); op('start'); assert (cur().eng.groups() == np.repeat(g, 4)).all(); redraw()
    op('group', op='PARTS'); assert set(np.unique(cur().eng.groups())) == {1}; op('group', op='CLEAR'); assert not cur().eng.info['grouped']; redraw()
    counts = []
    for a in (80, 45, 20): st().group_angle = np.radians(a); assert op('group', op='NORMALS') == {'FINISHED'}; counts.append(len(np.unique(cur().eng.groups())))
    assert 1 < counts[0] < counts[1] < counts[2], counts; g = cur().eng.groups().copy(); shot('groups_normals'); op('undo'); assert len(np.unique(cur().eng.groups())) == counts[1]; op('redo'); assert (cur().eng.groups() == g).all()


def sets(me): a = me.attributes.get('.sculpt_face_set'); return a and np.array([d.value for d in a.data])


def links_ok(what):
    """Every mesh that a mesh or an object refers to is really there. A pointer into freed memory often shows another mesh."""
    o = cur().obj if cur() else bpy.context.active_object; there = {m.session_uid for m in bpy.data.meshes}
    assert o.data.session_uid in there, what
    if cur(): assert o.data.native_sculpt.real is not None and o.data.name.startswith(o.data.native_sculpt.real.name.split('.')[0]), (what, o.data.name)
    real = o.data.native_sculpt.real or o.data; assert real.session_uid in there and real.native_sculpt.real is None, (what, real.name)
    d = real.native_sculpt
    for p in (d.blob, d.base):
        if p: assert p.session_uid in there and p.native_sculpt.real is None, (what, p.name)
    assert d.blob is None or d.blob.name.startswith('.NativeSculpt'), (what, d.blob.name); assert d.base is None or not d.base.name.startswith('.NativeSculpt'), (what, d.base.name)


def can_redo():
    with bpy.context.temp_override(**view3d()): return bpy.ops.ed.redo.poll()


def undone(do, levels=2, ticks=False, first=None):
    """Does something between two steps that have nothing to do with the sculpt, then undoes and redoes over them."""
    def scene(): cube_sphere(4, 'Other').location = (3, 0, 0); return cube_sphere(12)
    o = fresh(12, levels, obj=scene); other = lambda: bpy.data.objects['Other']; stroke()
    if first is not None: cur().eng.set_level(first)
    cur().flush(); cur().push('Write'); cur().eng.set_level(levels); stroke(dy=60)
    op('layer', op='ADD'); stroke(dy=-60); cur().eng.mask('FILL'); op('group', op='NEW'); b = pos()  # the stored sculpt needs more room
    for x in (4, 5, 6): other().location.x = x; bpy.ops.ed.undo_push(message='move')
    do(o)
    if ticks:
        for _ in range(12): yield
    for i in range(3):
        for k in range(6): op('undo'); redraw(); links_ok(f'undo {k}'); yield
        for k in range(8):
            if can_redo(): op('redo'); redraw(); links_ok(f'redo {k}')
            yield
    assert (pos() == b).all(); stroke(); q = pos(); S().leave(); close(coords(o), q); activate(o); op('start'); close(pos(), q); redraw()


def test_undo_after_saving():
    yield from undone(lambda o: [bpy.ops.wm.save_as_mainfile(filepath=BLEND) for _ in range(2)])
def test_undo_after_saving_later():
    yield from undone(lambda o: [bpy.ops.wm.save_as_mainfile(filepath=BLEND) for _ in range(2)], ticks=True)
def test_undo_after_parking():
    """As before an export or a render."""
    yield from undone(lambda o: S().park(), ticks=True)
def test_undo_right_after_parking():
    yield from undone(lambda o: S().park())
def test_undo_after_writing():
    yield from undone(lambda o: cur().flush(force=True))
def test_undo_after_writing_another_level():
    def do(o): cur().eng.set_level(1); cur().flush(); cur().eng.set_level(2); cur().flush()
    yield from undone(do)
def test_undo_after_writing_first_level():
    def do(o): cur().eng.set_level(0); cur().flush(); cur().eng.set_level(2)
    yield from undone(do)
def test_undo_after_writing_other_mesh():
    yield from undone(lambda o: cur().flush(), first=0)


def test_undo_after_disabling():
    fresh(12, 2); stroke(); cur().flush(); cur().push('Write'); op('layer', op='ADD'); stroke(dy=60)
    import addon_utils
    addon_utils.disable(PKG)
    for i in range(3):
        for k in range(4): bpy.ops.ed.undo(); redraw(); yield
        for k in range(5):
            if can_redo(): bpy.ops.ed.redo(); redraw()
            yield
    addon_utils.enable(PKG)


def test_face_sets_in_the_mesh():
    """Polygroups are the face sets of the mesh, in both directions."""
    def grid():
        o = cube_sphere(8); me = o.data; a = me.attributes.new('.sculpt_face_set', 'INT', 'FACE')
        a.data.foreach_set('value', [2 if p.center.x > 0 else 1 for p in me.polygons]); return o
    right = lambda me: np.array([p.center.x > 0 for p in me.polygons])
    o = fresh(8, 0, obj=grid); e = cur().eng; assert set(np.unique(e.groups())) == {1, 2}, 'taken over'; redraw()
    S().leave(); me = mesh(o); valid(me); assert ((sets(me) == 2) == right(me)).all(); assert me.native_sculpt.blob is None
    # Edited by Blender between two sessions, which must not wake up the old engine.
    me.attributes['.sculpt_face_set'].data[7].value = 9; op('start'); assert (cur().eng.groups() == 9).sum() == 1
    op('divide'); op('divide'); g = cur().eng.groups().copy(); S().leave(); me = mesh(o); valid(me); assert (sets(me) == g).all() and (g == 9).sum() == 16
    S().forget(); me.attributes['.sculpt_face_set'].data[0].value = 12; op('start'); e = cur().eng; assert e.info['levels'] == 3 and (e.groups() == 12).sum() == 1
    # A new one from the mask, by shortcut, gets the next number. Undo, redo and saving keep mesh and engine together.
    front_view(); ui = UI(); e.mask('CLEAR'); x, y = center(); before = e.groups().copy(); ui.move(x, y); yield
    yield from ui.drag([(x, 20), (x + 100, y), (2 * x - 20, 2 * y - 20)], ctrl=True); assert e.has_mask(); m = e.mask_values().copy(); ui.move(x, y); yield; ui.key('W', ctrl=True); yield; yield
    g = e.groups().copy(); assert g.max() == 13 and (g == 13).any() and not e.has_mask() and (g[g != 13] == before[g != 13]).all()
    cur().flush(); cur().push('Write Sculpt'); assert (sets(mesh(o)) == g).all(); op('undo'); assert (cur().eng.groups() == before).all(); op('redo'); assert (cur().eng.groups() == g).all()
    bpy.ops.wm.save_as_mainfile(filepath=BLEND); S().leave(); bpy.ops.wm.open_mainfile(filepath=BLEND); yield
    o = bpy.data.objects['Sphere']; assert (sets(mesh(o)) == g).all(); activate(o); op('start') if not cur() else None; assert (cur().eng.groups() == g).all()
    # Blender uses them: its own operator goes on counting from there.
    op('group', op='CLEAR'); S().leave(); assert sets(mesh(o)) is None
    op('start'); op('group', op='PARTS'); S().leave(); assert set(sets(mesh(o))) == {1}
    # Removed outside: gone. Written by an older version, which did not store them in the mesh: kept.
    op('start'); cur().eng.sync_face_sets(g.astype(np.int32)); cur().flush(force=True); S().leave(); S().forget(); me = mesh(o); assert (sets(me) == g).all()
    me.attributes.remove(me.attributes['.sculpt_face_set']); me.native_sculpt.sets = False; op('start'); assert (cur().eng.groups() == g).all(); cur().flush(force=True); S().leave(); S().forget()
    me = mesh(o); assert (sets(me) == g).all(); me.attributes.remove(me.attributes['.sculpt_face_set']); op('start'); assert not cur().eng.info['grouped']


def test_face_set_keys():
    """Ctrl+W makes one from the mask with every choice of shortcuts; Ctrl+Alt+W shrinks it."""
    for keys in ('BBRUSH', 'BLENDER', 'ZBRUSH'):
        fresh(8, 2, keys=keys); ui = UI(); e = cur().eng; x, y = center(); sculpt_view(e, cur().obj); ui.move(x + 40, y); yield
        e.mask_shape([(x, 0), (2 * x, 0), (2 * x, 2 * y), (x, 2 * y)]); assert e.has_mask(); ui.key('W', ctrl=True); yield; yield
        g = e.groups(); assert g is not None and set(np.unique(g)) == {1, 2} and not e.has_mask(), keys; n = (g == 2).sum()
        if keys != 'BBRUSH': ui.key('W', ctrl=True, alt=True); yield; yield; assert 0 < (e.groups() == 2).sum() < n, keys


def test_face_set_brush():
    """Blender's brush for face sets, done by the engine: a new one per stroke, inverted the one under the pointer."""
    for keys, inverts in (('BBRUSH', {'alt': True}), ('BLENDER', {'ctrl': True}), ('ZBRUSH', {'alt': True})):
        o = fresh(12, 3, keys=keys); ui = UI(); st().brush = 'FACE_SET'; assert st().B.sculpt_brush_type == 'DRAW_FACE_SETS' and st().brush == 'FACE_SET'
        st().size, st().strength = 40, 1; e = cur().eng; x, y = center(); p = pos(); r = view3d()['region']; crop = lambda n: pixels(n)[r.y + int(y) - 60:r.y + int(y) + 60, r.x + int(x) - 60:r.x + int(x) + 60]; ui.move(5, 5); yield; before = crop('sets_before')
        yield from ui.drag([(x, y), (x + 30, y)]); g = e.groups().copy(); assert set(np.unique(g)) == {1, 2}, keys; assert (pos() == p).all() and not cur().stroking
        ui.move(5, 5); yield; after = crop('sets_painted_' + keys)
        assert np.abs(after - before).max() > .1, 'the colors follow'
        yield from ui.drag([(x, y + 90), (x + 30, y + 90)]); assert set(np.unique(e.groups())) == {1, 2, 3}, keys; h = e.groups().copy()
        yield from ui.drag([(x, y), (x - 60, y)], **inverts); i = e.groups().copy(); assert (i == 2).sum() > (h == 2).sum() and i.max() == 3, keys
        op('undo'); assert (cur().eng.groups() == h).all(); op('undo'); assert (cur().eng.groups() == g).all()
        ui.move(5, 5); yield; same = crop('sets_undone')
        assert np.abs(same - after).max() < .02, 'the colors follow undo'
        op('redo'); op('redo'); assert (cur().eng.groups() == i).all(); S().leave(); assert (sets(mesh(o)) == i).all()


def test_drawing_through_python():
    """Vertex buffers, uniform buffers and a mix of them look the same, as on Vulkan. Also with face sets, hidden parts and lines."""
    fresh(24, 3); d = mod('draw'); few, whole, native = d.FEW, d.WHOLE, cur().renderer.native; d.WHOLE = 0; v = view3d(); r = v['region']
    def look(name, few_, engine=False):
        s = cur(); s.renderer.free(); s.renderer = d.Renderer(s.eng); s.renderer.native = engine; d.FEW = few_; redraw(); redraw()
        assert s.renderer.native == engine; return pixels(name)[r.y + 100:r.y + r.height - 100, r.x + 200:r.x + r.width - 200]
    same = lambda a, b: np.abs(a - b).max() < .03
    try:
        for step in ('plain', 'sets', 'hidden', 'lines'):
            e = cur().eng; w, h = sculpt_view(e, cur().obj)
            if step == 'sets': e.mask_shape([(w / 2, 0), (w, 0), (w, h), (w / 2, h)]); e.group_new(); e.stroke_begin('FACE_SET', size=80, strength=1.0); e.stroke_sample(w / 2 - 60, h / 2); e.stroke_end()
            if step == 'hidden': e.hide_shape([(0, 0), (w, 0), (w, h / 2 - 40), (0, h / 2 - 40)], keep=False)
            if step == 'lines': v['space_data'].overlay.show_wireframes = True
            pics = [look(f'python_{step}_{f}', f) for f in (0, 400)]; hot = cur().renderer.levels[3].hot; assert hot.any() and same(*pics), step
            # The engine also smooths the lines, which Python cannot.
            if native and step != 'lines': assert same(look(f'python_{step}_engine', 400, True), pics[0]), step
            # Sculpted after it was drawn from vertex buffers: now both kinds are on the screen.
            before = look('python_before', 0); d.FEW = 400; sculpt_view(e, cur().obj); e.stroke_begin('DRAW', size=50, strength=1.0); e.stroke_sample(w / 2, h / 2 + 60); e.stroke_end(); e.stroke_begin('FACE_SET', size=50, strength=1.0); e.stroke_sample(w / 2, h / 2 + 60); e.stroke_end(); redraw(); redraw()
            mixed = pixels('python_mixed')[r.y + 100:r.y + r.height - 100, r.x + 200:r.x + r.width - 200]; assert not same(mixed, before) and same(mixed, look('python_all', 0)), step
        # What was out of view is brought to the graphics card while idle, and is right once it comes into view.
        v['space_data'].overlay.show_wireframes = False; cur().eng.show_all(); front_view(1.3); look('python_near', 400); cur().moved = 0; redraw(6); b = cur().renderer.levels[3]; assert (b.created & ~b.hot).any() and cur().renderer.reserve and not cur().renderer.waiting
        front_view(); redraw(2); got = pixels('python_turned')[r.y + 100:r.y + r.height - 100, r.x + 200:r.x + r.width - 200]; assert same(got, look('python_whole', 0)), 'loaded in advance'
        # Small levels are loaded completely at first. While the view moves, nothing else is brought up to date.
        d.WHOLE = whole; look('python_all_at_once', 400); b = cur().renderer.levels[3]; assert b.created.all() and not b.hot.any() and same(pixels('python_all_at_once')[r.y + 100:r.y + r.height - 100, r.x + 200:r.x + r.width - 200], got)
        s = cur(); s.eng.group_parts(); s.eng.stroke_begin('MOVE', size=5000, strength=1, falloff='SPHERE'); s.eng.stroke_sample(w / 2, h / 2); s.eng.stroke_sample(w / 2 + 30, h / 2); s.eng.stroke_end(); front_view(1.3); redraw(); assert s.moving() and b.pending.any() and s.renderer.waiting and not s.renderer.spare
        s.moved = 0; redraw(8); assert not b.pending.any() and not s.renderer.waiting and len(s.renderer.solid) >= 1 and b.colored.all()
    finally: d.FEW, d.WHOLE = few, whole; v['space_data'].overlay.show_wireframes = False; cur().renderer.native = native


def test_shift_brush_and_sizes():
    fresh(12, 3); ui = UI(); ui.move(*center()); yield; p = pos()
    ui.key('FOUR', shift=True); yield; yield; assert st().shift_brush == 'INFLATE' and st().brush == 'DRAW'
    yield from ui.drag(line(), shift=True); assert np.linalg.norm(pos(), axis=1).max() > np.linalg.norm(p, axis=1).max() + .003 and st().brush == 'DRAW'; ui.key('SIX', shift=True); yield; yield; assert st().shift_brush == 'SMOOTH'
    ui.move(*center()); yield; ui.ev('WHEELUPMOUSE', 'PRESS', shift=True); yield; yield; assert st().shift_size == 66 and st().size == 60; ui.ev('WHEELDOWNMOUSE', 'PRESS', ctrl=True); yield; yield; assert st().mask_size == 54
    c = center(); ui.ev('RIGHTMOUSE', 'PRESS', ctrl=True); yield; ui.move(c[0] + 50, c[1], ctrl=True); yield; ui.ev('RIGHTMOUSE', 'RELEASE', ctrl=True); yield; yield; assert st().mask_size == 104, st().mask_size
    st().mask_size = 20; yield from ui.drag(line(), ctrl=True); a = cur().eng.mask_values().sum(); op('undo'); st().mask_size = 80; yield from ui.drag(line(), ctrl=True); assert cur().eng.mask_values().sum() > a * 2
    st().shift_size = st().mask_size = 0; ui.move(*center()); yield; ui.key('NINE'); yield; yield; assert st().brush == 'BUILDUP'; ui.key('ZERO'); yield; yield; assert st().brush == 'TRIM'


def test_new_brushes_and_lazy():
    fresh(12, 4); ui = UI(); p = pos()
    for b in ('BUILDUP', 'FLATTEN', 'TRIM', 'PINCH', 'HOOK', 'LAYER'):
        st().brush = b; yield from ui.drag(line()); q = pos(); assert (q != p).any() and np.isfinite(q).all(), b; shot('brush_' + b.lower()); op('undo'); assert (pos() == p).all(), b
    st().brush = 'DRAW'; x, y = center(); zig = [(x + 6 * i, y + (14 if i % 2 else -14)) for i in range(-20, 21)]
    def wobble(): m = np.abs(pos() - p).max(1) > 1e-6; return np.ptp(p[m][:, 2])
    st().size = 15; yield from ui.drag(zig); a = wobble(); op('undo'); st().lazy = 60; yield from ui.drag(zig); b = wobble(); assert b < a, (a, b); st().lazy = 0


def test_alpha_image():
    fresh(12, 4); ui = UI(); p = pos(); i = bpy.data.images.new('Alpha', 64, 32); a = np.ones((32, 64, 4), np.float32); a[:, :32, :3] = 0; i.pixels.foreach_set(a.ravel())
    st().alpha = i; st().size = 100; bpy.ops.ed.undo_push(message='alpha'); x, y = center(); yield from ui.drag([(x, y), (x, y)]); m = np.abs(pos() - p).max(1) > 1e-6; assert m.any() and p[m][:, 0].min() > -.05, p[m][:, 0].min(); op('undo')
    a[:, :, :3] = 1; i.pixels.foreach_set(a.ravel()); i.update(); yield from ui.drag([(x, y), (x, y)]); assert p[np.abs(pos() - p).max(1) > 1e-6][:, 0].min() < -.1, 'changed images are taken over'; op('undo')
    bpy.data.images.remove(i); yield from ui.drag([(x, y), (x, y)]); assert cur().alpha is None


def test_turn_brush():
    """The arrow keys turn the alpha as in Photoshop, and leave the frame alone."""
    fresh(12, 3, keys='BBRUSH'); front_view(); ui = UI(); c = center(); p = pos(); frame = bpy.context.scene.frame_current; b = st().B; deg = lambda: round(np.degrees(b.texture_slot.angle)) % 360; b.texture_slot.angle = 0
    i = bpy.data.images.new('half', 64, 64); a = np.zeros((64, 64, 4), np.float32); a[..., 3] = 1; a[:, 32:, :3] = 1; i.pixels.foreach_set(a.ravel()); st().alpha = i; st().size = 100; bpy.ops.ed.undo_push(message='alpha')
    ui.move(*c); yield
    for k, m, want in (('LEFT_ARROW', {}, 1), ('RIGHT_ARROW', {}, 0), ('RIGHT_ARROW', {}, 359), ('LEFT_ARROW', {}, 0), *[('LEFT_ARROW', {'shift': True}, 15 * n) for n in range(1, 7)]):
        ui.key(k, **m); yield; yield; assert deg() == want and st().B.name == 'Draw', (k, m, deg())
    redraw(); shot('turned'); assert mod('ops')._turned
    yield from ui.drag([c, c]); m = np.abs(pos() - p).max(1) > 1e-6; assert m.any() and p[m][:, 2].min() > -.05 and p[m][:, 0].min() < -.1, 'now the upper half'
    assert bpy.context.scene.frame_current == frame; t = time.perf_counter()
    while mod('ops')._turned and time.perf_counter() - t < 5: yield
    assert not mod('ops')._turned and not mod('ops')._turned_handle; b.texture_slot.angle = 0; st().alpha = None; bpy.data.images.remove(i)


def test_layer_slider_drag():
    """The strength below the list and the one in it follow a mouse drag, each as one undo step."""
    fresh(12, 3); w = view3d()['window']; a = next(a for a in w.screen.areas if a.type == 'PROPERTIES'); sp = a.spaces.active; ui = UI()
    base = pos(); op('layer', op='ADD'); stroke(); full = pos(); L = bpy.context.window_manager.native_sculpt_layers
    ui.move(300, 300); sp.pin_id = None; sp.use_pin_id = False; sp.context = 'DATA'
    for _ in range(8): yield
    r = next(r for r in a.regions if r.type == 'WINDOW')
    with bpy.context.temp_override(window=w, area=a, region=r):
        for _ in range(9): bpy.ops.view2d.scroll_down(page=True)
    for _ in range(20): yield
    shot('layer_slider')
    def go(x, y, *e): ui.x, ui.y = int(x), int(y); ui.ev(*(e or ('MOUSEMOVE', 'NOTHING')))
    for name, up in (('below', 118), ('list', 244)):  # pixels above the bottom of the scrolled panel
        L[0].strength = 1; cur().push(); op('layer', op='RECORD', uid=L[0].uid); n = cur().eng.info['undo']; seen = []
        for _ in range(5): yield
        x, y = r.x + r.width * .58, r.y + up; go(x, y); yield; go(x, y); yield; go(x, y, 'LEFTMOUSE', 'PRESS'); yield
        for k in range(1, 11):
            go(x - 6 * k, y); yield; yield
            if k == 5:  # a pause, in which the add-on stores its undo step
                for _ in range(30): yield
            seen.append(round(L[0].strength, 3))
        shot('layer_slider_' + name); go(ui.x, y, 'LEFTMOUSE', 'RELEASE'); yield; yield; print(' ', name, seen)
        assert len(set(seen)) > 6 and seen == sorted(seen, reverse=True), (name, seen)
        assert cur().eng.info['undo'] == n + 1; close(pos(), base + (full - base) * L[0].strength, 1e-5)


def test_button_tooltips():
    """The buttons that describe themselves by what they do."""
    n = 0
    for m in ('ops', 'gesture'):
        for c in vars(mod(m)).values():
            if isinstance(c, type) and 'description' in vars(c) and 'op' in getattr(c, '__annotations__', {}):
                p = bpy.context.window_manager.operator_properties_last(c.bl_idname)
                for i in p.bl_rna.properties['op'].enum_items: p.op = i.identifier; assert c.description(bpy.context, p), (c, i.identifier); n += 1
    assert n > 10, n


def test_silhouette():
    fresh(12, 3); front_view(5); W = view3d()['region']; plain = pixels('silhouette_off'); st().silhouette = True
    boxes = set()
    for c in ('BL', 'BR', 'TL', 'TR'):
        st().silhouette_corner = c; redraw(); a = pixels('silhouette_' + c)
        with bpy.context.temp_override(**view3d()): x, y, w, h = mod('session').silhouette_box(bpy.context, st())
        boxes.add((x, y)); k = a.shape[1] / view3d()['window'].width; r = a[int((W.y + y) * k) + 2:int((W.y + y + h) * k) - 2, int((W.x + x) * k) + 2:int((W.x + x + w) * k) - 2]
        dark = (r.max(2) < .05).mean(); assert .02 < dark < .9 and (r.min(2) > .5).mean() > .1, (c, dark)
        cy, cx = int((W.y + W.height / 2) * k), int((W.x + W.width / 2) * k); assert np.abs(a[cy - 40:cy + 40, cx - 40:cx + 40] - plain[cy - 40:cy + 40, cx - 40:cx + 40]).max() < .02, 'the view itself stays the same'
    assert len(boxes) == 4; ui = UI(); p = pos(); yield from ui.drag(line()); assert (pos() != p).any(); st().silhouette = False


def uncover():
    """Hide the brush shelf and the toolbar, which cover parts of the view. They slide away."""
    for _ in range(80):
        v = view3d()['space_data']; big = [r.type for r in view3d()['area'].regions if r.type in ('ASSET_SHELF', 'ASSET_SHELF_HEADER', 'TOOLS') and r.height > 1 and r.width > 1]
        if not big: return
        v.show_region_asset_shelf = v.show_region_toolbar = False; redraw(); yield
    print('  still covered by', big)


def brushes_loaded():
    """Blender reads its brushes in the background after opening a file, and only while events are handled."""
    if cur(): S().end()
    if bpy.context.mode != 'OBJECT': bpy.ops.object.mode_set(mode='OBJECT')
    clear(); cube_sphere(2); bpy.context.scene.native_sculpt.enabled = False; bpy.ops.object.mode_set(mode='SCULPT'); redraw()
    l = mod('brush').library().name; good = 0
    for _ in range(300):  # it may start over, so they have to stay for a while
        with bpy.context.temp_override(**view3d()):
            try: ok = bpy.ops.brush.asset_activate(asset_library_type='CUSTOM', asset_library_identifier=l, relative_asset_identifier='brushes.blend/Brush/Morph') == bpy.ops.brush.asset_activate(asset_library_type='ESSENTIALS', relative_asset_identifier='brushes/essentials_brushes-mesh_sculpt.blend/Brush/Draw') == {'FINISHED'}
            except RuntimeError: ok = False
        good = good + 1 if ok else 0
        if good == 8: break
        yield
    assert good == 8, 'the brushes do not load'
    yield from uncover(); bpy.ops.object.mode_set(mode='OBJECT'); bpy.context.scene.native_sculpt.enabled = True


run(run_tests([v for k, v in list(globals().items()) if k.startswith('test_') and callable(v)], brushes_loaded))
