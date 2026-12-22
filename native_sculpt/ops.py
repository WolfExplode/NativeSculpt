# SPDX-License-Identifier: GPL-3.0-or-later
import math

import blf  # noqa: F401  (keeps the font module loaded for the cursor)
import bpy
import gpu
from bpy.props import BoolProperty, EnumProperty, IntProperty
from gpu_extras.batch import batch_for_shader

from . import meshio, session
from .engine import EngineError
from .props import BRUSH_ITEMS

TOOL = 'native_sculpt.tool'


class NeedsSession:
    @classmethod
    def poll(cls, context):
        s = session.current
        return s is not None and not s.orphan and not s.stroking and context.mode == 'OBJECT'


def done(s):
    s.touched()
    session.sync_layers()
    session.redraw()


def set_tool(context, idname):
    for a in context.screen.areas if context.screen else ():
        if a.type == 'VIEW_3D':
            with context.temp_override(area=a, region=next(r for r in a.regions if r.type == 'WINDOW')):
                try:
                    bpy.ops.wm.tool_set_by_id(name=idname, space_type='VIEW_3D')
                except RuntimeError as e:
                    print('NativeSculpt:', e)
            return


class NS_OT_start(bpy.types.Operator):
    bl_idname = 'native_sculpt.start'
    bl_label = 'Start NativeSculpt'
    bl_description = 'Sculpt the active mesh with the native engine'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        why = session.why_not(context.active_object)
        if why:
            cls.poll_message_set(why)
        return why is None and session.current is None

    def execute(self, context):
        try:
            s = session.start(context.active_object)
        except (EngineError, MemoryError) as e:
            self.report({'ERROR'}, str(e) or 'Not enough memory')
            return {'CANCELLED'}
        if s.note:
            self.report({'WARNING'}, s.note)
        t = context.workspace.tools.from_space_view3d_mode('OBJECT', create=False)
        s.previous_tool = t.idname if t else 'builtin.select_box'
        set_tool(context, TOOL)
        return {'FINISHED'}


class NS_OT_stop(bpy.types.Operator):
    bl_idname = 'native_sculpt.stop'
    bl_label = 'Finish NativeSculpt'
    bl_description = 'Write the sculpt back to the mesh and leave'
    bl_options = {'REGISTER', 'UNDO'}

    mode: bpy.props.StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return session.current is not None and not session.current.stroking

    def execute(self, context):
        s = session.current
        if s.obj is None:
            self.report({'ERROR'}, 'The object was deleted: use Recover or Discard')
            return {'CANCELLED'}
        o = s.obj
        session.end()
        set_tool(context, getattr(s, 'previous_tool', 'builtin.select_box'))
        context.view_layer.objects.active = o
        if self.mode:
            bpy.ops.object.mode_set(mode=self.mode)
        return {'FINISHED'}


class NS_OT_recover(bpy.types.Operator):
    bl_idname = 'native_sculpt.recover'
    bl_label = 'Recover Sculpt'
    bl_description = 'The sculpted object was deleted: put the sculpt into a new object'
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return session.current is not None and session.current.orphan

    def execute(self, context):
        session.current.recover()
        session.redraw()
        return {'FINISHED'}


class NS_OT_discard(bpy.types.Operator):
    bl_idname = 'native_sculpt.discard'
    bl_label = 'Discard Sculpt'
    bl_description = 'Throw away the sculpt of the deleted object'

    @classmethod
    def poll(cls, context):
        return session.current is not None and session.current.orphan

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        session.end()
        set_tool(context, 'builtin.select_box')
        return {'FINISHED'}


class NS_OT_stroke(bpy.types.Operator):
    bl_idname = 'native_sculpt.stroke'
    bl_label = 'NativeSculpt Stroke'

    @classmethod
    def poll(cls, context):
        return NeedsSession.poll(context) and context.region_data is not None

    def invoke(self, context, event):
        s, st = session.current, context.scene.native_sculpt
        if event.ctrl and event.shift:
            bpy.ops.native_sculpt.gesture('INVOKE_DEFAULT')
            return {'FINISHED'}
        self.ctrl, self.sized = event.ctrl, 0
        rg, rd = context.region, context.region_data
        self.eng = s.eng
        self.region_ptr = rg
        s.renderer.update()  # raycasts need current bounds
        self.eng.set_view(rd.perspective_matrix @ s.obj.matrix_world, rg.width, rg.height)
        x, y = event.mouse_region_x, event.mouse_region_y
        self.start = (x, y)
        self.lazy, self.length = (x, y), 0
        empty = self.eng.raycast(x, y) is None
        if event.ctrl and (empty or st.mask_tool != 'BRUSH'):
            bpy.ops.native_sculpt.gesture('INVOKE_DEFAULT', mask=True)
            return {'FINISHED'}
        if empty:
            return bpy.ops.view3d.rotate('INVOKE_DEFAULT') and {'FINISHED'}
        brush, strength, size, invert = st.brush, st.strength, st.size, event.alt
        if event.ctrl:
            brush, strength, size = 'MASK', 1.0, st.mask_size or size
        elif event.shift:
            brush, strength, size = st.shift_brush, st.smooth_strength, st.shift_size or size
        invert = invert and brush != 'SMOOTH'
        if brush not in {'MOVE', 'HOOK'}:  # those have to stay under the pointer
            self.length = st.lazy
        if brush == 'MORPH' and not s.morph_here():
            l = self.eng.info['morph_level']
            self.report({'WARNING'}, 'Store a morph target first' if l < 0 else f'The morph target belongs to level {l + 1}')
            return {'CANCELLED'}
        s.use_alpha(st.alpha)
        tablet = event.is_tablet
        self.eng.stroke_begin(brush, size, strength, invert, st.symmetry_x, st.falloff, st.spacing,
                              float(tablet and st.pressure_size), float(tablet and st.pressure_strength))
        s.stroking = True
        self.sample(event)
        context.window_manager.modal_handler_add(self)
        rg.tag_redraw()
        return {'RUNNING_MODAL'}

    def sample(self, event):
        x, y = event.mouse_region_x, event.mouse_region_y
        a, b = self.lazy
        d = math.dist((x, y), (a, b))
        if self.length:  # the brush hangs on a string and only follows when that is tight
            k = max(0.0, 1 - self.length / d) if d else 0.0
            if not k and d:
                return
            x, y = a + (x - a) * k, b + (y - b) * k
        self.lazy = x, y
        self.sized = max(self.sized, math.dist(self.start, (event.mouse_region_x, event.mouse_region_y)))
        self.eng.stroke_sample(x, y, event.pressure if event.is_tablet else 1.0)

    def modal(self, context, event):
        s = session.current
        if s is None or s.eng is not self.eng:
            return {'CANCELLED'}
        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            self.sample(event)
            self.region_ptr.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            if self.ctrl and self.sized <= 5 and math.dist(self.start, (event.mouse_region_x, event.mouse_region_y)) <= 5:
                # A click with Ctrl blurs the mask, or sharpens it with Alt.
                self.eng.stroke_end(True)
                self.eng.mask('SHARPEN' if event.alt else 'BLUR')
            return self.finish(context, False)
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            return self.finish(context, True)
        return {'RUNNING_MODAL'}

    def finish(self, context, cancel):
        s = session.current
        self.eng.stroke_end(cancel)
        s.stroking = False
        done(s)
        return {'CANCELLED'} if cancel else {'FINISHED'}

    def cancel(self, context):
        s = session.current
        if s and s.eng is self.eng and s.stroking:
            self.eng.stroke_end()
            s.stroking = False


class NS_OT_undo(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.undo'
    bl_label = 'Undo Sculpt Step'

    def execute(self, context):
        s = session.current
        n = s.eng.info['levels']
        if not s.eng.undo():
            self.report({'INFO'}, 'Nothing to undo in this sculpt session')
            return {'CANCELLED'}
        if s.eng.info['levels'] != n:
            s.renderer.drop_level(min(n, s.eng.info['levels']))
        done(s)
        return {'FINISHED'}


class NS_OT_redo(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.redo'
    bl_label = 'Redo Sculpt Step'

    def execute(self, context):
        s = session.current
        n = s.eng.info['levels']
        if not s.eng.redo():
            return {'CANCELLED'}
        if s.eng.info['levels'] != n:
            s.renderer.drop_level(min(n, s.eng.info['levels']))
        done(s)
        return {'FINISHED'}


class NS_OT_divide(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.divide'
    bl_label = 'Divide'
    bl_description = 'Add a subdivision level with four times the faces'

    def execute(self, context):
        s = session.current
        faces = s.eng.info['faces'] * 4 ** (s.eng.info['levels'] - s.eng.info['level'])
        if faces > 200e6:
            self.report({'ERROR'}, f'{faces / 1e6:.0f}M faces is over the supported size')
            return {'CANCELLED'}
        first = s.eng.info['levels'] == 1
        try:
            s.eng.divide(context.scene.native_sculpt.divide_smooth)
        except EngineError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        s.renderer.drop_level(s.eng.info['levels'] - 1)
        if first and s.obj.vertex_groups:
            self.report({'WARNING'}, 'Vertex groups stay on level 1 and are not shown on higher levels')
        done(s)
        return {'FINISHED'}


class NS_OT_level(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.level'
    bl_label = 'Change Subdivision Level'
    bl_description = 'Step to a higher or lower subdivision level'

    delta: IntProperty(default=1)

    def execute(self, context):
        s = session.current
        l = s.eng.info['level'] + self.delta
        if not 0 <= l < s.eng.info['levels']:
            return {'CANCELLED'}
        s.eng.set_level(l)
        done(s)
        return {'FINISHED'}


class NS_OT_delete_higher(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.delete_higher'
    bl_label = 'Delete Higher'
    bl_description = 'Remove the levels above the current one'

    @classmethod
    def poll(cls, context):
        return super().poll(context) and session.current.eng.info['level'] < session.current.eng.info['levels'] - 1

    def execute(self, context):
        s = session.current
        s.eng.delete_higher()
        s.renderer.drop_level(s.eng.info['levels'])
        done(s)
        return {'FINISHED'}


class NS_OT_delete_lower(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.delete_lower'
    bl_label = 'Delete Lower'
    bl_description = 'Remove the levels below the current one'

    @classmethod
    def poll(cls, context):
        return super().poll(context) and session.current.eng.info['level'] > 0

    def execute(self, context):
        s = session.current
        try:
            s.delete_lower()
        except EngineError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        done(s)
        return {'FINISHED'}


class NS_OT_reconstruct(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.reconstruct'
    bl_label = 'Reconstruct Subdiv'
    bl_description = 'Find the coarser mesh the lowest level was divided from and add it as the new level 1'

    def execute(self, context):
        s = session.current
        try:
            s.reconstruct()
        except EngineError as e:
            self.report({'WARNING'}, f'Cannot reconstruct: {e}')
            return {'CANCELLED'}
        done(s)
        return {'FINISHED'}


class NS_OT_cage(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.cage'
    bl_label = 'Cage'
    bl_description = ('Recalculate this level so that dividing it leads back to the level above, '
                      'as before Divide smoothed it. The highest level keeps its shape')

    @classmethod
    def poll(cls, context):
        return super().poll(context) and session.current.eng.info['level'] < session.current.eng.info['levels'] - 1

    def execute(self, context):
        session.current.eng.cage()
        done(session.current)
        return {'FINISHED'}


class NS_OT_morph(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.morph'
    bl_label = 'Morph Target'
    op: EnumProperty(items=[
        ('STORE', 'StoreMT', 'Store the current shape of this level as the morph target'),
        ('SWITCH', 'Switch', 'Exchange the sculpt and the morph target'),
        ('DELETE', 'DelMT', 'Delete the morph target'),
        ('DIFF', 'CreateDiff Mesh', 'Make a closed mesh of everything that differs from the morph target')])

    @classmethod
    def description(cls, context, p):
        return next(i.description for i in cls.bl_rna.properties['op'].enum_items if i.identifier == p.op)

    def execute(self, context):
        s = session.current
        e = s.eng
        try:
            if self.op == 'STORE':
                e.morph_store()
            elif self.op == 'DELETE':
                e.morph_delete()
            elif self.op == 'SWITCH':
                e.morph_switch()
            else:
                o = meshio.difference_object(e, f'{s.name} Difference')
                if o is None:
                    self.report({'WARNING'}, 'The sculpt does not differ from the morph target')
                    return {'CANCELLED'}
                context.scene.collection.objects.link(o)
                o.matrix_world = s.obj.matrix_world
                o.hide_set(True)  # it would cover the sculpt
                self.report({'INFO'}, f'Created "{o.name}", hidden in the Outliner')
        except EngineError as err:
            self.report({'WARNING'}, str(err))
            return {'CANCELLED'}
        done(s)
        return {'FINISHED'}


class NS_OT_mask(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.mask'
    bl_label = 'Mask'
    op: EnumProperty(items=[
        ('CLEAR', 'Clear', 'Remove the mask'), ('INVERT', 'Invert', 'Exchange masked and free parts'),
        ('FILL', 'Fill', 'Mask everything visible'), ('GROW', 'Grow', 'Widen the mask'),
        ('SHRINK', 'Shrink', 'Narrow the mask'), ('BLUR', 'Blur', 'Soften the edge of the mask'),
        ('SHARPEN', 'Sharpen', 'Harden the edge of the mask')])

    @classmethod
    def description(cls, context, p):
        return next(i.description for i in cls.bl_rna.properties['op'].enum_items if i.identifier == p.op)

    def execute(self, context):
        session.current.eng.mask(self.op)
        done(session.current)
        return {'FINISHED'}


class NS_OT_layer(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.layer'
    bl_label = 'Sculpt Layer'
    op: EnumProperty(items=[
        ('ADD', 'Add', 'Add a layer and start recording'), ('RECORD', 'Record', 'Record strokes into this layer'),
        ('UP', 'Up', 'Move up'), ('DOWN', 'Down', 'Move down'), ('DELETE', 'Delete', 'Delete the layer and its sculpting'),
        ('MERGE', 'Merge Down', 'Merge into the layer below, or into the base sculpt')])
    uid: IntProperty(default=-1)

    @classmethod
    def description(cls, context, p):
        return next(i.description for i in cls.bl_rna.properties['op'].enum_items if i.identifier == p.op)

    def execute(self, context):
        s, wm = session.current, context.window_manager
        e, items, i = s.eng, wm.native_sculpt_layers, wm.native_sculpt_layer_index
        if self.op == 'ADD':
            e.layer_add(f'Layer {len(items) + 1}')
            i = len(items)
        else:
            uid = self.uid
            if uid < 0:
                if not 0 <= i < len(items):
                    return {'CANCELLED'}
                uid = items[i].uid
            if self.op == 'RECORD':
                e.layer_record(uid, e.info['recording'] != uid)
            elif self.op in {'UP', 'DOWN'}:
                e.layer_move(uid, 1 if self.op == 'UP' else -1)
                i += 1 if self.op == 'UP' else -1
            elif self.op == 'DELETE':
                e.layer_delete(uid)
            elif self.op == 'MERGE':
                e.layer_merge_down(uid)
                i -= 1
        done(s)
        wm.native_sculpt_layer_index = min(max(i, 0), max(len(items) - 1, 0))
        return {'FINISHED'}


class NS_OT_brush(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.brush'
    bl_label = 'Choose Brush'
    brush: EnumProperty(items=BRUSH_ITEMS)
    shift: BoolProperty(options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, p):
        return next(b[2] for b in BRUSH_ITEMS if b[0] == p.brush) + '.\nShift+click: use it while holding Shift'

    def invoke(self, context, event):
        self.shift = event.shift
        return self.execute(context)

    def execute(self, context):
        st = context.scene.native_sculpt
        if not self.shift:
            st.brush = self.brush
        elif self.brush != 'MASK':
            st.shift_brush = self.brush
        session.redraw()
        return {'FINISHED'}


class NS_OT_toggle(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.toggle_symmetry'
    bl_label = 'Toggle X Symmetry'

    def execute(self, context):
        st = context.scene.native_sculpt
        st.symmetry_x = not st.symmetry_x
        session.redraw()
        return {'FINISHED'}


class NS_OT_group(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.group'
    bl_label = 'Polygroups'
    op: EnumProperty(items=[
        ('NEW', 'Group', 'Make a polygroup from the mask and clear the mask. Without a mask: from what is visible'),
        ('PARTS', 'Auto Groups', 'Give every connected part its own polygroup'),
        ('CLEAR', 'Remove', 'Forget all polygroups')])

    @classmethod
    def description(cls, context, p):
        return next(i.description for i in cls.bl_rna.properties['op'].enum_items if i.identifier == p.op)

    def execute(self, context):
        s = session.current
        try:
            r = {'NEW': s.eng.group_new, 'PARTS': s.eng.group_parts, 'CLEAR': s.eng.group_clear}[self.op]()
        except EngineError as x:
            self.report({'WARNING'}, str(x))
            return {'CANCELLED'}
        if not r:
            self.report({'INFO'}, 'Nothing to group' if self.op != 'CLEAR' else 'There are no polygroups')
            return {'CANCELLED'}
        done(s)
        return {'FINISHED'}


class NS_OT_other_size(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.other_size'
    bl_label = 'Size of the Shift or Mask Brush'
    prop: EnumProperty(items=[('shift_size', 'Shift Size', ''), ('mask_size', 'Mask Size', '')])
    step: IntProperty()

    def execute(self, context):
        st = context.scene.native_sculpt
        old = getattr(st, self.prop) or st.size
        by = max(1, round(old * 0.1))
        setattr(st, self.prop, max(1, old + self.step * by))
        if context.area:
            context.area.tag_redraw()
        return {'FINISHED'}


class NativeSculptTool(bpy.types.WorkSpaceTool):
    bl_space_type = 'VIEW_3D'
    bl_context_mode = 'OBJECT'
    bl_idname = TOOL
    bl_label = 'NativeSculpt'
    bl_description = 'Sculpt with the native engine (start a session in the sidebar)'
    bl_icon = 'brush.generic'
    bl_cursor = 'PAINT_CROSS'
    bl_keymap = (
        ('native_sculpt.stroke', {'type': 'LEFTMOUSE', 'value': 'PRESS', 'any': True}, None),
    )

    def draw_settings(context, layout, tool):
        if session.current is None:
            layout.operator('native_sculpt.start', icon='SCULPTMODE_HLT')
            return
        st = context.scene.native_sculpt
        layout.prop(st, 'brush', text='')
        layout.prop(st, 'size')
        layout.prop(st, 'strength')
        layout.prop(st, 'symmetry_x', toggle=True, text='X')
        layout.prop(st, 'cut_tool')


CLASSES = (NS_OT_start, NS_OT_stop, NS_OT_recover, NS_OT_discard, NS_OT_stroke, NS_OT_undo, NS_OT_redo, NS_OT_divide,
           NS_OT_level, NS_OT_delete_higher, NS_OT_delete_lower, NS_OT_reconstruct, NS_OT_cage, NS_OT_morph, NS_OT_mask, NS_OT_layer, NS_OT_brush, NS_OT_toggle, NS_OT_group, NS_OT_other_size)

_keys = []
_cursor = None


def _key(km, idname, type_, props=None, **mods):
    k = km.keymap_items.new(idname, type_, 'PRESS', **mods)
    for a, v in (props or {}).items():
        setattr(k.properties, a, v)
    _keys.append((km, k))


def cursor_size(st):
    """Radius of the brush the held keys select."""
    ctrl, shift = _held
    return (st.mask_size if ctrl and not shift else st.shift_size if shift and not ctrl else 0) or st.size


_held = (False, False)


class NS_OT_held(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.held'
    bl_label = 'Show the Brush of the Held Keys'
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        global _held
        _held = (event.ctrl, event.shift)
        if context.area:
            context.area.tag_redraw()
        return {'PASS_THROUGH'}


CLASSES += (NS_OT_held,)


def draw_cursor(xy):
    s, c = session.current, bpy.context
    if s is None or s.orphan or s.gesture or c.mode != 'OBJECT' or c.region is None or c.region_data is None:
        return
    t = c.workspace.tools.from_space_view3d_mode('OBJECT', create=False)
    if t is None or t.idname != TOOL:
        return
    st = c.scene.native_sculpt
    r, n = cursor_size(st), 64
    pts = [(xy[0] + r * math.cos(i * math.tau / n), xy[1] + r * math.sin(i * math.tau / n)) for i in range(n + 1)]
    sh = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.blend_set('ALPHA')
    sh.uniform_float('color', (1.0, 0.75, 0.55, 0.8))
    batch_for_shader(sh, 'LINE_STRIP', {'pos': pts}).draw(sh)
    gpu.state.blend_set('NONE')


def register():
    global _cursor
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.utils.register_tool(NativeSculptTool, separator=True)
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc:
        # "Object Mode" comes before "3D View" and "Screen", so these win while a session runs
        # and fall through to Blender's own shortcuts otherwise (see NeedsSession.poll).
        km = kc.keymaps.new('Object Mode', space_type='EMPTY')
        _key(km, 'native_sculpt.undo', 'Z', ctrl=True)
        _key(km, 'native_sculpt.redo', 'Z', ctrl=True, shift=True)
        _key(km, 'native_sculpt.redo', 'Y', ctrl=True)
        _key(km, 'native_sculpt.level', 'D', {'delta': 1})
        _key(km, 'native_sculpt.level', 'D', {'delta': -1}, shift=True)
        _key(km, 'native_sculpt.divide', 'D', ctrl=True)
        _key(km, 'native_sculpt.toggle_symmetry', 'X')
        _key(km, 'native_sculpt.mask', 'I', {'op': 'INVERT'}, ctrl=True)
        _key(km, 'native_sculpt.stop', 'TAB', {'mode': 'EDIT'})
        _key(km, 'native_sculpt.radial', 'S', {'prop': 'size'})
        _key(km, 'native_sculpt.radial', 'F', {'prop': 'size'})
        _key(km, 'native_sculpt.radial', 'U', {'prop': 'strength'})
        _key(km, 'native_sculpt.radial', 'F', {'prop': 'strength'}, shift=True)
        _key(km, 'native_sculpt.group', 'W', {'op': 'NEW'}, ctrl=True)
        for k, op in (('EQUAL', 'GROW'), ('NUMPAD_PLUS', 'GROW'), ('MINUS', 'SHRINK'), ('NUMPAD_MINUS', 'SHRINK')):
            _key(km, 'native_sculpt.mask', k, {'op': op}, ctrl=True)
        for k, step in (('WHEELUPMOUSE', 1), ('WHEELDOWNMOUSE', -1)):
            _key(km, 'native_sculpt.other_size', k, {'prop': 'shift_size', 'step': step}, shift=True)
            _key(km, 'native_sculpt.other_size', k, {'prop': 'mask_size', 'step': step}, ctrl=True)
        _key(km, 'native_sculpt.radial', 'RIGHTMOUSE', {'prop': 'mask_size', 'hold': True}, ctrl=True)
        for k in ('LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_SHIFT', 'RIGHT_SHIFT'):
            for value in ('PRESS', 'RELEASE'):
                i = km.keymap_items.new('native_sculpt.held', k, value, any=True)
                _keys.append((km, i))
        keys = ('ONE', 'TWO', 'THREE', 'FOUR', 'FIVE', 'SIX', 'SEVEN', 'EIGHT', 'NINE', 'ZERO')
        for k, b in zip(keys, ('CLAY', 'DRAW', 'MOVE', 'INFLATE', 'CREASE', 'SMOOTH', 'MASK', 'MORPH', 'BUILDUP', 'TRIM')):
            _key(km, 'native_sculpt.brush', k, {'brush': b})
            _key(km, 'native_sculpt.brush', k, {'brush': b}, shift=True)  # chooses the Shift brush
    if not bpy.app.background:
        _cursor = bpy.types.WindowManager.draw_cursor_add(draw_cursor, (), 'VIEW_3D', 'WINDOW')


def unregister():
    global _cursor
    if _cursor is not None:
        bpy.types.WindowManager.draw_cursor_remove(_cursor)
        _cursor = None
    for km, k in _keys:
        km.keymap_items.remove(k)
    _keys.clear()
    bpy.utils.unregister_tool(NativeSculptTool)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)


class NS_OT_radial(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.radial'
    bl_label = 'Adjust Brush'
    bl_description = 'Drag left or right to change the brush'
    prop: EnumProperty(items=[('size', 'Size', ''), ('strength', 'Strength', ''), ('mask_size', 'Mask Size', '')])
    hold: BoolProperty(options={'SKIP_SAVE'})  # done when the button is let go

    def invoke(self, context, event):
        self.st = context.scene.native_sculpt
        self.old = getattr(self.st, self.prop)
        self.base = self.old or self.st.size
        self.x = event.mouse_x
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type == 'MOUSEMOVE':
            d = event.mouse_x - self.x
            if self.prop != 'strength':
                setattr(self.st, self.prop, max(1, int(self.base + d)))
            else:
                self.st.strength = self.old + d / 300
            if context.area:
                context.area.header_text_set(f'{self.prop.replace("_", " ").title()}: {getattr(self.st, self.prop):.3g}'
                                             + ('' if self.hold else '   (click to confirm)'))
                context.area.tag_redraw()
        elif (event.type == 'RIGHTMOUSE' and event.value == 'RELEASE') if self.hold else (
                event.type in {'LEFTMOUSE', 'RET'} and event.value == 'PRESS'):
            context.area.header_text_set(None)
            return {'FINISHED'}
        elif event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
            setattr(self.st, self.prop, self.old)
            context.area.header_text_set(None)
            return {'CANCELLED'}
        return {'RUNNING_MODAL'}


CLASSES += (NS_OT_radial,)
