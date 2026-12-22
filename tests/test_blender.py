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


def test_morph_panel_and_brush():
    o = fresh(12, 2); front_view(); ui = UI(); e = cur().eng; W = bpy.context.window_manager; p0 = pos(); st().brush = 'MORPH'
    yield from ui.drag(line()); assert (pos() == p0).all() and not cur().stroking  # nothing stored: a warning, no stroke
    op('morph', op='STORE'); st().brush = 'DRAW'; yield from ui.drag(line()); p1 = pos(); hit = np.abs(p1 - p0).max(1) > 0; assert hit.any()
    ui.key('EIGHT'); yield; yield; assert st().brush == 'MORPH'; st().strength = 1; st().size = 120
    yield from ui.drag(line(), alt=True); assert np.linalg.norm(pos() - p0, axis=1).max() > np.linalg.norm(p1 - p0, axis=1).max(), 'alt'; op('undo')
    for _ in range(4): yield from ui.drag(line(-20, 0, 14))
    assert np.abs(pos() - p0).max() < np.abs(p1 - p0).max() * .02; [op('undo') for _ in range(4)]; assert (pos() == p1).all()
    op('morph', op='SWITCH'); assert (pos() == p0).all(); op('morph', op='SWITCH'); assert (pos() == p1).all()
    n = e.info['undo']; assert W.native_sculpt_morph == 0
    for v in (10, 60, 50): W.native_sculpt_morph = v
    assert W.native_sculpt_morph == 50 and e.info['undo'] == n + 1; close(pos(), (p0 + p1) / 2, 1e-6)
    stroke(dy=90); assert W.native_sculpt_morph == 0; op('undo'); op('undo'); assert (pos() == p1).all()
    k = len(bpy.data.objects); op('morph', op='DIFF'); assert len(bpy.data.objects) == k + 1
    x = next(q for q in bpy.data.objects if q != o); valid(x.data); assert not x.visible_get() and len(x.data.polygons) > 10
    assert cur() and cur().obj == o; shot('morph_panel')
    S().end(); bpy.context.view_layer.objects.active = o; op('start'); assert cur().morph_here(); op('morph', op='SWITCH'); close(pos(), p0, 4e-6)
    op('morph', op='DELETE'); assert cur().eng.info['morph_level'] == -1; redraw()


def test_subdivision_panel():
    o = fresh(12, 0); W = bpy.context.window_manager; st().divide_smooth = False; op('divide'); st().divide_smooth = True; op('divide'); op('divide')
    assert W.native_sculpt_level == 4; W.native_sculpt_level = 2; redraw(); assert cur().eng.info['level'] == 1
    W.native_sculpt_level = 9; assert W.native_sculpt_level == 4; top = pos(); W.native_sculpt_level = 1; low = pos(); op('cage'); assert (pos() != low).any(); redraw()
    W.native_sculpt_level = 4; close(pos(), top, 6e-6); assert not bpy.ops.native_sculpt.cage.poll(); shot('levels_panel')


def textured(n=6):
    clear(); o = cube_sphere(n); me = o.data; uv = me.uv_layers.new(name='UVMap'); r = np.random.default_rng(3)
    uv.uv.foreach_set('vector', r.random(len(me.loops) * 2).astype(np.float32))
    for i in range(2): me.materials.append(bpy.data.materials.new(f'M{i}'))
    me.polygons.foreach_set('material_index', (np.arange(len(me.polygons)) % 2).astype(np.int32))
    g = o.vertex_groups.new(name='G'); g.add(list(range(0, len(me.vertices), 2)), .5, 'REPLACE'); return o


def uvs(me): a = np.empty(len(me.loops) * 2, np.float32); me.uv_layers[0].uv.foreach_get('vector', a); return a
def mats(me): a = np.empty(len(me.polygons), np.int32); me.polygons.foreach_get('material_index', a); return a


def test_delete_lower_keeps_mesh_data():
    o = fresh(obj=textured, levels=3); orig = len(o.data.vertices); cur().eng.set_level(2); stroke(); cur().flush(); u, m = uvs(o.data), mats(o.data)
    cur().eng.set_level(3); stroke(dy=40); top = pos(); cur().eng.set_level(2); op('delete_lower'); i = cur().eng.info; assert i['levels'] == 2 and i['level'] == 0
    cur().flush(); valid(o.data); assert (uvs(o.data) == u).all() and (mats(o.data) == m).all() and o.data.native_sculpt.level == 0; close(coords(o), pos(), 0)
    op('level', delta=1); redraw(); close(pos(), top, 6e-6); cur().flush(); valid(o.data); assert len(o.data.materials) == 2 and o.data.uv_layers
    bpy.ops.wm.save_as_mainfile(filepath=BLEND); op('undo'); cur().flush(); valid(o.data); assert cur().eng.info['levels'] == 4
    cur().eng.set_level(0); cur().flush(); assert len(o.data.vertices) < orig or orig == len(o.data.vertices); assert o.vertex_groups[0].weight(0) == .5 and len(o.data.polygons) == 216
    op('redo'); redraw(); cur().flush(); close(coords(o), cur().eng.positions()[:] if cur().eng.info['level'] else pos(), 0); valid(o.data)
    bpy.ops.wm.open_mainfile(filepath=BLEND); yield; o = bpy.data.objects['Sphere']; close(coords(o), top, 6e-6); bpy.context.view_layer.objects.active = o
    op('start'); assert cur().eng.info['levels'] == 2; op('level', delta=-1); S().end(); assert (uvs(o.data) == u).all(); valid(o.data)


def test_reconstruct_keeps_mesh_data():
    def flat():
        o = textured(); op('start'); op('divide'); op('divide'); S().end(); d = o.data.native_sculpt; d.blob = d.base = None; d.level = 0
        g = o.vertex_groups.new(name='W'); g.add(list(range(len(o.data.vertices))), .25, 'REPLACE'); return o
    o = fresh(obj=flat, levels=0); want = coords(o); n = len(want); u = uvs(o.data)
    op('reconstruct'); op('reconstruct'); assert cur().eng.info['levels'] == 3
    try: r = op('reconstruct')
    except RuntimeError: r = {'CANCELLED'}
    assert r == {'CANCELLED'} or cur().eng.info['levels'] == 4
    while cur().eng.info['levels'] > 3: op('undo')
    stroke(); full = pos(); cur().flush(); valid(o.data); assert len(o.data.vertices) == n and len(o.data.materials) == 2; close(coords(o), full, 0)
    cur().eng.set_level(0); S().end(); me = o.data; valid(me); assert len(me.polygons) == 216 and o.vertex_groups['W'].weight(5) == .25
    assert np.isin(np.round(uvs(me), 5), np.round(u, 5)).all() and np.bincount(mats(me)).tolist() == [108, 108]
    op('start'); cur().eng.set_level(2); close(pos(), full, 6e-6); S().end(); valid(o.data)
    # Undoing it all gives back the flat mesh with its own data.
    o = fresh(obj=flat, levels=0); u = uvs(o.data); want = coords(o); op('reconstruct'); stroke(); cur().flush(); op('undo'); op('undo'); assert cur().eng.info['levels'] == 1
    S().end(); valid(o.data); close(coords(o), want, 0); assert (uvs(o.data) == u).all() and o.vertex_groups['W'].weight(5) == .25


def test_blender_undo_across_reconstruct():
    def flat():
        clear(); o = cube_sphere(6); op('start'); op('divide'); S().end(); d = o.data.native_sculpt; d.blob = d.base = None; d.level = 0; return o
    o = fresh(obj=flat, levels=0); bpy.ops.ed.undo_push(message='a'); op('reconstruct'); stroke(); cur().flush(); bpy.ops.ed.undo_push(message='b'); want = pos()
    bpy.ops.ed.undo(); yield; close(pos(), want); cur().flush(); o = cur().obj; valid(o.data); close(coords(o), want, 0)
    op('level', delta=-1); op('delete_higher'); cur().flush(); valid(o.data); S().end(); assert len(o.data.polygons) == 216


def test_blender_level_limit():
    o = fresh(obj=textured, levels=3); o.native_sculpt_write_level = 2; stroke('CLAY'); full = pos(); n = cur().eng.info['undo']; cur().flush()
    assert cur().eng.info['level'] == 3 and (pos() == full).all() and cur().eng.info['undo'] == n
    valid(o.data); assert len(o.data.polygons) == 216 * 4 and len(o.data.materials) == 2 and np.bincount(mats(o.data)).tolist() == [432, 432]
    v = cur().eng.info['version']; assert not cur().flush() and cur().eng.info['version'] == v  # nothing left to write
    W = bpy.context.window_manager; op('morph', op='STORE'); stroke(dy=60); W.native_sculpt_morph = 40; cur().flush(); assert W.native_sculpt_morph == 40
    W.native_sculpt_morph = 0; op('undo'); full = pos()
    bpy.ops.wm.save_as_mainfile(filepath=BLEND); bpy.ops.wm.open_mainfile(filepath=BLEND); yield
    o = bpy.data.objects['Sphere']; bpy.context.view_layer.objects.active = o; assert len(o.data.polygons) == 216 * 4
    # The sculpt opens on its own level; a move of the written mesh carries the detail along.
    op('start'); assert cur().eng.info['level'] == 3; close(pos(), full, 6e-6); S().end()
    for x in o.data.vertices: x.co.z += .5
    o.data.update(); op('start'); assert not cur().note and cur().eng.info['level'] == 3; d = pos() - full; assert abs(d[:, 2] - .5).max() < 2e-3 and abs(d[:, :2]).max() < 2e-3
    # Levels are renumbered: level 2 becomes level 1 when level 1 goes, and back.
    op('level', delta=-1); op('level', delta=-1); op('delete_lower'); assert o.native_sculpt_write_level == 1; op('level', delta=1); cur().flush(); valid(o.data)
    assert len(o.data.polygons) == 216 * 4 and cur().eng.info['level'] == 1; op('level', delta=-1); op('reconstruct'); assert o.native_sculpt_write_level == 2
    o.native_sculpt_write_level = 0; cur().eng.set_level(3); S().end(); assert len(o.data.polygons) == 216 * 64; valid(o.data)
    # Limit 1 writes the original mesh.
    o = fresh(12, 2); n = len(o.data.vertices); o.native_sculpt_write_level = 1; stroke(); S().end(); assert o.data.native_sculpt.level == 0 and len(o.data.polygons) == 864; valid(o.data)


def test_engine_drawing_matches_python_drawing():
    def image():
        redraw(2); p = shot('draw_cmp'); i = bpy.data.images.load(p, check_existing=False); a = np.empty(len(i.pixels), np.float32); i.pixels.foreach_get(a); bpy.data.images.remove(i); return a
    fresh(24, 4); stroke('CLAY'); stroke('MASK', dy=70); r = cur().renderer
    if not r.native: return
    for dist in (1.6, 4, 14):  # near, whole object, coarse index buffers
        front_view(dist); redraw(); a = image(); assert r.native; r.native = False; redraw(); b = image(); r.native = True
        assert a.std() > .01 and np.abs(a - b).max() < .02, dist
        yield
    # Undo, level changes and new levels all reach the buffers.
    for f in (lambda: op('undo'), lambda: op('level', delta=-1), lambda: op('delete_higher'), lambda: op('divide'), lambda: stroke()):
        f(); front_view(2.6); redraw(); a = image(); r.native = False; r.levels = {}; b = image(); r.native = True; assert np.abs(a - b).max() < .02
        yield


def test_draws_in_every_shading_and_ortho():
    fresh(12, 3); stroke(); v = view3d()
    for sh in ('WIREFRAME', 'SOLID', 'MATERIAL', 'SOLID'): v['space_data'].shading.type = sh; redraw(3); yield
    front_view(ortho=True); yield from UI().drag(line(dy=40)); redraw(); assert cur().eng.info['undo'] == 5; shot('ortho')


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
    bpy.context.scene.native_sculpt.brush = 'DRAW'; S().end(); assert len(bpy.context.active_object.data.polygons) == n


def test_trim_gestures():
    o = fresh(12, 3); ui = UI(); e = cur().eng; n = e.info['faces']; st().cut_tool = 'TRIM_LINE'; x, y = center(); line_ = [(x - 200, y), (x, y + 5), (x + 200, y + 10)]
    yield from ui.drag(line_, **HELD); assert e.info['faces'] == n and e.info['levels'] == 4 and not cur().stroking, 'refused with levels'
    op('single_level'); assert e.info['levels'] == 1; ui.move(*line_[0], **HELD); yield; ui.ev('LEFTMOUSE', 'PRESS', **HELD); yield; ui.move(*line_[2], **HELD); yield; shot('trim_line'); ui.ev('LEFTMOUSE', 'RELEASE', **HELD); yield
    z = pos()[:, 2]; assert e.info['faces'] != n and z.min() > -.2 and z.max() > .9, (z.min(), z.max()); shot('trimmed'); cur().flush(); valid(o.data); assert closed(o.data); close(coords(o), pos(), 0)
    stroke('CLAY', dy=60); op('undo'); ui.key('Z', ctrl=True); yield; yield; assert e.info['faces'] == n; yield from ui.drag(line_, alt=True, **HELD); z = pos()[:, 2]; assert z.max() < .2 and z.min() < -.9
    op('undo'); st().cut_tool = 'TRIM_RECT'; yield from ui.drag(box(70, 50), **HELD); assert np.abs(pos()[:, [0, 2]]).max() < .7; cur().flush(); valid(o.data); assert closed(o.data)
    op('divide'); stroke('CLAY', size=30); S().end(); valid(o.data); assert closed(o.data); op('start'); assert cur().eng.info['levels'] == 2
    fresh(12, 2); op('single_level'); e = cur().eng; st().cut_tool = 'SLICE_LINE'; yield from ui.drag(line_, **HELD); m = e.info['faces']; assert e.info['hidden'] == 0
    yield from ui.drag([(x, y + 60), (x, y + 60)], **HELD); assert 0 < e.info['hidden'] < m, 'a click isolates one part'; shot('sliced')
    op('hide', op='DELETE'); cur().flush(); valid(cur().obj.data); assert closed(cur().obj.data) and pos()[:, 2].min() > -.2
    bpy.ops.wm.save_as_mainfile(filepath=BLEND); op('undo'); op('undo'); op('undo'); cur().flush(); valid(cur().obj.data); assert e.info['levels'] == 1
    bpy.ops.wm.open_mainfile(filepath=BLEND); yield; o = bpy.data.objects['Sphere']; assert closed(o.data); bpy.context.view_layer.objects.active = o; op('start'); assert len(pos()) == len(o.data.vertices)


def test_cut_keeps_mesh_data():
    def smooth_uv():
        o = textured(); a = np.empty(len(o.data.loops), np.int32); o.data.loops.foreach_get('vertex_index', a); o.data.uv_layers[0].uv.foreach_set('vector', (coords(o)[a][:, [0, 2]] * .4 + .5).ravel()); return o
    o = fresh(obj=smooth_uv, levels=2); op('single_level'); cur().flush(); ui = UI(); x, y = center(); st().cut_tool = 'TRIM_LINE'
    yield from ui.drag([(x - 200, y), (x, y), (x + 200, y + 10)], **HELD); yield from ui.drag([(x + 20, y + 200), (x + 20, y), (x + 20, y - 200)], alt=True, **HELD); cur().flush(); me = o.data; valid(me)
    assert closed(me) and len(me.materials) == 2 and me.uv_layers and set(np.unique(mats(me))) == {0, 1}
    a = np.empty(len(me.loops), np.int32); me.loops.foreach_get('vertex_index', a); u = uvs(me).reshape(-1, 2); has = (u != 0).any(1)  # caps have none
    d = np.abs(u - (coords(o)[a][:, [0, 2]] * .4 + .5)).max(1)[has]; assert has.mean() > .3 and d.max() < .05, (has.mean(), d.max())
    op('undo'); op('undo'); cur().flush(); valid(o.data); assert (mats(o.data) >= 0).all() and o.data.uv_layers; op('redo'); cur().flush(); valid(o.data); assert closed(o.data) and len(o.data.materials) == 2
    # Without anything to carry over, the materials still stay.
    o = fresh(12, 1); o.data.materials.append(bpy.data.materials.new('One')); cur().flush(force=True); op('single_level'); yield from ui.drag([(x - 200, y), (x, y), (x + 200, y + 10)], **HELD); S().end(); valid(o.data); assert closed(o.data) and len(o.data.materials) == 1


# ---------------------------------------------------------------- 0.6: BBrush controls, mask shapes, polygroups

def pixels(name):
    q = shot(name); i = bpy.data.images.load(q, check_existing=False); a = np.empty(len(i.pixels), np.float32); i.pixels.foreach_get(a)
    w, h = i.size; bpy.data.images.remove(i); return a.reshape(h, w, 4)[..., :3]


def test_remesh():
    o = fresh(12, 2); ui = UI(); st().remesh_res = 90; st().remesh_drag = False; me = o.data; e = cur().eng
    front_view(6); redraw(); miss = [(12, 12), (30, 30), (60, 50)]
    yield from ui.drag(miss, ctrl=True); assert e.info['levels'] == 3, 'off: only the mask is cleared'
    assert op('remesh') == {'FINISHED'} and st().remesh_drag and e.info['levels'] == 1; n = e.info['undo']; assert op('remesh') == {'CANCELLED'} and e.info['undo'] == n
    front_view(); stroke('HOOK', size=70, strength=1); front_view(6); redraw(); a = e.info['stack']; sculpt_view(e, o); e.mask_shape([(0, 0), (2000, 0), (2000, 2000), (0, 2000)]); assert e.has_mask()
    yield from ui.drag(miss, ctrl=True); assert not e.has_mask() and e.info['stack'] == a, 'the first drag clears the mask'
    yield from ui.drag(miss, ctrl=True); assert e.info['stack'] != a; shot('remesh'); cur().flush(); valid(o.data); assert closed(o.data) and len(o.data.vertices) == e.info['verts']; close(coords(o), pos(), 0)
    ui.key('Z', ctrl=True); yield; yield; assert e.info['stack'] == a; ui.key('Z', ctrl=True, shift=True); yield; yield; assert e.info['stack'] != a
    op('divide'); stroke('CLAY'); yield from ui.drag(miss, ctrl=True); assert e.info['levels'] == 2, 'dividing ends it'; p = pos(); S().end(); assert closed(o.data); op('start'); close(pos(), p); assert cur().eng.info['levels'] == 2


def test_remesh_carries_data():
    def obj():
        o = cube_sphere(12); me = o.data
        for name in ('a', 'b'): me.materials.append(bpy.data.materials.new(name))
        x = np.array([p.center.x for p in me.polygons]); me.polygons.foreach_set('material_index', (x > 0).astype(np.int32))
        c = me.color_attributes.new('Col', 'FLOAT_COLOR', 'POINT'); k = np.ones((len(me.vertices), 4), np.float32); k[:, 0] = coords(o)[:, 0] > 0; c.data.foreach_set('color', k.ravel())
        g = o.vertex_groups.new(name='right'); g.add([v.index for v in me.vertices if v.co.x > 0], 1.0, 'REPLACE'); return o
    for levels in (0, 2):
        o = fresh(levels=levels, obj=obj); st().remesh_res = 70; op('remesh'); S().end(); me = o.data; valid(me); assert closed(me) and len(me.materials) == 2
        x = np.array([p.center.x for p in me.polygons]); m = np.array([p.material_index for p in me.polygons]); assert (m[x > .2] == 1).all() and (m[x < -.2] == 0).all()
        if levels: continue
        k = np.empty(len(me.vertices) * 4, np.float32); me.color_attributes['Col'].data.foreach_get('color', k); k = k.reshape(-1, 4)[:, 0]; x = coords(o)[:, 0]; assert k[x > .2].min() > .99 and k[x < -.2].max() < .01
        w = np.array([sum(g.weight for g in v.groups) for v in me.vertices]); assert w[x > .2].min() > .99 and w[x < -.2].max() < .01


def test_mask_gestures():
    fresh(12, 3); front_view(5); ui = UI(); e = cur().eng; p = pos(); M = lambda: e.mask_values().copy()
    yield from ui.drag([(40, 40), *[(center()[0] * t, center()[1] * t) for t in (.3, .6, 1)]], ctrl=True); a = M(); assert 0 < a.sum() < len(a) and set(np.unique(a)) == {0, 1}, 'rectangle from empty space'
    n = e.info['undo']; yield from ui.drag([(20, 20), (30, 40), (60, 60)], ctrl=True); assert M().max() == 0, 'missing the sculpt clears'; ui.key('Z', ctrl=True); yield; yield; assert (M() == a).all() and e.info['undo'] == n
    yield from ui.drag([center(), center()], ctrl=True); b = M(); assert ((b > 0) & (b < 1)).any(), 'click blurs'
    yield from ui.drag([center(), center()], ctrl=True, alt=True); c = M(); mid = lambda m: ((m > .1) & (m < .9)).sum(); assert mid(c) < mid(b), 'alt click sharpens'
    op('mask', op='CLEAR'); st().mask_tool = 'LASSO'; x, y = center(); yield from ui.drag([(x + 60 * np.cos(t), y + 60 * np.sin(t)) for t in np.linspace(0, 6, 20)], ctrl=True); d = M(); assert 0 < d.sum() < len(d) / 2
    ui.key('EQUAL', ctrl=True); yield; yield; g = M(); assert g.sum() > d.sum(); ui.key('MINUS', ctrl=True); yield; yield; assert M().sum() < g.sum()
    yield from ui.drag(box(200, 200), ctrl=True, alt=True); assert M().sum() < d.sum(); st().mask_tool = 'BRUSH'; assert (pos() == p).all() and not cur().stroking


def test_polygroup_controls():
    o = fresh(12, 3); front_view(5); ui = UI(); e = cur().eng; x, y = center(); n = e.info['faces']; ui.move(x, y); yield; yield; r = view3d()['region']; shown = lambda n: pixels(n)[r.y + int(y) - 200:r.y + int(y) + 200, r.x + int(x) - 200:r.x + int(x) + 200]; plain = shown('groups_none')  # without the panels; the pointer is in the picture
    yield from ui.drag([(x + 10, 20), (x + 100, y), (2 * x - 20, 2 * y - 20)], ctrl=True); ui.move(x, y); yield; ui.key('W', ctrl=True); yield; yield; assert e.info['grouped'] and not e.has_mask(); g = e.groups().copy(); assert set(np.unique(g)) == {0, 1}
    colored = shown('groups_shown')
    if cur().renderer.native: assert np.abs(colored - plain).max() > .1; st().show_groups = False; redraw(); assert np.abs(shown('groups_off') - plain).max() < .02; st().show_groups = True
    yield from ui.drag([(x + 60, y), (x + 60, y)], **HELD); assert e.info['hidden'] == (g == 0).sum(), 'isolates the polygroup'; shot('groups_isolated')
    yield from ui.drag([(20, 20), (20, 20)], **HELD); assert e.info['hidden'] == 0
    op('divide'); redraw(); assert (e.groups() == np.repeat(g, 4)).all(); S().end(); bpy.context.view_layer.objects.active = o; op('start'); assert (cur().eng.groups() == np.repeat(g, 4)).all(); redraw()
    op('group', op='PARTS'); assert set(np.unique(cur().eng.groups())) == {1}; op('group', op='CLEAR'); assert not cur().eng.info['grouped']; redraw()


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
    st().alpha = i; st().size = 100; x, y = center(); yield from ui.drag([(x, y), (x, y)]); m = np.abs(pos() - p).max(1) > 1e-6; assert m.any() and p[m][:, 0].min() > -.05, p[m][:, 0].min(); op('undo')
    a[:, :, :3] = 1; i.pixels.foreach_set(a.ravel()); i.update(); yield from ui.drag([(x, y), (x, y)]); assert p[np.abs(pos() - p).max(1) > 1e-6][:, 0].min() < -.1, 'changed images are taken over'; op('undo')
    bpy.data.images.remove(i); yield from ui.drag([(x, y), (x, y)]); assert cur().alpha is None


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


run(run_tests([v for k, v in list(globals().items()) if k.startswith('test_') and callable(v)]))
