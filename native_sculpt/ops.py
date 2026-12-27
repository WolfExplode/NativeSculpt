# SPDX-License-Identifier: GPL-3.0-or-later
import math

import blf  # noqa: F401  (keeps the font module loaded for the cursor)
import bpy
import gpu
import numpy as np
from bpy.props import BoolProperty, EnumProperty, IntProperty, StringProperty
from bpy_extras.view3d_utils import region_2d_to_origin_3d, region_2d_to_vector_3d
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

from . import brush as B, held, meshio, session, tools
from .engine import EngineError
from .held import bbrush, ctrl_masks
from .props import BRUSH_ITEMS

# Tools of Blender's Sculpt Mode that the engine does: gesture, and whether it takes away the inside.
TOOLS = {'builtin.box_mask': ('MASK_RECT', False), 'builtin.lasso_mask': ('MASK_LASSO', False),
         'builtin.line_mask': ('MASK_LINE', False), 'builtin.box_hide': ('SELECT_RECT', True),
         'builtin.lasso_hide': ('SELECT_LASSO', True), 'builtin.line_hide': ('SELECT_LINE', False),
         'builtin.box_trim': ('TRIM_RECT', True), 'builtin.lasso_trim': ('TRIM_LASSO', True),
         'builtin.line_trim': ('TRIM_LINE', False), 'native_sculpt.ellipse_hide': ('SELECT_ELLIPSE', True),
         'native_sculpt.line_slice': ('SLICE_LINE', False)}
PASS = ('builtin.cursor', 'builtin.annotate', 'builtin.measure',  # have nothing to do with the mesh
        'gizmo_plus.')  # works through gizmo.py


class NeedsSession:
    @classmethod
    def poll(cls, context):
        s = session.current
        return (s is not None and not s.orphan and not s.stroking and not s.parked and context.mode == 'SCULPT'
                and context.active_object is not None and context.active_object.session_uid == s.uid)


def done(s, message='Sculpt'):
    s.touched(message)
    session.sync_layers()
    session.redraw()


class NS_OT_start(bpy.types.Operator):
    bl_idname = 'native_sculpt.start'
    bl_label = 'Sculpt with NativeSculpt'
    bl_description = 'Enter Sculpt Mode with the native engine'

    @classmethod
    def poll(cls, context):
        why = session.why_not(context.active_object)
        if why:
            cls.poll_message_set(why)
        return why is None and session.current is None

    def execute(self, context):
        context.scene.native_sculpt.enabled = True
        try:
            s = session.start(context.active_object)
        except (EngineError, MemoryError) as e:
            self.report({'ERROR'}, str(e) or 'Not enough memory')
            return {'CANCELLED'}
        if s.note:
            self.report({'WARNING'}, s.note)
        return {'FINISHED'}


class NS_OT_stop(bpy.types.Operator):
    bl_idname = 'native_sculpt.stop'
    bl_label = 'Leave Sculpt Mode'
    bl_description = 'Go to another mode'

    mode: bpy.props.StringProperty(default='OBJECT', options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        s = session.current
        return s is not None and not s.stroking and not s.orphan

    def execute(self, context):
        session.leave(self.mode)
        return {'FINISHED'}


class NS_OT_recover(bpy.types.Operator):
    bl_idname = 'native_sculpt.recover'
    bl_label = 'Recover Sculpt'
    bl_description = 'The sculpted object was deleted: put the sculpt into a new object'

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
        return {'FINISHED'}


def reversed_by(b, brush, invert):
    """Whether a stroke of the engine's brush is inverted, with the direction set for Blender's one."""
    return invert != B.reverse(b) if B.kind(b) == brush else invert


def cuts_through(context, what, invert):
    """Will a stroke cut straight through? That needs no surface under the pointer. As strokeBegin() in the engine."""
    st, b = context.scene.native_sculpt, B.active(context)
    if not st.carve or st.carve_mode != 'CUT' or b is None:
        return False
    brush = held.kind(context, what)
    return reversed_by(b, brush, invert) if brush in {'DRAW', 'CLAY', 'BUILDUP', 'INFLATE', 'LAYER'} else (
        brush == 'CREASE' and not reversed_by(b, brush, invert))


class NS_OT_stroke(bpy.types.Operator):
    bl_idname = 'native_sculpt.stroke'
    bl_label = 'NativeSculpt Stroke'

    @classmethod
    def poll(cls, context):
        return context.region_data is not None and (
            NeedsSession.poll(context) or session.hold and session.ready(context.active_object))

    def invoke(self, context, event):
        if session.current is None:  # back in time before the session: this stroke is where history goes on
            try:
                session.start(context.active_object, auto=True)
            except (EngineError, MemoryError) as e:
                self.report({'ERROR'}, str(e) or 'Not enough memory')
                return {'CANCELLED'}
        s, st, keys = session.current, context.scene.native_sculpt, ctrl_masks()
        s.settle()
        tools.take()
        held.update(event)
        what, invert = held.pick(event.ctrl, event.shift, event.alt)
        if what == 'CUT':
            bpy.ops.native_sculpt.gesture('INVOKE_DEFAULT')
            return {'FINISHED'}
        if not event.ctrl and not event.shift and silhouette_part(context, event):
            bpy.ops.native_sculpt.silhouette('INVOKE_DEFAULT')
            return {'FINISHED'}
        tool = B.tool(context)
        if not B.is_brush_tool(tool) and not (keys and what):
            if tool in TOOLS:
                bpy.ops.native_sculpt.gesture('INVOKE_DEFAULT', tool=TOOLS[tool][0], flip=TOOLS[tool][1])
                return {'FINISHED'}
            if tool.startswith(PASS):
                return {'PASS_THROUGH'}
            self.report({'WARNING'}, 'NativeSculpt does not have this tool yet. Turn off NativeSculpt in the header to '
                                     'use it')
            return {'CANCELLED'}
        self.zmask, self.sized = keys and what == 'MASK', 0
        self.switches = bbrush() and not what and not invert
        rg, rd = context.region, context.region_data
        self.eng = s.eng
        self.region_ptr = rg
        s.renderer.update()  # raycasts need current bounds
        self.eng.set_view(rd.perspective_matrix @ s.obj.matrix_world, rg.width, rg.height)
        x, y = event.mouse_region_x, event.mouse_region_y
        self.start = (x, y)
        self.lazy, self.length = (x, y), 0
        hit = self.eng.raycast(x, y)
        if keys:
            if what == 'MASK' and (hit is None or st.mask_tool != 'BRUSH'):
                bpy.ops.native_sculpt.gesture('INVOKE_DEFAULT', mask=True)
                return {'FINISHED'}
            if hit is None and not bbrush() and not cuts_through(context, what, invert):
                return bpy.ops.view3d.rotate('INVOKE_DEFAULT') and {'FINISHED'}
        if bbrush():
            held.lend(context, what)
        b = B.active(context)
        if b is None:
            self.report({'WARNING'}, 'Choose a brush first')
            return {'CANCELLED'}
        brush = held.kind(context, what)
        if brush is None:
            self.report({'WARNING'}, f'NativeSculpt cannot do the brush "{b.name}" yet. Turn off NativeSculpt in the '
                                     'header to use it')
            return {'CANCELLED'}
        self.args = what, brush, invert
        if brush == 'MORPH' and not s.morph_here():
            l = self.eng.info['morph_level']
            self.report({'WARNING'}, 'Store a morph target first: Sculpt menu > Morph Target > Store' if l < 0 else f'The morph target belongs to level {l + 1}')
            return {'CANCELLED'}
        s.stroking, self.begun = True, False
        held.stroke(what)
        if not bbrush():
            B.lend(context, brush)
        if hit is not None or cuts_through(context, what, invert):
            self.begin(context, event, hit)
        context.window_manager.modal_handler_add(self)
        rg.tag_redraw()
        return {'RUNNING_MODAL'}

    def begin(self, context, event, hit):
        """The pointer is on the sculpt. As in Blender, a stroke may start beside it. hit: None when it cuts from there on."""
        s, st = session.current, context.scene.native_sculpt
        what, brush, invert = self.args
        b = B.active(context)
        own = bbrush()  # everything as set for Blender's brush of the held keys
        if hit is not None:
            at = hit[:3]
            s.last_hit = s.obj.matrix_world @ Vector(at.tolist())
        else:  # a size in scene units is as large as it was on the sculpt
            at = s.obj.matrix_world.inverted_safe() @ s.last_hit if s.last_hit else sum(map(Vector, s.obj.bound_box), Vector()) / 8
            at = np.array(at, np.float32)
        size = held.size(context, what) or B.radius(context, b if own else B.chosen(context), self.eng, at, s.obj.matrix_world.median_scale)
        strength = {'MASK': 1.0, 'SHIFT': st.smooth_strength}.get(what) if not own else None
        if strength is None:
            strength = B.strength(context, b)
        if B.kind(b) == brush:
            falloff, spacing = B.falloff(b), max(0.01, b.spacing / 100)
        else:  # Blender did not find the brush of the held key
            falloff, spacing = 'SMOOTH', 0.1
        invert = brush != 'SMOOTH' and reversed_by(b, brush, invert)
        self.lazy = event.mouse_region_x, event.mouse_region_y
        if brush not in {'MOVE', 'HOOK'} and b.use_smooth_stroke:  # those have to stay under the pointer
            self.length = b.smooth_stroke_radius
        s.use_alpha(B.image(b) or st.alpha)
        self.eng.turn_alpha(b.texture_slot.angle)
        pen = event.is_tablet
        self.eng.stroke_begin(brush, size, strength, invert, B.symmetry(s.obj.data), falloff, spacing,
                              float(pen and b.use_pressure_size), float(pen and b.use_pressure_strength),
                              0 if not st.carve else s.carried()[1] + (3 if st.carve_mode == 'CUT' else 1))
        s.cutting = self.region_ptr.as_pointer()
        self.begun = True
        self.title = 'Mask' if brush == 'MASK' else brush.replace('_', ' ').title()
        self.sample(event)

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
            self.release(context)
            return {'CANCELLED'}
        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            if self.begun:
                self.sample(event)
            else:
                hit = self.eng.raycast(event.mouse_region_x, event.mouse_region_y)
                if hit is not None:
                    self.begin(context, event, hit)
            self.region_ptr.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            if self.zmask and self.sized <= 5 and math.dist(self.start, (event.mouse_region_x, event.mouse_region_y)) <= 5:
                # A click with Ctrl blurs the mask, or sharpens it with Alt.
                self.eng.stroke_end(True)
                self.eng.mask('SHARPEN' if event.alt else 'BLUR')
            held.update(event)
            if self.switches and math.dist(self.start, (event.mouse_region_x, event.mouse_region_y)) <= 5 >= self.sized:
                # A click on another object goes on with that one.
                o = under_pointer(context, event)
                if o and not session.why_not(o):
                    self.finish(context, True)
                    bpy.ops.native_sculpt.switch('INVOKE_DEFAULT')
                    return {'FINISHED'}
            return self.finish(context, False)
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            held.update(event)
            return self.finish(context, True)
        return {'RUNNING_MODAL'}

    def release(self, context):
        """The chosen brush is the active one again."""
        if not bbrush():
            B.give_back(context)
        held.stroke(None)  # may change the toolbar, so after the brush

    def finish(self, context, cancel):
        s = session.current
        self.release(context)
        text = s.stroke_end(cancel) if self.begun else ''
        if text:
            self.report({'WARNING'}, text)
        s.stroking = False
        if not self.begun:
            return {'CANCELLED'}
        done(s, self.title)
        return {'CANCELLED'} if cancel else {'FINISHED'}

    def cancel(self, context):
        s = session.current
        self.release(context)
        if s and s.eng is self.eng and s.stroking:
            if self.begun:
                s.stroke_end()
            s.stroking = False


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
        done(s, 'Divide')
        return {'FINISHED'}


class NS_OT_level(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.level'
    bl_label = 'Change Subdivision Level'
    bl_description = 'Step to a higher or lower subdivision level'

    delta: IntProperty(default=1)
    level: IntProperty(default=-1, options={'SKIP_SAVE'})  # go there instead

    def execute(self, context):
        s = session.current
        l = self.level if self.level >= 0 else s.eng.info['level'] + self.delta
        if not 0 <= l < s.eng.info['levels']:
            if self.level >= 0:
                self.report({'INFO'}, f"The sculpt has {s.eng.info['levels']} levels. Divide adds one")
            return {'CANCELLED'}
        s.eng.set_level(l)
        done(s, 'Change Level')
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
        done(s, 'Delete Higher Levels')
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
        done(s, 'Delete Lower Levels')
        return {'FINISHED'}


class NS_OT_reconstruct(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.reconstruct'
    bl_label = 'Reconstruct Lower Level'
    bl_description = 'Find the coarser mesh the lowest level was divided from and add it as the new level 1'

    def execute(self, context):
        s = session.current
        try:
            s.reconstruct()
        except EngineError as e:
            self.report({'WARNING'}, f'Cannot reconstruct: {e}')
            return {'CANCELLED'}
        done(s, 'Reconstruct Lower Level')
        return {'FINISHED'}


class NS_OT_cage(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.cage'
    bl_label = 'Recalculate Cage'
    bl_description = ('Recalculate this level so that dividing it leads back to the level above, '
                      'as before Divide smoothed it. The highest level keeps its shape')

    @classmethod
    def poll(cls, context):
        return super().poll(context) and session.current.eng.info['level'] < session.current.eng.info['levels'] - 1

    def execute(self, context):
        session.current.eng.cage()
        done(session.current, 'Recalculate Cage')
        return {'FINISHED'}


class NS_OT_morph(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.morph'
    bl_label = 'Morph Target'
    op: EnumProperty(items=[
        ('STORE', 'Store', 'Store the current shape of this level as the morph target'),
        ('SWITCH', 'Switch', 'Exchange the sculpt and the morph target'),
        ('DELETE', 'Delete', 'Delete the morph target'),
        ('DIFF', 'Create Difference Mesh', 'Make a closed mesh of everything that differs from the morph target')])

    @classmethod
    def description(cls, context, p):
        return next(i.description for i in p.bl_rna.properties['op'].enum_items if i.identifier == p.op)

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
        done(s, 'Morph Target')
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
        return next(i.description for i in p.bl_rna.properties['op'].enum_items if i.identifier == p.op)

    def execute(self, context):
        session.current.eng.mask(self.op)
        done(session.current, 'Mask')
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
        return next(i.description for i in p.bl_rna.properties['op'].enum_items if i.identifier == p.op)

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
        done(s, 'Sculpt Layer')
        wm.native_sculpt_layer_index = min(max(i, 0), max(len(items) - 1, 0))
        return {'FINISHED'}


class NS_OT_brush(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.brush'
    bl_label = 'Choose Brush'
    brush: EnumProperty(items=BRUSH_ITEMS)
    shift: BoolProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        if self.shift:
            if self.brush != 'MASK':
                context.scene.native_sculpt.shift_brush = self.brush
                session.redraw()
            return {'FINISHED'}
        try:
            B.activate(self.brush)
        except RuntimeError:
            self.report({'WARNING'}, f'Blender does not find the brush "{B.ASSET[self.brush]}"' + (
                '. Is the asset library "NativeSculpt" turned on in Preferences > File Paths?' if self.brush == 'MORPH' else ''))
            return {'CANCELLED'}
        return {'FINISHED'}


class NS_OT_toggle(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.toggle_symmetry'
    bl_label = 'Toggle X Symmetry'

    def execute(self, context):
        me = context.active_object.data
        me.use_mirror_x = not me.use_mirror_x
        session.redraw()
        return {'FINISHED'}


class NS_OT_missing(NeedsSession, bpy.types.Operator):
    """Takes the shortcuts of Blender's Sculpt Mode that would only work on the stand-in."""
    bl_idname = 'native_sculpt.missing'
    bl_label = 'Not in NativeSculpt'
    bl_options = {'INTERNAL'}
    name: StringProperty()

    def execute(self, context):
        self.report({'WARNING'}, f'NativeSculpt does not have {self.name} yet. Turn off NativeSculpt in the header to use it')
        return {'CANCELLED'}


class NS_OT_frame(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.frame'
    bl_label = 'Center on Last Stroke'

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.region_data is not None

    def execute(self, context):
        p = session.current.last_hit
        if p is None:
            return bpy.ops.view3d.view_all()
        context.region_data.view_location = p
        return {'FINISHED'}


class NS_OT_vertex_group(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.vertex_group'
    bl_label = 'Mask and Vertex Groups'
    op: EnumProperty(items=[
        ('NEW', 'To New Vertex Group', 'Make a vertex group with the mask as weights'),
        ('ADD', 'Add to Vertex Group', 'Add the mask to the weights of a vertex group'),
        ('FROM', 'From Vertex Group', 'Replace the mask by the weights of a vertex group')])
    name: StringProperty(options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, p):
        return (next(i.description for i in p.bl_rna.properties['op'].enum_items if i.identifier == p.op)
                + '. With subdivision levels, vertex groups are only as fine as level 1')

    def invoke(self, context, event):
        if self.op == 'NEW' or self.name:
            return self.execute(context)
        names, op = session.current.group_names(), self.op
        if not names:
            self.report({'INFO'}, 'The sculpt has no vertex groups')
            return {'CANCELLED'}

        def draw(menu, _):
            for n in names:
                p = menu.layout.operator('native_sculpt.vertex_group', text=n, icon='GROUP_VERTEX', translate=False)
                p.op, p.name = op, n
        context.window_manager.popup_menu(draw, title=self.properties.bl_rna.properties['op'].enum_items[op].name)
        return {'FINISHED'}

    def execute(self, context):
        s = session.current
        if self.op != 'NEW' and self.name not in s.group_names():
            self.report({'WARNING'}, 'There is no such vertex group')
            return {'CANCELLED'}
        if self.op == 'FROM':
            if s.mask_from_group(self.name):
                done(s)
            return {'FINISHED'}
        if not s.eng.mask_base().any():
            self.report({'WARNING'}, 'Nothing is masked' if not s.eng.has_mask() else 'The mask lies between the points of level 1')
            return {'CANCELLED'}
        name = s.mask_to_group(self.name if self.op == 'ADD' else None)
        s.push('Mask to Vertex Group')
        self.report({'INFO'}, f'Mask added to the vertex group "{name}"')
        return {'FINISHED'}


def under_pointer(context, event):
    """The object there, or None when it is the sculpt itself or nothing."""
    s, r, rd = session.current, context.region, context.region_data
    xy = event.mouse_region_x, event.mouse_region_y
    start, way = region_2d_to_origin_3d(r, rd, xy), region_2d_to_vector_3d(r, rd, xy)
    hit, place, _, _, o, _ = context.scene.ray_cast(context.evaluated_depsgraph_get(), start, way)
    if not hit or o.original == context.active_object:
        return None
    s.renderer.update()
    s.eng.set_view(rd.perspective_matrix @ s.obj.matrix_world, r.width, r.height)
    own = s.eng.raycast(*xy)
    if own is not None and (s.obj.matrix_world @ Vector(own[:3].tolist()) - start).dot(way) < (place - start).dot(way):
        return None  # the sculpt lies in front
    return o.original


class NS_OT_switch(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.switch'
    bl_label = 'Sculpt Object under Pointer'
    bl_description = 'Finish this sculpt and go on with the object under the pointer'
    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.region_data is not None

    def invoke(self, context, event):
        o = under_pointer(context, event)
        why = session.why_not(o) if o else 'Point at another mesh object'
        if why:
            self.report({'INFO'}, why)
            return {'CANCELLED'}
        session.leave()
        for x in context.selected_objects:
            x.select_set(False)
        o.select_set(True)
        context.view_layer.objects.active = o
        return bpy.ops.native_sculpt.start()


def silhouette_part(context, event):
    """MOVE or SIZE when the pointer is on the silhouette, else None."""
    st = context.scene.native_sculpt
    if not st.silhouette:
        return None
    x, y, w, h = session.silhouette_box(context, st)
    a, b = event.mouse_region_x - x, event.mouse_region_y - y
    if not (0 <= a <= w and 0 <= b <= h):
        return None
    # The corner towards the middle of the view changes the size.
    a, b = w - a if st.silhouette_corner[1] == 'L' else a, h - b if st.silhouette_corner[0] == 'B' else b
    return 'SIZE' if max(a, b) < 24 else 'MOVE'


class NS_OT_silhouette(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.silhouette'
    bl_label = 'Move or Resize Silhouette'
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        st = context.scene.native_sculpt
        self.part = silhouette_part(context, event)
        if not self.part:
            return {'CANCELLED'}
        self.box, self.region = session.silhouette_box(context, st), context.region
        self.old = st.silhouette_size, tuple(st.silhouette_shift)
        # Where it would be without the shift, so that dragging beyond the border leaves nothing to drag back.
        st.silhouette_shift = 0, 0
        self.home = session.silhouette_box(context, st)[:2]
        st.silhouette_shift = self.old[1]
        self.start = event.mouse_x, event.mouse_y
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        st = context.scene.native_sculpt
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            st.silhouette_size, st.silhouette_shift = self.old
            self.region.tag_redraw()
            return {'CANCELLED'}
        if event.type == 'MOUSEMOVE':
            dx, dy = event.mouse_x - self.start[0], event.mouse_y - self.start[1]
            x, y, w, h = self.box
            W, H = self.region.width, self.region.height
            if self.part == 'MOVE':
                st.silhouette_shift = (round(min(max(0, x + dx), max(0, W - w)) - self.home[0]),
                                       round(min(max(0, y + dy), max(0, H - h)) - self.home[1]))
            else:
                dx, dy = dx if st.silhouette_corner[1] == 'L' else -dx, dy if st.silhouette_corner[0] == 'B' else -dy
                st.silhouette_size = round(self.old[0] + 50 * (dx / W + dy / H))
            self.region.tag_redraw()
        elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            return {'FINISHED'}
        return {'RUNNING_MODAL'}


class NS_OT_group(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.group'
    bl_label = 'Face Sets'
    op: EnumProperty(items=[
        ('NEW', 'Group', 'Make a face set from the mask and clear the mask. Without a mask: from what is visible'),
        ('PARTS', 'Auto Groups', 'Give every connected part its own face set'),
        ('NORMALS', 'Group by Normals', 'Give every side its own face set: connected faces that point the same way, up to Max Angle'),
        ('CLEAR', 'Remove', 'Give everything the same face set')])

    @classmethod
    def description(cls, context, p):
        return next(i.description for i in p.bl_rna.properties['op'].enum_items if i.identifier == p.op)

    def execute(self, context):
        s = session.current
        try:
            r = {'NEW': s.eng.group_new, 'PARTS': s.eng.group_parts, 'CLEAR': s.eng.group_clear,
                 'NORMALS': lambda: s.eng.group_normals(math.degrees(context.scene.native_sculpt.group_angle))}[self.op]()
        except EngineError as x:
            self.report({'WARNING'}, str(x))
            return {'CANCELLED'}
        if not r:
            self.report({'INFO'}, 'Nothing to group' if self.op != 'CLEAR' else 'There are no face sets')
            return {'CANCELLED'}
        done(s, 'Face Sets')
        return {'FINISHED'}


class NS_OT_grow(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.grow'
    bl_label = 'Grow or Shrink'
    bl_description = 'Grow or shrink the face set under the pointer. Beside the sculpt, or without face sets: the mask'
    shrink: BoolProperty(options={'SKIP_SAVE'})
    mask: BoolProperty(default=True, options={'SKIP_SAVE'}, description='Without a face set under the pointer, do it to the mask')

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.region_data is not None

    def invoke(self, context, event):
        s, r = session.current, context.region
        e = s.eng
        if e.info['grouped']:
            s.renderer.update()
            e.set_view(context.region_data.perspective_matrix @ s.obj.matrix_world, r.width, r.height)
            did = e.group_grow(event.mouse_region_x, event.mouse_region_y, not self.shrink)
            if did is not None:
                if did:
                    done(s, 'Face Sets')
                return {'FINISHED' if did else 'CANCELLED'}
        if not self.mask:
            return {'CANCELLED'}
        e.mask('SHRINK' if self.shrink else 'GROW')
        done(s, 'Mask')
        return {'FINISHED'}


class NS_OT_other_size(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.other_size'
    bl_label = 'Size of the Shift or Mask Brush'
    prop: EnumProperty(items=[('shift_size', 'Shift Size', ''), ('mask_size', 'Mask Size', '')])
    step: IntProperty()

    def execute(self, context):
        st = context.scene.native_sculpt
        if bbrush():
            held.lend(context, 'SHIFT' if self.prop == 'shift_size' else 'MASK')
            B.resize(context, 10 * self.step)
        else:
            old = getattr(st, self.prop) or round(B.pixels(context, B.active(context)))
            setattr(st, self.prop, max(1, old + self.step * max(1, round(old * 0.1))))
        if context.area:
            context.area.tag_redraw()
            for r in context.area.regions:
                r.tag_redraw()
        return {'FINISHED'}


class NS_OT_chosen(NeedsSession, bpy.types.Operator):
    """Comes before Blender's shortcuts with Shift that change the brush, such as Shift+F: they are for the chosen one."""
    bl_idname = 'native_sculpt.chosen'
    bl_label = 'Back to the Chosen Brush'
    bl_options = {'INTERNAL'}

    def execute(self, context):
        held.rest()
        return {'PASS_THROUGH'}


CLASSES = (NS_OT_start, NS_OT_stop, NS_OT_recover, NS_OT_discard, NS_OT_stroke, NS_OT_missing, NS_OT_frame, NS_OT_divide,
           NS_OT_level, NS_OT_delete_higher, NS_OT_delete_lower, NS_OT_reconstruct, NS_OT_cage, NS_OT_morph, NS_OT_mask, NS_OT_layer, NS_OT_brush, NS_OT_toggle, NS_OT_group, NS_OT_grow, NS_OT_other_size, NS_OT_chosen,
           NS_OT_vertex_group, NS_OT_switch, NS_OT_silhouette)

_keys = []
_cursor = None


def _key(km, idname, type_, props=None, **mods):
    k = km.keymap_items.new(idname, type_, 'PRESS', **mods)
    for a, v in (props or {}).items():
        setattr(k.properties, a, v)
    _keys.append((km, k))


class NS_OT_held(bpy.types.Operator):  # without a session too, or a key let go would be missed
    bl_idname = 'native_sculpt.held'
    bl_label = 'Show the Brush of the Held Keys'
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        held.update(event)
        return {'PASS_THROUGH'}


CLASSES += (NS_OT_held,)


def draw_cursor(xy):
    s, c = session.current, bpy.context
    if s is None or s.orphan or s.gesture or c.mode != 'SCULPT' or c.region is None or c.region_data is None:
        return
    r, n = held.size(c, held.current(c)), 64  # Blender draws the usual one
    if not r:
        return
    pts = [(xy[0] + r * math.cos(i * math.tau / n), xy[1] + r * math.sin(i * math.tau / n)) for i in range(n + 1)]
    sh = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.blend_set('ALPHA')
    sh.uniform_float('color', (1.0, 0.75, 0.55, 0.8))
    batch_for_shader(sh, 'LINE_STRIP', {'pos': pts}).draw(sh)
    gpu.state.blend_set('NONE')


MISSING = (('A', 'Expand Mask', {'shift': True}), ('A', 'Expand Mask by Normals', {'shift': True, 'alt': True}),
           ('W', 'Expand Face Set', {'shift': True}), ('W', 'Expand Active Face Set', {'shift': True, 'alt': True}),
           ('X', 'Color Filter', {'ctrl': True}),
           ('PAGE_UP', 'Grow Visibility', {}), ('PAGE_DOWN', 'Shrink Visibility', {}))
DIGITS = ('ZERO', 'ONE', 'TWO', 'THREE', 'FOUR', 'FIVE', 'SIX', 'SEVEN', 'EIGHT', 'NINE')


MASK_FILTERS = {'SMOOTH': 'BLUR', 'SHARPEN': 'SHARPEN', 'GROW': 'GROW', 'SHRINK': 'SHRINK'}


def _flood(p):
    return ('mask', {'op': 'INVERT' if p.mode == 'INVERT' else 'FILL' if p.value > 0.5 else 'CLEAR'})


def _not_yet(name):
    return lambda p: ('missing', {'name': name})


# What the engine does in place of Blender's operators, given their settings. None: nothing.
INSTEAD = {
    'sculpt.face_set_change_visibility': lambda p: ('hide_part', {'isolate': p.mode == 'TOGGLE'}),
    'paint.hide_show_all': lambda p: ('hide', {'op': 'SHOW'}) if p.action == 'SHOW' else None,
    'paint.visibility_invert': lambda p: ('hide', {'op': 'INVERT'}),
    'paint.visibility_filter': _not_yet('Grow and Shrink Visibility'),
    'object.subdivision_set': lambda p: ('level', {'delta': p.level} if p.relative else {'level': p.level}),
    'paint.mask_flood_fill': _flood,
    'paint.mask_box_gesture': lambda p: ('gesture', {'tool': 'MASK_RECT', 'wait': True, 'flip': p.value < 0.5}),
    'sculpt.mask_filter': lambda p: ('mask', {'op': MASK_FILTERS[p.filter_type]}) if p.filter_type in MASK_FILTERS else None,
    'sculpt.face_sets_create': lambda p: ('group', {'op': 'NEW'}) if p.mode in {'MASKED', 'VISIBLE'} else None,
    'object.voxel_remesh': lambda p: ('remesh', {}),
    'object.voxel_size_edit': lambda p: ('radial', {'prop': 'remesh_res'}),
    'sculpt.expand': _not_yet('Expand'),
    'sculpt.face_set_edit': lambda p: ('grow', {'shrink': p.mode == 'SHRINK', 'mask': False}) if p.mode in {'GROW', 'SHRINK'}
    else ('missing', {'name': 'Edit Face Set'}),
    'sculpt.color_filter': _not_yet('Color Filter'),
}


def own_keys(km):
    """The user's keys of Blender's Sculpt Mode, whatever they are, for what the engine does instead."""
    theirs = bpy.context.window_manager.keyconfigs.user.keymaps.get('Sculpt')
    seen = set()
    # The key for the brush's size, F in Blender, does size and strength. With Shift or Ctrl for the brush that they pick.
    for k in list(theirs.keymap_items) if theirs else ():
        if k.active and k.idname == 'wm.radial_control' and k.properties.data_path_primary == 'tool_settings.sculpt.brush.size' and not (
                k.any or k.ctrl or k.shift or k.alt or k.oskey or k.key_modifier != 'NONE') and k.type not in {i[0] for i in seen}:
            for what, ctrl, shift in (('CHOSEN', 0, 0), ('SHIFT', 0, 1), ('MASK', 1, 0)):
                _key(km, 'native_sculpt.adjust', k.type, {'what': what}, ctrl=ctrl, shift=shift)
                seen.add((k.type, 'PRESS', False, ctrl, shift, 0, 0, 'NONE'))
    for k in list(theirs.keymap_items) if theirs else ():
        new = INSTEAD[k.idname](k.properties) if k.active and k.idname in INSTEAD else None
        on = k.type, k.value, k.any, k.ctrl, k.shift, k.alt, k.oskey, k.key_modifier
        if k.active and k.idname.startswith(('wm.radial_control', 'wm.context_')) and k.shift == 1 and not k.ctrl and not k.alt:
            new = 'chosen', {}
        if new is None or on in seen:
            continue
        seen.add(on)
        mods = {'any': True} if k.any else {'ctrl': k.ctrl, 'shift': k.shift, 'alt': k.alt, 'oskey': k.oskey}
        i = km.keymap_items.new('native_sculpt.' + new[0], k.type, k.value, key_modifier=k.key_modifier, repeat=k.repeat, **mods)
        for a, v in new[1].items():
            setattr(i.properties, a, v)
        _keys.append((km, i))


def bbrush_keys(km):
    own_keys(km)
    _key(km, 'native_sculpt.hide', 'X', {'op': 'DELETE_VISIBLE'})  # Blender's swaps the colors of the brush
    _key(km, 'native_sculpt.group', 'W', {'op': 'NEW'}, ctrl=True)
    for a, b, shrink in (('EQUAL', 'NUMPAD_PLUS', False), ('MINUS', 'NUMPAD_MINUS', True)):
        _key(km, 'native_sculpt.grow', a, {'shrink': shrink}, ctrl=True)
        _key(km, 'native_sculpt.grow', b, {'shrink': shrink}, ctrl=True)
    for k, way in (('LEFT_ARROW', 1), ('RIGHT_ARROW', -1)):  # as in Photoshop
        _key(km, 'native_sculpt.turn', k, {'degrees': way}, repeat=True)
        _key(km, 'native_sculpt.turn', k, {'degrees': 15 * way}, shift=True, repeat=True)
    size_keys(km)
    # Shift alone is left to other add-ons. Also without a session: BBrush brought this menu, a keymap may lack it.
    for ctrl, shift, alt in ((0, 0, 0), (1, 0, 0), (0, 0, 1), (1, 1, 0), (1, 0, 1), (0, 1, 1), (1, 1, 1)):
        _key(km, 'wm.call_panel', 'RIGHTMOUSE', {'name': 'VIEW3D_PT_sculpt_context_menu'}, ctrl=ctrl, shift=shift, alt=alt)


def size_keys(km):
    for k, step in (('WHEELUPMOUSE', 1), ('WHEELDOWNMOUSE', -1)):
        _key(km, 'native_sculpt.other_size', k, {'prop': 'shift_size', 'step': step}, shift=True)
        _key(km, 'native_sculpt.other_size', k, {'prop': 'mask_size', 'step': step}, ctrl=True)


def held_keys(kc):
    window = kc.keymaps.new('Window', space_type='EMPTY')  # also over the headers and panels
    for k in ('LEFT_CTRL', 'RIGHT_CTRL', 'LEFT_SHIFT', 'RIGHT_SHIFT', 'LEFT_ALT', 'RIGHT_ALT'):
        for value in ('PRESS', 'RELEASE'):
            _keys.append((window, window.keymap_items.new('native_sculpt.held', k, value, any=True)))


def keys():
    """(Re)build the shortcuts. All need a session, so Blender's own work without one. The last one added wins."""
    drop_keys()
    kc = bpy.context.window_manager.keyconfigs.addon
    if not kc:
        return
    km = kc.keymaps.new('Sculpt', space_type='EMPTY')
    _keys.append((km, km.keymap_items.new('native_sculpt.stroke', 'LEFTMOUSE', 'PRESS', any=True)))
    _key(km, 'native_sculpt.switch', 'Q', alt=True)
    _key(km, 'native_sculpt.frame', 'NUMPAD_PERIOD')
    held_keys(kc)
    from . import boolean  # which imports this module
    boolean.keys(kc)
    if bbrush():
        bbrush_keys(km)
        return
    _key(km, 'native_sculpt.stop', 'TAB', {'mode': 'EDIT'})
    # Blender's Sculpt Mode, done by the engine
    for k, name, mods in MISSING:
        _key(km, 'native_sculpt.missing', k, {'name': name}, **mods)
    _key(km, 'native_sculpt.remesh', 'R', ctrl=True)
    _key(km, 'native_sculpt.radial', 'R', {'prop': 'remesh_res'})
    _key(km, 'native_sculpt.mask', 'M', {'op': 'CLEAR'}, alt=True)
    _key(km, 'native_sculpt.mask', 'I', {'op': 'INVERT'}, ctrl=True)
    _key(km, 'native_sculpt.gesture', 'B', {'tool': 'MASK_RECT', 'wait': True})
    _key(km, 'native_sculpt.gesture', 'RIGHTMOUSE', {'tool': 'MASK_LASSO', 'button': 'RIGHTMOUSE'}, ctrl=True, shift=True)
    _key(km, 'native_sculpt.gesture', 'RIGHTMOUSE', {'tool': 'MASK_LASSO', 'button': 'RIGHTMOUSE', 'flip': True}, ctrl=True)
    _key(km, 'native_sculpt.hide_part', 'H', {'isolate': True}, shift=True)
    _key(km, 'native_sculpt.hide_part', 'H')
    _key(km, 'native_sculpt.hide', 'H', {'op': 'SHOW'}, alt=True)
    for i in range(6):
        _key(km, 'native_sculpt.level', DIGITS[i], {'level': i}, ctrl=True)
    _key(km, 'native_sculpt.level', 'ONE', {'delta': -1}, alt=True)
    _key(km, 'native_sculpt.level', 'TWO', {'delta': 1}, alt=True)
    _key(km, 'native_sculpt.group', 'W', {'op': 'NEW'}, ctrl=True)
    _key(km, 'native_sculpt.grow', 'W', {'shrink': True, 'mask': False}, ctrl=True, alt=True)
    if not ctrl_masks():
        return
    _key(km, 'native_sculpt.level', 'D', {'delta': 1})
    _key(km, 'native_sculpt.level', 'D', {'delta': -1}, shift=True)
    _key(km, 'native_sculpt.divide', 'D', ctrl=True)
    _key(km, 'native_sculpt.toggle_symmetry', 'X')
    _key(km, 'native_sculpt.radial', 'S', {'prop': 'size'})
    _key(km, 'native_sculpt.radial', 'U', {'prop': 'strength'})
    for a, b, op in (('EQUAL', 'NUMPAD_PLUS', 'GROW'), ('MINUS', 'NUMPAD_MINUS', 'SHRINK')):
        _key(km, 'native_sculpt.mask', a, {'op': op}, ctrl=True)
        _key(km, 'native_sculpt.mask', b, {'op': op}, ctrl=True)
    for k, op in (('A', 'SHOW'), ('I', 'INVERT')):
        _key(km, 'native_sculpt.hide', k, {'op': op}, ctrl=True, shift=True)
    size_keys(km)
    _key(km, 'native_sculpt.radial', 'RIGHTMOUSE', {'prop': 'mask_size', 'hold': True}, ctrl=True)
    for k, b in zip(DIGITS[1:] + DIGITS[:1],
                    ('CLAY', 'DRAW', 'MOVE', 'INFLATE', 'CREASE', 'SMOOTH', 'MASK', 'MORPH', 'BUILDUP', 'TRIM')):
        _key(km, 'native_sculpt.brush', k, {'brush': b})
        _key(km, 'native_sculpt.brush', k, {'brush': b, 'shift': True}, shift=True)


def drop_keys():
    for km, k in _keys:
        km.keymap_items.remove(k)
    _keys.clear()


def register():
    global _cursor
    for c in CLASSES:
        bpy.utils.register_class(c)
    if not bpy.app.background:
        _cursor = bpy.types.WindowManager.draw_cursor_add(draw_cursor, (), 'VIEW_3D', 'WINDOW')


def unregister():
    global _cursor
    if _cursor is not None:
        bpy.types.WindowManager.draw_cursor_remove(_cursor)
        _cursor = None
    if bpy.app.timers.is_registered(hide_turned):
        bpy.app.timers.unregister(hide_turned)
    hide_turned()
    drop_keys()
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)


class NS_OT_radial(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.radial'
    bl_label = 'Adjust Brush'
    bl_description = 'Drag left or right to change the brush'
    prop: EnumProperty(items=[('size', 'Size', ''), ('strength', 'Strength', ''), ('mask_size', 'Mask Size', ''),
                              ('remesh_res', 'Resolution', '')])
    hold: BoolProperty(options={'SKIP_SAVE'})  # done when the button is let go

    def invoke(self, context, event):
        if self.prop in {'size', 'strength'}:  # Blender's own way, with its preview
            p = 'tool_settings.sculpt.'
            u = p + 'unified_paint_settings.'
            bpy.ops.wm.radial_control(
                'INVOKE_DEFAULT', data_path_primary=p + 'brush.' + self.prop, data_path_secondary=u + self.prop,
                use_secondary=u + 'use_unified_' + self.prop, rotation_path=p + 'brush.texture_slot.angle',
                color_path=p + 'brush.cursor_color_add', image_id=p + 'brush')
            return {'FINISHED'}
        self.st = context.scene.native_sculpt
        self.old = getattr(self.st, self.prop)
        self.base = self.old or round(B.pixels(context, B.active(context)))
        self.x = event.mouse_x
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type == 'MOUSEMOVE':
            d = event.mouse_x - self.x
            setattr(self.st, self.prop, max(1, int(self.base + d)))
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


class NS_OT_adjust(NeedsSession, bpy.types.Operator):
    """Blender's wm.radial_control for two settings: its look, numbers and Ctrl. That one has to know the setting before the
    pointer moves, and only looks at left and right. The first direction counts until the end, so the other setting stays."""
    bl_idname = 'native_sculpt.adjust'
    bl_label = 'Adjust Size or Strength'
    bl_description = 'Drag left or right for the size of the brush, up or down for its strength'
    what: EnumProperty(name='Brush', options={'SKIP_SAVE'}, items=[
        ('CHOSEN', 'Chosen Brush', ''), ('SHIFT', 'Shift Brush', 'The brush used while holding Shift'),
        ('MASK', 'Mask Brush', 'The brush used while holding Ctrl')])

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.region_data is not None and B.active(context) is not None

    def invoke(self, context, event):
        s, sc = session.current, context.tool_settings.sculpt
        what = '' if self.what == 'CHOSEN' else self.what
        if what:
            held.lend(context, what)
        else:
            held.rest()
        held.stroke(what)  # the brush stays, also when the key is let go before the end
        b = self.brush = B.active(context)
        self.region, self.ui = context.region, context.preferences.system.ui_scale
        self.at = event.mouse_region_x, event.mouse_region_y
        s.renderer.update()
        s.eng.set_view(context.region_data.perspective_matrix @ s.obj.matrix_world, self.region.width, self.region.height)
        hit = s.eng.raycast(*self.at)
        self.radius = self.pixels = (B.pixels(context, b) if hit is None else
                                     B.radius(context, b, s.eng, hit[:3], s.obj.matrix_world.median_scale))
        self.sizes, self.strengths = B.owner(context, b, 'use_unified_size'), B.owner(context, b, 'use_unified_strength')
        self.size_prop = 'unprojected_size' if self.sizes.use_locked_size == 'SCENE' else 'size'
        self.old = getattr(self.sizes, self.size_prop), self.strengths.strength
        self.way, self.typed, self.snap, self.by, self.shapes = '', '', False, (0, 0), {}
        self.cursor, sc.show_brush = sc.show_brush, False  # Blender's circle follows the pointer, this one stays
        context.window.cursor_modal_set('SCROLL_XY')
        hide_turned()
        # As Blender does. A handler of the view would blend the colors differently.
        self.handle = bpy.types.WindowManager.draw_cursor_add(self.draw_brush, (), 'VIEW_3D', 'WINDOW')
        context.window_manager.modal_handler_add(self)
        self.show(context)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            self.by = event.mouse_region_x - self.at[0], event.mouse_region_y - self.at[1]
            self.drag(context)
        elif event.type in {'LEFTMOUSE', 'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
            self.close(context, event)
            return {'FINISHED'}
        elif event.type in {'RIGHTMOUSE', 'ESC'} and event.value == 'PRESS':
            setattr(self.sizes, self.size_prop, self.old[0])
            self.strengths.strength = self.old[1]
            self.close(context, event)
            return {'CANCELLED'}
        elif event.type in {'LEFT_CTRL', 'RIGHT_CTRL'}:  # held since before, as for the mask brush, it does not snap
            self.snap = event.value == 'PRESS'
            self.drag(context)
        elif event.value == 'PRESS':
            self.type(context, event)
        return {'RUNNING_MODAL'}

    def type(self, context, event):
        """A number in place of the pointer: for the size, or the strength after moving up or down."""
        c = event.unicode if event.unicode and event.unicode in '0123456789.,' else DIGIT_KEYS.get(event.type, '')
        c = c.replace(',', '.')
        if event.type == 'BACK_SPACE' and self.typed:
            self.typed = self.typed[:-1]
            if not self.typed:  # the pointer again
                self.drag(context)
                return
        elif c and not (c == '.' and '.' in self.typed):
            self.typed += c
            self.way = self.way or 'SIZE'
        else:
            return
        v = float('0' + self.typed)
        if self.way == 'STRENGTH':
            self.strengths.strength = min(v, self.most())
        elif self.size_prop == 'size':
            self.set_pixels(v / 2)
        else:
            self.set_pixels(self.radius * v / self.old[0])
        self.show(context)

    def drag(self, context):
        if self.typed:
            return
        (dx, dy), dead = self.by, 6 * self.ui  # pixels until the direction is clear
        if not self.way:
            if max(abs(dx), abs(dy)) <= dead:
                return
            self.way = 'SIZE' if abs(dx) >= abs(dy) else 'STRENGTH'
            context.window.cursor_modal_set('SCROLL_X' if self.way == 'SIZE' else 'SCROLL_Y')
        d = dx if self.way == 'SIZE' else dy
        d = math.copysign(max(0, abs(d) - dead), d)
        if self.way == 'SIZE':
            r = self.radius + d
            self.set_pixels(max(5, round(r / 5) * 5) if self.snap else r)  # tens of the diameter
        else:
            v = self.old[1] + d / ((DIAL - DIAL_MIN) * self.ui)
            self.strengths.strength = min(max(0, round(v, 1) if self.snap else v), self.most())
        self.show(context)

    def most(self):
        return max(1, self.old[1])

    def set_pixels(self, r):
        self.pixels = min(max(1, r), 5000)
        if self.size_prop == 'size':
            self.sizes.size = round(2 * self.pixels)
        else:
            self.sizes.unprojected_size = self.old[0] * self.pixels / self.radius

    def show(self, context):
        size = f'{self.sizes.size}' if self.size_prop == 'size' else f'{self.sizes.unprojected_size:.4f}'
        if self.typed:
            size = strength = self.typed + '|'
        else:
            strength = f'{self.strengths.strength:.3f}'
        context.area.header_text_set('     '.join([*([f'Size: {size}'] if self.way != 'STRENGTH' else []),
                                                   *([f'Strength: {strength}'] if self.way != 'SIZE' else [])]))
        context.area.tag_redraw()

    def close(self, context, event=None):
        if self.handle:
            bpy.types.WindowManager.draw_cursor_remove(self.handle)
            self.handle = None
        context.tool_settings.sculpt.show_brush = self.cursor
        context.window.cursor_modal_restore()
        if context.area:
            context.area.header_text_set(None)
        if event:
            held.update(event)
        held.stroke(None)

    def cancel(self, context):
        self.close(context)

    def draw_brush(self, _):
        if bpy.context.region != self.region:
            return
        at = self.region.x + self.at[0], self.region.y + self.at[1]
        b, strong = self.brush, self.way == 'STRENGTH'
        if strong not in self.shapes:
            self.shapes[strong] = brush_texture(b, strong)
        if strong:
            v = self.strengths.strength
            draw_dial(at, b, self.shapes[strong], v / 2 + 0.5, f'{v:.3f}', ring=v, curve=True)
        else:
            draw_rings(at, b, self.shapes[strong], 0.75, ((self.pixels, 2, 0.8), (self.radius, 1, 0.5)))


DIGIT_KEYS = {**{k: str(i) for i, k in enumerate(DIGITS)}, **{f'NUMPAD_{i}': str(i) for i in range(10)},
              'PERIOD': '.', 'NUMPAD_PERIOD': '.', 'COMMA': '.'}
DIAL, DIAL_MIN = 200, 35  # radius of the circles that Blender shows a strength or an angle with


def alpha_image(b):
    """The image that shapes what this brush does, or None."""
    if B.kind(b) not in {'DRAW', 'CLAY', 'BUILDUP', 'INFLATE', 'LAYER'}:
        return None
    return B.image(b) or bpy.context.scene.native_sculpt.alpha


def brush_texture(b, falloff, n=256):
    """What Blender fills the circle with: the brush's image, and its falloff. None: nothing."""
    image = alpha_image(b)
    a = meshio.alpha(image, n) if image else None
    if a is None and not falloff:
        return None
    x = (np.arange(n, dtype=np.float32) + 0.5) * 2 / n - 1
    f = B.falloff(b)
    v = np.interp(1 - np.hypot(x[:, None], x), np.linspace(0, 1, len(f)), f, left=0)
    if a is not None:
        i = np.arange(n) * len(a) // n
        v = v * a[np.ix_(i, i)]
    p = np.ones((n, n, 4), np.float32)
    p[..., 3] = v
    return gpu.types.GPUTexture((n, n), format='RGBA16F', data=gpu.types.Buffer('FLOAT', n * n * 4, p.ravel()))


def draw_line(pts, width, color):
    sh, w = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR'), bpy.context.window
    sh.bind()
    sh.uniform_float('viewportSize', (w.width, w.height))
    sh.uniform_float('lineWidth', width)
    sh.uniform_float('color', color)
    batch_for_shader(sh, 'LINE_STRIP', {'pos': [(*p, 0) for p in pts]}).draw(sh)


def circle(at, r, n=80):
    return [(at[0] + r * math.cos(i * math.tau / n), at[1] + r * math.sin(i * math.tau / n)) for i in range(n + 1)]


def draw_rings(at, b, texture, alpha, rings, radius=None):
    """The brush as Blender's radial control shows it, in the window. rings: radius, width of the line, alpha. The texture fills the first."""
    gpu.state.blend_set('ALPHA')
    if texture:
        r, t = radius or rings[0][0], b.texture_slot.angle
        s, c = r * math.sin(t), r * math.cos(t)
        uv = [(0, 0), (1, 0), (1, 1), (0, 0), (1, 1), (0, 1)]
        pos = [(at[0] + (2 * u - 1) * c - (2 * v - 1) * s, at[1] + (2 * u - 1) * s + (2 * v - 1) * c, 0) for u, v in uv]
        sh = gpu.shader.from_builtin('IMAGE_COLOR')
        sh.bind()
        sh.uniform_float('color', (0, 0, 0, alpha))
        sh.uniform_sampler('image', texture)
        batch_for_shader(sh, 'TRIS', {'pos': pos, 'texCoord': uv}).draw(sh)
    for r, width, a in rings:
        draw_line(circle(at, r), width, (*b.cursor_color_add[:3], a))
    gpu.state.blend_set('NONE')


def draw_dial(at, b, texture, alpha, text, ring=None, curve=False, angle=None, note=''):
    """How Blender shows a value that is not a size, in a circle of its own."""
    (x, y), p = at, bpy.context.preferences
    ui, theme = p.system.ui_scale, p.themes[0].view_3d.space
    big, small, color = DIAL * ui, DIAL_MIN * ui, b.cursor_color_add[:3]
    rings = [(big, 1, 0.5)]
    if ring is not None:
        rings.insert(0, (min(ring, 1) * (big - small) + small, 2, 0.8))
    draw_rings(at, b, texture, alpha, rings, big)
    gpu.state.blend_set('ALPHA')
    if angle is not None:
        s, c = math.sin(angle), math.cos(angle)
        draw_line([(x + c * r, y + s * r) for r in (small, big)], 1, (*color, 0.8))
    flat, rim = gpu.shader.from_builtin('UNIFORM_COLOR'), circle(at, small)
    flat.uniform_float('color', (0, 0, 0, 0.2))
    batch_for_shader(flat, 'TRIS', {'pos': [(*q, 0) for a, c in zip(rim, rim[1:]) for q in (at, a, c)]}).draw(flat)
    draw_line(rim, 1, (*color, 0.5))
    if curve:
        f, u = B.falloff(b), np.linspace(-1, 1, 121)
        h = np.interp(1 - abs(u), np.linspace(0, 1, len(f)), f)
        draw_line(np.column_stack((x + u * big, y + h * big)).tolist(), 2, (0.8, 0.8, 0.8, 0.85))
    points = p.ui_styles[0].widget.points
    blf.color(0, *theme.text_hi, 1)
    for t, size, at_y in ((text, 1.75 * points * ui, y), (note, points * ui, y - small - points * ui)):
        if t:
            blf.size(0, size)
            w, h = blf.dimensions(0, t)
            blf.position(0, x - w / 2, at_y - h / 2, 0)
            blf.draw(0, t)
    gpu.state.blend_set('NONE')


CLASSES += (NS_OT_adjust,)

_turned = None  # what the arrow keys show for a moment: region, place, brush, its texture and the image that is from
_turned_handle = None


def draw_turned(_):
    if _turned is None or bpy.context.region != _turned[0]:
        return
    region, at, b, texture, _ = _turned
    a = b.texture_slot.angle
    draw_dial((region.x + at[0], region.y + at[1]), b, texture, 0.75, f'{round(math.degrees(a)) % 360}', angle=a,
              note='' if texture else 'No texture or alpha to turn')


def hide_turned():
    global _turned, _turned_handle
    _turned = None
    if _turned_handle:
        bpy.types.WindowManager.draw_cursor_remove(_turned_handle)
        _turned_handle = None
        session.redraw()


class NS_OT_turn(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.turn'
    bl_label = 'Turn Brush'
    bl_description = 'Turn the texture or alpha of the brush'
    degrees: IntProperty(name='Degrees', default=1, description='Counterclockwise')

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.region_data is not None and B.active(context) is not None

    def invoke(self, context, event):
        global _turned, _turned_handle
        held.rest()  # Shift is for larger steps here
        b = B.active(context)
        slot = b.texture_slot
        slot.angle = math.radians((round(math.degrees(slot.angle)) + self.degrees) % 360)
        image = alpha_image(b)
        uid = image.session_uid if image else 0
        same = _turned is not None and _turned[2] == b and _turned[4] == uid
        _turned = (context.region, (event.mouse_region_x, event.mouse_region_y), b,
                   _turned[3] if same else brush_texture(b, False), uid)
        if _turned_handle is None:
            _turned_handle = bpy.types.WindowManager.draw_cursor_add(draw_turned, (), 'VIEW_3D', 'WINDOW')
        if bpy.app.timers.is_registered(hide_turned):
            bpy.app.timers.unregister(hide_turned)
        bpy.app.timers.register(hide_turned, first_interval=1, persistent=True)
        context.area.tag_redraw()
        return {'FINISHED'}


CLASSES += (NS_OT_turn,)
