# SPDX-License-Identifier: GPL-3.0-or-later
"""Sculpt booleans: like Boolean modifiers, but for sculpts, and done by the engine. They are set up in Object Mode with
the keys of Hard Ops and listed in the Modifiers tab. While an object has some, its session goes on in Object Mode (see
session.holds), so that Blender does not have to handle the dense mesh."""
import bpy
import numpy as np
from bpy.props import EnumProperty, IntProperty
from bpy_extras.view3d_utils import region_2d_to_origin_3d, region_2d_to_vector_3d
from mathutils import Vector

from . import meshio, session
from .engine import EngineError
from .ops import _key, _keys
from .props import BOOLEAN_ITEMS

# Hard Ops' operators, whose keys are used, and the keys without it.
KEYS = {'UNION': ('hops.bool_union_hotkey', 'EQUAL', False), 'SUBTRACT': ('hops.bool_difference_hotkey', 'MINUS', False),
        'INTERSECT': ('hops.bool_intersect_hotkey', 'EIGHT', False), 'SLICE': ('hops.slash_hotkey', 'SLASH', False),
        'INSET': ('hops.bool_inset', 'SLASH', True)}
LEAST = 128  # resolution of a boolean on a coarse sculpt
NAME = {i[0]: i[1] for i in BOOLEAN_ITEMS}
ICON = {i[0]: i[3] for i in BOOLEAN_ITEMS}


# ---------------------------------------------------------------------- which object

def is_sculpt(o):
    """Was it sculpted with the engine?"""
    if o is None or o.type != 'MESH':
        return False
    d = o.data.native_sculpt
    return d.real is not None or d.stack != ''


def owner(cutter):
    """The object that has a boolean with this one."""
    for o in bpy.context.view_layer.objects:
        if session.pending(o) and any(b.object == cutter for b in o.native_sculpt_booleans):
            return o
    return None


def target(context):
    """The sculpt that is meant, and the objects to use on it: the active object and the other selected ones, or the sculpt
    that a selected cutter belongs to."""
    a = context.active_object
    if a is None or context.mode != 'OBJECT':
        return None, []
    others = [o for o in context.selected_objects if o != a and o.type == 'MESH']
    if is_sculpt(a):
        if others:
            return a, others
        if session.pending(a):
            return a, []
    if a.type == 'MESH' and a.select_get():
        mine = others + [a]
        o = owner(a)
        if o and o not in mine and all(any(b.object == c for b in o.native_sculpt_booleans) for c in mine):
            return o, mine
    return None, []


def listed(context):
    """The sculpt whose list is shown: that of the active object, or the one the active object is used on."""
    a = context.active_object
    return a if session.pending(a) else owner(a) if a else None


def dress(b):
    """Show a cutter as one."""
    o = b.object
    b.display, b.render = o.display_type, o.hide_render
    o.display_type, o.hide_render = 'WIRE', True


def undress(b):
    o = b.object
    if o and b.display and owner(o) is None:
        o.display_type, o.hide_render = b.display, b.render


def drop(o, i):
    """Take a boolean off the list. Returns its object."""
    b = o.native_sculpt_booleans[i]
    c, display, render = b.object, b.display, b.render
    o.native_sculpt_booleans.remove(i)
    o.native_sculpt_boolean = max(0, min(o.native_sculpt_boolean, len(o.native_sculpt_booleans) - 1))
    if c and display and owner(c) is None:
        c.display_type, c.hide_render = display, render
    return c


def add(o, cutter, op):
    """Returns whether it is a new one. An object that is there already gets the other operation."""
    L = o.native_sculpt_booleans
    b = next((b for b in L if b.object == cutter), None)
    new = b is None
    if new:
        b = L.add()
        b.object = cutter
        b.depth = max(1e-5, 0.02 * max(o.dimensions))
        other = next((x for p in bpy.data.objects if p.type == 'MESH' for x in p.native_sculpt_booleans
                      if x.object == cutter and x.display), None)
        if other:
            b.display, b.render = other.display, other.render
        else:
            dress(b)
        o.native_sculpt_boolean = len(L) - 1
    b.op = op
    return new


# ---------------------------------------------------------------------- the engine

def resolution(s):
    """Lattice steps along the longest side for faces as large as those of the sculpt. May be more than there can be."""
    o = s.obj
    if o.native_sculpt_boolean_res:
        return o.native_sculpt_boolean_res
    me, i = s.mesh, s.eng.info
    n = len(me.polygons)
    pick = range(n) if n <= 4096 else np.random.default_rng(0).integers(0, n, 4096).tolist()
    area = sum(me.polygons[k].area for k in pick) / len(pick) * n
    faces = i['corners'] / 4 * 4 ** (i['levels'] - 1 - i['level'])
    b = s.eng.bounds()
    side = float(max(b[3:] - b[:3]))
    # Surfaces that lie askew in the lattice get more faces than fit on them, on average half as many again.
    res = side / (1.5 * area / faces) ** 0.5 if area > 0 else LEAST
    # The same as before keeps all points away from the cut where they are.
    if s.res and abs(res / s.res - 1) < 0.25:
        return s.res
    return max(LEAST, round(res))


def inset_tool(s, b, res):
    """The part of the cutter that is not deeper in the sculpt than the depth of the inset. res 0: exact."""
    o, me = s.obj, None
    shape, matrix = s._shape(b.object)
    inner = tool = None
    try:
        shape.transform(matrix)
        if matrix.determinant() < 0:
            shape.flip_normals()
        me = s.mesh.copy()
        n = len(me.vertices) * 3
        co, no = np.empty(n, np.float32), np.empty(n, np.float32)
        me.vertices.foreach_get('co', co)
        me.vertex_normals.foreach_get('vector', no)
        no = no.reshape(-1, 3)
        if not res and len(me.polygons) < 4000000:  # at sharp corners the point has to go further for the same depth
            fn, cv = np.empty((len(me.polygons), 3), np.float32), np.empty(len(me.loops), np.int32)
            me.polygon_normals.foreach_get('vector', fn.ravel())
            me.loops.foreach_get('vertex_index', cv)
            d = (no[cv] * np.repeat(fn, np.diff(meshio.face_offsets(me)), 0)).sum(1)
            d = np.bincount(cv, d, len(no)) / np.maximum(1, np.bincount(cv, minlength=len(no)))
            no = no / np.clip(d, 0.3, 1)[:, None].astype(np.float32)
        me.vertices.foreach_set('co', co - no.ravel() * (b.depth / max(1e-9, o.matrix_world.median_scale)))
        me.update()
        inner, tool = meshio.create_engine(me), meshio.create_engine(shape, flat=True)
        if not res:
            tool.exact(inner, 'SUBTRACT')
            return tool
        q, e = s.eng.bounds(), tool.bounds()
        step = float(max(q[3:] - q[:3])) / res
        tool.boolean(inner, 'SUBTRACT', int(min(4096, max(LEAST, float(max(e[3:] - e[:3])) / step))))
        inner.free()
        inner = None
        return tool
    except (EngineError, MemoryError) as e:
        if tool:
            tool.free()
        if not res and 'nothing would be left' in str(e):
            raise EngineError('the two objects do not overlap') from None
        raise
    finally:
        if inner:
            inner.free()
        for m in (shape, me):
            if m:
                bpy.data.meshes.remove(m)


def new_object(s, like):
    """What the engine holds, as a new object next to the sculpt."""
    old, maps = like
    name = f'{s.obj.name} Slice'
    if maps:
        me = meshio.cut_base(s.eng, old)
        me.name = name
    else:
        me = bpy.data.meshes.new(name)
        meshio.write_base_topology(s.eng, me)
        for m in s.mesh.materials:
            me.materials.append(m)
    meshio.write_positions(s.eng, me)
    meshio.write_face_sets(s.eng, me)
    me.native_sculpt.stack = 'slice'  # a sculpt as well, see is_sculpt
    o = bpy.data.objects.new(name, me)
    for c in s.obj.users_collection:
        c.objects.link(o)
    o.matrix_world = s.obj.matrix_world
    return o


def apply_one(s, group, res):
    """Do booleans of the same kind at once. res 0: exact. Returns the new objects."""
    op, cutters = group[0].op, [b.object for b in group]
    if None in cutters:
        raise EngineError('The object of a boolean was deleted: remove it from the list')
    if op == 'INSET':
        tool = inset_tool(s, group[0], res)
        try:
            s._cut(lambda maps: s.eng.boolean(tool, 'SUBTRACT', res, None, maps) if res else s.eng.exact(tool, 'SUBTRACT', None, maps))
        finally:
            tool.free()
    elif op == 'SLICE':
        like = s.carried()
        state = s.eng.info['state']
        s.boolean(cutters, 'INTERSECT', res)
        try:
            o = new_object(s, like)
        finally:
            n = s.eng.info['levels']
            while s.eng.info['state'] > state and s.eng.undo():
                pass
            if s.eng.info['levels'] != n:
                s.renderer.drop_level(1)
        try:
            s.boolean(cutters, 'SUBTRACT', res)
        except (EngineError, MemoryError):
            me = o.data
            bpy.data.objects.remove(o)
            bpy.data.meshes.remove(me)
            raise
        return [o]
    else:
        s.boolean(cutters, op, res)
    return []


def groups(booleans):
    """In their order, neighbors that can be done at once together."""
    out = []
    for b in booleans:
        if out and out[-1][0].op == b.op and b.op in {'UNION', 'SUBTRACT'}:
            out[-1].append(b)
        else:
            out.append([b])
    return out


def ensure(o):
    """The session of the object, in Object Mode."""
    s = session.current
    if s and s.uid == o.session_uid and not s.sculpting:
        return s
    return session.start(o, sculpt=False, push=False)


# ---------------------------------------------------------------------- operators

class ObjectMode:
    @classmethod
    def poll(cls, context):
        s = session.current
        return context.mode == 'OBJECT' and context.scene.native_sculpt.enabled and not (s and (s.stroking or s.orphan))


class OnList(ObjectMode):
    @classmethod
    def poll(cls, context):
        return super().poll(context) and listed(context) is not None


class NS_OT_boolean(ObjectMode, bpy.types.Operator):
    bl_idname = 'native_sculpt.boolean'
    bl_label = 'Sculpt Boolean'
    op: EnumProperty(name='Operation', items=BOOLEAN_ITEMS, default='SUBTRACT')

    @classmethod
    def description(cls, context, p):
        return next(i[2] for i in BOOLEAN_ITEMS if i[0] == p.op) + '. Select the other objects first, then the sculpt'

    @classmethod
    def poll(cls, context):
        # Where this says no, the key goes on to Hard Ops.
        if not super().poll(context):
            return False
        o, cutters = target(context)
        return o is not None and o.native_sculpt_boolean_keys and bool(cutters)

    def execute(self, context):
        o, cutters = target(context)
        why = session.why_not(o)
        if why:
            self.report({'WARNING'}, why)
            return {'CANCELLED'}
        context.window.cursor_set('WAIT')
        try:
            s = ensure(o)
        except (EngineError, MemoryError) as e:
            self.report({'ERROR'}, str(e) or 'Not enough memory')
            return {'CANCELLED'}
        finally:
            context.window.cursor_set('DEFAULT')
        if s.note:
            self.report({'WARNING'}, s.note)
        for c in cutters:
            add(o, c, self.op)
        session.refresh()
        # As in Hard Ops: go on with the cutters, to move them.
        o.select_set(False)
        context.view_layer.objects.active = cutters[-1]
        s.push(f'Sculpt {NAME[self.op]}')
        session.redraw()
        return {'FINISHED'}


class NS_OT_boolean_apply(OnList, bpy.types.Operator):
    bl_idname = 'native_sculpt.boolean_apply'
    bl_label = 'Apply Sculpt Booleans'
    bl_description = 'Change the sculpt for good. Subdivision levels, layers and the morph target become part of the new mesh'
    index: IntProperty(default=-1, options={'SKIP_SAVE'})  # -1: all that are used

    def execute(self, context):
        o = listed(context)
        L = o.native_sculpt_booleans
        some = [L[self.index]] if 0 <= self.index < len(L) else [b for b in L if b.show]
        if not some:
            self.report({'INFO'}, 'No boolean is turned on')
            return {'CANCELLED'}
        done, new, error = [], [], ''
        context.window.cursor_set('WAIT')
        try:
            s = ensure(o)
            i = s.eng.info
            if i['hidden']:
                s.eng.show_all()
            want = 0 if o.native_sculpt_boolean_method == 'EXACT' else resolution(s)
            res = min(4096, want)
            for g in groups(some):
                new += apply_one(s, g, res)
                s.res = res or s.res
                done += [b.object.name for b in g]
        except (EngineError, MemoryError) as e:
            error = str(e) or 'Not enough memory'
        finally:
            context.window.cursor_set('DEFAULT')
        if error:
            self.report({'WARNING'}, error)
        if not done:
            return {'CANCELLED'}
        if want > 4096 and not o.native_sculpt_boolean_res:
            self.report({'WARNING'}, 'The sculpt is denser than booleans can be (resolution 4096), so it lost some detail')
        elif i['levels'] > 1 and not error:
            self.report({'INFO'}, 'The subdivision levels became one. Undo brings them back')
        for k in reversed(range(len(L))):
            if L[k].object and L[k].object.name in done:
                c = drop(o, k)
                if owner(c) is None:
                    c.select_set(False)
                    c.hide_set(True)
        for x in context.selected_objects:
            x.select_set(False)
        o.select_set(True)
        context.view_layer.objects.active = o
        for x in new:
            x.select_set(True)
        finish(s, o, self.bl_label)
        return {'FINISHED'}


def finish(s, o, message):
    """After a change to the list: write the sculpt, and give the object back to Blender when nothing is left on it."""
    s.flush()
    if session.pending(o):
        s.fit_again()
        s.push(message)
    else:
        session.end()
        bpy.ops.ed.undo_push(message=message)
    session.redraw()


class NS_OT_boolean_remove(OnList, bpy.types.Operator):
    bl_idname = 'native_sculpt.boolean_remove'
    bl_label = 'Remove Sculpt Boolean'
    bl_description = 'Take the boolean off the sculpt. Its object stays'
    index: IntProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        o = listed(context)
        if not 0 <= self.index < len(o.native_sculpt_booleans):
            return {'CANCELLED'}
        s = session.current
        drop(o, self.index)
        if s and s.uid == o.session_uid:
            finish(s, o, self.bl_label)
        else:
            bpy.ops.ed.undo_push(message=self.bl_label)
        return {'FINISHED'}


class NS_OT_boolean_move(OnList, bpy.types.Operator):
    bl_idname = 'native_sculpt.boolean_move'
    bl_label = 'Move Sculpt Boolean'
    bl_description = 'Change the order in which the booleans are applied'
    index: IntProperty(options={'SKIP_SAVE'})
    way: IntProperty(default=1, options={'SKIP_SAVE'})

    def execute(self, context):
        L, to = listed(context).native_sculpt_booleans, self.index + self.way
        if not (0 <= self.index < len(L) and 0 <= to < len(L)):
            return {'CANCELLED'}
        L.move(self.index, to)
        bpy.ops.ed.undo_push(message=self.bl_label)
        return {'FINISHED'}


def modifiers(o):
    """Boolean modifiers that sculpt booleans can replace."""
    return [m for m in o.modifiers if m.type == 'BOOLEAN' and m.operand_type == 'OBJECT' and m.object and m.object.type == 'MESH']


class NS_OT_boolean_import(ObjectMode, bpy.types.Operator):
    bl_idname = 'native_sculpt.boolean_import'
    bl_label = 'Take Over Boolean Modifiers'
    bl_description = 'Make sculpt booleans of the Boolean modifiers of this sculpt, which are slow on dense meshes'

    @classmethod
    def poll(cls, context):
        o = context.active_object
        return super().poll(context) and is_sculpt(o) and bool(modifiers(o)) and session.why_not(o) is None

    def execute(self, context):
        o = context.active_object
        found = [(m.name, m.object, {'DIFFERENCE': 'SUBTRACT'}.get(m.operation, m.operation), m.show_viewport) for m in modifiers(o)]
        for name, *_ in found:  # first, or Blender works them out again
            o.modifiers.remove(o.modifiers[name])
        try:
            s = ensure(o)
        except (EngineError, MemoryError) as e:
            self.report({'ERROR'}, str(e) or 'Not enough memory')
            bpy.ops.ed.undo_push(message=self.bl_label)
            return {'CANCELLED'}
        for _, c, op, show in found:
            add(o, c, op)
            o.native_sculpt_booleans[o.native_sculpt_boolean].show = show
        session.refresh()
        s.push(self.bl_label)
        return {'FINISHED'}


def cage_at(context, xy, near=8):
    """The dense cutter whose cage has a line under the pointer."""
    s, r = session.current, context.region
    best, least = None, near * context.preferences.system.ui_scale
    for _, o, c in s.preview.cages() if s.renderer.preview else ():
        if o.display_type != 'BOUNDS' or o.hide_select or not o.visible_in_viewport_get(context.space_data):
            continue
        m = np.array(context.region_data.perspective_matrix @ o.matrix_world)
        p = np.c_[c.lines, np.ones(len(c.lines))] @ m.T
        w = p[:, 3].reshape(-1, 2).min(1)
        q = ((p[:, :2] / np.maximum(p[:, 3:], 1e-9) + 1) / 2 * (r.width, r.height)).reshape(-1, 2, 2)[w > 1e-9]
        if not len(q):
            continue
        a, d = q[:, 0], q[:, 1] - q[:, 0]
        t = np.clip(((xy - a) * d).sum(1) / np.maximum((d * d).sum(1), 1e-9), 0, 1)
        k = np.linalg.norm(a + d * t[:, None] - xy, axis=1).min()
        if k < least:
            best, least = o, k
    return best


class NS_OT_select(ObjectMode, bpy.types.Operator):
    """Blender does not see the sculpt while the engine draws it in Object Mode."""
    bl_idname = 'native_sculpt.select'
    bl_label = 'Select Sculpt'
    bl_options = {'INTERNAL'}
    toggle: bpy.props.BoolProperty(options={'SKIP_SAVE'})
    extend: bpy.props.BoolProperty(options={'SKIP_SAVE'})
    deselect: bpy.props.BoolProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        s = session.current
        return (super().poll(context) and s is not None and not s.sculpting and context.region_data is not None
                and s.obj is not None and s.attached() and s.obj.visible_in_viewport_get(context.space_data)
                and not s.obj.hide_select)

    def invoke(self, context, event):
        s, r, rd = session.current, context.region, context.region_data
        o, xy = s.obj, (event.mouse_region_x, event.mouse_region_y)
        s.renderer.update()
        s.eng.set_view(rd.perspective_matrix @ o.matrix_world, r.width, r.height)
        own = s.eng.raycast(*xy)
        a, way = region_2d_to_origin_3d(r, rd, xy), region_2d_to_vector_3d(r, rd, xy)
        hit, place, _, _, front, _ = context.scene.ray_cast(context.evaluated_depsgraph_get(), a, way)
        caged = {c.session_uid for _, c, _ in s.preview.cages() if c.display_type == 'BOUNDS'} if s.renderer.preview else set()
        cutter = cage_at(context, xy) if not hit or front.session_uid in caged else None
        if cutter:
            o = cutter
        elif own is None:
            return {'PASS_THROUGH'}
        elif hit and front.session_uid not in caged and (place - a).dot(way) < (o.matrix_world @ Vector(own[:3].tolist()) - a).dot(way):
            return {'PASS_THROUGH'}  # something is in front
        if self.deselect or self.toggle and o.select_get() and context.active_object == o:
            o.select_set(False)
        else:
            if not (self.toggle or self.extend):
                for x in context.selected_objects:
                    x.select_set(False)
            o.select_set(True)
            context.view_layer.objects.active = o
        bpy.ops.ed.undo_push(message='Select')
        session.redraw()
        return {'FINISHED'}


# ---------------------------------------------------------------------- panel and menu

class NS_UL_booleans(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index):
        r = layout.row(align=True)
        r.prop(item, 'op', text='', icon_only=True, emboss=False)
        c = item.object
        if c and c.name in context.view_layer.objects:
            r.prop(c, 'name', text='', emboss=False)
        else:
            r.label(text=c.name if c else 'Missing object', icon='ERROR')
        r.prop(item, 'show', text='', icon='RESTRICT_VIEW_OFF' if item.show else 'RESTRICT_VIEW_ON', emboss=False)

    def filter_items(self, context, data, prop):
        return [], []


class NS_PT_booleans(bpy.types.Panel):
    bl_label = 'Sculpt Booleans'
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'modifier'

    @classmethod
    def poll(cls, context):
        o = context.object
        return o is not None and o.type == 'MESH' and (is_sculpt(o) or owner(o) is not None)

    def draw(self, context):
        l, o = self.layout, context.object
        if not session.pending(o) and owner(o):  # a cutter
            o = owner(o)
            l.label(text=f'Used on {o.name}', icon='OBJECT_DATA')
        L, i = o.native_sculpt_booleans, o.native_sculpt_boolean
        if modifiers(o) and o == context.object:
            l.operator('native_sculpt.boolean_import', icon='MODIFIER')
        if not L:
            l.label(text='Select objects, then the sculpt', icon='INFO')
            l.prop(o, 'native_sculpt_boolean_keys')
            return
        r = l.row()
        r.template_list('NS_UL_booleans', '', o, 'native_sculpt_booleans', o, 'native_sculpt_boolean', rows=3)
        c = r.column(align=True)
        c.operator('native_sculpt.boolean_remove', text='', icon='REMOVE').index = i
        c.separator()
        for way, icon in ((-1, 'TRIA_UP'), (1, 'TRIA_DOWN')):
            p = c.operator('native_sculpt.boolean_move', text='', icon=icon)
            p.index, p.way = i, way
        l.use_property_split = True
        l.use_property_decorate = False
        if 0 <= i < len(L):
            l.prop(L[i], 'op')
            if L[i].op == 'INSET':
                l.prop(L[i], 'depth')
        l.row().prop(o, 'native_sculpt_boolean_method', expand=True)
        if o.native_sculpt_boolean_method == 'REMESH':
            l.prop(o, 'native_sculpt_boolean_res', text='Resolution' if o.native_sculpt_boolean_res else 'Auto Resolution')
        r = l.row(align=True)
        r.operator('native_sculpt.boolean_apply', text='Apply').index = i
        r.operator('native_sculpt.boolean_apply', text='Apply All').index = -1
        if context.mode != 'OBJECT':
            l.label(text='Apply them in Object Mode', icon='INFO')
        elif session.current and session.current.uid == o.session_uid and session.current.eng.info['levels'] > 1:
            l.label(text='Replaces the levels', icon='INFO')


def draw_apply(self, context):
    if listed(context) is not None:
        self.layout.separator()
        self.layout.operator('native_sculpt.boolean_apply', text='Sculpt Booleans')


# ---------------------------------------------------------------------- keys

def keys(kc):
    """The keys that Hard Ops has in the user's keymap. Ours come first, and let through what is not for a sculpt."""
    km = kc.keymaps.new('Object Mode', space_type='EMPTY')
    user = bpy.context.window_manager.keyconfigs.user.keymaps
    theirs = [k for k in user['Object Mode'].keymap_items if k.active] if 'Object Mode' in user else []
    for op, (idname, key, shift) in KEYS.items():
        found = [k for k in theirs if k.idname == idname and k.map_type == 'KEYBOARD']
        for k in found:
            _key(km, 'native_sculpt.boolean', k.type, {'op': op}, ctrl=k.ctrl, shift=k.shift, alt=k.alt, oskey=k.oskey)
        if not found:
            _key(km, 'native_sculpt.boolean', key, {'op': op}, ctrl=True, shift=shift)
    seen = set()
    for m in user:
        if m.name != '3D View' and not m.name.startswith('3D View Tool: '):
            continue
        for k in m.keymap_items:
            on = k.type, k.value, k.ctrl, k.shift, k.alt, k.oskey
            if k.idname != 'view3d.select' or not k.active or on in seen or k.ctrl or k.alt or k.oskey or k.any:
                continue
            seen.add(on)
            i = km.keymap_items.new('native_sculpt.select', k.type, k.value, shift=k.shift)
            for p in ('toggle', 'extend', 'deselect'):
                setattr(i.properties, p, getattr(k.properties, p))
            _keys.append((km, i))


def _late_keys():
    """Once the other add-ons are there, since the last keys added come first."""
    from . import ops
    ops.keys()


CLASSES = (NS_OT_boolean, NS_OT_boolean_apply, NS_OT_boolean_remove, NS_OT_boolean_move, NS_OT_boolean_import, NS_OT_select,
           NS_UL_booleans, NS_PT_booleans)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.VIEW3D_MT_object_apply.append(draw_apply)
    bpy.app.timers.register(_late_keys, first_interval=1, persistent=True)


def unregister():
    if bpy.app.timers.is_registered(_late_keys):
        bpy.app.timers.unregister(_late_keys)
    bpy.types.VIEW3D_MT_object_apply.remove(draw_apply)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
