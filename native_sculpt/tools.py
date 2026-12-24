# SPDX-License-Identifier: GPL-3.0-or-later
"""The toolbar is that of Blender's Sculpt Mode (see ops.TOOLS). During a session it has two tools more."""
import bpy

BRUSH = 'builtin.brush'


def _tool(idname, label, icon, text):
    return type('Tool_' + idname, (bpy.types.WorkSpaceTool,), {
        'bl_space_type': 'VIEW_3D', 'bl_context_mode': 'SCULPT', 'bl_idname': 'native_sculpt.' + idname, 'bl_label': label,
        'bl_description': text, 'bl_icon': icon, 'bl_cursor': 'PAINT_CROSS', 'bl_keymap': ()})


TOOLS = ((_tool('ellipse_hide', 'Ellipse Hide', 'ops.gpencil.primitive_circle', 'Hide what lies in an ellipse'), 'builtin.line_hide'),
         (_tool('line_slice', 'Line Slice', 'ops.mesh.bisect', 'Cut along a line into two closed parts'), 'builtin.line_trim'))
_shown = False

# Tools for the held keys, as in BBrush: which setting they are for, and per tool its value, name and icon.
HELD = {'MASK': ('mask_tool', (('BRUSH', 'Mask', 'brush.sculpt.mask'), None,
                               ('RECT', 'Box Mask', 'ops.sculpt.border_mask'), ('LASSO', 'Lasso Mask', 'ops.sculpt.lasso_mask'),
                               ('LINE', 'Line Mask', 'ops.sculpt.line_mask'),
                               ('CIRCLE', 'Circular Mask', 'ops.gpencil.primitive_circle'),
                               ('ELLIPSE', 'Ellipse Mask', 'ops.gpencil.primitive_circle'))),
        'CUT': ('cut_tool', (('SELECT_RECT', 'Box Hide', 'ops.sculpt.border_hide'),
                             ('SELECT_LASSO', 'Lasso Hide', 'ops.sculpt.lasso_hide'),
                             ('SELECT_LINE', 'Line Hide', 'ops.sculpt.line_hide'),
                             ('SELECT_CIRCLE', 'Circular Hide', 'ops.gpencil.primitive_circle'),
                             ('SELECT_ELLIPSE', 'Ellipse Hide', 'ops.gpencil.primitive_circle'), None,
                             ('TRIM_RECT', 'Box Trim', 'ops.sculpt.box_trim'), ('TRIM_LASSO', 'Lasso Trim', 'ops.sculpt.lasso_trim'),
                             ('TRIM_LINE', 'Line Trim', 'ops.sculpt.line_trim'),
                             ('SLICE_LINE', 'Line Slice', 'ops.mesh.bisect')))}
PREFIX = 'native_sculpt.held_'
_held, _normal, _before = '', None, ''  # what the toolbar is for, Blender's tools, and the active one among them


def _bar():
    from bl_ui.space_toolsystem_common import ToolSelectPanelHelper as T
    return T._tool_class_from_space_type('VIEW_3D')._tools


def _active(context):
    t = context.workspace.tools.from_space_view3d_mode('SCULPT', create=False)
    return t.idname if t else ''


def _held_tools(what):
    from bpy.utils.toolsystem import ToolDef
    return [t and ToolDef.from_dict({'idname': PREFIX + t[0].lower(), 'label': t[1], 'icon': t[2],
                                     # Or Blender hides the brush shelf and the circle of the brush
                                     **({'options': {'USE_BRUSHES'}, 'brush_type': 'MASK'} if t[0] == 'BRUSH' else {'cursor': 'PAINT_CROSS'})})
            for t in HELD[what][1]]


def held(context, what):
    """Show the tools for these held keys, or with '' the usual ones."""
    global _held, _normal, _before
    if what not in HELD:
        what = ''
    if what == _held:
        return
    from bl_ui.space_toolsystem_common import activate_by_id
    take()
    bar = _bar()
    if not _held:
        _normal, _before = bar['SCULPT'], _active(context)
    _held = what
    bar['SCULPT'] = _held_tools(what) if what else _normal
    if what:
        choose()
    else:
        _normal = None
        if context.mode == 'SCULPT' and not activate_by_id(context, 'VIEW_3D', _before):
            activate_by_id(context, 'VIEW_3D', BRUSH)
    _redraw()


def take():
    """The tool clicked in the toolbar is the one for the held keys from now on."""
    if not _held:
        return
    prop, items = HELD[_held]
    st, now = bpy.context.scene.native_sculpt, _active(bpy.context)
    x = next((t[0] for t in items if t and PREFIX + t[0].lower() == now), None)
    if x and getattr(st, prop) != x:
        setattr(st, prop, x)


def taken(context):
    """Whether the setting is up to date with the toolbar. For drawing, which must not change anything."""
    return not _held or _active(context) == PREFIX + getattr(context.scene.native_sculpt, HELD[_held][0]).lower()


def masking(context):
    """Whether the mask brush is the tool of the held keys."""
    return _held == 'MASK' and _active(context) == PREFIX + 'brush'


def choose(settings=None, context=None):
    """The other way round: the toolbar shows what was chosen."""
    if _held:
        from bl_ui.space_toolsystem_common import activate_by_id
        activate_by_id(bpy.context, 'VIEW_3D', PREFIX + getattr(bpy.context.scene.native_sculpt, HELD[_held][0]).lower())


def _redraw():
    for w in bpy.context.window_manager.windows:
        for a in w.screen.areas:
            if a.type == 'VIEW_3D':
                for r in a.regions:
                    if r.type in {'TOOLS', 'TOOL_HEADER', 'ASSET_SHELF'}:
                        r.tag_redraw()


def show():
    global _shown
    held(bpy.context, '')
    if not _shown:
        _shown = True
        for tool, after in TOOLS:
            bpy.utils.register_tool(tool, after={after})


def hide():
    global _shown
    held(bpy.context, '')
    leave()
    if _shown:
        _shown = False
        for tool, _ in TOOLS:
            bpy.utils.unregister_tool(tool)


def leave():
    """Put the brush where one of these tools is active, in every workspace: also in files saved during a session."""
    from bl_ui.space_toolsystem_common import ToolSelectPanelHelper as T
    item = next((i for i in T._tools_flatten(T._tool_class_from_space_type('VIEW_3D')._tools['SCULPT'])
                 if i and i.idname == BRUSH), None)
    for w in bpy.data.workspaces:
        t = w.tools.from_space_view3d_mode('SCULPT', create=False)
        if t and item and t.idname.startswith('native_sculpt.'):
            # Blender crashes when any of these is left out.
            t.setup(idname=item.idname, keymap=item.keymap[0] if item.keymap else '', cursor=item.cursor or 'DEFAULT',
                    options=item.options or set(), gizmo_group=item.widget or '', brush_type=item.brush_type or 'ANY',
                    data_block='', operator='', index=0, idname_fallback='', keymap_fallback='')


def register():
    pass


def unregister():
    hide()
