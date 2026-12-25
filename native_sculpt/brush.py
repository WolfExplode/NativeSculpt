# SPDX-License-Identifier: GPL-3.0-or-later
"""What the engine makes of Blender's own brush: its type, size, strength, falloff, texture and so on."""
import os

import bpy
import numpy as np

from .engine import TABLE

# Blender's brush types and the engine's brush for each. The others have no counterpart.
KINDS = {'DRAW': 'DRAW', 'DRAW_SHARP': 'DRAW', 'CLAY': 'CLAY', 'CLAY_STRIPS': 'BUILDUP', 'CLAY_THUMB': 'CLAY',
         'LAYER': 'LAYER', 'INFLATE': 'INFLATE', 'BLOB': 'INFLATE', 'CREASE': 'CREASE', 'SMOOTH': 'SMOOTH',
         'PLANE': 'FLATTEN', 'PINCH': 'PINCH', 'GRAB': 'MOVE', 'SNAKE_HOOK': 'HOOK', 'MASK': 'MASK',
         'DRAW_FACE_SETS': 'FACE_SET', 'DISPLACEMENT_ERASER': 'MORPH'}  # which is the type of the Morph brush in assets/brushes.blend
# Brush assets that stand for the engine's brushes: Blender's own, and Morph from the add-on's library
ASSET = {'DRAW': 'Draw', 'CLAY': 'Clay', 'SMOOTH': 'Smooth', 'MOVE': 'Grab', 'INFLATE': 'Inflate/Deflate',
         'CREASE': 'Crease Sharp', 'MASK': 'Mask', 'MORPH': 'Morph', 'BUILDUP': 'Clay Strips',
         'FLATTEN': 'Flatten/Contrast', 'TRIM': 'Scrape/Fill', 'PINCH': 'Pinch/Magnify', 'HOOK': 'Snake Hook',
         'LAYER': 'Layer', 'FACE_SET': 'Face Set Paint'}
CARVES = {'DRAW', 'CLAY', 'BUILDUP', 'INFLATE', 'LAYER', 'CREASE'}  # can dig in, so Carve makes a difference
REVERSED = {'SUBTRACT', 'DEFLATE', 'CONTRAST', 'MAGNIFY', 'DEEPEN', 'PEAKS'}

_x = np.linspace(0, 1, TABLE, dtype=np.float32)  # 0 at the rim, 1 at the centre
FALLOFF = {'SMOOTH': 3 * _x ** 2 - 2 * _x ** 3, 'SMOOTHER': _x ** 3 * (_x * (_x * 6 - 15) + 10),
           'SPHERE': np.sqrt(2 * _x - _x ** 2), 'ROOT': np.sqrt(_x), 'SHARP': _x ** 2, 'LIN': _x, 'POW4': _x ** 4,
           'INVSQUARE': _x * (2 - _x), 'CONSTANT': np.ones_like(_x)}

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets')
LIBRARY = 'NativeSculpt'


def _same(a, b):
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def library():
    """The asset library with the add-on's own brushes, by which Blender's brush shelf shows them."""
    return next((l for l in bpy.context.preferences.filepaths.asset_libraries if _same(l.path, ASSETS)), None)


def register():
    l = library()
    if l:
        l.enabled = True
        return
    libs = bpy.context.preferences.filepaths.asset_libraries
    old = next((l for l in libs if l.name == LIBRARY and not os.path.isdir(l.path)), None)  # the add-on has moved
    if old:
        old.path, old.enabled = ASSETS, True
    else:
        libs.new(name=LIBRARY, directory=ASSETS)


def unregister():
    """Only turns it off: Blender does not find the brushes of a library that was removed and added again."""
    l = library()
    if l:
        l.enabled = False


def active(context):
    return context.tool_settings.sculpt.brush


def tool(context):
    t = context.workspace.tools.from_space_view3d_mode('SCULPT', create=False)
    return t.idname if t else ''


def is_brush_tool(idname):
    return idname == 'builtin.brush' or idname.startswith('builtin_brush')


def activate(k):
    """Make the asset for one of the engine's brushes the active one. RuntimeError when Blender does not find it."""
    _activate(*asset(k))


def asset(k):
    if k == 'MORPH':
        l = library()
        return 'CUSTOM', l.name if l else '', 'brushes.blend/Brush/Morph'
    return 'ESSENTIALS', '', 'brushes/essentials_brushes-mesh_sculpt.blend/Brush/' + ASSET[k]


def exists(ref):
    """Whether an asset library has the file of this asset."""
    l = next((l for l in bpy.context.preferences.filepaths.asset_libraries if l.name == ref[1]), None)
    return l is not None and os.path.isfile(os.path.join(l.path, ref[2].split('.blend')[0] + '.blend'))


def reference(context):
    """The asset of the active brush, or None."""
    r = context.tool_settings.sculpt.brush_asset_reference
    return (r.asset_library_type, r.asset_library_identifier, r.relative_asset_identifier) if r else None


def _is(a, b):
    return a[:2] == b[:2] and a[2].replace('\\', '/') == b[2].replace('\\', '/')


def _activate(library_type, library_name, path):
    return bpy.ops.brush.asset_activate(asset_library_type=library_type, asset_library_identifier=library_name,
                                        relative_asset_identifier=path)


_lent = None  # the chosen brush, its asset, the tool, and the asset in its place, while there is one


def chosen(context):
    return _lent[0] if _lent else active(context)


def lend(context, k, assets=()):
    """Put another brush in the place of the chosen one, as Blender does for Shift. So all of Blender shows it. The first
    of the assets that Blender finds; without any, one for the engine's brush, unless the chosen one is of that kind."""
    global _lent
    b, r = active(context), reference(context)
    if _lent or b is None or r is None or not assets and kind(b) == k:
        return
    old = tool(context)
    for a in assets or (asset(k),):
        if _is(a, r):
            return
        try:
            if 'FINISHED' in _activate(*a):
                _lent = b, r, old, reference(context)
                return
        except RuntimeError:
            pass  # the stroke works without


def lent():
    return _lent is not None


def forget():
    """The file with the brushes is gone."""
    global _lent
    _lent = None


def give_back(context):
    """The chosen brush is the active one again. Returns the asset and kind of a brush that was picked meanwhile, or None."""
    global _lent
    if _lent is None or context.mode != 'SCULPT':  # Blender only does it in the mode, so later then
        return None
    (_, ref, old, was), _lent = _lent, None
    now, b = reference(context), active(context)
    picked = (now, kind(b)) if now and b and not _is(now, was) else None
    try:
        _activate(*ref)
        if tool(context) != old:
            bpy.ops.wm.tool_set_by_id(name=old)
    except RuntimeError as e:
        print('NativeSculpt: could not go back to the chosen brush:', e)
    return picked


def kind(b):
    """The engine's brush, or None."""
    k = KINDS.get(b.sculpt_brush_type)
    if k == 'FLATTEN' and (b.plane_height == 0 or b.plane_depth == 0):
        return 'TRIM'  # works on one side of the plane only
    return k


def reverse(b):
    """Does the brush work the other way round than the engine's by default?"""
    d = b.direction
    if b.sculpt_brush_type == 'CREASE':  # the engine's cuts in, as Blender's does when it subtracts
        return d == 'ADD'
    if b.sculpt_brush_type == 'PLANE':
        return (d in REVERSED) != (b.plane_height == 0 and b.plane_depth > 0)
    return d in REVERSED


def falloff(b):
    p = b.curve_distance_falloff_preset
    if p != 'CUSTOM':
        return FALLOFF[p]
    c = b.curve_distance_falloff
    c.initialize()
    return np.array([c.evaluate(c.curves[0], 1 - x) for x in _x.tolist()], np.float32).clip(0, 1)


def owner(context, b, unified):
    """What has the size or strength: the brush, or the settings for all brushes."""
    ups = context.tool_settings.sculpt.unified_paint_settings
    return ups if getattr(ups, unified) else b


def pixels(context, b):
    """Radius on the screen. Not for brushes with a size in the scene."""
    return max(1.0, owner(context, b, 'use_unified_size').size / 2)


def resize(context, by):
    """Change the size of the active brush where Blender keeps it: in the brush, or for all brushes."""
    b = active(context)
    if b is None:
        return
    o = owner(context, b, 'use_unified_size')
    if o.use_locked_size == 'SCENE':
        bpy.ops.brush.scale_size(scalar=1.1 if by > 0 else 1 / 1.1)
    else:
        o.size = min(max(1, o.size + by), 10000)


def radius(context, b, eng, point, scale):
    """Radius in pixels at a point of the surface."""
    o = owner(context, b, 'use_unified_size')
    if o.use_locked_size != 'SCENE':
        return pixels(context, b)
    one = eng.radius_at(point, 1.0) * scale
    return max(1.0, o.unprojected_size / 2 / one) if one > 0 else pixels(context, b)


def strength(context, b):
    return owner(context, b, 'use_unified_strength').strength


def image(b):
    t = b.texture
    return t.image if t is not None and t.type == 'IMAGE' else None


def symmetry(me):
    return me.use_mirror_x + 2 * me.use_mirror_y + 4 * me.use_mirror_z
