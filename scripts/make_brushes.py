"""Make native_sculpt/assets/brushes.blend, the brushes Blender's shelf shows besides its own, with their pictures.
Only needed after changing something here: blender -b --factory-startup --python scripts/make_brushes.py"""
import os

import bpy
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'native_sculpt', 'assets', 'brushes.blend')
CONTRAST = '650ad315-0880-451e-8f49-7339af60808a'  # Blender's catalog
N, AA = 256, 3


def step(a, b, x):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


def morph_picture():
    """A shape on a ball that goes back into it on the right, where a dashed line keeps its outline."""
    n = N * AA
    x, y = np.meshgrid((np.arange(n) + .5) / n * 2 - 1, (np.arange(n) + .5) / n * 2 - 1)
    px = 2 / N
    # the ball, larger than the picture as on Blender's
    r, cy = 1.12, -.25
    d = np.hypot(x, y - cy)
    ball = np.sqrt(np.clip(r * r - d * d, 0, None))
    # the shape: a thick round slab
    a, q = np.arctan2(y + .02, x), np.hypot(x, y + .02)
    rim = .66
    inside = rim - q
    left = 1 - step(-.10, .42, x + .35 * y)
    bump = step(-.02, .20, inside) * left
    h = ball + .24 * bump
    gy, gx = np.gradient(h, 2 / n)
    normal = np.stack([-gx, -gy, np.ones_like(h)], -1)
    normal /= np.linalg.norm(normal, axis=-1, keepdims=True)
    light = np.array([-.25, .55, .8]); light /= np.linalg.norm(light)
    lit = np.clip(normal @ light, 0, 1)
    tone = (.16 + .24 * lit) * (1 - bump) + (.30 + .60 * lit) * bump
    rgb = np.repeat(tone[..., None], 3, -1)
    # the outline, dashed, where the shape is gone
    dash = step(-.45, -.25, np.cos(a * 14))
    line = (1 - step(.038, .038 + px, np.abs(inside))) * step(.16, .18, x + .35 * y) * step(.35, .65, dash)
    rgb = rgb * (1 - line[..., None]) + np.array([1, .49, .38]) * line[..., None]
    alpha = np.maximum(1 - step(r - px, r, d), line)
    p = np.concatenate([rgb * alpha[..., None], alpha[..., None]], -1).reshape(N, AA, N, AA, 4).mean((1, 3))
    p[..., :3] /= np.maximum(p[..., 3:], 1e-6)
    return p.astype(np.float32)


def main():
    b = bpy.data.brushes.new('Morph', mode='SCULPT')
    b.sculpt_brush_type = 'DISPLACEMENT_ERASER'  # the nearest of Blender's types; see brush.KINDS
    b.size, b.strength, b.spacing = 100, 1.0, 10
    b.curve_distance_falloff_preset = 'SMOOTHER'
    b.use_pressure_strength = True
    b.cursor_color_add = b.cursor_color_subtract = .75, .75, .75, .9
    b.asset_mark()
    m = b.asset_data
    m.catalog_id = CONTRAST
    m.author, m.license = 'NativeSculpt', 'GPL-3.0-or-later'
    m.description = 'Paint the stored morph target back. Inverted: push away from it'
    b.preview_ensure()
    b.preview.image_size = N, N
    b.preview.image_pixels_float.foreach_set(morph_picture().ravel())
    bpy.data.libraries.write(OUT, {b}, compress=True)
    print('wrote', OUT, os.path.getsize(OUT))


main()
