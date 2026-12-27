# SPDX-License-Identifier: GPL-3.0-or-later
"""Bulk exchange between the engine and Blender meshes through raw array addresses.

Addresses are fetched right before each use: asking for them makes Blender un-share the array
from undo steps, so writing to them never alters a stored undo state.
"""
import ctypes

import bpy
import numpy as np

from . import engine as E

BLOB_PREFIX = '.NativeSculpt data'


def address(collection):
    return collection[0].as_pointer() if len(collection) else 0


def corner_verts(me):
    return address(me.attributes['.corner_vert'].data)


def positions(me):
    return address(me.vertices)


def face_offsets(me):
    a = np.empty(len(me.polygons) + 1, np.int32)
    me.polygons.foreach_get('loop_start', a[:-1])
    a[-1] = len(me.loops)
    return a


_raw_starts = None


def face_starts(me):
    """Address of the array of face starts, one more than there are faces, or None. foreach_set takes a second for 40M faces."""
    global _raw_starts
    if _raw_starts is None:  # Blender does not promise that a face is a place in this array, so try it out
        t = bpy.data.meshes.new('.NativeSculpt')
        try:
            t.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (2, 0, 0)], [], [(0, 1, 2, 3), (1, 4, 2), (0, 2, 4)])
            a = [t.polygons[k].as_pointer() for k in range(3)]
            _raw_starts = [x - a[0] for x in a] == [0, 4, 8] and np.ctypeslib.as_array((ctypes.c_int * 4).from_address(a[0])).tolist() == [0, 4, 7, 10]
        finally:
            bpy.data.meshes.remove(t)
    return address(me.polygons) if _raw_starts and len(me.polygons) else None


def topology_hash(me):
    h = E.hash_bytes(corner_verts(me), len(me.loops) * 4)
    return f'{len(me.vertices)}:{len(me.polygons)}:{len(me.loops)}:{h:x}'


def tag_positions(me):
    """Tell Blender the raw position array changed (normals, bounds, depsgraph)."""
    me.vertices[0].co = me.vertices[0].co
    me.update()


def _triangles(me):
    me.calc_loop_triangles()
    n = len(me.loop_triangles)
    tris, faces = np.empty(n * 3, np.int32), np.empty(n, np.int32)
    me.loop_triangles.foreach_get('vertices', tris)
    me.loop_triangles.foreach_get('polygon_index', faces)
    return tris, faces


def _flags(me, name, domain):
    a = me.attributes.get(name)
    if a is None or a.domain != domain or a.data_type != 'BOOLEAN' or not len(a.data):
        return None
    x = np.empty(len(a.data), bool)
    a.data.foreach_get('value', x)
    return x if x.any() else None


def sharp_edges(me, flat=False):
    """Edges that are marked sharp, as pairs of vertices, or None. flat: also those of flat faces."""
    x = _flags(me, 'sharp_edge', 'EDGE')
    f = _flags(me, 'sharp_face', 'FACE') if flat and len(me.polygons) < 4000000 else None
    if f is not None:
        e = np.empty(len(me.loops), np.int32)
        me.loops.foreach_get('edge_index', e)
        x = np.zeros(len(me.edges), bool) if x is None else x
        x[e[np.repeat(f, np.diff(face_offsets(me)))]] = True
    if x is None:
        return None
    v = np.empty(len(me.edges) * 2, np.int32)
    me.edges.foreach_get('vertices', v)
    return v.reshape(-1, 2)[x]


def create_engine(me, flat=False):
    off = face_offsets(me)
    tris = faces = None
    if (np.diff(off) > 4).any():
        tris, faces = _triangles(me)
    eng = E.Engine.create(positions(me), len(me.vertices), corner_verts(me), off, len(me.polygons), tris, faces)
    sharp = sharp_edges(me, flat)
    if sharp is not None:
        eng.set_sharp(sharp)
    return eng


def create_joined(meshes):
    """One engine for several meshes, which are used as tools."""
    co, cv, off, tris, faces, sharp = [], [], [np.zeros(1, np.int32)], [], [], []
    nv = nc = nf = 0
    many = any((np.diff(face_offsets(me)) > 4).any() for me in meshes)
    for me in meshes:
        a, b = np.empty(len(me.vertices) * 3, np.float32), np.empty(len(me.loops), np.int32)
        me.vertices.foreach_get('co', a)
        me.loops.foreach_get('vertex_index', b)
        co.append(a)
        cv.append(b + nv)
        off.append(face_offsets(me)[1:] + nc)
        if many:
            t, f = _triangles(me)
            tris.append(t + nv)
            faces.append(f + nf)
        e = sharp_edges(me, True)
        if e is not None:
            sharp.append(e + nv)
        nv, nc, nf = nv + len(me.vertices), nc + len(me.loops), nf + len(me.polygons)
    join = lambda x: np.concatenate(x).astype(x[0].dtype) if x else None
    eng = E.Engine.create(join(co), nv, join(cv), join(off), nf, join(tris), join(faces))
    if sharp:
        eng.set_sharp(join(sharp))
    return eng


def write_positions(eng, me):
    eng.get_positions(positions(me))
    tag_positions(me)


FACE_SETS = '.sculpt_face_set'


def face_sets(me):
    """Address of Blender's face sets, or None."""
    a = me.attributes.get(FACE_SETS)
    return address(a.data) if a and a.domain == 'FACE' and a.data_type == 'INT' and len(a.data) else None


def write_face_sets(eng, me):
    """Polygroups become the face sets of the mesh. Without any it gets none, as Blender itself leaves it."""
    a = me.attributes.get(FACE_SETS)
    grouped = eng.info['grouped']
    if a and not (grouped and face_sets(me)):
        me.attributes.remove(a)
        a = None
    if grouped:
        if a is None:
            me.attributes.new(FACE_SETS, 'INT', 'FACE')
        eng.get_face_sets(face_sets(me))


def write_base_topology(eng, me):
    nv, nf, nc = eng.base_sizes()
    ne = eng.base_edge_count()
    me.clear_geometry()
    me.vertices.add(nv)
    me.edges.add(ne)
    me.loops.add(nc)
    me.polygons.add(nf)
    starts = face_starts(me)
    off = np.empty(nf + 1, np.int32) if starts is None else starts
    eng.fill_base(corner_verts(me), off, address(me.attributes['.corner_edge'].data), address(me.attributes['.edge_verts'].data))
    if starts is None:
        me.polygons.foreach_set('loop_start', off[:-1])
    if eng.get_sharp():  # an exact boolean left a seam
        eng.get_sharp(address(me.attributes.new('sharp_edge', 'BOOLEAN', 'EDGE').data))
    me.update()


_VALUE = {'FLOAT': ('value', np.float32, 1), 'INT': ('value', np.int32, 1), 'BOOLEAN': ('value', bool, 1),
          'FLOAT2': ('vector', np.float32, 2), 'FLOAT_VECTOR': ('vector', np.float32, 3),
          'FLOAT_COLOR': ('color', np.float32, 4), 'BYTE_COLOR': ('color', np.float32, 4)}


def _attributes(me):
    return [a.name for a in me.attributes if a.domain in {'POINT', 'CORNER', 'FACE'} and a.data_type in _VALUE
            and a.name != 'position' and not a.name.startswith('.')]


def has_attributes(me):
    """Is there anything besides the shape that a new base mesh should get from this one?"""
    if _attributes(me):
        return True
    a = bpy.data.objects.new('.NativeSculpt', me)
    try:
        return len(a.vertex_groups) > 0
    finally:
        bpy.data.objects.remove(a)


def reconstructed_base(eng, old):
    """Mesh for the lowest level after Reconstruct, with the attributes of the mesh it came from."""
    return _mapped_base(eng, old, ())


def cut_base(eng, old):
    """The same after a cut. New points get values between those of their old neighbours, caps get none."""
    return _mapped_base(eng, old, (eng.cut_mix(0), eng.cut_mix(1)))


def _mapped_base(eng, old, mixes):
    v, c, f = eng.reconstruct_map()
    me = bpy.data.meshes.new(old.name)
    write_base_topology(eng, me)
    pick = {'POINT': v, 'CORNER': c, 'FACE': f}
    mix = dict(zip(('POINT', 'CORNER'), mixes))

    def mapped(x, domain, blend):
        i = pick[domain]
        y = x[i]
        y[i < 0] = 0
        if blend and domain in mix:
            to, ids, w = mix[domain]
            y[to] = sum(x[ids[:, k]] * np.where(ids[:, k] < 0, 0, w[:, k])[:, None] for k in range(3))
        return y
    co = np.empty(len(old.vertices) * 3, np.float32)
    old.vertices.foreach_get('co', co)
    me.vertices.foreach_set('co', mapped(co.reshape(-1, 3), 'POINT', True).ravel())
    for m in old.materials:
        me.materials.append(m)
    for name in _attributes(old):
        a = old.attributes[name]
        prop, dtype, dim = _VALUE[a.data_type]
        x = np.empty(len(a.data) * dim, dtype)
        a.data.foreach_get(prop, x)
        b = me.attributes.get(name) or me.attributes.new(name, a.data_type, a.domain)
        b.data.foreach_set(prop, mapped(x.reshape(-1, dim), b.domain, dtype == np.float32).ravel())
    if old.uv_layers.active and old.uv_layers.active.name in me.uv_layers:
        me.uv_layers.active = me.uv_layers[old.uv_layers.active.name]
    a, b = bpy.data.objects.new('.NativeSculpt', old), None
    try:
        if a.vertex_groups:
            b = bpy.data.objects.new('.NativeSculpt', me)
            to = [b.vertex_groups.new(name=g.name) for g in a.vertex_groups]
            for i, o in enumerate(v.tolist()):
                for g in old.vertices[o].groups if o >= 0 else ():
                    to[g.group].add((i,), g.weight, 'REPLACE')
    finally:
        for o in (a, b):
            if o:
                bpy.data.objects.remove(o)
    me.update()
    return me


def difference_object(eng, name):
    co, cv, n = eng.difference_mesh()
    if not len(n):
        return None
    me = bpy.data.meshes.new(name)
    me.vertices.add(len(co))
    me.loops.add(len(cv))
    me.polygons.add(len(n))
    me.vertices.foreach_set('co', co.ravel())
    me.loops.foreach_set('vertex_index', cv)
    me.polygons.foreach_set('loop_start', np.concatenate([[0], np.cumsum(n)[:-1]]).astype(np.int32))
    me.update(calc_edges=True)
    return bpy.data.objects.new(name, me)


def write_level(eng, me, base):
    """Fill `me` with the topology of the engine's current level (> 0)."""
    i = eng.info
    ne = eng.edge_count()
    me.clear_geometry()
    me.vertices.add(i['verts'])
    me.edges.add(ne)
    me.loops.add(i['corners'])
    me.polygons.add(i['faces'])
    starts = face_starts(me)
    if starts is None:
        me.polygons.foreach_set('loop_start', np.arange(0, i['corners'], 4, dtype=np.int32))
    else:
        a = np.arange(0, i['corners'] + 1, 4, dtype=np.int32)
        ctypes.memmove(starts, a.ctypes.data, a.nbytes)
    # Only a base with several materials needs to know which of its faces each face came from.
    mi = base.attributes.get('material_index') if base is not None else None
    orig = np.empty(i['faces'], np.int32) if mi and mi.domain == 'FACE' and mi.data_type == 'INT' else None
    eng.topology(corner_verts(me), address(me.attributes['.corner_edge'].data),
                 address(me.attributes['.edge_verts'].data), orig)
    eng.get_positions(positions(me))
    if base is not None:
        copy_attributes(eng, me, base, orig)
    tag_positions(me)


def copy_attributes(eng, me, base, orig):
    me.materials.clear()
    for m in base.materials:
        me.materials.append(m)
    if orig is not None:
        a = np.empty(len(base.polygons), np.int32)
        base.attributes['material_index'].data.foreach_get('value', a)
        me.polygons.foreach_set('material_index', a[orig])
    active = base.uv_layers.active.name if base.uv_layers.active else None
    for uv in base.uv_layers:
        src = np.empty(len(base.loops) * 2, np.float32)
        uv.uv.foreach_get('vector', src)
        dst = me.uv_layers.new(name=uv.name, do_init=False)
        if dst:
            eng.corner_attr(src, 2, address(dst.uv))
    if active and active in me.uv_layers:
        me.uv_layers.active = me.uv_layers[active]


# ---- session data (levels, layers, mask) inside the .blend
# Stored as the position bytes of a hidden, vertex-only mesh datablock, which Blender saves,
# shares between undo steps and carries along with the object like any other data.

def write_blob(eng, blob, name):
    n = eng.serialized_size()
    need = (n + 11) // 12
    if blob is None or blob.users > 1 or not need <= len(blob.vertices) <= need * 1.5 + 64:
        blob = bpy.data.meshes.new(f'{BLOB_PREFIX} {name}')
        blob.vertices.add(need + need // 16)
    if eng.serialize(positions(blob)) != n:
        raise E.EngineError('could not store sculpt data')
    return blob


def read_blob(blob):
    return E.Engine.deserialize(positions(blob), len(blob.vertices) * 12)


def alpha(image, limit=1024):
    """Brightness of an image as a square array of 0..1, or None when it has no pixels."""
    w, h = image.size
    if not w or not h:
        return None
    a = np.empty(w * h * image.channels, np.float32)
    image.pixels.foreach_get(a)
    a = a.reshape(h, w, image.channels)
    c = image.channels
    g = a[..., :3] @ np.array([0.2126, 0.7152, 0.0722], np.float32) if c >= 3 else a[..., 0].copy()
    if c in (2, 4):
        g *= a[..., -1]
    n = min(limit, max(w, h))
    # Average what falls into one cell of a smaller image, repeat what a larger one needs.
    k = max(1, -(-max(w, h) // n))
    if k > 1:
        g = np.pad(g, ((0, -h % k), (0, -w % k)), 'edge')
        g = g.reshape(g.shape[0] // k, k, g.shape[1] // k, k).mean((1, 3))
    m = max(g.shape)
    out = np.zeros((m, m), np.float32)  # not square: centered
    y, x = (m - g.shape[0]) // 2, (m - g.shape[1]) // 2
    out[y:y + g.shape[0], x:x + g.shape[1]] = g
    return np.clip(np.nan_to_num(out), 0, 1)
