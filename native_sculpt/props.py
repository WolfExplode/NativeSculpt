# SPDX-License-Identifier: GPL-3.0-or-later
import math
import os

import bpy
import bpy.utils.previews
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty,
                       IntProperty, IntVectorProperty, PointerProperty, StringProperty)

from . import brush, session, tools

_previews = None

BRUSH_ITEMS = [
    ('DRAW', 'Draw', 'Raise the surface (Standard)'),
    ('CLAY', 'Clay', 'Build up flat layers of clay'),
    ('SMOOTH', 'Smooth', 'Even out the surface'),
    ('MOVE', 'Move', 'Grab and pull the surface'),
    ('INFLATE', 'Inflate', 'Push every point along its own normal'),
    ('CREASE', 'Crease', 'Cut a sharp line and pinch it (DamStandard)'),
    ('MASK', 'Mask', 'Protect areas from sculpting'),
    ('MORPH', 'Morph', 'Paint the stored morph target back. Alt pushes away from it'),
    ('BUILDUP', 'Clay Buildup', 'Pile up clay with a hard edge (ClayBuildup)'),
    ('FLATTEN', 'Flatten', 'Press the surface onto a plane (hPolish)'),
    ('TRIM', 'Trim Dynamic', 'Shave off what stands out. Alt fills what lies deeper'),
    ('PINCH', 'Pinch', 'Pull points together. Alt spreads them'),
    ('HOOK', 'Snake Hook', 'Pull out horns and strands'),
    ('LAYER', 'Layer', 'Raise by one even height per stroke'),
    ('FACE_SET', 'Face Set Paint', 'Paint a new face set. Inverted: go on with the one where the stroke begins'),
]

BOOLEAN_ITEMS = [
    ('UNION', 'Union', 'Add the object to the sculpt', 'SELECT_EXTEND', 0),
    ('SUBTRACT', 'Difference', 'Cut the object out of the sculpt', 'SELECT_SUBTRACT', 1),
    ('INTERSECT', 'Intersect', 'Keep only what is inside both', 'SELECT_INTERSECT', 2),
    ('SLICE', 'Slash', 'Cut the object out of the sculpt, and keep what was cut out as a new object', 'SELECT_DIFFERENCE', 3),
    ('INSET', 'Inset', 'Press the object into the surface, to an even depth', 'MOD_SOLIDIFY', 4),
]

CUT_ITEMS = [
    ('SELECT_RECT', 'Isolate Box', 'Show only what the rectangle touches. Alt hides what is inside'),
    ('SELECT_LASSO', 'Isolate Lasso', 'Show only what the lasso touches. Alt hides what is inside'),
    ('TRIM_LINE', 'Trim Line', 'Cut off the shaded side of a line and close the cut. Alt changes the side'),
    ('SLICE_LINE', 'Slice Line', 'Cut along a line into two closed parts. Ctrl+Shift+click then isolates one'),
    ('TRIM_RECT', 'Trim Box', 'Keep only the inside of a rectangle. Alt cuts the inside away. The other way round with the '
     'BBrush shortcuts'),
    ('TRIM_LASSO', 'Trim Lasso', 'Keep only the inside of a lasso. Alt cuts the inside away. The other way round with the '
     'BBrush shortcuts'),
    ('SELECT_LINE', 'Hide Line', 'Hide the shaded side of a line. Alt changes the side'),
    ('SELECT_CIRCLE', 'Isolate Circle', 'Show only what the circle touches. Alt hides what is inside'),
    ('SELECT_ELLIPSE', 'Isolate Ellipse', 'Show only what the ellipse touches. Alt hides what is inside'),
]

MASK_ITEMS = [
    ('BRUSH', 'Brush', 'Ctrl+drag on the sculpt paints the mask'),
    ('RECT', 'Box', 'Ctrl+drag masks what lies in a rectangle'),
    ('LASSO', 'Lasso', 'Ctrl+drag masks what lies in a lasso'),
    ('LINE', 'Line', 'Ctrl+drag masks the shaded side of a line'),
    ('CIRCLE', 'Circle', 'Ctrl+drag masks what lies in a circle'),
    ('ELLIPSE', 'Ellipse', 'Ctrl+drag masks what lies in an ellipse'),
]


def load_pictures():
    global _previews
    _previews = bpy.utils.previews.new()
    path = os.path.join(bpy.utils.system_resource('DATAFILES'), 'assets', 'brushes', 'essentials_brushes-mesh_sculpt.blend')
    for idn, name in brush.ASSET.items():
        p = os.path.join(brush.ASSETS, 'brushes.blend') if idn == 'MORPH' else path
        if os.path.exists(p):
            _previews.load(idn, f'{p}/Brush/{name}', 'BLEND')


def brush_icon(idn):
    return _previews[idn].icon_id if _previews and idn in _previews else 0


def brush_props():
    """Needs the pictures, so it cannot be part of the class body."""
    items = [(*b, brush_icon(b[0]), i) for i, b in enumerate(b for b in BRUSH_ITEMS if b[0] != 'MASK')]
    NSSettings.__annotations__['shift_brush'] = EnumProperty(
        name='Shift Brush', items=items, default='SMOOTH', update=_shift,
        description='Brush used while holding Shift. With the ZBrush shortcuts also Shift + number')


def _alpha_ok(self, image):
    return image.type != 'RENDER_RESULT'


def _shift(self, _):
    self.shift_asset = ''


def _corner(self, _):
    self.silhouette_shift = 0, 0


def _enabled(self, _):
    if not self.enabled and session.current:
        session.end()


class NSSettings(bpy.types.PropertyGroup):
    # shift_brush: see brush_props
    shift_asset: StringProperty()  # the very brush, when it was picked in the shelf with Shift held
    enabled: BoolProperty(name='NativeSculpt', default=True, update=_enabled,
                          description='Sculpt with the fast engine of NativeSculpt. Off: with Blender\'s own, which has '
                          'brushes that NativeSculpt lacks')
    smooth_strength: FloatProperty(name='Shift Strength', description='Strength of the brush used while holding Shift',
                                   default=0.7, min=0, max=1, subtype='FACTOR')
    shift_size: IntProperty(name='Shift Size', description='Size of the Shift brush, also Shift+wheel. 0: same as the brush',
                            default=0, min=0, max=2000, soft_max=500, subtype='PIXEL')
    mask_size: IntProperty(name='Mask Size', description='Size of the mask brush, also Ctrl+wheel and Ctrl+right drag. '
                           '0: same as the brush', default=0, min=0, max=2000, soft_max=500, subtype='PIXEL')
    mask_tool: EnumProperty(name='Ctrl', description='What Ctrl+drag does on the sculpt. On empty space it is always a shape',
                            items=MASK_ITEMS, update=tools.choose)
    alpha: PointerProperty(type=bpy.types.Image, name='Alpha', poll=_alpha_ok,
                           description='Gray image that shapes the brushes which build up, when the brush has no texture')
    silhouette: BoolProperty(name='Silhouette', description='Show the outline of the sculpt in a corner')
    silhouette_size: IntProperty(name='Size', default=25, min=10, max=50, subtype='PERCENTAGE')
    silhouette_shift: IntVectorProperty(size=2)  # away from the corner
    silhouette_corner: EnumProperty(name='Corner', default='BL', update=_corner, items=[
        ('BL', 'Bottom Left', ''), ('BR', 'Bottom Right', ''), ('TL', 'Top Left', ''), ('TR', 'Top Right', '')])
    group_angle: FloatProperty(name='Max Angle', default=math.radians(45), min=math.radians(5), max=math.radians(90),
                               subtype='ANGLE', step=100, precision=0,
                               description='Face Sets by Normals: how far faces may turn away from the direction of their '
                                           'face set. Lower values make more face sets')
    carve: BoolProperty(name='Carve', description='Brushes that dig in leave the far side alone instead of pushing it out, and open a hole '
                        'where they get there. Holes need a sculpt made with Remesh (DynaMesh)')
    carve_mode: EnumProperty(name='Carve Mode', items=[
        ('DIG', 'Dig', 'Work like the brush, and open a hole where it gets to the far side'),
        ('CUT', 'Cut Through', 'Take away everything under the brush, right through the sculpt along the view. '
         'Strength and falloff do not matter, and the stroke can start beside the sculpt')])
    divide_smooth: BoolProperty(name='Smooth', default=True,
                                description='Smooth the surface when dividing. Off: divide without changing the shape')
    remesh_res: IntProperty(name='Resolution', default=128, min=8, max=4096, soft_min=16, soft_max=1024,
                            description='Number of faces along the longest side of the sculpt')
    remesh_drag: BoolProperty(name='Remesh with Ctrl+Drag', description='Ctrl+drag beside the sculpt remeshes it, as in '
                              'ZBrush. With a mask, the first drag clears the mask')
    remesh_blur: IntProperty(name='Blur', description='Smooth the surface when remeshing. Low values only take off roughness, high '
                             'ones melt details away. See History for where. '
                             'Masked parts are left alone', default=0, min=0, max=100)
    remesh_polish: BoolProperty(name='Polish', description='Smooth and flatten the surface when remeshing, but keep its edges. Works on '
                                'the same places as Blur')
    remesh_history: IntProperty(name='History', default=10, min=0, soft_max=50, description='Blur and Polish only smooth what the last '
                                'strokes and booleans changed: the newest fully, older ones less, and nothing that is this many '
                                'steps old. Edges elsewhere stay sharp. 0 smooths the whole sculpt')
    remesh_weld: BoolProperty(name='Weld Nearby Parts', description='DynaMesh and Union also join separate parts that are '
                              'close but do not touch. Parts that overlap always become one. Creases within a part stay open')
    remesh_gap: FloatProperty(name='Merge Distance', description='Largest gap to bridge between two parts, as a part of the '
                              'longest side of the sculpt. Exact to about one face',
                              default=2, min=0.01, max=50, soft_min=0.1, soft_max=10, precision=2, step=10, subtype='PERCENTAGE')
    cut_tool: EnumProperty(name='Ctrl+Shift', description='What Ctrl+Shift+drag does', items=CUT_ITEMS, update=tools.choose)


def _shown(self, _):
    session.redraw()


def _sculptless(self, o):
    return o.type == 'MESH' and o != self.id_data


class NSBoolean(bpy.types.PropertyGroup):
    """A boolean that waits to be applied to the object it belongs to."""
    object: PointerProperty(type=bpy.types.Object, name='Object', poll=_sculptless, description='Its modifiers count')
    op: EnumProperty(name='Operation', items=BOOLEAN_ITEMS, default='SUBTRACT', update=_shown)
    show: BoolProperty(name='Use', default=True, update=_shown,
                       description='Show it, and apply it with Apply All. Off: it is left out and stays in the list')
    depth: FloatProperty(name='Depth', description='How deep Inset goes into the surface', default=0.1, min=1e-5,
                         subtype='DISTANCE', update=_shown)
    # How the object was shown before
    display: StringProperty()
    render: BoolProperty()


class NSMeshData(bpy.types.PropertyGroup):
    blob: PointerProperty(type=bpy.types.Mesh)
    base: PointerProperty(type=bpy.types.Mesh)
    real: PointerProperty(type=bpy.types.Mesh)  # on a stand-in: the mesh it stands for
    level: IntProperty()
    sets: BoolProperty()  # its face sets are up to date: having none means that there are none
    topology: StringProperty()
    stack: StringProperty()


def _strength(self, _):
    s = session.current
    if s and not session.syncing():
        s.eng.layer_strength(self.uid, self.strength)
        s.touched(later=True)
        session.sync_layers()
        session.redraw()


def _visible(self, _):
    s = session.current
    if s and not session.syncing():
        s.eng.layer_visible(self.uid, self.visible)
        s.touched(later=True)
        session.sync_layers()
        session.redraw()


def _name(self, _):
    s = session.current
    if s and not session.syncing():
        s.eng.layer_rename(self.uid, self.name)
        s.touched()


def _edited(s):
    s.touched(later=True)
    session.sync_layers()
    session.redraw()


def _get_level(self):
    return session.current.eng.info['level'] + 1 if session.current else 1


def _set_level(self, value):
    s = session.current
    if s and not s.stroking and not s.orphan:
        s.eng.set_level(value - 1)
        _edited(s)


def _write_level(self, _):
    s = session.current
    if s and s.obj == self:
        s.flushed = -1


# The slider starts at 0 for each new drag: any other edit makes the current shape the new zero.
def _get_morph(self):
    s = session.current
    return s.morph_value if s and s.morph_version == s.eng.info['version'] else 0.0


def _set_morph(self, value):
    s = session.current
    if not s or s.stroking or s.orphan or not s.morph_here():
        return
    if s.morph_version != s.eng.info['version']:
        s.morph_tag += 1
    s.eng.morph_by(value / 100, s.morph_tag)
    s.morph_value, s.morph_version = value, s.eng.info['version']
    _edited(s)


class NSLayer(bpy.types.PropertyGroup):
    uid: IntProperty()
    name: StringProperty(name='Name', update=_name)
    strength: FloatProperty(name='Strength', soft_min=0, soft_max=1, min=-10, max=10, update=_strength)
    visible: BoolProperty(name='Visible', update=_visible)


CLASSES = (NSSettings, NSBoolean, NSMeshData, NSLayer)


def register():
    load_pictures()
    brush_props()
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.native_sculpt = PointerProperty(type=NSSettings)
    bpy.types.Mesh.native_sculpt = PointerProperty(type=NSMeshData)
    bpy.types.Object.native_sculpt_active = BoolProperty()  # hidden by a session of a version before 0.8
    bpy.types.Object.native_sculpt_step = StringProperty()  # see Session.tag
    bpy.types.Object.native_sculpt_write_level = IntProperty(
        name='Blender Level', min=0, max=16, update=_write_level,
        description='Highest subdivision level given to the Blender mesh. A lower one saves memory and time on '
                    'dense sculpts; the full sculpt is still stored in the file. 0: the level being sculpted')
    bpy.types.Object.native_sculpt_booleans = CollectionProperty(type=NSBoolean)
    bpy.types.Object.native_sculpt_boolean = IntProperty()  # the selected one
    bpy.types.Object.native_sculpt_boolean_res = IntProperty(
        name='Resolution', min=0, max=4096, description='Number of faces along the longest side after a boolean. 0: as dense as the sculpt is')
    bpy.types.Object.native_sculpt_boolean_method = EnumProperty(
        name='Method', items=(
            ('REMESH', 'Remeshed', 'Even quads all over, as from DynaMesh: good to sculpt on. Detail and edges are as fine as the resolution'),
            ('EXACT', 'Exact', 'Keep both surfaces as they are, with all points and all detail, and split faces only along the seam, which stays sharp')),
        description='How the sculpt booleans of this object are applied')
    bpy.types.Object.native_sculpt_boolean_keys = BoolProperty(
        name='Boolean Keys for the Sculpt', default=True,
        description='The boolean shortcuts of Object Mode make sculpt booleans on this object. Off: they do what they do on other objects')
    bpy.types.WindowManager.native_sculpt_layers = CollectionProperty(type=NSLayer)
    bpy.types.WindowManager.native_sculpt_layer_index = IntProperty()
    bpy.types.WindowManager.native_sculpt_level = IntProperty(
        name='Level', description='Subdivision level. 1 is the lowest', min=1, max=16, get=_get_level, set=_set_level)
    bpy.types.WindowManager.native_sculpt_morph = FloatProperty(
        name='Morph', description='Blend towards the morph target. 100: onto it, negative: away from it',
        min=-100, max=100, precision=0, subtype='PERCENTAGE', get=_get_morph, set=_set_morph)


def unregister():
    global _previews
    del bpy.types.Scene.native_sculpt, bpy.types.Mesh.native_sculpt, bpy.types.Object.native_sculpt_active
    del bpy.types.Object.native_sculpt_write_level, bpy.types.Object.native_sculpt_step
    del bpy.types.Object.native_sculpt_booleans, bpy.types.Object.native_sculpt_boolean
    del bpy.types.Object.native_sculpt_boolean_method, bpy.types.Object.native_sculpt_boolean_res, bpy.types.Object.native_sculpt_boolean_keys
    del bpy.types.WindowManager.native_sculpt_layers, bpy.types.WindowManager.native_sculpt_layer_index
    del bpy.types.WindowManager.native_sculpt_level, bpy.types.WindowManager.native_sculpt_morph
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
    bpy.utils.previews.remove(_previews)
    _previews = None
