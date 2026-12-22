# SPDX-License-Identifier: GPL-3.0-or-later
import bpy

from . import session
from .props import BRUSH_ITEMS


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
            g.operator('native_sculpt.brush', text=name, depress=st.brush == idn).brush = idn
        c = l.column(align=True)
        c.prop(st, 'size', slider=True)
        c.prop(st, 'strength', slider=True)
        c.prop(st, 'smooth_strength', slider=True)
        c.prop(st, 'spacing', slider=True)
        l.prop(st, 'falloff')
        r = l.row(align=True)
        r.prop(st, 'pressure_size', text='Size', toggle=True, icon='STYLUS_PRESSURE')
        r.prop(st, 'pressure_strength', text='Strength', toggle=True, icon='STYLUS_PRESSURE')
        l.prop(st, 'symmetry_x', toggle=True, icon='MOD_MIRROR')
        l.prop(st, 'color')


class NS_PT_levels(NeedsSession, bpy.types.Panel):
    bl_label = 'Subdivision'

    def draw(self, context):
        l, i = self.layout, session.current.eng.info
        r = l.row(align=True)
        a = r.row(align=True)
        a.enabled = i['level'] > 0
        a.operator('native_sculpt.level', text='', icon='TRIA_LEFT').delta = -1
        a = r.row(align=True)
        a.alignment = 'CENTER'
        a.label(text=f"Level {i['level'] + 1} of {i['levels']}")
        a = r.row(align=True)
        a.enabled = i['level'] < i['levels'] - 1
        a.operator('native_sculpt.level', text='', icon='TRIA_RIGHT').delta = 1
        r = l.row(align=True)
        r.operator('native_sculpt.divide', icon='MOD_SUBSURF')
        r.operator('native_sculpt.delete_higher')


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
        r = self.layout.row(align=True)
        for op in ('CLEAR', 'INVERT', 'FILL'):
            r.operator('native_sculpt.mask', text=op.title()).op = op


class NSPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__
    write_back_minutes: bpy.props.FloatProperty(
        name='Write back every (minutes)', default=3, min=0, max=60,
        description='While you pause, copy the sculpt into the Blender mesh so autosave can include it. 0 turns it off')

    def draw(self, context):
        self.layout.prop(self, 'write_back_minutes')


CLASSES = (NS_PT_main, NS_PT_brush, NS_PT_levels, NS_UL_layers, NS_PT_layers, NS_PT_mask, NSPreferences)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
