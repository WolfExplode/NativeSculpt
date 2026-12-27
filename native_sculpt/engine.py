# SPDX-License-Identifier: GPL-3.0-or-later
"""ctypes binding of the native engine. Works without bpy, so tests can use it directly."""
import ctypes as C
import os

import numpy as np

BRUSHES = ('DRAW', 'CLAY', 'SMOOTH', 'MOVE', 'INFLATE', 'CREASE', 'MASK', 'MORPH',
           'BUILDUP', 'FLATTEN', 'TRIM', 'PINCH', 'HOOK', 'LAYER', 'FACE_SET')
MASK_OPS = ('CLEAR', 'INVERT', 'FILL', 'GROW', 'SHRINK', 'BLUR', 'SHARPEN')
FALLOFFS = ('SMOOTH', 'SPHERE', 'SHARP', 'LINEAR', 'TABLE')
TABLE = 257  # values of a falloff given as an array, from the rim to the centre


class EngineError(RuntimeError):
    pass


class BrushParams(C.Structure):
    _fields_ = [
        ('type', C.c_int), ('falloff', C.c_int), ('invert', C.c_int), ('sym', C.c_int),
        ('size', C.c_float), ('strength', C.c_float), ('spacing', C.c_float),
        ('pressure_size', C.c_float), ('pressure_strength', C.c_float), ('carve', C.c_int),
    ]


_lib = None


def lib():
    global _lib
    if _lib is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ns_engine.dll')
        d = C.CDLL(path)
        vp, i, f, i64 = C.c_void_p, C.c_int, C.c_float, C.c_int64
        sigs = {
            'ns_abi': (i,), 'ns_free_memory': (i64,), 'ns_error': (C.c_char_p,), 'ns_init': (None,), 'ns_shutdown': (None,),
            'ns_create': (vp, vp, i, vp, vp, i, vp, i, vp), 'ns_free': (None, vp),
            'ns_serialize': (i64, vp, vp), 'ns_deserialize': (vp, vp, i64),
            'ns_info': (None, vp, vp), 'ns_set_undo_limit': (None, vp, i64), 'ns_forget': (None, vp),
            'ns_chunk_sizes': (None, vp, vp), 'ns_lod_build': (i, vp, i, vp), 'ns_lod_copy': (None, vp), 'ns_lods': (i, vp),
            'ns_gl_draw': (i, vp, vp, vp, f, f, i, i, vp), 'ns_gl_wire': (i, vp, vp, vp, f, f), 'ns_gl_free': (None,), 'ns_gl_release': (None,),
            'ns_update_draw': (i, vp, vp), 'ns_fill_verts': (None, vp, vp, i, vp, vp),
            'ns_tint_state': (i, vp, vp, vp), 'ns_fill_tints': (None, vp, vp, i, vp, vp),
            'ns_solid_tints': (None, vp, vp, i, vp, vp),
            'ns_wire': (i, vp, vp, vp, f, f, vp, vp, vp), 'ns_wire_lines': (i, vp, i, i, vp, vp),
            'ns_visible': (i, vp, vp, vp, f, f, vp, vp), 'ns_bounds': (None, vp, vp),
            'ns_view': (None, vp, vp, vp, f, f), 'ns_raycast': (i, vp, f, f, vp),
            'ns_falloff': (None, vp),
            'ns_radius_at': (f, vp, f, f, f, f),
            'ns_stroke_begin': (i, vp, vp), 'ns_stroke_sample': (i, vp, f, f, f), 'ns_stroke_end': (i, vp, i), 'ns_carved': (i, vp), 'ns_swath': (i, vp, vp, i), 'ns_carve': (i, vp, i),
            'ns_transform_begin': (i, vp, i, vp), 'ns_transform_to': (i, vp, vp), 'ns_free_center': (i, vp, vp),
            'ns_edge_at': (i, vp, f, f, f, f, vp),
            'ns_undo': (i, vp), 'ns_redo': (i, vp), 'ns_divide': (i, vp, i), 'ns_cage': (i, vp), 'ns_delete_lower': (i, vp),
            'ns_reconstruct': (i, vp), 'ns_reconstruct_map': (None, vp, vp, vp, vp),
            'ns_morph': (i, vp, i), 'ns_morph_by': (i, vp, f, i),
            'ns_diff_build': (i, vp, vp), 'ns_diff_copy': (None, vp, vp, vp, vp),
            'ns_set_level': (i, vp, i),
            'ns_delete_higher': (i, vp), 'ns_mask_op': (i, vp, i),
            'ns_hide': (i, vp, i, vp, i, i), 'ns_hide_state': (i, vp, vp), 'ns_hide_tris': (i, vp, i, vp),
            'ns_cut': (i, vp, vp, i, i, i, i), 'ns_delete_hidden': (i, vp, i), 'ns_remesh': (i, vp, i, f, f, i, i, i),
            'ns_boolean': (i, vp, vp, vp, i, i, f, f, i, i, i), 'ns_dense': (i, vp, i, vp), 'ns_exact': (i, vp, vp, vp, i, i), 'ns_set_sharp': (None, vp, vp, i), 'ns_get_sharp': (i, vp, vp), 'ns_field': (i, vp, i, vp, vp, vp), 'ns_check': (i, vp), 'ns_cut_mix': (i, vp, i, vp),
            'ns_layer_add': (i, vp, C.c_char_p), 'ns_layer_op': (i, vp, i, i, f),
            'ns_layer_rename': (i, vp, i, C.c_char_p), 'ns_layer_get': (i, vp, i, vp, vp, vp, i),
            'ns_get_positions': (None, vp, vp), 'ns_sync_positions': (i64, vp, vp, f),
            'ns_get_base': (None, vp, vp, vp, vp, vp), 'ns_base_edges': (i64, vp), 'ns_base_sizes': (None, vp, vp), 'ns_has_mask': (i, vp),
            'ns_edge_count': (i64, vp), 'ns_get_topology': (None, vp, vp, vp, vp, vp),
            'ns_corner_attr': (i, vp, vp, i, vp), 'ns_copy': (None, vp, vp, i64), 'ns_hash': (C.c_uint64, vp, i64),
            'ns_ptr_positions': (vp, vp), 'ns_ptr_normals': (vp, vp), 'ns_ptr_mask': (vp, vp), 'ns_test_whole': (None, i),
            'ns_mask_base': (None, vp, vp), 'ns_mask_set_base': (i, vp, vp),
            'ns_mask_shape': (i, vp, vp, i, i, i), 'ns_group': (i, vp, i), 'ns_group_normals': (i, vp, f), 'ns_group_grow': (i, vp, f, f, i), 'ns_groups': (i, vp, vp), 'ns_get_face_sets': (i, vp, vp), 'ns_sync_face_sets': (i64, vp, vp, i), 'ns_alpha': (i, vp, vp, i), 'ns_alpha_angle': (None, vp, f),
        }
        for name, (res, *args) in sigs.items():
            fn = getattr(d, name)
            fn.restype = res
            fn.argtypes = args
        if d.ns_abi() != 26:
            raise EngineError('ns_engine.dll does not match this add-on version')
        d.ns_init()
        _lib = d
    return _lib


def unload():
    """Stop worker threads and release the DLL file so the add-on can be updated or removed."""
    global _lib
    if _lib is None:
        return
    _lib.ns_gl_release()
    _lib.ns_shutdown()
    handle = _lib._handle
    _lib = None
    C.windll.kernel32.FreeLibrary.argtypes = [C.c_void_p]
    C.windll.kernel32.FreeLibrary(handle)


def _p(a):
    return a.ctypes.data if isinstance(a, np.ndarray) else a


class Engine:
    """One sculpt session. Array arguments may be numpy arrays or raw addresses."""

    INFO = ('levels', 'level', 'verts', 'faces', 'chunks', 'undo', 'redo', 'layers', 'recording',
            'active', 'version', 'memory', 'undo_memory', 'corners', 'stack', 'morph_level', 'hidden', 'grouped', 'state')

    def __init__(self, handle):
        if not handle:
            raise EngineError(lib().ns_error().decode())
        self.h = handle
        self._info = np.zeros(len(self.INFO), np.int64)

    @classmethod
    def create(cls, co, nv, corner_vert, face_off, nf, tris=None, tri_face=None):
        nt = 0 if tris is None else len(tri_face)
        return cls(lib().ns_create(_p(co), nv, _p(corner_vert), _p(face_off), nf,
                                   _p(tris) if nt else None, nt, _p(tri_face) if nt else None))

    @classmethod
    def deserialize(cls, address, nbytes):
        return cls(lib().ns_deserialize(_p(address), nbytes))

    def free(self):
        if self.h:
            lib().ns_free(self.h)
            self.h = None

    def _check(self, r):
        if r < 0:
            raise EngineError(lib().ns_error().decode())
        return r

    @property
    def info(self):
        lib().ns_info(self.h, self._info.ctypes.data)
        return dict(zip(self.INFO, self._info.tolist()))

    def serialized_size(self):
        return self._check(lib().ns_serialize(self.h, None))

    def serialize(self, address):
        return self._check(lib().ns_serialize(self.h, _p(address)))

    def chunk_sizes(self):
        n = self.info['chunks']
        v = np.empty(n, np.int32)
        lib().ns_chunk_sizes(self.h, v.ctypes.data)
        return v

    def lods(self):
        return lib().ns_lods(self.h)

    def chunk_tris(self, lod=0):
        """Triangles of all chunks in chunk-local vertex indices, and the count per chunk."""
        n = np.empty(self.info['chunks'], np.int32)
        self._check(lib().ns_lod_build(self.h, lod, n.ctypes.data))
        a = np.empty((int(n.sum()), 3), np.int32)
        lib().ns_lod_copy(a.ctypes.data)
        return a, n

    def refresh(self):
        """Bring normals and bounds up to date without listing what changed."""
        lib().ns_update_draw(self.h, None)

    def update_draw(self, n):
        a = np.empty(n, np.int32)
        return a[:lib().ns_update_draw(self.h, a.ctypes.data)]

    def fill_verts(self, chunks, offsets, out):
        c, o = np.ascontiguousarray(chunks, np.int32), np.ascontiguousarray(offsets, np.int64)
        lib().ns_fill_verts(self.h, c.ctypes.data, len(c), o.ctypes.data, out.ctypes.data)

    def tint_state(self, n):
        """A number that changes when the colors of all polygroups do (0: no groups), and the chunks whose colors
        changed since the last call."""
        a, k = np.empty(n, np.int32), C.c_int()
        return lib().ns_tint_state(self.h, a.ctypes.data, C.addressof(k)), a[:k.value]

    def solid_tints(self, chunks):
        """Whether each chunk has a single polygroup color, and which."""
        c = np.ascontiguousarray(chunks, np.int32)
        a, b = np.zeros(len(c), np.uint8), np.zeros(len(c), np.uint32)
        lib().ns_solid_tints(self.h, c.ctypes.data, len(c), a.ctypes.data, b.ctypes.data)
        return a.astype(bool), b

    def fill_tints(self, chunks, offsets, out):
        """Polygroup colors, 4 bytes per vertex, laid out like fill_verts."""
        c, o = np.ascontiguousarray(chunks, np.int32), np.ascontiguousarray(offsets, np.int64)
        lib().ns_fill_tints(self.h, c.ctypes.data, len(c), o.ctypes.data, out.ctypes.data)

    # order='C' in these: numpy would keep the columns of a Blender matrix.
    def visible(self, mvp, cam, width, height, n):
        """Indices of chunks to draw, and the level of detail for each."""
        a, b = np.empty(n, np.int32), np.empty(n, np.int32)
        m, c = np.array(mvp, np.float32, order='C'), np.array(cam, np.float32)
        k = lib().ns_visible(self.h, m.ctypes.data, c.ctypes.data, width, height, a.ctypes.data, b.ctypes.data)
        return a[:k], b[:k]

    def gl_draw(self, mvp, cam, width, height, spare=0, tint=False):
        """Draw the current level with the bound shader and upload up to `spare` chunks out of view.
        tint: also give the shader the polygroup colors, as attribute 1. Returns the number of uploaded chunks, -1 if not possible, and how many are still waiting."""
        m, c, left = np.array(mvp, np.float32, order='C'), np.array(cam, np.float32), C.c_int()
        return lib().ns_gl_draw(self.h, m.ctypes.data, c.ctypes.data, width, height, spare, tint, C.addressof(left)), left.value

    def gl_wire(self, mvp, cam, width, height):
        """Draw the wireframe with the bound shader, after gl_draw. Returns the number of lines."""
        m, c = np.array(mvp, np.float32, order='C'), np.array(cam, np.float32)
        return lib().ns_gl_wire(self.h, m.ctypes.data, c.ctypes.data, width, height)

    def wire(self, mvp, cam, width, height, chunks):
        """Chunks that show lines, the finest level of each to draw (steps coarser than the current one) and the width
        of its faces in pixels at a distance of 1."""
        m, c = np.array(mvp, np.float32, order='C'), np.array(cam, np.float32)
        a, b, w = np.empty(chunks, np.int32), np.empty(chunks, np.int32), np.empty(chunks, np.float32)
        k = lib().ns_wire(self.h, m.ctypes.data, c.ctypes.data, width, height, a.ctypes.data, b.ctypes.data, w.ctypes.data)
        return a[:k], b[:k], w[:k]

    def wire_lines(self, chunk, level):
        """Lines of a chunk as pairs of its vertices: those of the coarsest level, then what each finer one adds, down to `level`."""
        end = np.empty(7, np.int32)
        n = lib().ns_wire_lines(self.h, chunk, level, None, end.ctypes.data)
        a = np.empty((n // 2, 2), np.int32)
        lib().ns_wire_lines(self.h, chunk, level, a.ctypes.data, end.ctypes.data)
        return np.split(a, end[end >= 0][:-1] // 2)

    def bounds(self):
        a = np.empty(6, np.float32)
        lib().ns_bounds(self.h, a.ctypes.data)
        return a

    def set_view(self, mvp, width, height):
        m = np.asarray(mvp, np.float64)
        a, b = m.astype(np.float32).copy(), np.linalg.inv(m).astype(np.float32).copy()
        lib().ns_view(self.h, a.ctypes.data, b.ctypes.data, width, height)

    def raycast(self, x, y):
        a = np.empty(6, np.float32)
        return a if lib().ns_raycast(self.h, x, y, a.ctypes.data) else None

    def stroke_begin(self, brush, size=50.0, strength=0.5, invert=False, sym_x=False, falloff='SMOOTH',
                     spacing=0.1, pressure_size=0.0, pressure_strength=0.0, carve=0):
        """sym_x: X symmetry, or the sum of 1 for X, 2 for Y and 4 for Z. falloff: a name or an array of TABLE values.
        carve: a brush that digs leaves the far side alone, and makes a hole where it gets there. 1: during the stroke,
        2: carved() tells at the end that carve() is needed, for a mesh with data to carry over. 3, 4: as 1 and 2, but
        everything under the brush goes, right through the sculpt along the view, when the stroke ends."""
        if not isinstance(falloff, str):
            t = np.ascontiguousarray(falloff, np.float32)
            assert t.shape == (TABLE,)
            lib().ns_falloff(t.ctypes.data)
            falloff = 'TABLE'
        p = BrushParams(BRUSHES.index(brush), FALLOFFS.index(falloff), invert, sym_x, size, strength,
                        spacing, pressure_size, pressure_strength, carve)
        self._check(lib().ns_stroke_begin(self.h, C.addressof(p)))

    def stroke_sample(self, x, y, pressure=1.0):
        return self._check(lib().ns_stroke_sample(self.h, x, y, pressure))

    def stroke_end(self, cancel=False):
        return self._check(lib().ns_stroke_end(self.h, cancel))

    def swath(self):
        """What a stroke with carve 3 or 4 has gone over so far: rows of x, y, radius at both ends of a piece, in pixels."""
        a = np.empty((4096, 6), np.float32)
        return a[:self._check(lib().ns_swath(self.h, a.ctypes.data, len(a)))]

    def carved(self):
        """After a stroke with carve. '': all is done, 'HOLE': carve() has to open one, 'HELD': the surface stopped at
        the far side, because holes need a sculpt made by remesh(), without levels, layers, morph target and hidden parts."""
        return ('', 'HOLE', 'HELD')[self._check(lib().ns_carved(self.h))]

    def carve(self, maps=False):
        return self._check(lib().ns_carve(self.h, maps))

    # ---- the gizmo. A transform is a stroke: stroke_end finishes or cancels it.
    def transform_begin(self, pivot, sym=0):
        """Get ready to move what is visible and not masked. sym as for strokes: the side of the pivot leads, the other
        one mirrors it. False, and nothing begun, when there is nothing to move."""
        a = np.array(pivot, np.float32)
        return bool(self._check(lib().ns_transform_begin(self.h, sym, a.ctypes.data)))

    def transform_to(self, matrix):
        """Transform from the shape at the beginning, not from the last call."""
        m = np.array(matrix, np.float32, order='C')[:3].copy()
        self._check(lib().ns_transform_to(self.h, m.ctypes.data))

    def free_center(self):
        """The middle of what is visible and not masked, or None."""
        a = np.empty(3, np.float32)
        return a if self._check(lib().ns_free_center(self.h, a.ctypes.data)) else None

    def edge_at(self, x, y, pixels, longer):
        """The ends of the nearest visible edge that is at least `longer` pixels long, or sharp, or a border of the mesh, a
        polygroup or the mask. None when there is none that near."""
        a = np.empty(6, np.float32)
        return a.reshape(2, 3) if self._check(lib().ns_edge_at(self.h, x, y, pixels, longer, a.ctypes.data)) else None

    def radius_at(self, point, pixels):
        """Length at a point of the surface that looks this many pixels long."""
        return lib().ns_radius_at(self.h, *map(float, point), pixels)

    def undo(self):
        return bool(self._check(lib().ns_undo(self.h)))

    def forget(self):
        """Give up all steps that could be undone, for memory."""
        lib().ns_forget(self.h)

    def redo(self):
        return bool(self._check(lib().ns_redo(self.h)))

    def divide(self, smooth=True):
        self._check(lib().ns_divide(self.h, smooth))

    def cage(self):
        self._check(lib().ns_cage(self.h))

    def delete_lower(self):
        self._check(lib().ns_delete_lower(self.h))

    def reconstruct(self):
        """Add a coarser level below the lowest one, or raise EngineError when there is none."""
        self._check(lib().ns_reconstruct(self.h))

    def reconstruct_map(self):
        """Old Blender vertex, corner and face for each one of the reconstructed base mesh."""
        a = [np.empty(n, np.int32) for n in (self.base_sizes()[k] for k in (0, 2, 1))]
        lib().ns_reconstruct_map(self.h, *(x.ctypes.data for x in a))
        return a

    def morph_store(self): self._check(lib().ns_morph(self.h, 0))
    def morph_delete(self): self._check(lib().ns_morph(self.h, 1))
    def morph_switch(self): self._check(lib().ns_morph(self.h, 2))

    def morph_by(self, t, tag=0):
        """Move the surface by t towards the morph target. Calls with the same tag replace each other."""
        self._check(lib().ns_morph_by(self.h, t, tag))

    def difference_mesh(self):
        """Points, corner vertices and face sizes of the closed shell between surface and target."""
        n = np.zeros(3, np.int32)
        self._check(lib().ns_diff_build(self.h, n.ctypes.data))
        co, cv, k = np.empty((n[0], 3), np.float32), np.empty(n[1], np.int32), np.empty(n[2], np.int32)
        lib().ns_diff_copy(self.h, co.ctypes.data, cv.ctypes.data, k.ctypes.data)
        return co, cv, k

    def set_level(self, level):
        return self._check(lib().ns_set_level(self.h, level))

    def delete_higher(self):
        self._check(lib().ns_delete_higher(self.h))

    def mask(self, op):
        self._check(lib().ns_mask_op(self.h, MASK_OPS.index(op)))

    def mask_shape(self, pts, on=True, sym=False):
        """Mask or unmask what lies in the outline. None when it misses, otherwise whether anything changed."""
        a = np.array(pts, np.float32).reshape(-1, 2)
        r = self._check(lib().ns_mask_shape(self.h, a.ctypes.data, len(a), on, sym))
        return None if r == 2 else bool(r)

    def mask_base(self):
        """The mask at the vertices of the base mesh, in Blender's order."""
        a = np.empty(self.base_sizes()[0], np.float32)
        lib().ns_mask_base(self.h, a.ctypes.data)
        return a

    def set_mask_base(self, weights):
        """Mask the visible part by a value per vertex of the base mesh. Returns whether anything changed."""
        a = np.ascontiguousarray(weights, np.float32)
        assert a.shape == (self.base_sizes()[0],)
        return bool(self._check(lib().ns_mask_set_base(self.h, a.ctypes.data)))

    # ---- polygroups, which are Blender's face sets. 1: the default, in no other group
    def group_new(self):
        """Group the masked faces and clear the mask, or without a mask the visible faces. All of them: like group_clear."""
        return bool(self._check(lib().ns_group(self.h, 0)))

    def group_parts(self): return bool(self._check(lib().ns_group(self.h, 1)))
    def group_normals(self, degrees=45.0):
        """A group per connected part that faces the same way, up to that many degrees (5 to 90) from its direction."""
        return bool(self._check(lib().ns_group_normals(self.h, degrees)))

    def group_clear(self): return bool(self._check(lib().ns_group(self.h, 2)))

    def group_grow(self, x, y, grow=True):
        """Grow or shrink the polygroup under a pixel. None when there is no surface, otherwise whether it did."""
        r = self._check(lib().ns_group_grow(self.h, x, y, grow))
        return None if r == 2 else bool(r)

    def groups(self):
        """Polygroup per face of the current level, or None."""
        a = np.empty(self.info['faces'], np.uint16)
        return a if lib().ns_groups(self.h, a.ctypes.data) else None

    def get_face_sets(self, out):
        """Write an int32 per face of the current level in Blender's order. False, and nothing written, without groups."""
        return bool(lib().ns_get_face_sets(self.h, _p(out)))

    def sync_face_sets(self, sets=None, apply=True):
        """Take over Blender's face sets, given like that. None: all are the default. Not an undo step. Returns how
        many faces differed. apply=False: only count them."""
        return self._check(lib().ns_sync_face_sets(self.h, None if sets is None else _p(sets), apply))

    def set_alpha(self, a=None):
        """Square array of 0..1, rows from the bottom, that shapes the brushes which build up. None: no alpha."""
        a = np.ascontiguousarray(a if a is not None else np.empty((0, 0)), np.float32)
        self._check(lib().ns_alpha(self.h, a.ctypes.data, len(a)))

    def turn_alpha(self, angle):
        """Radians, counterclockwise on the screen."""
        lib().ns_alpha_angle(self.h, angle)

    # ---- hiding. Points are region pixels; two of them make a line that acts on its left side.
    def _hide(self, op, pts=(), sym=False):
        a = np.array(pts, np.float32).reshape(-1, 2)
        return self._check(lib().ns_hide(self.h, op, a.ctypes.data, len(a), sym))

    def hide_shape(self, pts, keep=True, sym=False):
        """Hide what the outline does not touch, or what lies in it. None when it misses the surface,
        otherwise whether anything changed."""
        r = self._hide(0 if keep else 1, pts, sym)
        return None if r == 2 else bool(r)

    def show_all(self): return self._hide(2) == 1
    def hide_invert(self): return self._hide(3) == 1

    def hide_click(self, x, y):
        """Isolate or hide the connected part under a pixel. None when there is no surface."""
        r = self._hide(4, (x, y))
        return None if r == 2 else bool(r)

    def hide_state(self, n):
        """A number that changes with the hidden faces (0: none), and per chunk 0 visible, 1 partly, 2 hidden."""
        a = np.zeros(n, np.uint8)
        return lib().ns_hide_state(self.h, a.ctypes.data), a

    def visible_tris(self, chunk):
        a = np.empty((lib().ns_hide_tris(self.h, chunk, None), 3), np.int32)
        lib().ns_hide_tris(self.h, chunk, a.ctypes.data)
        return a

    # ---- cutting. Needs a mesh with a single level.
    def cut(self, pts, mode='KEEP', sym=False, maps=False):
        """Keep the inside of the outline, REMOVE it, or SLICE into two closed parts. Returns 0 when nothing
        was cut off, 1 when done, 2 when part of the cut could not be closed."""
        a = np.array(pts, np.float32).reshape(-1, 2)
        return self._check(lib().ns_cut(self.h, a.ctypes.data, len(a), ('KEEP', 'REMOVE', 'SLICE').index(mode), sym, maps))

    def delete_hidden(self, maps=False):
        return bool(self._check(lib().ns_delete_hidden(self.h, maps)))

    def remesh(self, res, maps=False, merge=0.0, blur=0.0, polish=False, history=0):
        """DynaMesh: even quads around the whole volume, res of them along its longest side. All levels are
        replaced by one. Returns 0 when nothing changed since the last remesh at this resolution, 1 when
        all is new, 2 when only the sculpted places are. Repairs open, unjoined and inside out meshes.
        merge: separate parts up to this far apart are welded, as a fraction of the longest side.
        blur: smoothing of the new places, 0 to 100. polish: smoothing that keeps edges. Masked places are not
        smoothed. With more of these than the last time, everything is smoothed and the result is 1.
        history: only smooth what was sculpted in this many last steps, the newer the more. 0: everything the same."""
        return self._check(lib().ns_remesh(self.h, res, merge * res, blur, polish, history, maps))

    def check(self):
        """For tests: raises when something the engine keeps after a partial remesh does not fit together."""
        self._check(lib().ns_check(self.h))

    def boolean(self, tool, op, res, matrix=None, maps=False, merge=0.0, blur=0.0, polish=False, history=0):
        """DynaMesh together with another engine's sculpt: UNION, SUBTRACT or INTERSECT. matrix leads from its
        space to this one. res counts along the longest side of this sculpt. Returns 1 or 2 like remesh.
        The rest is as there; merge is only used by UNION."""
        m = np.array(np.eye(4) if matrix is None else matrix, np.float32)[:3].ravel()
        return self._check(lib().ns_boolean(self.h, tool.h, m.ctypes.data, ('UNION', 'SUBTRACT', 'INTERSECT').index(op),
                                            res, merge * res, blur, polish, history, maps))

    def exact(self, tool, op, matrix=None, maps=False):
        """Like boolean(), but both surfaces stay as they are, and only faces on the seam are split. Returns 0 when that changes nothing."""
        m = np.array(np.eye(4) if matrix is None else matrix, np.float32)[:3].ravel()
        return self._check(lib().ns_exact(self.h, tool.h, m.ctypes.data, ('UNION', 'SUBTRACT', 'INTERSECT').index(op), maps))

    def set_sharp(self, edges):
        """Edges of the lowest level to show as sharp in Blender: pairs of vertices."""
        e = np.ascontiguousarray(edges, np.int32)
        lib().ns_set_sharp(self.h, e.ctypes.data, len(e))

    def get_sharp(self, out=None):
        """How many there are. Writes a bool per edge of the base mesh, after fill_base."""
        return lib().ns_get_sharp(self.h, _p(out) if out is not None else None)

    def field(self, n):
        """Distances of a lattice of n points a side from the surface, in its steps and negative inside, as an array of
        z, y, x. Also the place of its first point, and the length of a step."""
        a, at, box = np.empty((n, n, n), np.float32), np.empty(4, np.float32), self.bounds()
        self._check(lib().ns_field(self.h, n, box.ctypes.data, a.ctypes.data, at.ctypes.data))
        return a, at[:3], float(at[3])

    def cut_mix(self, kind):
        """For vertices (0) or corners (1) between old ones: new index, three old indices or -1, weights."""
        n = lib().ns_cut_mix(self.h, kind, None)
        a = np.empty((n, 7), np.int32)
        lib().ns_cut_mix(self.h, kind, a.ctypes.data)
        return a[:, 0], a[:, 1:4], a[:, 4:].copy().view(np.float32)

    def layer_add(self, name):
        return self._check(lib().ns_layer_add(self.h, name.encode()))

    def _layer(self, uid, op, v=0.0):
        return self._check(lib().ns_layer_op(self.h, uid, op, v))

    def layer_strength(self, uid, v): self._layer(uid, 0, v)
    def layer_visible(self, uid, v): self._layer(uid, 1, v)
    def layer_record(self, uid, on): self._layer(uid, 2, on)
    def layer_move(self, uid, direction): self._layer(uid, 3, direction)
    def layer_delete(self, uid): self._layer(uid, 4)
    def layer_merge_down(self, uid): self._layer(uid, 5)

    def layer_rename(self, uid, name):
        lib().ns_layer_rename(self.h, uid, name.encode())

    def layers(self):
        """Bottom to top: list of (uid, name, strength, visible)."""
        out, s, v, buf = [], C.c_float(), C.c_int(), C.create_string_buffer(256)
        i = 0
        while True:
            uid = lib().ns_layer_get(self.h, i, C.addressof(s), C.addressof(v), C.addressof(buf), 256)
            if uid < 0:
                return out
            out.append((uid, buf.value.decode(errors='replace'), s.value, bool(v.value)))
            i += 1

    def get_positions(self, out):
        lib().ns_get_positions(self.h, _p(out))

    def sync_positions(self, co, eps):
        return lib().ns_sync_positions(self.h, _p(co), eps)

    def base_sizes(self):
        a = np.empty(3, np.int32)
        lib().ns_base_sizes(self.h, a.ctypes.data)
        return a.tolist()

    def base_topology(self):
        _, nf, nc = self.base_sizes()
        cv, off = np.empty(nc, np.int32), np.empty(nf + 1, np.int32)
        lib().ns_get_base(self.h, cv.ctypes.data, off.ctypes.data, None, None)
        return cv, off

    def base_edge_count(self):
        return self._check(lib().ns_base_edges(self.h))

    def fill_base(self, corner_vert, face_start, corner_edge, edge_verts):
        """The base mesh with its edges, straight into Blender's arrays. Call base_edge_count first."""
        lib().ns_get_base(self.h, _p(corner_vert), _p(face_start), _p(corner_edge), _p(edge_verts))

    def has_mask(self):
        return bool(lib().ns_has_mask(self.h))

    def edge_count(self):
        return self._check(lib().ns_edge_count(self.h))

    def topology(self, corner_vert, corner_edge, edge_verts, orig_face):
        lib().ns_get_topology(self.h, _p(corner_vert), _p(corner_edge), _p(edge_verts), _p(orig_face))

    def corner_attr(self, src, dim, out):
        self._check(lib().ns_corner_attr(self.h, _p(src), dim, _p(out)))

    # Zero-copy views in engine order, valid until the next level or topology change. After a remesh of only a part, a copy.
    def _view(self, fn, dim, ctype=C.c_float):
        n = self.info['verts']
        what = {3: int(fn is lib().ns_ptr_normals), 1: 2}[dim]
        if lib().ns_dense(self.h, what, None):
            a = np.empty((n, dim) if dim > 1 else n, np.float32)
            lib().ns_dense(self.h, what, a.ctypes.data)
            return a
        a = np.ctypeslib.as_array((ctype * (n * dim)).from_address(fn(self.h)))
        return a.reshape(n, dim) if dim > 1 else a

    def positions(self): return self._view(lib().ns_ptr_positions, 3)
    def normals(self): return self._view(lib().ns_ptr_normals, 3)
    def mask_values(self): return self._view(lib().ns_ptr_mask, 1)


def copy(dst, src, nbytes):
    lib().ns_copy(_p(dst), _p(src), nbytes)


def free_memory():
    """Bytes of memory that nothing uses."""
    return lib().ns_free_memory()


def hash_bytes(address, nbytes):
    return lib().ns_hash(_p(address), nbytes)
