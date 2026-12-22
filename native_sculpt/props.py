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
]


class NSSettings(bpy.types.PropertyGroup):
    brush: EnumProperty(name='Brush', items=BRUSH_ITEMS, default='CLAY')
    size: IntProperty(name='Size', description='Brush radius in pixels', default=60, min=1, max=2000, soft_max=500,
                      subtype='PIXEL')
    strength: FloatProperty(name='Strength', default=0.5, min=0, max=1, subtype='FACTOR')
    smooth_strength: FloatProperty(name='Shift Smooth', description='Strength of smoothing while holding Shift',
                                   default=0.7, min=0, max=1, subtype='FACTOR')
    falloff: EnumProperty(name='Falloff', default='SMOOTH', items=[
        ('SMOOTH', 'Smooth', ''), ('SPHERE', 'Sphere', ''), ('SHARP', 'Sharp', ''), ('LINEAR', 'Linear', '')])
    spacing: FloatProperty(name='Spacing', description='Distance between dabs relative to brush diameter',
                           default=0.1, min=0.02, max=1, subtype='FACTOR')
    pressure_size: BoolProperty(name='Pressure Size', description='Pen pressure changes the size')
    pressure_strength: BoolProperty(name='Pressure Strength', description='Pen pressure changes the strength',
                                    default=True)
    symmetry_x: BoolProperty(name='X Symmetry', default=True)
    color: FloatVectorProperty(name='Color', description='Display color of the sculpt', subtype='COLOR_GAMMA',
                               default=(0.62, 0.42, 0.34), min=0, max=1)


class NSMeshData(bpy.types.PropertyGroup):
    blob: PointerProperty(type=bpy.types.Mesh)
    base: PointerProperty(type=bpy.types.Mesh)
    level: IntProperty()
    topology: StringProperty()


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
    bpy.types.WindowManager.native_sculpt_layers = CollectionProperty(type=NSLayer)
    bpy.types.WindowManager.native_sculpt_layer_index = IntProperty()


def unregister():
    del bpy.types.Scene.native_sculpt, bpy.types.Mesh.native_sculpt, bpy.types.Object.native_sculpt_active
    del bpy.types.WindowManager.native_sculpt_layers, bpy.types.WindowManager.native_sculpt_layer_index
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
