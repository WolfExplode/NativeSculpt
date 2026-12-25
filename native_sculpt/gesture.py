# SPDX-License-Identifier: GPL-3.0-or-later
"""Ctrl+Shift: hide, trim and slice with shapes drawn on the screen, as in ZBrush. Ctrl: mask with them."""
import math

import bpy
import gpu
from bpy.props import BoolProperty, EnumProperty, StringProperty
from gpu_extras.batch import batch_for_shader
from mathutils.geometry import tessellate_polygon

from . import held, session
from .engine import EngineError
from .held import bbrush, ctrl_masks
from .ops import NeedsSession, done, silhouette_part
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


def how(st):
    """The options of the Remesh panel, as the engine takes them."""
    return {'merge': st.remesh_gap / 100 if st.remesh_weld else 0.0, 'blur': st.remesh_blur, 'polish': st.remesh_polish,
            'history': st.remesh_history}


def remesh(op, context, run=None, after=None):
    s, st = session.current, context.scene.native_sculpt
    before = s.eng.info
    context.window.cursor_set('WAIT')
    try:
        r = run(s) if run else s.remesh(st.remesh_res, **how(st))
    except (EngineError, MemoryError) as x:
        op.report({'WARNING'}, str(x) or 'Not enough memory')
        return {'CANCELLED'}
    finally:
        context.window.cursor_set('DEFAULT')
    if not r:
        if (st.remesh_blur or st.remesh_polish) and st.remesh_history and before['levels'] == 1:
            op.report({'INFO'}, 'Nothing new to remesh or smooth. Set History to 0 to smooth the whole sculpt')
        else:
            op.report({'INFO'}, 'Nothing changed since the last remesh at this resolution')
        return {'CANCELLED'}
    lost = [n for n, x in (('Levels', before['levels'] > 1), ('layers', before['layers'] > 0),
                           ('the morph target', before['morph_level'] >= 0)) if x]
    if lost:
        text = ' and '.join(lost)
        op.report({'INFO'}, f'{text[0].upper()}{text[1:]} became part of the new mesh. Undo brings them back')
    if after:
        after()
    done(s, op.bl_label)
    return {'FINISHED'}


class NS_OT_remesh(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.remesh'
    bl_label = 'DynaMesh'
    bl_description = ('Rebuild the sculpt from even faces. Overlapping parts become one, holes are closed and errors in the mesh '
                      'repaired. At the same '
                      'resolution only the places sculpted since the last time are rebuilt. Subdivision levels are '
                      'replaced by a single one')

    def execute(self, context):
        context.scene.native_sculpt.remesh_drag = True
        return remesh(self, context)


BOOLEAN_ITEMS = [('UNION', 'Union', 'Add the other object to the sculpt'),
                 ('SUBTRACT', 'Subtract', 'Cut the other object out of the sculpt'),
                 ('INTERSECT', 'Intersect', 'Keep only what is inside both')]


def selected_cutters():
    return [o for o in session.current.others() if o.type == 'MESH']


def cutters(context):
    """Objects for a boolean: the selected ones, or else the one picked in the panel."""
    c = context.scene.native_sculpt.cutter
    return selected_cutters() or ([c] if c else [])


class NS_OT_boolean(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.boolean'
    bl_label = 'DynaMesh Boolean'
    op: EnumProperty(items=BOOLEAN_ITEMS)
    selected: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})  # without a selected object the key is for the mask

    @classmethod
    def description(cls, context, p):
        return (next(x[2] for x in BOOLEAN_ITEMS if x[0] == p.op)
                + ', and rebuild it from even faces as DynaMesh does. The other object itself is not changed')

    @classmethod
    def poll(cls, context):
        return super().poll(context) and bool(cutters(context))

    def invoke(self, context, event):
        if self.selected and not selected_cutters():
            return {'PASS_THROUGH'}
        return self.execute(context)

    def execute(self, context):
        st, objects = context.scene.native_sculpt, cutters(context)
        def hide():
            for o in objects if st.cutter_hide else ():
                o.hide_set(True)
        return remesh(self, context, lambda s: s.boolean(objects, self.op, st.remesh_res, **how(st)), hide)


class NS_OT_boolean_menu(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.boolean_menu'
    bl_label = 'Boolean Menu'

    def execute(self, context):
        return bpy.ops.wm.call_menu(name='NS_MT_boolean')


class NS_OT_gesture(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.gesture'
    bl_label = 'Hide or Cut'
    bl_description = 'Ctrl+Shift+drag: use the chosen hide or cut tool'
    mask: BoolProperty(options={'SKIP_SAVE'})
    # From a tool of the toolbar. Otherwise the held keys were used, which have more meanings.
    tool: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    flip: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})  # the tool does what the key that reverses it does otherwise
    wait: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})  # from a shortcut: the drag comes later
    button: StringProperty(default='LEFTMOUSE', options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.region_data is not None

    def invoke(self, context, event):
        self.s = s = session.current
        s.settle()
        # The key that reverses a tool: Alt as in ZBrush, Ctrl as in Blender. Not while it is part of the shortcut.
        self.key = '' if self.button != 'LEFTMOUSE' else 'alt' if ctrl_masks() or not self.tool else 'ctrl'
        self.waiting = self.wait
        if self.tool and not self.wait and silhouette_part(context, event):
            bpy.ops.native_sculpt.silhouette('INVOKE_DEFAULT')
            return {'FINISHED'}
        self.region, self.area = context.region, context.area
        s.renderer.update()  # raycasts need current bounds
        self.view(context)
        st = context.scene.native_sculpt
        tool = self.tool or (st.cut_tool if not self.mask else 'MASK_' + st.mask_tool.replace('BRUSH', 'RECT'))
        self.what, self.shape = tool.split('_')
        if not self.tool and bbrush() and self.what == 'TRIM' and self.shape != 'LINE':
            self.flip = True  # BBrush used Blender's own, which cut the inside away
        self.last = p = (event.mouse_region_x, event.mouse_region_y)
        self.start, self.pts = p, [p]
        self.alt, self.moving, self.dragged = self.reverse(event), False, False
        s.stroking = s.gesture = True
        self.handle = bpy.types.SpaceView3D.draw_handler_add(self.draw_shape, (), 'WINDOW', 'POST_PIXEL')
        context.window_manager.modal_handler_add(self)
        if self.wait:
            context.window.cursor_modal_set('CROSSHAIR')
        return {'RUNNING_MODAL'}

    def reverse(self, event):
        return bool(self.key and getattr(event, self.key)) != self.flip

    def view(self, context):
        s, r = self.s, context.region_data
        s.eng.set_view(r.perspective_matrix @ s.obj.matrix_world, self.region.width, self.region.height)

    def modal(self, context, event):
        if session.current is not self.s:
            self.close()
            return {'CANCELLED'}
        self.alt = self.reverse(event)
        if self.waiting:
            if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
                self.close()
                return {'CANCELLED'}
            if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
                self.waiting = False
                self.last = self.start = (event.mouse_region_x, event.mouse_region_y)
                self.pts = [self.start]
            return {'RUNNING_MODAL'}
        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            self.move(event.mouse_region_x, event.mouse_region_y)
            why = why_not_cut(self.s) if self.dragged and self.what in {'TRIM', 'SLICE'} else None
            if why:
                self.close()
                self.report({'WARNING'}, why)
                return {'CANCELLED'}
        elif event.type == 'SPACE':
            self.moving = event.value == 'PRESS'
        elif event.type in {'ESC', 'RIGHTMOUSE'} - {self.button} and event.value == 'PRESS':
            self.close()
            held.update(event)
            return {'CANCELLED'}
        elif event.type == self.button and event.value == 'RELEASE':
            self.move(event.mouse_region_x, event.mouse_region_y)
            self.close()
            held.update(event)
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
        elif self.shape in {'ELLIPSE', 'CIRCLE'} and not self.tool:  # around the point where the drag began
            a, b = self.start
            r, q = abs(x - a), abs(y - b)
            if self.shape == 'CIRCLE':
                r = q = max(r, q)
            self.pts = [(a + r * math.cos(t), b + q * math.sin(t)) for t in (math.tau * i / 64 for i in range(64))]
        elif self.shape == 'ELLIPSE':
            a, b = self.start
            self.pts = [((a + x) / 2 + (x - a) / 2 * math.cos(t), (b + y) / 2 + (y - b) / 2 * math.sin(t))
                        for t in (math.tau * i / 48 for i in range(48))]
        else:
            self.pts = [self.start, (x, y)]

    def close(self):
        self.s.stroking = self.s.gesture = False
        if self.handle:
            bpy.types.SpaceView3D.draw_handler_remove(self.handle, 'WINDOW')
            self.handle = None
        if self.wait:
            bpy.context.window.cursor_modal_restore()
        self.region.tag_redraw()

    def cancel(self, context):
        self.close()

    def apply(self, context):
        s, e = self.s, self.s.eng
        if self.tool and not self.dragged:
            return {'CANCELLED'}
        self.view(context)
        sym = s.obj.data.use_mirror_x
        if self.shape == 'LINE' and (self.what == 'MASK' or self.what == 'SELECT' and not self.alt):
            self.pts.reverse()  # the engine works on the left of a line, and the right one is shaded
        try:
            if self.what == 'MASK':
                if not self.dragged:
                    # On the sculpt a click blurs the mask, or sharpens it with Alt. Beside it, it inverts.
                    e.mask('INVERT' if e.raycast(*self.start) is None else 'SHARPEN' if self.alt else 'BLUR')
                elif e.mask_shape(self.pts, not self.alt, sym) is None:
                    if self.tool:
                        return {'CANCELLED'}
                    if context.scene.native_sculpt.remesh_drag and e.info['levels'] == 1 and not e.has_mask():
                        return remesh(self, context)
                    e.mask('FILL' if self.alt and self.shape == 'RECT' and bbrush() else 'CLEAR')
                done(s, 'Mask')
                return {'FINISHED'}
            if not self.dragged:
                if e.hide_click(*self.start) is None:
                    e.show_all()
            elif self.what == 'SELECT':
                if e.hide_shape(self.pts, not self.alt and self.shape != 'LINE', sym) is None:
                    if self.tool:
                        return {'CANCELLED'}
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
                done(s, 'Trim')
                return {'FINISHED'}
        except (EngineError, MemoryError) as x:
            self.report({'WARNING'}, str(x) or 'Not enough memory')
            return {'CANCELLED'}
        done(s, 'Hide')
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
                # The shaded side goes away: right of the drawing direction, left with Alt. A mask line always masks,
                # or clears, the right.
                k = -120 if self.alt and self.what != 'MASK' else 120
                side = GREEN if self.what == 'MASK' and not self.alt else RED
                c, d = (a[0] + dy * k, a[1] - dx * k), (b[0] + dy * k, b[1] - dx * k)
                on, off = (*side, 0.45), (*side, 0.0)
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
        ('DELETE', 'Delete Hidden', 'Delete the hidden parts. Needs a sculpt without subdivision levels')])

    @classmethod
    def description(cls, context, p):
        return next(i.description for i in p.bl_rna.properties['op'].enum_items if i.identifier == p.op)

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
        done(s, 'Hide')
        return {'FINISHED'}


class NS_OT_hide_part(NeedsSession, bpy.types.Operator):
    bl_idname = 'native_sculpt.hide_part'
    bl_label = 'Hide Face Set'
    bl_description = 'Hide the face set under the pointer, or the connected part when there are no face sets'
    isolate: BoolProperty(options={'SKIP_SAVE'}, description='Show only that one, or everything when something is hidden')

    @classmethod
    def poll(cls, context):
        return super().poll(context) and context.region_data is not None

    def invoke(self, context, event):
        s, r = session.current, context.region
        e = s.eng
        s.renderer.update()
        e.set_view(context.region_data.perspective_matrix @ s.obj.matrix_world, r.width, r.height)
        xy = event.mouse_region_x, event.mouse_region_y
        if self.isolate and e.info['hidden']:
            e.show_all()
        elif e.info['hidden']:  # a click hides the part then
            if e.hide_click(*xy) is None:
                return {'CANCELLED'}
        else:  # a click isolates the part then
            if e.hide_click(*xy) is None:
                return {'CANCELLED'}
            if not self.isolate:
                e.hide_invert()
        done(s, 'Hide')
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
        done(s, 'Keep Highest Level Only')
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


CLASSES = (NS_OT_gesture, NS_OT_remesh, NS_OT_boolean, NS_OT_boolean_menu, NS_OT_hide, NS_OT_hide_part, NS_OT_single_level, NS_OT_cut_tool)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
