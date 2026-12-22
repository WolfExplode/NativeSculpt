# SPDX-License-Identifier: GPL-3.0-or-later
import bpy

from . import session
from .gesture import why_not_cut
from .props import BRUSH_ITEMS, CUT_ITEMS


def count(n):
    return f'{n / 1e6:.2f}M' if n >= 1e6 else f'{n / 1e3:.1f}k' if n >= 1000 else str(n)


class Base:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'NativeSculpt'


class NS_PT_main(Base, bpy.types.Panel):
    bl_label = 'NativeSculpt'

    def draw(self, context):
        l, s = self.layout, session.current
        if s is None:
            c = l.column()
            c.scale_y = 1.5
            c.operator('native_sculpt.start', text='Start Sculpting', icon='SCULPTMODE_HLT')
            why = session.why_not(context.active_object)
            if why:
                l.label(text=why, icon='INFO')
            return
        if s.orphan:
            l.label(text='The object was deleted', icon='ERROR')
            l.operator('native_sculpt.recover', icon='RECOVER_LAST')
            l.operator('native_sculpt.discard', icon='TRASH')
            return
        i = s.eng.info
        c = l.column()
        c.scale_y = 1.3
        c.operator('native_sculpt.stop', text='Finish', icon='CHECKMARK').mode = ''
        l.label(text=f"{s.name}: {count(i['verts'])} points", icon='MESH_DATA')
        r = l.row(align=True)
        a = r.row(align=True)
        a.enabled = i['undo'] > 0
        a.operator('native_sculpt.undo', text=f"Undo ({i['undo']})", icon='LOOP_BACK')
        a = r.row(align=True)
        a.enabled = i['redo'] > 0
        a.operator('native_sculpt.redo', text='Redo', icon='LOOP_FORWARDS')


class NeedsSession(Base):
    @classmethod
    def poll(cls, context):
        return session.current is not None and not session.current.orphan


class NS_PT_brush(NeedsSession, bpy.types.Panel):
    bl_label = 'Brush'

    def draw(self, context):
        l, st = self.layout, context.scene.native_sculpt
        g = l.grid_flow(columns=2, even_columns=True, align=True)
        for idn, name, _ in BRUSH_ITEMS:
            g.operator('native_sculpt.brush', text=name, depress=st.brush == idn,
                       icon='EVENT_SHIFT' if st.shift_brush == idn else 'NONE').brush = idn
        c = l.column(align=True)
        c.prop(st, 'size', slider=True)
        c.prop(st, 'strength', slider=True)
        c.prop(st, 'spacing', slider=True)
        c.prop(st, 'lazy', slider=True)
        c = l.column(align=True)
        c.prop(st, 'smooth_strength', slider=True)
        c.prop(st, 'shift_size', slider=True)
        l.prop(st, 'falloff')
        r = l.row(align=True)
        r.prop(st, 'pressure_size', text='Size', toggle=True, icon='STYLUS_PRESSURE')
        r.prop(st, 'pressure_strength', text='Strength', toggle=True, icon='STYLUS_PRESSURE')
        l.prop(st, 'symmetry_x', toggle=True, icon='MOD_MIRROR')
        l.template_ID(st, 'alpha', open='image.open', text='Alpha')
        l.prop(st, 'color')


class NS_PT_levels(NeedsSession, bpy.types.Panel):
    bl_label = 'Subdivision'

    def draw(self, context):
        l, i = self.layout, session.current.eng.info
        top = i['levels'] - 1
        r = l.row(align=True)
        a = r.row(align=True)
        a.enabled = i['level'] > 0
        a.operator('native_sculpt.level', text='', icon='TRIA_LEFT').delta = -1
        a = r.row(align=True)
        a.enabled = top > 0
        a.prop(context.window_manager, 'native_sculpt_level', text=f'SDiv (of {top + 1})')
        a = r.row(align=True)
        a.enabled = i['level'] < top
        a.operator('native_sculpt.level', text='', icon='TRIA_RIGHT').delta = 1
        r = l.row(align=True)
        r.operator('native_sculpt.divide', icon='MOD_SUBSURF')
        r.prop(context.scene.native_sculpt, 'divide_smooth', toggle=True)
        c = l.column(align=True)
        r = c.row(align=True)
        r.operator('native_sculpt.delete_lower', text='Del Lower')
        r.operator('native_sculpt.delete_higher', text='Del Higher')
        r = c.row(align=True)
        r.operator('native_sculpt.reconstruct')
        r.operator('native_sculpt.cage')
        if top > 0 and session.current.obj:
            o = session.current.obj
            l.prop(o, 'native_sculpt_write_level')
            if 0 < o.native_sculpt_write_level <= i['level']:
                l.label(text=f'Blender mesh stops at level {o.native_sculpt_write_level}', icon='INFO')
            elif i['verts'] > 5e7:
                l.label(text='A lower Blender Level saves memory', icon='INFO')


class NS_PT_remesh(NeedsSession, bpy.types.Panel):
    bl_label = 'DynaMesh'

    def draw(self, context):
        l, st, i = self.layout, context.scene.native_sculpt, session.current.eng.info
        l.prop(st, 'remesh_res')
        l.operator('native_sculpt.remesh', icon='MOD_REMESH')
        l.prop(st, 'remesh_drag')
        if i['hidden']:
            l.label(text='Show everything before remeshing', icon='INFO')
        elif i['levels'] > 1:
            l.label(text='Replaces the subdivision levels', icon='INFO')


class NS_PT_cut(NeedsSession, bpy.types.Panel):
    bl_label = 'Hide and Cut (Ctrl+Shift)'

    def draw(self, context):
        l, st, s = self.layout, context.scene.native_sculpt, session.current
        g = l.grid_flow(columns=2, even_columns=True, align=True, row_major=True)
        for idn, name, _ in CUT_ITEMS:
            g.operator('native_sculpt.cut_tool', text=name, depress=st.cut_tool == idn).tool = idn
        hidden, levels = s.eng.info['hidden'] > 0, s.eng.info['levels']
        r = l.row(align=True)
        r.enabled = hidden
        for op, name in (('SHOW', 'Show All'), ('INVERT', 'Invert')):
            r.operator('native_sculpt.hide', text=name).op = op
        a = r.row(align=True)
        a.enabled = levels == 1
        a.operator('native_sculpt.hide', text='Del Hidden').op = 'DELETE'
        if not st.cut_tool.startswith('SELECT') and why_not_cut(s):
            if levels > 1:
                l.label(text='Cutting needs a single level', icon='INFO')
                l.operator('native_sculpt.single_level')
            else:
                l.label(text='Show everything before cutting', icon='INFO')


class NS_PT_morph(NeedsSession, bpy.types.Panel):
    bl_label = 'Morph Target'

    def draw(self, context):
        l, s = self.layout, session.current
        level, here = s.eng.info['morph_level'], s.morph_here()
        r = l.row(align=True)
        r.operator('native_sculpt.morph', text='StoreMT').op = 'STORE'
        a = r.row(align=True)
        a.enabled = here
        a.operator('native_sculpt.morph', text='Switch').op = 'SWITCH'
        a = r.row(align=True)
        a.enabled = level >= 0
        a.operator('native_sculpt.morph', text='DelMT').op = 'DELETE'
        c = l.column(align=True)
        c.enabled = here
        c.prop(context.window_manager, 'native_sculpt_morph', slider=True)
        c.operator('native_sculpt.morph', text='CreateDiff Mesh').op = 'DIFF'
        if level < 0:
            l.label(text='Nothing stored')
        elif not here:
            l.label(text=f'Stored on level {level + 1}', icon='INFO')


class NS_UL_layers(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_prop, index):
        rec = session.current and session.current.eng.info['recording'] == item.uid
        r = layout.row(align=True)
        o = r.operator('native_sculpt.layer', text='', icon='REC' if rec else 'RADIOBUT_OFF', emboss=False,
                       depress=bool(rec))
        o.op, o.uid = 'RECORD', item.uid
        r.prop(item, 'name', text='', emboss=False)
        r.prop(item, 'strength', text='', slider=True)
        r.prop(item, 'visible', text='', icon='HIDE_OFF' if item.visible else 'HIDE_ON', emboss=False)

    def filter_items(self, context, data, prop):
        return [], []


class NS_PT_layers(NeedsSession, bpy.types.Panel):
    bl_label = 'Layers'

    def draw(self, context):
        l, wm = self.layout, context.window_manager
        r = l.row()
        r.template_list('NS_UL_layers', '', wm, 'native_sculpt_layers', wm, 'native_sculpt_layer_index', rows=4,
                        sort_reverse=True, sort_lock=True)
        c = r.column(align=True)
        c.operator('native_sculpt.layer', text='', icon='ADD').op = 'ADD'
        a = c.column(align=True)
        a.enabled = len(wm.native_sculpt_layers) > 0
        for op, ic in (('DELETE', 'REMOVE'), ('UP', 'TRIA_UP'), ('DOWN', 'TRIA_DOWN'), ('MERGE', 'TRIA_DOWN_BAR')):
            a.operator('native_sculpt.layer', text='', icon=ic).op = op
        rec = session.current.eng.info['recording']
        name = next((i.name for i in wm.native_sculpt_layers if i.uid == rec), None)
        l.label(text=f'Recording into {name}' if name else 'Sculpting the base', icon='REC' if name else 'BLANK1')


class NS_PT_mask(NeedsSession, bpy.types.Panel):
    bl_label = 'Mask'

    def draw(self, context):
        l, st = self.layout, context.scene.native_sculpt
        l.row(align=True).prop(st, 'mask_tool', expand=True)
        l.prop(st, 'mask_size', slider=True)
        c = l.column(align=True)
        for ops in (('CLEAR', 'INVERT', 'FILL'), ('GROW', 'SHRINK'), ('BLUR', 'SHARPEN')):
            r = c.row(align=True)
            for op in ops:
                r.operator('native_sculpt.mask', text=op.title()).op = op


class NS_PT_groups(NeedsSession, bpy.types.Panel):
    bl_label = 'Polygroups'

    def draw(self, context):
        l, i = self.layout, session.current.eng.info
        r = l.row(align=True)
        r.operator('native_sculpt.group', text='Group').op = 'NEW'
        r.operator('native_sculpt.group', text='Auto Groups').op = 'PARTS'
        r = l.row(align=True)
        r.enabled = i['grouped'] > 0
        r.prop(context.scene.native_sculpt, 'show_groups', text='Show', toggle=True)
        r.operator('native_sculpt.group', text='Remove').op = 'CLEAR'
        if i['grouped'] and not session.current.renderer.native:
            l.label(text='Colors need the OpenGL backend', icon='INFO')


class NS_PT_silhouette(NeedsSession, bpy.types.Panel):
    bl_label = 'Silhouette'
    bl_options = {'DEFAULT_CLOSED'}

    def draw_header(self, context):
        self.layout.prop(context.scene.native_sculpt, 'silhouette', text='')

    def draw(self, context):
        c, st = self.layout.column(), context.scene.native_sculpt
        c.enabled = st.silhouette
        c.prop(st, 'silhouette_size', slider=True)
        c.prop(st, 'silhouette_corner', text='')


class NSPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__
    write_back_minutes: bpy.props.FloatProperty(
        name='Write back every (minutes)', default=3, min=0, max=60,
        description='While you pause, copy the sculpt into the Blender mesh so autosave can include it. 0 turns it off')

    def draw(self, context):
        self.layout.prop(self, 'write_back_minutes')


CLASSES = (NS_PT_main, NS_PT_brush, NS_PT_levels, NS_PT_remesh, NS_PT_cut, NS_PT_morph, NS_UL_layers, NS_PT_layers, NS_PT_mask, NS_PT_groups, NS_PT_silhouette, NSPreferences)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
