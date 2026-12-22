# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty,
                       IntProperty, PointerProperty, StringProperty)

from . import session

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
]

CUT_ITEMS = [
    ('SELECT_RECT', 'Select Rect', 'Show only what the rectangle touches. Alt hides what is inside'),
    ('SELECT_LASSO', 'Select Lasso', 'Show only what the lasso touches. Alt hides what is inside'),
    ('TRIM_LINE', 'Trim Curve', 'Cut off the shaded side of a line and close the cut. Alt changes the side'),
    ('SLICE_LINE', 'Slice Curve', 'Cut along a line into two closed parts. Ctrl+Shift+click then isolates one'),
    ('TRIM_RECT', 'Trim Rect', 'Keep only the inside of a rectangle. Alt cuts the inside away'),
    ('TRIM_LASSO', 'Trim Lasso', 'Keep only the inside of a lasso. Alt cuts the inside away'),
]

MASK_ITEMS = [
    ('BRUSH', 'Brush', 'Ctrl+drag on the sculpt paints the mask'),
    ('RECT', 'Rect', 'Ctrl+drag masks what lies in a rectangle'),
    ('LASSO', 'Lasso', 'Ctrl+drag masks what lies in a lasso'),
]


def _alpha_ok(self, image):
    return image.type != 'RENDER_RESULT'


class NSSettings(bpy.types.PropertyGroup):
    brush: EnumProperty(name='Brush', items=BRUSH_ITEMS, default='CLAY')
    size: IntProperty(name='Size', description='Brush radius in pixels', default=60, min=1, max=2000, soft_max=500,
                      subtype='PIXEL')
    strength: FloatProperty(name='Strength', default=0.5, min=0, max=1, subtype='FACTOR')
    shift_brush: EnumProperty(name='Shift Brush', items=[b for b in BRUSH_ITEMS if b[0] != 'MASK'], default='SMOOTH',
                              description='Brush used while holding Shift. Shift+click a brush to choose it')
    smooth_strength: FloatProperty(name='Shift Strength', description='Strength of the brush used while holding Shift',
                                   default=0.7, min=0, max=1, subtype='FACTOR')
    shift_size: IntProperty(name='Shift Size', description='Size of the Shift brush, also Shift+wheel. 0: same as the brush',
                            default=0, min=0, max=2000, soft_max=500, subtype='PIXEL')
    mask_size: IntProperty(name='Mask Size', description='Size of the mask brush, also Ctrl+wheel and Ctrl+right drag. '
                           '0: same as the brush', default=0, min=0, max=2000, soft_max=500, subtype='PIXEL')
    mask_tool: EnumProperty(name='Ctrl', description='What Ctrl+drag does on the sculpt. On empty space it is always a shape',
                            items=MASK_ITEMS)
    lazy: IntProperty(name='Lazy Mouse', description='Length of the string the brush is pulled by, for steady lines. 0: off',
                      default=0, min=0, max=500, soft_max=150, subtype='PIXEL')
    alpha: PointerProperty(type=bpy.types.Image, name='Alpha', poll=_alpha_ok,
                           description='Gray image that shapes Draw, Clay, Clay Buildup, Inflate and Layer')
    show_groups: BoolProperty(name='Show Polygroups', description='Color the polygroups', default=True)
    silhouette: BoolProperty(name='Silhouette', description='Show the outline of the sculpt in a corner')
    silhouette_size: IntProperty(name='Size', default=25, min=10, max=50, subtype='PERCENTAGE')
    silhouette_corner: EnumProperty(name='Corner', default='BL', items=[
        ('BL', 'Bottom Left', ''), ('BR', 'Bottom Right', ''), ('TL', 'Top Left', ''), ('TR', 'Top Right', '')])
    falloff: EnumProperty(name='Falloff', default='SMOOTH', items=[
        ('SMOOTH', 'Smooth', ''), ('SPHERE', 'Sphere', ''), ('SHARP', 'Sharp', ''), ('LINEAR', 'Linear', '')])
    spacing: FloatProperty(name='Spacing', description='Distance between dabs relative to brush diameter',
                           default=0.1, min=0.02, max=1, subtype='FACTOR')
    pressure_size: BoolProperty(name='Pressure Size', description='Pen pressure changes the size')
    pressure_strength: BoolProperty(name='Pressure Strength', description='Pen pressure changes the strength',
                                    default=True)
    divide_smooth: BoolProperty(name='Smt', default=True,
                                description='Smooth the surface when dividing. Off: divide without changing the shape')
    remesh_res: IntProperty(name='Resolution', default=128, min=8, max=4096, soft_min=16, soft_max=1024,
                            description='Number of faces along the longest side of the sculpt')
    remesh_drag: BoolProperty(name='Remesh with Ctrl+Drag', description='Ctrl+drag beside the sculpt remeshes it, as in '
                              'ZBrush. With a mask, the first drag clears the mask')
    cut_tool: EnumProperty(name='Ctrl+Shift', description='What Ctrl+Shift+drag does', items=CUT_ITEMS)
    symmetry_x: BoolProperty(name='X Symmetry', default=True)
    color: FloatVectorProperty(name='Color', description='Display color of the sculpt', subtype='COLOR_GAMMA',
                               default=(0.62, 0.42, 0.34), min=0, max=1)


class NSMeshData(bpy.types.PropertyGroup):
    blob: PointerProperty(type=bpy.types.Mesh)
    base: PointerProperty(type=bpy.types.Mesh)
    level: IntProperty()
    topology: StringProperty()
    stack: StringProperty()


def _strength(self, _):
    s = session.current
    if s and not session.syncing():
        s.eng.layer_strength(self.uid, self.strength)
        s.touched()
        session.sync_layers()
        session.redraw()


def _visible(self, _):
    s = session.current
    if s and not session.syncing():
        s.eng.layer_visible(self.uid, self.visible)
        s.touched()
        session.sync_layers()
        session.redraw()


def _name(self, _):
    s = session.current
    if s and not session.syncing():
        s.eng.layer_rename(self.uid, self.name)
        s.touched()


def _edited(s):
    s.touched()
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


CLASSES = (NSSettings, NSMeshData, NSLayer)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.native_sculpt = PointerProperty(type=NSSettings)
    bpy.types.Mesh.native_sculpt = PointerProperty(type=NSMeshData)
    bpy.types.Object.native_sculpt_active = BoolProperty()
    bpy.types.Object.native_sculpt_write_level = IntProperty(
        name='Blender Level', min=0, max=16, update=_write_level,
        description='Highest subdivision level given to the Blender mesh. A lower one saves memory and time on '
                    'dense sculpts; the full sculpt is still stored in the file. 0: the level being sculpted')
    bpy.types.WindowManager.native_sculpt_layers = CollectionProperty(type=NSLayer)
    bpy.types.WindowManager.native_sculpt_layer_index = IntProperty()
    bpy.types.WindowManager.native_sculpt_level = IntProperty(
        name='SDiv', description='Subdivision level. 1 is the lowest', min=1, max=16, get=_get_level, set=_set_level)
    bpy.types.WindowManager.native_sculpt_morph = FloatProperty(
        name='Morph', description='Blend towards the morph target. 100: onto it, negative: away from it',
        min=-100, max=100, precision=0, subtype='PERCENTAGE', get=_get_morph, set=_set_morph)


def unregister():
    del bpy.types.Scene.native_sculpt, bpy.types.Mesh.native_sculpt, bpy.types.Object.native_sculpt_active
    del bpy.types.Object.native_sculpt_write_level
    del bpy.types.WindowManager.native_sculpt_layers, bpy.types.WindowManager.native_sculpt_layer_index
    del bpy.types.WindowManager.native_sculpt_level, bpy.types.WindowManager.native_sculpt_morph
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
