# SPDX-License-Identifier: GPL-3.0-or-later
"""Where the features show up in Blender's Sculpt Mode. During a session some of Blender's own menus and panels list what
the engine does instead (see INSTEAD): their usual entries would only work on the stand-in. Blender itself repeats panels
with the ".sculpt_mode" context as popovers in the tool header, and the whole tab in the Properties editor."""
import bpy

from . import brush, held, session, tools
from .gesture import BOOLEAN_ITEMS, selected_cutters
from .held import bbrush, ctrl_masks
from .props import brush_icon


def count(n):
    return f'{n / 1e6:.2f}M' if n >= 1e6 else f'{n / 1e3:.1f}k' if n >= 1000 else str(n)


def running():
    return session.current is not None and not session.current.orphan


# ---------------------------------------------------------------------- header menus

class NS_MT_boolean(bpy.types.Menu):
    bl_label = 'Boolean'

    def draw(self, context):
        for op, name, _ in BOOLEAN_ITEMS:
            self.layout.operator('native_sculpt.boolean', text=name).op = op


class NS_MT_morph(bpy.types.Menu):
    bl_label = 'Morph Target'

    def draw(self, context):
        l, here = self.layout, running() and session.current.morph_here()
        l.operator('native_sculpt.morph', text='Store').op = 'STORE'
        c = l.column()
        c.enabled = here
        c.operator('native_sculpt.morph', text='Switch').op = 'SWITCH'
        c.operator('native_sculpt.morph', text='Create Difference Mesh').op = 'DIFF'
        l.separator()
        c = l.column()
        c.enabled = running() and session.current.eng.info['morph_level'] >= 0
        c.operator('native_sculpt.morph', text='Delete').op = 'DELETE'


def draw_sculpt(self, context):
    l, i = self.layout, session.current.eng.info
    c = l.column()
    c.enabled = i['hidden'] > 0
    c.operator('native_sculpt.hide', text='Show All').op = 'SHOW'
    c.operator('native_sculpt.hide', text='Invert Visible').op = 'INVERT'
    r = c.row()
    r.enabled = i['levels'] == 1
    r.operator('native_sculpt.hide', text='Delete Hidden').op = 'DELETE'
    l.separator()
    l.operator('native_sculpt.divide', icon='MOD_SUBSURF')
    for delta, name, ok in ((1, 'Higher Level', i['level'] < i['levels'] - 1), (-1, 'Lower Level', i['level'] > 0)):
        r = l.row()
        r.enabled = ok
        r.operator('native_sculpt.level', text=name).delta = delta
    l.operator('native_sculpt.single_level')
    l.separator()
    l.operator('native_sculpt.remesh', text='Remesh', icon='MOD_REMESH')
    l.menu('NS_MT_boolean')
    l.menu('NS_MT_morph')
    l.separator()
    l.operator('native_sculpt.switch', text='Transfer Sculpt Mode')


def draw_mask(self, context):
    l = self.layout
    for ops in (('FILL', 'CLEAR', 'INVERT'), ('BLUR', 'SHARPEN', 'GROW', 'SHRINK')):
        for op in ops:
            l.operator('native_sculpt.mask', text=('Smooth' if op == 'BLUR' else op.title()) + ' Mask').op = op
        l.separator()
    for op, name in (('NEW', 'To New Vertex Group'), ('ADD', 'Add to Vertex Group...'), ('FROM', 'From Vertex Group...')):
        l.operator('native_sculpt.vertex_group', text=name).op = op


def draw_face_sets(self, context):
    l = self.layout
    l.operator('native_sculpt.group', text='Face Set from Masked or Visible').op = 'NEW'
    l.operator('native_sculpt.group', text='Face Sets from Loose Parts').op = 'PARTS'
    l.operator('native_sculpt.group', text='Face Sets by Normals').op = 'NORMALS'
    l.prop(context.scene.native_sculpt, 'group_angle', slider=True)
    l.separator()
    c = l.column()
    c.enabled = session.current.eng.info['grouped'] > 0
    c.operator('native_sculpt.group', text='Remove All').op = 'CLEAR'


def draw_mask_pie(self, context):
    pie = self.layout.menu_pie()
    for op, name in (('INVERT', 'Invert'), ('CLEAR', 'Clear'), ('BLUR', 'Smooth'), ('SHARPEN', 'Sharpen'), ('GROW', 'Grow'),
                     ('SHRINK', 'Shrink')):
        pie.operator('native_sculpt.mask', text=name + ' Mask').op = op


def draw_face_sets_pie(self, context):
    pie = self.layout.menu_pie()
    pie.operator('native_sculpt.group', text='Face Set from Masked or Visible').op = 'NEW'
    pie.operator('native_sculpt.group', text='Face Sets from Loose Parts').op = 'PARTS'
    pie.operator('native_sculpt.group', text='Face Sets by Normals').op = 'NORMALS'
    pie.operator('native_sculpt.hide', text='Invert Visible').op = 'INVERT'
    pie.operator('native_sculpt.hide', text='Show All').op = 'SHOW'


def draw_symmetry(self, context):
    l, me = self.layout, context.object.data
    l.use_property_split = True
    l.use_property_decorate = False
    r = l.row(align=True, heading='Mirror')
    for a in 'xyz':
        r.prop(me, 'use_mirror_' + a, text=a.upper(), toggle=True)


def draw_menus(self, context):
    """After the menus of the 3D view header."""
    l, s = self.layout, session.current
    if s and s.orphan:
        l.label(text='The sculpted object was deleted', icon='ERROR')
        l.operator('native_sculpt.recover', text='Recover', icon='RECOVER_LAST')
        l.operator('native_sculpt.discard', text='Discard', icon='TRASH')
    elif context.mode == 'SCULPT':
        why = session.why_not(context.active_object)
        r = l.row()
        r.enabled = why is None
        r.prop(context.scene.native_sculpt, 'enabled', text='NativeSculpt' if why is None else f'NativeSculpt: {why}',
               toggle=True, icon='SCULPTMODE_HLT')


def draw_alpha(self, context):
    """Blender's own brushes cannot take a texture made in this file, so there is one for all brushes."""
    if running():
        self.layout.label(text='Alpha without a texture')
        self.layout.template_ID(context.scene.native_sculpt, 'alpha', open='image.open')


def draw_overlays(self, context):
    """In Blender's popover for the overlays of Sculpt Mode."""
    if not running():
        return
    l, st = self.layout, context.scene.native_sculpt
    r = l.row(align=True)
    r.prop(st, 'silhouette')
    r = r.row(align=True)
    r.active = st.silhouette
    r.prop(st, 'silhouette_size', text='', slider=True)
    r.prop(st, 'silhouette_corner', text='')


def draw_held(l, context, what):
    """What the held keys pick, in the tool header in place of the chosen brush."""
    st, b, ups = context.scene.native_sculpt, brush.chosen(context), context.tool_settings.sculpt.unified_paint_settings
    shape = 'cut_tool' if what == 'CUT' else 'mask_tool' if what == 'MASK' and ctrl_masks() and st.mask_tool != 'BRUSH' else ''
    if shape:
        l.label(text='Ctrl+Shift' if what == 'CUT' else 'Mask')
        l.prop(st, shape, text='')
        return
    k = held.kind(context, what)
    l.template_asset_shelf_popover('VIEW3D_AST_brush_sculpt', name=brush.ASSET[k], icon_value=brush_icon(k))
    if held.size(context, what):
        l.prop(st, held.SIZE[what], text='Radius', slider=True)
    else:
        o = ups if ups.use_unified_size or b is None else b
        l.prop(o, 'unprojected_size' if o.use_locked_size == 'SCENE' else 'size', text='Size', slider=True)
    if what == 'SHIFT':
        l.prop(st, 'smooth_strength', text='Strength', slider=True)


def _tool_settings(self, context):
    what = held.current(context) if running() and context.mode == 'SCULPT' else ''
    if what and not tools.taken(context) and not bpy.app.timers.is_registered(tools.take):
        bpy.app.timers.register(tools.take, first_interval=0)  # another tool was clicked
    # With the BBrush shortcuts Blender's own is right, since the brush of the held keys is the active one.
    if what and not (bbrush() and (what == 'SHIFT' or what == 'MASK' and context.scene.native_sculpt.mask_tool == 'BRUSH')):
        draw_held(self.layout, context, what)
    else:
        _blender_tool_settings(self, context)
        b = brush.active(context)
        if running() and context.mode == 'SCULPT' and b and brush.is_brush_tool(brush.tool(context)) and brush.kind(b) in brush.CARVES:
            st, r = context.scene.native_sculpt, self.layout.row(align=True)
            r.prop(st, 'carve')
            if st.carve:
                r.prop(st, 'carve_mode', text='')


_blender_tool_settings = None


# ---------------------------------------------------------------------- panels

class Base:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Tool'

    @classmethod
    def poll(cls, context):
        return running() and context.mode == 'SCULPT'

    def split(self):
        self.layout.use_property_split = True
        self.layout.use_property_decorate = False
        return self.layout


class NS_PT_keys(Base, bpy.types.Panel):
    bl_label = 'Held Keys'
    bl_context = '.sculpt_mode'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        l, st = self.split(), context.scene.native_sculpt
        c = l.column(align=True)
        c.prop(st, 'shift_brush', text='Shift')
        if ctrl_masks() and not bbrush():
            c.prop(st, 'shift_size', text='Size', slider=True)
        if not bbrush():
            c.prop(st, 'smooth_strength', text='Strength', slider=True)
        if not ctrl_masks():
            return
        c = l.column(align=True)
        c.prop(st, 'mask_tool', text='Ctrl: Mask')
        if not bbrush():
            c.prop(st, 'mask_size', text='Size', slider=True)
        l.prop(st, 'cut_tool', text='Ctrl+Shift')


class ModePanel(Base):
    bl_context = '.sculpt_mode'  # with the dot: also a popover in the tool header


class DataPanel(Base):
    """In the Object Data tab of the Properties editor."""
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_category = ''
    bl_context = 'data'

    @classmethod
    def poll(cls, context):
        # The editor may be pinned to another mesh.
        o = session.current.obj if super().poll(context) else None
        return o is not None and getattr(context, 'mesh', None) == o.data


class NS_PT_levels(DataPanel, bpy.types.Panel):
    bl_label = 'Subdivision'

    def draw(self, context):
        l, i, o = self.split(), session.current.eng.info, session.current.obj
        top = i['levels'] - 1
        r = l.row(align=True)
        r.enabled = top > 0
        r.prop(context.window_manager, 'native_sculpt_level', text=f'Level (of {top + 1})')
        a = r.row(align=True)
        a.enabled = i['level'] > 0
        a.operator('native_sculpt.level', text='', icon='TRIA_DOWN').delta = -1
        a = r.row(align=True)
        a.enabled = i['level'] < top
        a.operator('native_sculpt.level', text='', icon='TRIA_UP').delta = 1
        l.label(text=f"{count(i['verts'])} points, {count(i['faces'])} faces", icon='MESH_DATA')
        l.operator('native_sculpt.divide', icon='MOD_SUBSURF')
        l.prop(context.scene.native_sculpt, 'divide_smooth')
        r = l.row(align=True)
        r.operator('native_sculpt.delete_lower')
        r.operator('native_sculpt.delete_higher')
        c = l.column(align=True)
        c.operator('native_sculpt.reconstruct')
        c.operator('native_sculpt.cage')
        if top > 0 and o:
            l.prop(o, 'native_sculpt_write_level')
            if 0 < o.native_sculpt_write_level <= i['level']:
                l.label(text=f'Blender mesh stops at level {o.native_sculpt_write_level}', icon='INFO')
            elif i['verts'] > 5e7:
                l.label(text='A lower Blender Level saves memory', icon='INFO')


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


class NS_PT_layers(DataPanel, bpy.types.Panel):
    bl_label = 'Sculpt Layers'

    def draw(self, context):
        l, wm = self.layout, context.window_manager
        r = l.row()
        r.template_list('NS_UL_layers', '', wm, 'native_sculpt_layers', wm, 'native_sculpt_layer_index', rows=4,
                        sort_reverse=True, sort_lock=True)
        side = r.column()
        some = len(wm.native_sculpt_layers) > 0
        for ops in ((('ADD', 'ADD'), ('DELETE', 'REMOVE')), (('UP', 'TRIA_UP'), ('DOWN', 'TRIA_DOWN')),
                    (('MERGE', 'TRIA_DOWN_BAR'),)):
            c = side.column(align=True)
            for op, icon in ops:
                a = c.row(align=True)
                a.enabled = some or op == 'ADD'
                a.operator('native_sculpt.layer', text='', icon=icon).op = op
        i = wm.native_sculpt_layer_index
        if 0 <= i < len(wm.native_sculpt_layers):  # in the list, a full slider looks just like the selected row
            l.prop(wm.native_sculpt_layers[i], 'strength', slider=True)
        rec = session.current.eng.info['recording']
        name = next((i.name for i in wm.native_sculpt_layers if i.uid == rec), None)
        l.label(text=f'Recording into {name}' if name else 'Sculpting the base', icon='REC' if name else 'BLANK1')


def draw_remesh(self, context):
    l, st, i = self.layout, context.scene.native_sculpt, session.current.eng.info
    l.use_property_split = True
    l.use_property_decorate = False
    l.prop(st, 'remesh_res')
    l.prop(st, 'remesh_blur', slider=True)
    l.prop(st, 'remesh_polish')
    a = l.column()
    a.active = (st.remesh_blur > 0 or st.remesh_polish) and i['levels'] == 1
    a.prop(st, 'remesh_history')
    l.prop(st, 'remesh_weld')
    a = l.column()
    a.active = st.remesh_weld
    a.prop(st, 'remesh_gap', slider=True)
    if ctrl_masks():
        l.prop(st, 'remesh_drag')
    l.operator('native_sculpt.remesh', text='Remesh')
    if i['hidden']:
        l.label(text='Show everything before remeshing', icon='INFO')
    elif i['levels'] > 1:
        l.label(text='Replaces the subdivision levels', icon='INFO')
    l.separator()
    picked = selected_cutters()
    if picked:
        l.label(text=f'Boolean with {picked[0].name if len(picked) == 1 else f"{len(picked)} selected objects"}',
                icon='OBJECT_DATA')
    else:
        l.prop(st, 'cutter', text='Boolean with')
    r = l.row(align=True)
    for op, name, _ in BOOLEAN_ITEMS:
        r.operator('native_sculpt.boolean', text=name).op = op
    l.prop(st, 'cutter_hide')


class NS_PT_morph(ModePanel, bpy.types.Panel):
    bl_label = 'Morph Target'
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        l, s = self.split(), session.current
        level, here = s.eng.info['morph_level'], s.morph_here()
        r = l.row(align=True)
        r.operator('native_sculpt.morph', text='Store').op = 'STORE'
        a = r.row(align=True)
        a.enabled = here
        a.operator('native_sculpt.morph', text='Switch').op = 'SWITCH'
        a = r.row(align=True)
        a.enabled = level >= 0
        a.operator('native_sculpt.morph', text='Delete').op = 'DELETE'
        c = l.column()
        c.enabled = here
        c.prop(context.window_manager, 'native_sculpt_morph', slider=True)
        c.operator('native_sculpt.morph', text='Create Difference Mesh').op = 'DIFF'
        if level < 0:
            l.label(text='Nothing stored', icon='INFO')
        elif not here:
            l.label(text=f'Stored on level {level + 1}', icon='INFO')


# ---------------------------------------------------------------------- in place of Blender's own

INSTEAD = {'VIEW3D_MT_sculpt': draw_sculpt, 'VIEW3D_MT_mask': draw_mask, 'VIEW3D_MT_face_sets': draw_face_sets,
           'VIEW3D_MT_sculpt_mask_edit_pie': draw_mask_pie, 'VIEW3D_MT_sculpt_face_sets_edit_pie': draw_face_sets_pie,
           'VIEW3D_PT_sculpt_voxel_remesh': draw_remesh, 'VIEW3D_PT_sculpt_symmetry': draw_symmetry,
           'VIEW3D_PT_sculpt_symmetry_for_topbar': draw_symmetry}
_own = {}  # Blender's functions


def _instead(cls, ours):
    old = cls.draw

    def draw(self, context):
        if running() and context.mode == 'SCULPT':
            ours(self, context)
        else:
            old(self, context)
    _own[cls] = old, draw
    cls.draw = draw


def _give_back(cls):
    old, ours = _own.pop(cls)
    if cls.draw is ours:
        cls.draw = old
        return
    # Another add-on has added entries since. Blender then keeps all functions in a list.
    funcs = getattr(cls.draw, '_draw_funcs', [])
    if ours in funcs:
        funcs[funcs.index(ours)] = old


def _no_dyntopo(cls, context):
    return not running() and _dyntopo(context)


_dyntopo = None


def _shelf(cls, asset):
    """Only the mask brushes while the key for them is held. Among all brushes the active one is often out of sight."""
    c = bpy.context
    if running() and c.region and c.region.type == 'ASSET_SHELF' and tools.masking(c) and not cls.brush_type_poll(c, asset):
        return False
    return super(cls, cls).asset_poll(asset)


def _keys(self, context):
    from . import ops
    ops.keys()


class NSPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__
    keys: bpy.props.EnumProperty(name='Shortcuts', update=_keys, default='BBRUSH', items=[
        ('BBRUSH', 'BBrush', 'Your own keys of Blender\'s Sculpt Mode, with those of the BBrush add-on: Ctrl masks, Alt inverts, '
         'Shift smooths, Ctrl+Shift hides and cuts, and the toolbar shows the tools for the held keys', 2),
        ('BLENDER', 'Blender', 'Those of Blender\'s Sculpt Mode: Ctrl inverts the brush, Alt masks, Shift smooths', 0),
        ('ZBRUSH', 'ZBrush', 'Ctrl masks, Alt inverts, Shift smooths, Ctrl+Shift hides and cuts, D and Shift+D change the '
         'level, dragging beside the sculpt rotates the view', 1)])
    write_back_minutes: bpy.props.FloatProperty(
        name='Write back every (minutes)', default=3, min=0, max=60,
        description='While you pause, copy the sculpt into the Blender mesh so autosave can include it. 0 turns it off')

    def draw(self, context):
        self.layout.row().prop(self, 'keys', expand=True)
        self.layout.prop(self, 'write_back_minutes')


CLASSES = (NS_MT_boolean, NS_MT_morph, NS_PT_keys, NS_PT_levels, NS_UL_layers, NS_PT_layers, NS_PT_morph, NSPreferences)
ADDED = (('VIEW3D_MT_editor_menus', draw_menus), ('VIEW3D_PT_overlay_sculpt', draw_overlays),
         ('VIEW3D_PT_tools_brush_texture', draw_alpha))


def register():
    global _dyntopo, _blender_tool_settings
    for c in CLASSES:
        bpy.utils.register_class(c)
    for name, fn in ADDED:
        getattr(bpy.types, name).append(fn)
    for name, fn in INSTEAD.items():
        _instead(getattr(bpy.types, name), fn)
    p = bpy.types.VIEW3D_PT_sculpt_dyntopo
    _dyntopo = p.poll
    p.poll = classmethod(_no_dyntopo)
    bpy.types.VIEW3D_AST_brush_sculpt.asset_poll = classmethod(_shelf)
    h = bpy.types.VIEW3D_HT_tool_header
    _blender_tool_settings = h.draw_tool_settings
    h.draw_tool_settings = _tool_settings


def unregister():
    bpy.types.VIEW3D_PT_sculpt_dyntopo.poll = _dyntopo
    del bpy.types.VIEW3D_AST_brush_sculpt.asset_poll  # it inherits Blender's
    bpy.types.VIEW3D_HT_tool_header.draw_tool_settings = _blender_tool_settings
    for cls in list(_own):
        _give_back(cls)
    for name, fn in ADDED:
        getattr(bpy.types, name).remove(fn)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
