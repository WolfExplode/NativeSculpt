# SPDX-License-Identifier: GPL-3.0-or-later
"""Ctrl+Shift: hide, trim and slice with shapes drawn on the screen, as in ZBrush. Ctrl: mask with them."""
import math

import bpy
import gpu
from bpy.props import BoolProperty, EnumProperty
from gpu_extras.batch import batch_for_shader
from mathutils.geometry import tessellate_polygon

from . import session
from .engine import EngineError
from .ops import NeedsSession, done
from .props import CUT_ITEMS

CLICK = 5  # pixels: anything shorter is a click
GREEN, RED = (0.25, 0.9, 0.35), (1.0, 0.25, 0.2)


def why_not_cut(s):
    """Reason the sculpt cannot be cut right now, or None."""
    if s.eng.info['levels'] > 1:
        return 'Cutting needs a sculpt without subdivision levels: press Keep Highest Level Only first'
    if s.eng.info['hidden']:
        return 'Show everything before cutting: hidden parts would be cut too'
    return None


def remesh(op, context):
    s, st = session.current, context.scene.native_sculpt
    before = s.eng.info
    context.window.cursor_set('WAIT')
    try:
        r = s.remesh(st.remesh_res)
    except (EngineError, MemoryError) as x:
        op.report({'WARNING'}, str(x) or 'Not enough memory')
        return {'CANCELLED'}
    finally:
        context.window.cursor_set('DEFAULT')
    if not r:
        op.report({'INFO'}, 'Nothing changed since the last remesh at this resolution')
        return {'CANCELLED'}
    lost = [n for n, x in (('Levels', before['levels'] > 1), ('layers', before['layers'] > 0),
                           ('the morph target', before['morph_level'] >= 0)) if x]
    if lost:
        text = ' and '.join(lost)
        op.report({'INFO'}, f'{text[0].upper()}{text[1:]} became part of the new mesh. Undo brings them back')
    done(s)
    return {'FINISHED'}


class NS_OT_remesh(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.remesh'
    bl_label = 'DynaMesh'
    bl_description = ('Rebuild the sculpt from even faces. Overlapping parts become one and holes are closed. At the same '
                      'resolution only the places sculpted since the last time are rebuilt. Subdivision levels are '
                      'replaced by a single one')

    def execute(self, context):
        context.scene.native_sculpt.remesh_drag = True
        return remesh(self, context)


class NS_OT_gesture(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.gesture'
    bl_label = 'Hide or Cut'
    bl_description = 'Ctrl+Shift+drag: use the chosen hide or cut tool'
    mask: BoolProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.region_data is not None

    def invoke(self, context, event):
        self.s = s = session.current
        self.region, self.area = context.region, context.area
        s.renderer.update()  # raycasts need current bounds
        self.view(context)
        st = context.scene.native_sculpt
        self.tool = st.cut_tool if not self.mask else 'MASK_LASSO' if st.mask_tool == 'LASSO' else 'MASK_RECT'
        self.what, self.shape = self.tool.split('_')
        self.last = p = (event.mouse_region_x, event.mouse_region_y)
        self.start, self.pts = p, [p]
        self.alt, self.moving, self.dragged = event.alt, False, False
        s.stroking = s.gesture = True
        self.handle = bpy.types.SpaceView3D.draw_handler_add(self.draw_shape, (), 'WINDOW', 'POST_PIXEL')
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def view(self, context):
        s, r = self.s, context.region_data
        s.eng.set_view(r.perspective_matrix @ s.obj.matrix_world, self.region.width, self.region.height)

    def modal(self, context, event):
        if session.current is not self.s:
            self.close()
            return {'CANCELLED'}
        self.alt = event.alt
        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            self.move(event.mouse_region_x, event.mouse_region_y)
            why = why_not_cut(self.s) if self.dragged and self.what in {'TRIM', 'SLICE'} else None
            if why:
                self.close()
                self.report({'WARNING'}, why)
                return {'CANCELLED'}
        elif event.type == 'SPACE':
            self.moving = event.value == 'PRESS'
        elif event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            self.close()
            return {'CANCELLED'}
        elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            self.move(event.mouse_region_x, event.mouse_region_y)
            self.close()
            return self.apply(context)
        self.region.tag_redraw()
        return {'RUNNING_MODAL'}

    def move(self, x, y):
        dx, dy = x - self.last[0], y - self.last[1]
        self.last = (x, y)
        if self.moving:
            self.start = (self.start[0] + dx, self.start[1] + dy)
            self.pts = [(a + dx, b + dy) for a, b in self.pts]
            return
        self.dragged = self.dragged or math.dist(self.start, (x, y)) > CLICK
        if self.shape == 'LASSO':
            if math.dist(self.pts[-1], (x, y)) >= 2:
                self.pts.append((x, y))
        elif self.shape == 'RECT':
            a, b = self.start
            self.pts = [(a, b), (x, b), (x, y), (a, y)]
        else:
            self.pts = [self.start, (x, y)]

    def close(self):
        self.s.stroking = self.s.gesture = False
        if self.handle:
            bpy.types.SpaceView3D.draw_handler_remove(self.handle, 'WINDOW')
            self.handle = None
        self.region.tag_redraw()

    def cancel(self, context):
        self.close()

    def apply(self, context):
        s, e = self.s, self.s.eng
        self.view(context)
        sym = context.scene.native_sculpt.symmetry_x
        try:
            if self.what == 'MASK':
                if not self.dragged:
                    # On the sculpt a click blurs the mask, or sharpens it with Alt. Beside it, it inverts.
                    e.mask('INVERT' if e.raycast(*self.start) is None else 'SHARPEN' if self.alt else 'BLUR')
                elif e.mask_shape(self.pts, not self.alt, sym) is None:
                    if context.scene.native_sculpt.remesh_drag and e.info['levels'] == 1 and not e.has_mask():
                        return remesh(self, context)
                    e.mask('CLEAR')
                done(s)
                return {'FINISHED'}
            if not self.dragged:
                if e.hide_click(*self.start) is None:
                    e.show_all()
            elif self.what == 'SELECT':
                if e.hide_shape(self.pts, not self.alt, sym) is None:
                    e.hide_invert()
            else:
                why = why_not_cut(s)
                if why:
                    raise EngineError(why)
                mode = 'SLICE' if self.what == 'SLICE' else 'REMOVE' if self.alt else 'KEEP'
                context.window.cursor_set('WAIT')
                try:
                    r = s.cut(self.pts, mode, sym)
                finally:
                    context.window.cursor_set('DEFAULT')
                if r == 0:
                    self.report({'INFO'}, 'Nothing was cut off')
                    return {'CANCELLED'}
                if r == 2:
                    self.report({'WARNING'}, 'The mesh has open borders there, so part of the cut was left open')
                done(s)
                return {'FINISHED'}
        except (EngineError, MemoryError) as x:
            self.report({'WARNING'}, str(x) or 'Not enough memory')
            return {'CANCELLED'}
        session.redraw()
        return {'FINISHED'}

    def draw_shape(self):
        # Handlers run for every 3D view; the shape belongs to one.
        if bpy.context.region != self.region or not self.dragged:
            return
        lines = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
        fill = gpu.shader.from_builtin('SMOOTH_COLOR')
        gpu.state.blend_set('ALPHA')
        pts = self.pts
        if self.shape == 'LINE':
            (ax, ay), (bx, by) = pts
            n = math.dist(*pts) or 1
            dx, dy = (bx - ax) / n, (by - ay) / n
            far = self.region.width + self.region.height
            a, b = (ax - dx * far, ay - dy * far), (bx + dx * far, by + dy * far)
            if self.what != 'SLICE':
                # The shaded side goes away: right of the drawing direction, left with Alt.
                k = -120 if self.alt else 120
                c, d = (a[0] + dy * k, a[1] - dx * k), (b[0] + dy * k, b[1] - dx * k)
                on, off = (*RED, 0.45), (*RED, 0.0)
                batch_for_shader(fill, 'TRIS', {'pos': [a, b, d, a, d, c], 'color': [on, on, off, on, off, off]}).draw(fill)
            path, color = [a, b], (1, 1, 1, 0.9)
        else:
            color = (*(RED if self.alt else GREEN), 1.0)
            path = [*pts, pts[0]]
            if len(pts) > 2:
                tri = [pts[i] for t in tessellate_polygon([[(*p, 0) for p in pts]]) for i in t]
                if tri:
                    batch_for_shader(fill, 'TRIS', {'pos': tri, 'color': [(*color[:3], 0.18)] * len(tri)}).draw(fill)
        if len(path) > 1:
            lines.bind()
            lines.uniform_float('viewportSize', (self.region.width, self.region.height))
            lines.uniform_float('lineWidth', 2.0)
            lines.uniform_float('color', color)
            batch_for_shader(lines, 'LINE_STRIP', {'pos': [(*p, 0) for p in path]}).draw(lines)
        gpu.state.blend_set('NONE')


class NS_OT_hide(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.hide'
    bl_label = 'Visibility'
    op: EnumProperty(items=[
        ('SHOW', 'Show All', 'Show the whole sculpt'),
        ('INVERT', 'Invert', 'Exchange hidden and visible parts'),
        ('DELETE', 'Del Hidden', 'Delete the hidden parts. Needs a sculpt without subdivision levels')])

    @classmethod
    def description(cls, context, p):
        return next(i.description for i in cls.bl_rna.properties['op'].enum_items if i.identifier == p.op)

    def execute(self, context):
        s = session.current
        if self.op == 'DELETE':
            try:
                if not s.delete_hidden():
                    return {'CANCELLED'}
            except (EngineError, MemoryError) as x:
                self.report({'WARNING'}, str(x) or 'Not enough memory')
                return {'CANCELLED'}
            done(s)
            return {'FINISHED'}
        s.eng.show_all() if self.op == 'SHOW' else s.eng.hide_invert()
        session.redraw()
        return {'FINISHED'}


class NS_OT_single_level(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.single_level'
    bl_label = 'Keep Highest Level Only'
    bl_description = 'Remove all lower subdivision levels, so the sculpt can be cut. Undo brings them back'

    @classmethod
    def poll(cls, context):
        return super().poll(context) and session.current.eng.info['levels'] > 1

    def execute(self, context):
        s = session.current
        home = s.eng.info['level']
        s.eng.set_level(s.eng.info['levels'] - 1)
        try:
            s.delete_lower()
        except (EngineError, MemoryError) as x:
            s.eng.set_level(home)
            self.report({'ERROR'}, str(x) or 'Not enough memory')
            return {'CANCELLED'}
        done(s)
        return {'FINISHED'}


class NS_OT_cut_tool(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.cut_tool'
    bl_label = 'Choose Ctrl+Shift Tool'
    tool: EnumProperty(items=CUT_ITEMS)

    @classmethod
    def description(cls, context, p):
        return next(b[2] for b in CUT_ITEMS if b[0] == p.tool)

    def execute(self, context):
        context.scene.native_sculpt.cut_tool = self.tool
        session.redraw()
        return {'FINISHED'}


CLASSES = (NS_OT_gesture, NS_OT_remesh, NS_OT_hide, NS_OT_single_level, NS_OT_cut_tool)
_keys = []


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc:
        km = kc.keymaps.new('Object Mode', space_type='EMPTY')
        for key, op in (('A', 'SHOW'), ('I', 'INVERT')):
            k = km.keymap_items.new('native_sculpt.hide', key, 'PRESS', ctrl=True, shift=True)
            k.properties.op = op
            _keys.append((km, k))


def unregister():
    for km, k in _keys:
        km.keymap_items.remove(k)
    _keys.clear()
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
