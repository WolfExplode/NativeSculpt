# SPDX-License-Identifier: GPL-3.0-or-later
"""Held keys pick another brush or tool than the chosen one. The stroke, the cursor and the tool header all ask here which:
'' the chosen brush, 'SHIFT' the Shift brush, 'MASK' the mask brush or shape, 'CUT' the hide or cut tool."""
import bpy

from . import brush as B, session, tools

SIZE = {'SHIFT': 'shift_size', 'MASK': 'mask_size'}  # settings of the add-on, for the ZBrush shortcuts
# The Shift brush of the BBrush add-on, where the user has saved one
SMOOTH = 'CUSTOM', 'User Library', 'Saved\\Brushes\\BBrush_Smooth.asset.blend/Brush/BBrush_Smooth'

_down = False, False, False  # Ctrl, Shift, Alt
_now = ''  # with the BBrush shortcuts: the held keys that Blender's active brush and the toolbar are for
_stroke = None  # what the running stroke uses, whatever happens to the keys meanwhile


def ctrl_masks():
    """The BBrush and ZBrush shortcuts: Ctrl masks, Alt inverts, Ctrl+Shift hides and cuts."""
    p = session.prefs()
    return p is not None and p.keys != 'BLENDER'


def bbrush():
    p = session.prefs()
    return p is not None and p.keys == 'BBRUSH'


def pick(ctrl, shift, alt):
    """What these keys pick, and whether they invert it."""
    if ctrl_masks():
        if alt and not ctrl and bbrush():
            shift = False  # Alt inverts the chosen brush there, with Shift too
        return 'CUT' if ctrl and shift else 'MASK' if ctrl else 'SHIFT' if shift else '', alt
    return 'MASK' if alt else 'SHIFT' if shift else '', ctrl


def current(context):
    if _stroke is not None:
        return _stroke
    what = pick(*_down)[0]
    return what if ctrl_masks() or B.is_brush_tool(B.tool(context)) else ''  # Blender's other tools have their own keys


def kind(context, what):
    """The engine's brush, or None when it has none for the chosen one. Not for 'CUT'."""
    if what == 'MASK':
        return 'MASK'
    if what == 'SHIFT' and not (bbrush() and B.lent()):
        return context.scene.native_sculpt.shift_brush
    return B.kind(B.active(context))


def size(context, what):
    """Radius in pixels when it has one of its own, otherwise 0."""
    return getattr(context.scene.native_sculpt, SIZE[what]) if what in SIZE and ctrl_masks() and not bbrush() else 0


def update(event):
    """Remember the held keys. Also after a drag, which keeps their events to itself."""
    global _down
    down = event.ctrl, event.shift, event.alt
    if _down != down:
        _down = down
        session.redraw()
    toolbar(event.value == 'PRESS')


def toolbar(press=False):
    """With the BBrush shortcuts the brush of the held keys is Blender's active one, so its size, cursor, header and shelf
    are for that. The toolbar has the tools for the keys, but not during a stroke, which shows its brush."""
    global _now
    c, s = bpy.context, session.current
    if _stroke is not None:
        return tools.held(c, '')
    use = s is not None and not s.orphan and c.mode == 'SCULPT' and bbrush() and c.area and c.area.type == 'VIEW_3D'
    what = pick(*_down)[0] if use else ''
    if what != _now or press or not what and B.lent():
        if what != _now or not what:
            rest()
        _now = what
        lend(c, what)
    tools.held(c, what)


def lend(context, what):
    """Make the brush of these keys Blender's active one, unless it is already."""
    if B.lent() or what not in SIZE:
        return
    tools.held(context, '')  # Blender looks for the brush's tool among its own
    st = context.scene.native_sculpt
    if what == 'MASK':
        B.lend(context, 'MASK', (B.asset('MASK'),))
    else:
        own = (tuple(st.shift_asset.split('\n')),) if st.shift_asset else (SMOOTH,) if st.shift_brush == 'SMOOTH' and B.exists(SMOOTH) else ()
        B.lend(context, st.shift_brush, (*own, B.asset(st.shift_brush)))


def rest():
    """The chosen brush and Blender's tools are back. A brush picked while Shift was held is the Shift brush from now on."""
    c = bpy.context
    tools.held(c, '')
    if not B.lent():
        return
    w = c.window or c.window_manager.windows[0]
    a = c.area if c.area and c.area.type == 'VIEW_3D' else next((a for a in w.screen.areas if a.type == 'VIEW_3D'), None)
    if a is None:
        return
    with c.temp_override(window=w, area=a, region=next(r for r in a.regions if r.type == 'WINDOW')):
        picked = B.give_back(bpy.context)
    if picked and _now == 'SHIFT' and picked[1] not in {None, 'MASK'}:
        st = c.scene.native_sculpt
        st.shift_brush = picked[1]
        st.shift_asset = '\n'.join(picked[0])


def stroke(what):
    """A stroke begins with this, or ends with None."""
    global _stroke
    _stroke = what
    toolbar()
    session.redraw()
