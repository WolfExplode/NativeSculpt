# SPDX-License-Identifier: GPL-3.0-or-later
"""Bulk exchange between the engine and Blender meshes through raw array addresses.

Addresses are fetched right before each use: asking for them makes Blender un-share the array
from undo steps, so writing to them never alters a stored undo state.
"""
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


def topology_hash(me):
    h = E.hash_bytes(corner_verts(me), len(me.loops) * 4)
    return f'{len(me.vertices)}:{len(me.polygons)}:{len(me.loops)}:{h:x}'


def tag_positions(me):
    """Tell Blender the raw position array changed (normals, bounds, depsgraph)."""
    me.vertices[0].co = me.vertices[0].co
    me.update()


def create_engine(me):
    off = face_offsets(me)
    tris = faces = None
    if (np.diff(off) > 4).any():
        me.calc_loop_triangles()
        n = len(me.loop_triangles)
        tris, faces = np.empty(n * 3, np.int32), np.empty(n, np.int32)
        me.loop_triangles.foreach_get('vertices', tris)
        me.loop_triangles.foreach_get('polygon_index', faces)
    return E.Engine.create(positions(me), len(me.vertices), corner_verts(me), off, len(me.polygons), tris, faces)


def write_positions(eng, me):
    eng.get_positions(positions(me))
    tag_positions(me)


def write_base_topology(eng, me):
    nv, nf, nc = eng.base_sizes()
    cv, off = eng.base_topology()
    me.clear_geometry()
    me.vertices.add(nv)
    me.loops.add(nc)
    me.polygons.add(nf)
    me.polygons.foreach_set('loop_start', off[:-1])
    me.loops.foreach_set('vertex_index', cv)
    me.update(calc_edges=True, calc_edges_loose=True)


def write_level(eng, me, base):
    """Fill `me` with the topology of the engine's current level (> 0)."""
    i = eng.info
    ne = eng.edge_count()
    me.clear_geometry()
    me.vertices.add(i['verts'])
    me.edges.add(ne)
    me.loops.add(i['corners'])
    me.polygons.add(i['faces'])
    me.polygons.foreach_set('loop_start', np.arange(0, i['corners'], 4, dtype=np.int32))
    orig = np.empty(i['faces'], np.int32)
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
    mi = base.attributes.get('material_index')
    if mi and mi.domain == 'FACE' and mi.data_type == 'INT':
        a = np.empty(len(base.polygons), np.int32)
        mi.data.foreach_get('value', a)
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
