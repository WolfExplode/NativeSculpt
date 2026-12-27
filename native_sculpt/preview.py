# SPDX-License-Identifier: GPL-3.0-or-later
"""Shows sculpt booleans before they are applied. No mesh is made for that: the sculpt and each cutter are a small lattice of
distances to their surface (Engine.field), as textures. The shaders ask these, for every pixel of a surface, whether the
result has one there (see draw.CUT). Moving a cutter only changes a matrix, however dense the sculpt is."""
import ctypes
import time

import bpy
import gpu
import numpy as np
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix

from . import meshio
from .draw import MOST_CUTS
from .engine import EngineError, hash_bytes

SCULPT = 192      # points along each side of the lattice of the sculpt
CUTTER = 128      # and of a cutter,
MANY = 8          # with more cutters than that:
SMALLER = 64
DENSE = 5000      # faces: the wireframe of a cutter with more is one solid color, so it gets a cage instead
CAGE = 8          # faces of the cage along its longest side
OVERLAP = 0.08    # of surfaces that meet, in lattice steps of the sculpt
PAUSE = 0.4       # seconds without a stroke before the sculpt is looked at again
OPS = ('UNION', 'SUBTRACT', 'INTERSECT', 'SLICE', 'INSET')


def texture(a):
    n = a.shape[2]
    t = gpu.types.GPUTexture((n, n, a.shape[0]), format='R16F', data=gpu.types.Buffer('FLOAT', a.size, a.ravel()))
    t.filter_mode(True)
    t.extend_mode('EXTEND')
    return t


def to_texture(at, step, n):
    """From where the mesh is to 0..1 across its lattice."""
    m = Matrix.Diagonal((*[1 / (step * n)] * 3, 1))
    m.translation = [0.5 / n - x / (step * n) for x in at.tolist()]
    return m


def cage(d):
    """A coarse wireframe of the surface that a field is about: the ends of its lines, two for each, in steps of the field, and which way
    the surface looks there. None when it is too thin for one. A cell of a coarser lattice gets a point where the surface runs through it, in the corner if it has one."""
    # With room for the last coarse point to be outside
    d = np.pad(d, (0, d.shape[0] // CAGE + 1), 'edge')
    inside, n = d < 0, d.shape[0]
    volume = np.count_nonzero(inside)
    for step in (max(1, round(n / (CAGE + 2))), 3, 2):
        g = inside[::step, ::step, ::step]
        if abs(np.count_nonzero(g) * step ** 3 - volume) < 0.3 * volume:
            break
    else:
        return None
    m = g.shape[0]
    cell, place, normal, quads = [], [], [], []
    around = np.array([(0, 0), (0, 1), (1, 1), (1, 0)])
    for a in range(3):  # z, y, x
        b, c = (a + 1) % 3, (a + 2) % 3
        h = np.moveaxis(g, a, 0)
        at = np.stack(np.nonzero(h[1:] != h[:-1]), -1)  # lattice lines the surface crosses
        at = at[:, np.argsort([a] + [k for k in range(3) if k != a])]
        # Where, by the finer steps along that line
        fine = np.repeat(at[:, None] * step, step + 1, 1)
        fine[..., a] += np.arange(step + 1)
        v = d[tuple(np.moveaxis(fine, -1, 0))]
        k = np.argmax((v[:, 1:] < 0) != (v[:, :-1] < 0), 1)
        r = np.arange(len(k))
        p = fine[r, k].astype(np.float64)
        p[:, a] += v[r, k] / (v[r, k] - v[r, k + 1])
        q = np.clip(np.rint(p).astype(int), 1, n - 2)
        no = np.stack([d[tuple((q + e).T)] - d[tuple((q - e).T)] for e in np.eye(3, dtype=int)], -1)
        no /= np.maximum(np.linalg.norm(no, axis=1), 1e-9)[:, None]
        near = np.repeat(at[:, None], 4, 1)
        near[..., b] -= around[:, 0]
        near[..., c] -= around[:, 1]
        ids = near @ np.array([m * m, m, 1])
        quads.append(ids)
        for x, y in ((cell, ids), (place, np.repeat(p, 4, 0)), (normal, np.repeat(no, 4, 0))):
            x.append(y.reshape(-1, *y.shape[2:]) if x is cell else y)
    cells, i = np.unique(np.concatenate([c.ravel() for c in cell]), return_inverse=True)
    place, normal, k = np.concatenate(place), np.concatenate(normal), len(cells)
    mean = np.zeros((k, 3))
    np.add.at(mean, i, place)
    mean /= np.bincount(i, minlength=k)[:, None]
    # The point that lies in all the planes of the surface around it, and close to the middle where these leave it open
    A, B = np.zeros((k, 3, 3)), np.zeros((k, 3))
    np.add.at(A, i, normal[:, :, None] * normal[:, None])
    np.add.at(B, i, normal * ((place - mean[i]) * normal).sum(1)[:, None])
    move = np.linalg.solve(A + np.eye(3) * 0.05, B[..., None])[..., 0]
    co = mean + np.clip(move, -step, step)
    q = np.searchsorted(cells, np.concatenate(quads))
    e = np.unique(np.sort(np.stack([q, np.roll(q, -1, 1)], -1).reshape(-1, 2), 1), axis=0)
    out = np.zeros((k, 3))
    np.add.at(out, i, normal)
    return co[e.ravel()][:, ::-1].astype(np.float32), out[e.ravel()][:, ::-1].astype(np.float32)


def raw(address, n, kind):
    return np.ctypeslib.as_array((kind * n).from_address(address)).copy()


def shape(me, dense):
    """Points, normals and triangles to draw. A dense mesh gives one normal for each of its points: its edges are too short to see
    that they are not sharp. A light one has them per corner."""
    v = raw(meshio.corner_verts(me), len(me.loops), ctypes.c_int)
    co = raw(meshio.positions(me), len(me.vertices) * 3, ctypes.c_float).reshape(-1, 3)
    if dense:
        no = np.empty(len(co) * 3, np.float32)
        me.vertex_normals.foreach_get('vector', no)
    else:
        no = np.empty(len(v) * 3, np.float32)
        me.corner_normals.foreach_get('vector', no)
    if len(v) == 4 * len(me.polygons) and dense and (np.diff(meshio.face_offsets(me)) == 4).all():
        t = v.reshape(-1, 4)[:, (0, 1, 2, 0, 2, 3)]
    else:
        me.calc_loop_triangles()
        t = np.empty(len(me.loop_triangles) * 3, np.int32)
        me.loop_triangles.foreach_get('vertices' if dense else 'loops', t)
    return co if dense else co[v], no.reshape(-1, 3), np.ascontiguousarray(t.reshape(-1, 3))


def facing(d, mesh, at, step):
    """1 when most faces look away from the inside, -1 when the mesh is inside out. From a few thousand of them."""
    co, t = mesh
    p = (co[t[::max(1, len(t) // 4000)]] - at) / step
    no = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    no /= np.maximum(np.linalg.norm(no, axis=1), 1e-12)[:, None]
    out, back = (np.clip(np.rint(p.mean(1) + no * k), 0, d.shape[0] - 1).astype(int)[:, ::-1] for k in (1.5, -1.5))
    return 1.0 if (d[tuple(out.T)] >= d[tuple(back.T)]).mean() >= 0.5 else -1.0


def content(me):
    """Tells whether a mesh is the same as before, in 3 ms for 4 million points, where a new Cutter takes 600."""
    starts = meshio.face_starts(me)
    if starts is None:
        a = meshio.face_offsets(me)
        starts = a.ctypes.data
    key = [len(me.vertices), len(me.loops), len(me.polygons), hash_bytes(meshio.positions(me), len(me.vertices) * 12),
           hash_bytes(meshio.corner_verts(me), len(me.loops) * 4), hash_bytes(starts, len(me.polygons) * 4)]
    if len(me.polygons) <= DENSE:  # shows which edges are sharp
        no = np.empty(len(me.loops) * 3, np.float32)
        me.corner_normals.foreach_get('vector', no)
        key.append(hash_bytes(no.ctypes.data, no.nbytes))
    return tuple(key)


class Cutter:
    """The mesh of a cutter as its modifiers show it."""

    def __init__(self, me, n, key):
        self.key = key  # see content
        eng = meshio.create_engine(me)
        try:
            self.field, at, step = eng.field(n)
            self.dense, self.lines, self.cage = len(me.polygons) > DENSE, None, None
            if self.dense:
                found = cage(self.field)
                if found:
                    self.lines, self.outwards = found[0] * step + at, found[1]
        finally:
            eng.free()
        self.n, self.matrix = n, to_texture(at, step, n)
        self.mesh = shape(me, self.dense)
        self.way = facing(self.field, (self.mesh[0], self.mesh[2]), at, step)
        self.batch = None

    def draw(self, sh):
        if self.batch is None:
            co, no, t = self.mesh
            self.batch = batch_for_shader(sh, 'TRIS', {'pos': co, 'normal': no}, indices=t)
            self.mesh = None
        self.batch.draw(sh)

    def draw_cage(self, sh):
        if self.cage is None:
            a, b = self.lines[::2], self.lines[1::2]
            at = np.stack([a, a, b, b], 1).reshape(-1, 3)
            to = np.stack([b, b, a, a], 1).reshape(-1, 3)
            t = (np.arange(len(a), dtype=np.int32)[:, None] * 4 + np.array([0, 1, 2, 0, 2, 3], np.int32)).reshape(-1, 3)
            no = np.repeat(self.outwards.reshape(-1, 2, 3), 2, 1).reshape(-1, 3)
            side = np.tile(np.array([1, -1, 1, -1], np.float32), len(a))  # seen from its own end each time
            self.cage = batch_for_shader(sh, 'TRIS', {'pos': at, 'other': to, 'side': side, 'normal': no}, indices=t)
        self.cage.draw(sh)


class Preview:
    def __init__(self, s):
        self.s = s
        self.known = {}       # session_uid of the object: Cutter, or None when it has no volume
        self.dirty = set()    # those that changed since
        self.maybe = set()    # or may have, by an undo
        self.field = None     # of the sculpt: distances, matrix
        self.seen = None      # what it was made from
        self.free()

    def free(self):
        """Only what is on the graphics card, which is made again when it is drawn."""
        self.sculpt = self.cuts = self.values = self.buffer = None
        self.stacked = ()
        for c in self.known.values():
            if c:
                c.cage = None
            if c and c.batch:
                c.key = None  # has to be made again
                self.dirty.update(k for k, x in self.known.items() if x is c)

    def entries(self):
        """The booleans that are shown."""
        o = self.s.obj
        return [b for b in o.native_sculpt_booleans if b.show and b.object and b.object != o][:MOST_CUTS] if o else []

    # ---- working out, outside of drawing
    def due(self):
        """Is there something to work out? The sculpt waits for a pause in sculpting."""
        s, L = self.s, self.entries()
        if not L:
            return False
        n = CUTTER if len(L) <= MANY else SMALLER
        wait = s.sculpting and (time.monotonic() - s.last_edit <= PAUSE or s.moving())
        for b in L:
            c = self.known.get(b.object.session_uid, False)
            if c is False or b.object.session_uid in self.dirty or c and c.n != n:
                return True
        if self.stale() and self.field is None:
            return True
        return not wait and (self.stale() or any(b.object.session_uid in self.maybe for b in L))

    def stale(self):
        i = self.s.eng.info
        return self.seen != (i['state'], i['level'], i['verts'])

    def update(self):
        """Returns whether anything changed."""
        s, L = self.s, self.entries()
        if s.stroking or not self.due():
            return False
        n, changed = CUTTER if len(L) <= MANY else SMALLER, False
        for b in L:
            o, uid = b.object, b.object.session_uid
            old = self.known.get(uid, False)
            if old is False or uid in self.dirty or uid in self.maybe or old and old.n != n:
                c = self.known[uid] = self.look(o, n, old or None)
                self.dirty.discard(uid)
                self.maybe.discard(uid)
                changed = changed or c is not old
                show = 'BOUNDS' if c and c.dense else 'WIRE'
                if c and o.display_type != show and o.display_type in {'WIRE', 'BOUNDS'}:
                    o.display_type = show
        used = {b.object.session_uid for b in s.obj.native_sculpt_booleans if b.object}
        for uid in [u for u in self.known if u not in used]:
            del self.known[uid]
            self.dirty.discard(uid)
            self.maybe.discard(uid)
        if self.stale():
            i = s.eng.info
            self.seen, self.sculpt = (i['state'], i['level'], i['verts']), None
            try:
                a, at, step = s.eng.field(SCULPT)
                self.field = a * step, to_texture(at, step, SCULPT), step  # in its own units, for the depth of an inset
            except (EngineError, MemoryError) as e:
                print('NativeSculpt: no preview:', e)
                self.field = None
            changed = True
        return changed

    def look(self, o, n, old):
        ev = o.evaluated_get(bpy.context.evaluated_depsgraph_get())
        try:
            me = ev.to_mesh()
            if me is None or not me.polygons:  # Blender leaves out the modifiers of hidden objects
                return old
            key = content(me)
            return old if old and old.n == n and old.key == key else Cutter(me, n, key)
        except (EngineError, MemoryError, RuntimeError) as e:
            print(f'NativeSculpt: no preview of {o.name}:', e)
            return None
        finally:
            ev.to_mesh_clear()

    # ---- drawing
    def ready(self):
        """Bring everything to the graphics card. Returns whether there is something to show."""
        L = [(b, self.known.get(b.object.session_uid)) for b in self.entries()]
        self.shown = L = [(b, c) for b, c in L if c]
        if not L or self.field is None or len({c.n for _, c in L}) > 1:
            return False
        if self.sculpt is None:
            self.sculpt = texture(self.field[0])
        if self.cuts is None or [id(c) for _, c in L] != [id(c) for c in self.stacked]:
            self.stacked = tuple(c for _, c in L)
            self.cuts = texture(np.concatenate([c.field for c in self.stacked]))
        world, scale = self.s.obj.matrix_world, max(1e-9, self.s.obj.matrix_world.median_scale)
        v = np.zeros((4 + 7 * MOST_CUTS, 4), np.float32)
        v[0] = len(L), scale, OVERLAP * self.field[2], 0
        v[1:4] = np.array(self.field[1])[:3]
        for k, (b, c) in enumerate(L):
            i, m = 4 + 7 * k, b.object.matrix_world
            v[i:i + 3] = np.array(c.matrix @ m.inverted_safe() @ world)[:3]
            v[i + 3] = OPS.index(b.op), b.depth / scale, 0, 0
            v[i + 4:i + 7] = np.array(world.inverted_safe() @ m)[:3]
        if self.values is None or not np.array_equal(v, self.values):
            self.values, self.buffer = v, gpu.types.GPUUniformBuf(gpu.types.Buffer('FLOAT', v.size, v.ravel()))
        return True

    def bind(self, sh):
        sh.uniform_block('cuts', self.buffer)
        sh.uniform_sampler('field_sculpt', self.sculpt)
        sh.uniform_sampler('field_cuts', self.cuts)

    def floors(self):
        return [-1 - k for k, (b, _) in enumerate(self.shown) if b.op == 'INSET']

    def cages(self):
        """Dense cutters, drawn coarsely where they are outside the sculpt. Those that are added are seen anyway."""
        return [(k + 1, b.object, c) for k, (b, c) in enumerate(self.shown) if c.lines is not None and b.op != 'UNION']

    def surfaces(self):
        """The cutters, whose surface becomes a part of the result."""
        return [(k + 1, b.object.matrix_world.copy(), c) for k, (b, c) in enumerate(self.shown) if b.op != 'SLICE']
