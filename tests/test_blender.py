"""Safety and control tests in a real Blender window: scripts/blender.sh tests/test_blender.py [-- test_name ...]"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bl_common import *

NS = enable()
PKG = NS.__name__
mod = lambda n: sys.modules[f'{PKG}.{n}']
BLEND = os.path.join(OUT, 'test.blend')
S = lambda: mod('session')
cur = lambda: S().current
st = lambda: bpy.context.scene.native_sculpt


def op(name, **k):
    with bpy.context.temp_override(**view3d()):
        return eval('bpy.ops.native_sculpt.' + name)(**k)


def fresh(n=12, levels=3, obj=None):
    if cur(): S().end()
    clear()
    o = obj() if obj else cube_sphere(n)
    assert op('start') == {'FINISHED'}
    for _ in range(levels): op('divide')
    front_view(); st().symmetry_x = False; st().brush = 'DRAW'; st().size = 60; st().strength = .6
    return o


def stroke(brush='DRAW', dx=0, dy=0, **k):
    e = cur().eng; o = cur().obj; redraw()
    w, h = sculpt_view(e, o); k.setdefault('size', 60); k.setdefault('strength', .6)
    e.stroke_begin(brush, **k)
    for i in range(10): e.stroke_sample(w / 2 + dx + 8 * i, h / 2 + dy)
    assert e.stroke_end() > 0; cur().touched(); redraw()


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
        assert len(o.data.vertices) == cur().eng.info['verts'] and len(o.data.polygons) == cur().eng.info['faces']
        a = np.empty((len(o.data.vertices), 3), np.float32); cur().eng.get_positions(a); close(coords(o), a, 0); valid(o.data)
    assert not o.visible_get(); S().end(); assert o.visible_get() and not o.native_sculpt_active
    # Shading normals Blender computes must be those of the new shape.
    n = np.empty(len(o.data.vertices) * 3, np.float32); o.data.vertex_normals.foreach_get('vector', n)
    assert ((n.reshape(-1, 3) * coords(o)).sum(1) > 0).mean() > .99


def test_reopen_keeps_levels_and_layers():
    o = fresh(12, 3); base = pos(); op('layer', op='ADD'); stroke('CLAY'); full = pos()
    S().end(); op('start'); i = cur().eng.info
    assert i['levels'] == 4 and i['level'] == 3 and i['layers'] == 1; close(pos(), full)
    cur().eng.layer_visible(cur().eng.layers()[0][0], False); close(pos(), base)


def test_save_reload():
    o = fresh(12, 3); op('layer', op='ADD'); stroke('CLAY'); full = pos(); stroke('MASK', dy=80); m = cur().eng.mask_values().copy()
    bpy.ops.wm.save_as_mainfile(filepath=BLEND)
    assert cur() is not None and not o.visible_get()      # session goes on
    stroke('DRAW', dy=-80)                                 # not saved
    assert bpy.data.is_dirty, 'Blender would not warn about unsaved work'
    bpy.ops.wm.open_mainfile(filepath=BLEND); yield
    assert cur() is None
    o = bpy.data.objects['Sphere']; assert o.visible_get() and not o.native_sculpt_active; close(coords(o), full)
    bpy.context.view_layer.objects.active = o; op('start'); close(pos(), full); close(cur().eng.mask_values(), m, 0)
    assert cur().eng.info['layers'] == 1 and cur().eng.info['levels'] == 4


def test_save_compressed_at_low_level():
    o = fresh(12, 3); stroke('CLAY'); full = pos(); cur().eng.set_level(1)
    bpy.ops.wm.save_as_mainfile(filepath=BLEND, compress=True); bpy.ops.wm.open_mainfile(filepath=BLEND); yield
    bpy.context.view_layer.objects.active = bpy.data.objects['Sphere']; op('start'); assert cur().eng.info['level'] == 1
    cur().eng.set_level(3); close(pos(), full)


def test_load_new_file_mid_session():
    fresh(); stroke(); bpy.ops.wm.read_homefile(use_empty=False); yield; redraw(); assert cur() is None
    yield


def test_hidden_object_repaired_after_crash():
    o = fresh(); stroke(); cur().flush()
    # Autosave writes the file without save handlers, with the object hidden.
    bpy.app.handlers.save_pre.remove(S().on_save_pre)
    try: bpy.ops.wm.save_as_mainfile(filepath=BLEND)
    finally: bpy.app.handlers.save_pre.append(S().on_save_pre)
    want = pos(); bpy.ops.wm.open_mainfile(filepath=BLEND); yield
    o = bpy.data.objects['Sphere']; assert o.visible_get() and not o.native_sculpt_active; close(coords(o), want)


def test_mode_switch_mid_session():
    for mode in ('EDIT', 'SCULPT', 'VERTEX_PAINT'):
        o = fresh(); stroke(); want = pos()
        # The hidden object cannot change mode by itself; showing it again makes that possible.
        o.hide_set(False); bpy.ops.object.mode_set(mode=mode)
        for _ in range(30): yield
        assert cur() is None and o.mode == mode and o.visible_get(), (cur(), o.mode)
        bpy.ops.object.mode_set(mode='OBJECT'); close(coords(o), want)
        o = fresh(); stroke(); want = pos(); op('stop', mode=mode); assert o.mode == mode and cur() is None
        bpy.ops.object.mode_set(mode='OBJECT'); close(coords(o), want)


def test_not_drawn_twice_when_unhidden():
    o = fresh(); o.hide_set(False)
    for _ in range(30): yield
    assert cur() and not o.visible_get()


def test_disable_addon_mid_session():
    o = fresh(12, 2); op('layer', op='ADD'); stroke(); want = pos()
    if PKG != 'native_sculpt' : return
    for _ in range(2):
        bpy.ops.preferences.addon_disable(module=PKG); yield; redraw()
        assert o.visible_get(); close(coords(o), want)
        bpy.ops.preferences.addon_enable(module=PKG); yield
        bpy.context.view_layer.objects.active = o; op('start'); close(pos(), want); assert cur().eng.info['layers'] == 1


def test_delete_object_then_undo():
    o = fresh(12, 2); bpy.ops.ed.undo_push(message='start'); stroke(); want = pos()
    bpy.data.objects.remove(o); bpy.ops.ed.undo_push(message='delete')
    for _ in range(25): yield
    assert cur().orphan; redraw()
    bpy.ops.ed.undo(); yield; redraw()
    assert not cur().orphan and cur().obj is not None; close(pos(), want)
    o = cur().obj; S().end(); close(coords(o), want)


def test_delete_object_then_recover():
    for lv in (0, 2):
        o = fresh(12, lv); stroke(); want = pos(); buf = np.empty_like(want); cur().eng.get_positions(buf)
        me = o.data; bpy.data.objects.remove(o); bpy.data.meshes.remove(me)
        for _ in range(25): yield
        assert cur().orphan; redraw(); op('recover'); assert not cur().orphan; close(pos(), want)
        o = cur().obj; stroke(dy=50); want = np.empty_like(want); cur().eng.get_positions(want); S().end(); close(coords(o), want, 0); valid(o.data)


def test_disable_while_object_deleted():
    if PKG != 'native_sculpt': return
    o = fresh(12, 1); stroke(); want = pos(); bpy.data.objects.remove(o)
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
            try: bpy.ops.ed.undo()
            except RuntimeError: break
        if not bpy.context.scene.objects: break
        o = bpy.context.scene.objects[0]; redraw(); assert o.visible_get()
        k = [n for n, w in (('A', a), ('B', b), ('C', c)) if (coords(o) == w).all()]; assert k, 'mixed state'; seen.append(k[0])
        if k == ['A']: break
    assert 'B' in seen and seen[-1] == 'A', seen
    for _ in range(12):
        try: bpy.ops.ed.redo()
        except RuntimeError: break
    assert (coords(bpy.context.scene.objects[0]) == c).all()


def test_blender_undo_mid_session():
    fresh(12, 2); bpy.ops.ed.undo_push(message='x'); stroke(); want = pos(); cur().flush(); bpy.ops.ed.undo_push(message='y')
    bpy.ops.ed.undo(); yield; redraw()
    close(pos(), want); o = cur().obj; assert not o.visible_get(); stroke(dy=60); want = pos(); S().end(); close(coords(o), want)


def test_outside_edits_are_kept():
    o = fresh(12, 2); stroke(); S().end()
    a = coords(o).copy(); a[:50] += .1; o.data.vertices.foreach_set('co', a.ravel()); o.data.update()
    op('start'); assert cur().eng.info['levels'] == 3; close(pos(), a); S().end()
    # Changed topology: levels cannot be kept, the mesh itself must be.
    bpy.ops.object.mode_set(mode='EDIT'); bpy.ops.mesh.select_all(action='SELECT'); bpy.ops.mesh.subdivide(); bpy.ops.object.mode_set(mode='OBJECT')
    a = coords(o).copy(); old = o.data.native_sculpt.blob
    op('start'); assert cur().note and cur().eng.info['levels'] == 1; S().end(); close(coords(o), a, 0); assert old.use_fake_user


def test_duplicate_has_own_data():
    o = fresh(12, 2); op('layer', op='ADD'); stroke(); want = pos(); S().end()
    d = o.copy(); d.data = o.data.copy(); bpy.context.scene.collection.objects.link(d); bpy.context.view_layer.objects.active = d
    op('start'); stroke(dy=70); dw = pos(); S().end()
    bpy.context.view_layer.objects.active = o; op('start'); close(pos(), want); assert cur().eng.info['layers'] == 1; S().end()
    bpy.context.view_layer.objects.active = d; op('start'); close(pos(), dw)


def test_uv_materials_and_base_kept():
    def make():
        o = cube_sphere(6); me = o.data; uv = me.uv_layers.new(name='UVMap'); r = np.random.default_rng(0).random(len(me.loops) * 2).astype(np.float32)
        uv.uv.foreach_set('vector', r); [me.materials.append(bpy.data.materials.new(f'M{k}')) for k in range(2)]
        me.polygons.foreach_set('material_index', np.arange(len(me.polygons)) % 2); o.vertex_groups.new(name='G').add([1, 2], .5, 'ADD'); return o
    o = fresh(obj=make, levels=2); base = o.data; r = np.empty(len(base.loops) * 2, np.float32); base.uv_layers[0].uv.foreach_get('vector', r)
    stroke(); S().end(); me = o.data; assert me is not base and len(me.materials) == 2 and me.uv_layers[0].name == 'UVMap'
    mi = np.empty(len(me.polygons), int); me.polygons.foreach_get('material_index', mi); assert np.bincount(mi).tolist() == [len(mi) // 2] * 2
    u = np.empty(len(me.loops) * 2, np.float32); me.uv_layers[0].uv.foreach_get('vector', u); assert u.min() >= 0 and u.max() <= 1
    close(np.array([u[::2].mean()]), np.array([r[::2].mean()]), 1e-2)
    op('start'); cur().eng.set_level(0); S().end(); assert o.data == base and base.uv_layers and o.vertex_groups[0].weight(1) == .5; valid(base)


def test_odd_meshes():
    def ngons():
        me = bpy.data.meshes.new('N'); import bmesh; bm = bmesh.new(); bmesh.ops.create_cone(bm, cap_ends=True, segments=9, radius1=1, radius2=.4, depth=1.5)
        bm.verts.new((3, 3, 3)); bm.to_mesh(me); bm.free(); return link(me, 'N')
    for lv in (0, 2):
        o = fresh(obj=ngons, levels=lv); stroke('MOVE', size=600); redraw(); S().end(); valid(o.data); op('start'); redraw(); S().end()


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
        v = getattr(st(), prop); assert abs(v - old - (d if prop == 'size' else d / 300)) < .02, (k, old, v); ui.move(*center()); yield
    want = pos(); o = cur().obj; ui.key('TAB'); yield; yield; assert cur() is None and o.mode == 'EDIT', (cur(), o.mode)
    bpy.ops.object.mode_set(mode='OBJECT'); close(coords(o), want)


def test_shortcuts_free_without_session():
    if cur(): S().end()
    clear(); o = cube_sphere(4); ui = UI(); ui.move(*center()); yield; x = o.location.x
    ui.key('S'); yield; yield; ui.move(center()[0] + 200, center()[1]); yield; ui.ev('LEFTMOUSE', 'PRESS'); ui.ev('LEFTMOUSE', 'RELEASE'); yield; yield
    assert o.scale.x != 1, 'S should scale again'
    ui.key('TAB'); yield; yield; assert o.mode == 'EDIT'; bpy.ops.object.mode_set(mode='OBJECT')


def test_layer_panel():
    fresh(12, 3); v = view3d(); v['space_data'].show_region_ui = True; yield
    r = next(r for r in v['area'].regions if r.type == 'UI')
    try: r.active_panel_category = 'NativeSculpt'
    except Exception as x: print('  category', x)
    L = bpy.context.window_manager.native_sculpt_layers; base = pos()
    op('layer', op='ADD'); stroke(); one = pos(); op('layer', op='ADD'); stroke('CLAY', dy=70); two = pos(); assert [l.name for l in L] == ['Layer 1', 'Layer 2']
    yield; shot('panel')
    L[1].visible = False; close(pos(), one); L[1].visible = True; L[0].strength = 0; L[1].strength = 0; close(pos(), base)
    L[0].strength = 1; L[1].strength = 1; close(pos(), two); L[0].name = 'Pores'; assert cur().eng.layers()[0][1] == 'Pores'
    W = bpy.context.window_manager; W.native_sculpt_layer_index = 0; op('layer', op='UP'); assert [l.name for l in L] == ['Layer 2', 'Pores']; close(pos(), two)
    W.native_sculpt_layer_index = 1; op('layer', op='MERGE'); assert len(L) == 1; close(pos(), two)
    op('layer', op='DELETE'); assert len(L) == 0; close(pos(), base, 4e-6); op('undo'); assert len(L) == 1; close(pos(), two, 4e-6)
    n = cur().eng.info['recording']; op('layer', op='RECORD'); assert cur().eng.info['recording'] != n
    cur().eng.set_level(1); op('delete_higher'); op('undo'); redraw(); assert cur().eng.info['level'] == 1; cur().eng.set_level(3); close(pos(), two, 4e-6)


def test_draws_in_every_shading_and_ortho():
    fresh(12, 3); stroke(); v = view3d()
    for sh in ('WIREFRAME', 'SOLID', 'MATERIAL', 'SOLID'): v['space_data'].shading.type = sh; redraw(3); yield
    front_view(ortho=True); yield from UI().drag(line(dy=40)); redraw(); assert cur().eng.info['undo'] == 5; shot('ortho')


run(run_tests([v for k, v in list(globals().items()) if k.startswith('test_') and callable(v)]))
