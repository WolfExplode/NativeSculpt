# SPDX-License-Identifier: GPL-3.0-or-later
"""The sculpt session: owns the engine while an object is in Sculpt Mode and keeps Blender's data safe.

During a session the object holds a stand-in: a tiny mesh, so that Blender neither draws nor prepares the dense one.
Its `native_sculpt.real` is the user's mesh. Everything that leaves Sculpt Mode, saves, renders or exports gets that back.

In Object Mode the session goes on while the object has sculpt booleans to apply (see holds and boolean.py). Its mesh is
always written there, so nothing is lost when the engine has to go.

Undo is Blender's own. Every step stores in the object which state of the engine belongs to it (see Session.tag), and
the engine follows after an undo. Sessions that ended sleep for a while, so undo can go back into them."""
import ctypes
import threading
import time
import traceback
import uuid

import bpy
import gpu
import numpy as np
from bpy.app.handlers import persistent
from mathutils import Color, Matrix
from gpu_extras.batch import batch_for_shader

from . import brush, draw, meshio, preview
from .engine import EngineError, free_memory

current = None          # the running Session, at most one
chained = None          # the undo or redo that again() asked for last
asleep = []             # ended sessions that undo can come back to, oldest first
KEEP = 4e9              # bytes of memory they may always use together. More while that leaves as much free
hold = False            # an undo step was reached where Sculpt Mode had no session yet: wait for the first stroke
_draw_handle = None
_undone = False         # Blender's next report of changes follows an undo
_syncing = False
_wanted = ''            # a render waits for park(): ASKED, WORKING


def find_object(uid, name):
    o = bpy.data.objects.get(name)
    if o is not None and o.session_uid == uid:
        return o
    for o in bpy.data.objects:
        if o.session_uid == uid:
            return o
    return None


def why_not(obj):
    """Reason the object cannot be sculpted, or None."""
    if obj is None or obj.type != 'MESH':
        return 'Select a mesh object'
    me = obj.data
    if not obj.is_editable or not me.is_editable:
        return 'Linked data cannot be sculpted'
    if me.shape_keys:
        return 'Meshes with shape keys are not supported'
    if any(m.type == 'MULTIRES' for m in obj.modifiers):
        return 'Apply the Multires modifier first (Reconstruct Lower Level brings its levels back)'
    if obj.mode == 'SCULPT' and obj.use_dynamic_topology_sculpting:
        return 'Dyntopo is on'
    if not me.polygons:
        return 'The mesh has no faces'
    return None


class Session:
    def __init__(self, obj):
        reason = why_not(obj)
        if reason:
            raise EngineError(reason)
        if obj.mode not in {'OBJECT', 'SCULPT'}:
            bpy.ops.object.mode_set(mode='OBJECT')
        me = obj.data
        self.note = ''
        self.eng = self._load(me)
        # Delete Lower and Reconstruct replace the lowest level and with it the base mesh. Each set of
        # levels has a key, stored on the meshes written for it. bases: key -> name of its base mesh.
        self.token = uuid.uuid4().hex[:12]
        self.bases = {}
        me.native_sculpt.stack = self.key()
        self.morph_tag, self.morph_value, self.morph_version = 0, 0.0, -1
        self.uid, self.name = obj.session_uid, obj.name
        self.orphan = False
        self.limit = obj.native_sculpt_write_level
        self.flushed = self.eng.info['version'] if not self.note else -1
        self.last_edit = self.last_flush = time.monotonic()
        self.cutting = None  # the region of the stroke, for on_draw
        self.stroking = False  # the mouse is busy: no writing back, no other operators
        self.gesture = False
        self.parked = False   # the object has its real mesh for a moment, for a render or an export
        self.sculpting = True  # or in Object Mode, see holds
        self.forgot = 0       # undo steps of the engine before this one were given up, see trim
        self.res = 0          # of the last remesh or boolean
        self.objects = 0      # how many there were when strays() looked
        self.auto = False     # started by itself, right after Blender's own undo step for entering Sculpt Mode
        self.pushed = ''      # tag of the last undo step
        self.writes = self.written = 0
        self.views, self.moved = {}, 0.0  # what each 3D view looked at, and when the last one changed that
        self.last_hit = None  # where the last stroke was, in world space
        self.alpha = None  # what the engine's alpha was made from
        self.links, self.unused, self.stand_in = [], set(), 0  # see link, discard and hide
        self.world = obj.matrix_world.copy()
        self.renderer = draw.Renderer(self.eng)
        self.preview = preview.Preview(self)  # of the sculpt booleans

    def _load(self, me):
        d = me.native_sculpt
        if d.blob is not None:
            if d.topology == meshio.topology_hash(me):
                try:
                    eng = meshio.read_blob(d.blob)
                    b = eng.bounds()
                    # Edits made outside the session (same topology) become an edit of the level that
                    # was written, which can be below the sculpted one.
                    cur = eng.info['level']
                    if eng.set_level(d.level) == d.level:
                        eng.sync_positions(meshio.positions(me), float(max(abs(b)) * 4e-6 + 1e-12))
                        self._take_sets(eng, me)
                        eng.set_level(cur)
                        return eng
                    eng.free()
                except EngineError as e:
                    print('NativeSculpt:', e)
            # Never destroy data we could not use.
            d.blob.use_fake_user = True
            self.note = 'Mesh changed outside NativeSculpt: levels and layers were set aside'
        eng = meshio.create_engine(me)
        self._take_sets(eng, me)
        return eng

    def _take_sets(self, eng, me):
        """The face sets of the mesh count, also when they were changed outside the session."""
        sets = meshio.face_sets(me)
        if sets is None and not me.native_sculpt.sets:
            return  # written by a version that kept them to itself
        try:
            eng.sync_face_sets(sets)
        except EngineError as e:
            print('NativeSculpt:', e)

    # ---- object access
    @property
    def obj(self):
        o = find_object(self.uid, self.name)
        if o is not None:
            self.name = o.name
        return o

    @property
    def mesh(self):
        """The user's mesh, also while the object holds the stand-in."""
        me = self.obj.data
        return me.native_sculpt.real or me

    @mesh.setter
    def mesh(self, me):
        o = self.obj
        if o.data.native_sculpt.real:
            self.link(o.data.native_sculpt, 'real', me)
        else:
            o.data = me

    # ---- references between meshes. On undo, Blender keeps what is the same in both steps as it is. A reference made
    # since the last step may then lead to a mesh that this undo takes away, and following it crashes Blender.
    def link(self, owner, prop, me):
        """Change a reference to a mesh, and remember the old one until there is an undo step with the new one."""
        old = getattr(owner, prop)
        if old != me:
            self.links.append((owner.id_data.session_uid, prop, old.session_uid if old else 0))
            setattr(owner, prop, me)

    def discard(self, me):
        """Remove an unused mesh, but not before there is an undo step without it."""
        self.unused.add(me.session_uid)

    def clean(self):
        for me in [m for m in bpy.data.meshes if m.session_uid in self.unused] if self.unused else ():
            if me.users == 0:
                bpy.data.meshes.remove(me)
        self.unused.clear()

    def unlink(self):
        """Blender is about to undo or redo: the references are again those of the last step."""
        if self.obj and not self.attached():
            self.hide()
        if not self.links:
            return
        there = {m.session_uid: m for m in bpy.data.meshes}
        for uid, prop, old in reversed(self.links):
            if uid in there and (not old or old in there):
                setattr(there[uid].native_sculpt, prop, there.get(old))
        self.links.clear()

    def moving(self):
        """Is a view being turned? Then anything that can wait does, for even frames."""
        return time.monotonic() - self.moved < 0.3

    def key(self):
        return f"{self.token}:{self.eng.info['stack']}"

    def mesh_key(self, me):
        k = me.native_sculpt.stack
        return k if k.startswith(self.token) else f'{self.token}:1'

    def base_mesh(self, key):
        """Base mesh for a set of levels, made again without attributes if Blender lost it."""
        me = bpy.data.meshes.get(self.bases.get(key, ''))
        nv, nf, _ = self.eng.base_sizes()
        if me is None or len(me.vertices) != nv or len(me.polygons) != nf:
            me = bpy.data.meshes.new(self.name)
            meshio.write_base_topology(self.eng, me)
            for m in self.mesh.materials if self.obj else ():
                me.materials.append(m)
            self.bases[key] = me.name
        return me

    def attached(self):
        o = self.obj
        return o is not None and o.data.native_sculpt.real is not None

    def hide(self):
        """Give the object the stand-in."""
        o = self.obj
        self.parked = False
        if o.data.native_sculpt.real:
            return
        real = o.data
        # The one from before, when it was only put away for a moment: the undo steps know that one.
        me = next((m for m in bpy.data.meshes if m.session_uid == self.stand_in and m.native_sculpt.real == real), None)
        if me is None:
            me = bpy.data.meshes.new(f'{real.name} Sculpt')
            # Corners of the bounding box, for framing the view, and a face without area: Sculpt Mode wants one.
            me.from_pydata([(0, 0, 0)] * 11, [], [(8, 9, 10)])
        self.stand_in = me.session_uid
        self.unused.discard(self.stand_in)
        me.materials.clear()
        for m in real.materials:
            me.materials.append(m)
        copy_settings(real, me)
        me.native_sculpt.real = real
        o.data = me
        self.bounds = None
        self.fit()

    def fit(self):
        b = self.eng.bounds()
        if self.bounds is not None and np.allclose(b, self.bounds, atol=float(np.ptp(b)) * 1e-3):
            return
        self.bounds = b
        me = self.obj.data
        me.vertices.foreach_set('co', self.box(b).ravel())
        me.update()

    def box(self, b):
        """The points of the stand-in."""
        co = [[b[i & 1 and 3], b[(i >> 1 & 1) * 3 + 1], b[(i >> 2) * 3 + 2]] for i in range(8)] + [(b[:3] + b[3:]) / 2] * 3
        return np.array(co, np.float32)

    def drift(self):
        """In Object Mode Blender's tools change the stand-in. None: they did not, a matrix: they moved its points,
        as Apply Scale and Set Origin do, False: something else."""
        me = self.obj.data
        a = self.box(self.eng.bounds())
        if len(me.vertices) != len(a):
            return False
        b = np.empty(a.size, np.float32)
        me.vertices.foreach_get('co', b)
        b, size = b.reshape(-1, 3), float(np.ptp(a, axis=0).max())
        if np.allclose(a, b, rtol=0, atol=size * 1e-5 + 1e-12):
            return None
        a4 = np.c_[a - a[8], np.ones(len(a))].astype(np.float64)
        m, _, rank, _ = np.linalg.lstsq(a4, b.astype(np.float64), rcond=1e-9)
        if rank < 4 or not np.allclose(a4 @ m, b, rtol=0, atol=float(np.ptp(b, axis=0).max()) * 1e-3 + 1e-12):
            return False
        return Matrix((*m.T.tolist(), (0, 0, 0, 1))) @ Matrix.Translation((-a[8]).tolist())

    def fit_again(self):
        self.bounds = None
        self.fit()

    def show(self):
        o = self.obj
        if o is not None:
            me = o.data
            if restore(o, keep=True):
                self.discard(me)

    # ---- undo
    def tag(self):
        return f"{self.token}:{self.eng.info['state']}:{self.written}"

    def push(self, message='Sculpt'):
        """Add a step to Blender's undo history that remembers the state of the engine."""
        o = self.obj
        if o is None:
            return
        o.native_sculpt_step = self.pushed = self.tag()
        self.clean()
        self.links.clear()
        try:
            bpy.ops.ed.undo_push(message=message)
        except RuntimeError as e:
            print('NativeSculpt:', e)

    def settle(self):
        """Before a new edit: give the last one from a slider its own undo step."""
        if self.pushed and self.tag() != self.pushed:
            self.push()

    def goto(self, tag):
        """Bring the engine to the state of an undo step."""
        want, self.written = (int(x) for x in tag.split(':')[1:])
        e = self.eng
        while True:
            i = e.info
            if i['state'] == want or not (e.undo() if i['state'] > want else e.redo()):
                break
            if (i['state'] < want) and e.info['state'] > want:
                e.undo()
                break
            n = e.info['levels']
            if n != i['levels']:
                self.renderer.drop_level(min(n, i['levels']))
        self.pushed = tag
        self.last_edit = time.monotonic()
        self.flushed = -1  # the mesh is as old as the step
        self.morph_version = -1

    def memory(self):
        i = self.eng.info
        return i['memory'] + i['undo_memory']

    def wakes(self, o):
        """Can this ended session go on with the object as it is? Undo may have left it at another step."""
        tag = o.native_sculpt_step
        if tag.startswith(self.token + ':') and self.forgot <= int(tag.split(':')[1]) != self.eng.info['state']:
            self.goto(tag)
            if not self.unchanged(o.data):
                return False
            self.flushed = self.eng.info['version']
            return True
        return self.unchanged(o.data)

    def unchanged(self, me):
        """Does the mesh still hold what this session wrote last?"""
        d = me.native_sculpt
        if d.stack != self.key() or d.level >= self.eng.info['levels']:
            return False
        cur = self.eng.info['level']
        self.eng.set_level(d.level)
        try:
            i = self.eng.info
            if len(me.vertices) != i['verts'] or len(me.polygons) != i['faces']:
                return False
            if d.topology and d.topology != meshio.topology_hash(me):
                return False
            a, b = np.empty((2, i['verts'] * 3), np.float32)
            self.eng.get_positions(a)
            me.vertices.foreach_get('co', b)
            return np.array_equal(a, b) and not self.eng.sync_face_sets(meshio.face_sets(me), apply=False)
        finally:
            self.eng.set_level(cur)

    # ---- writing back
    def flush(self, force=False, full=False):
        """Write the sculpt into the object's mesh. Cheap when nothing changed. The mesh gets the current
        level or, unless `full`, the object's level limit. Levels and layers are always stored whole."""
        info = self.eng.info
        o = self.obj
        if o is None:
            self.orphan = True
            return False
        if self.stroking or (not force and info['version'] == self.flushed):
            return False
        cur, slider = info['level'], info['version'] == self.morph_version
        limit = self.limit = o.native_sculpt_write_level
        if limit and not full and limit - 1 < cur:
            self.eng.set_level(limit - 1)
        try:
            self._write(o, cur)
        finally:
            self.eng.set_level(cur)
        self.flushed = self.eng.info['version']
        if slider:
            self.morph_version = self.flushed
        self.last_flush = time.monotonic()
        self.writes += 1
        self.written = self.writes
        return True

    def _write(self, o, cur):
        info = self.eng.info
        level, me = info['level'], self.mesh
        d = me.native_sculpt
        base = d.base if d.level > 0 and d.base else me
        old_blob = d.blob
        key, was = self.key(), self.mesh_key(me)
        same = key == was
        if not same:
            self.bases[was] = base.name
            base = self.base_mesh(key)
        if level == 0:
            target = base
            if len(target.vertices) != info['verts'] or len(target.polygons) != info['faces']:
                meshio.write_base_topology(self.eng, target)
            meshio.write_positions(self.eng, target)
        elif same and d.level == level and len(me.vertices) == info['verts'] and len(me.polygons) == info['faces']:
            target = me
            meshio.write_positions(self.eng, target)
        else:
            if d.level > 0 and me.users == 1:
                target = me
            else:
                target = bpy.data.meshes.new(me.name)
            self.link(target.native_sculpt, 'base', base)
            meshio.write_level(self.eng, target, base)
        meshio.write_face_sets(self.eng, target)
        t = target.native_sculpt
        t.sets = True
        t.level = level
        t.stack = key
        if level == 0:
            self.link(t, 'base', None)
        self.eng.set_level(cur)  # the stored sculpt opens on the level it was left on
        if info['levels'] > 1 or info['layers'] or info['morph_level'] >= 0 or self.eng.has_mask():
            blob = meshio.write_blob(self.eng, old_blob if target == me or me.users == 1 else None, target.name)
            self.link(t, 'blob', blob)
            t.topology = meshio.topology_hash(target)
        else:
            blob = None
            self.link(t, 'blob', None)
        if target != me:
            self.link(d, 'blob', None)
            self.mesh = target
            if d.level > 0 and me.users == 0:
                self.discard(me)
        if old_blob is not None and old_blob != blob and old_blob.users == 0:
            self.discard(old_blob)

    # ---- vertex groups. Blender keeps them on the base mesh, so with subdivision levels they are as coarse as level 1.
    def _groups(self):
        """The base mesh, and a temporary object that gives access to its vertex groups."""
        if self.key() != self.mesh_key(self.mesh):
            self.flush(force=True)  # the levels were replaced: write the new base mesh first
        me = self.mesh
        d = me.native_sculpt
        me = d.base if d.level > 0 and d.base else me
        return me, bpy.data.objects.new('.NativeSculpt', me)

    def group_names(self):
        _, o = self._groups()
        try:
            return [g.name for g in o.vertex_groups]
        finally:
            bpy.data.objects.remove(o)

    def mask_to_group(self, name=None):
        """Add the mask to a vertex group, or make a new one. Returns its name."""
        me, o = self._groups()
        try:
            g = o.vertex_groups.get(name) if name else None
            g = g or o.vertex_groups.new(name=name or 'Mask')
            w = np.round(self.eng.mask_base() * 1000).astype(np.int32)
            ids = np.argsort(w, kind='stable')
            values, first = np.unique(w[ids], return_index=True)
            for v, part in zip(values.tolist(), np.split(ids, first[1:])):
                if v:
                    g.add(part.tolist(), v / 1000, 'ADD')
            return g.name
        finally:
            bpy.data.objects.remove(o)

    def mask_from_group(self, name):
        me, o = self._groups()
        try:
            k = o.vertex_groups[name].index
        finally:
            bpy.data.objects.remove(o)
        w = np.zeros(len(me.vertices), np.float32)
        for v in me.vertices:
            for g in v.groups:
                if g.group == k:
                    w[v.index] = g.weight
        return self.eng.set_mask_base(w)

    def shift_limit(self, by):
        """Levels were renumbered: keep writing the same one."""
        o = self.obj
        if o.native_sculpt_write_level:
            o.native_sculpt_write_level = max(1, o.native_sculpt_write_level + by)

    def delete_lower(self):
        self.flush(force=True, full=True)  # the mesh of this level, with its UVs and materials, becomes the base
        me = self.mesh
        d = me.native_sculpt
        self.bases[self.mesh_key(me)] = d.base.name
        k = self.eng.info['level']
        self.eng.delete_lower()
        self.shift_limit(-k)
        d.base, d.level, d.stack = None, 0, self.key()
        self.bases[d.stack] = me.name
        self.flushed = -1

    def reconstruct(self):
        me = self.mesh
        d = me.native_sculpt
        if self.key() != self.mesh_key(me):
            old = self.base_mesh(self.key())  # replaced before, and not written back since
        else:
            old = d.base if d.level > 0 and d.base else me
        self.eng.reconstruct()
        new = meshio.reconstructed_base(self.eng, old)
        self.bases[self.key()] = new.name
        self.shift_limit(1)

    def carried(self):
        """The mesh to carry data over from when the engine makes a new one, and whether it has any."""
        me = self.mesh
        d = me.native_sculpt
        if self.key() != self.mesh_key(me):  # replaced before, and not written back since
            old = bpy.data.meshes.get(self.bases.get(self.key(), ''))
        else:
            old = d.base if d.level > 0 and d.base else me
        maps = old is not None and list(self.eng.base_sizes()[:2]) == [len(old.vertices), len(old.polygons)] \
            and meshio.has_attributes(old)
        return old, maps

    def _cut(self, change):
        """Run change(maps) in the engine. It replaces all levels by a new one; maps tells whether
        to keep track of where everything came from, for a mesh with data to carry over."""
        old, maps = self.carried()
        r = change(maps)
        if r and maps:
            self.bases[self.key()] = meshio.cut_base(self.eng, old).name
        return r

    def cut(self, pts, mode, sym):
        return self._cut(lambda maps: self.eng.cut(pts, mode, sym, maps))

    def delete_hidden(self):
        return self._cut(self.eng.delete_hidden)

    def delete_visible(self):
        """Leaves what was hidden, and shows it. One undo step for the user, who gets back what was visible."""
        i = self.eng.info
        if not i['hidden']:
            raise EngineError('Nothing is hidden, so this would delete the whole sculpt: isolate a part first')
        if i['levels'] > 1:  # before anything changes
            raise EngineError('Deleting needs a sculpt without subdivision levels: use Keep Highest Level Only first')
        self.eng.hide_invert()
        try:
            return self.delete_hidden()
        except (EngineError, MemoryError):
            self.eng.hide_invert()
            raise

    def remesh(self, res, **how):
        r = self._cut(lambda maps: self.eng.remesh(res, maps, **how))
        self.res = res
        return r

    def stroke_end(self, cancel=False):
        """Returns why Carve could not do its work, or an empty text."""
        self.eng.stroke_end(cancel)
        self.cutting = None
        left, i = self.eng.carved(), self.eng.info
        if left == 'HOLE':
            try:
                self._cut(self.eng.carve)
            except (EngineError, MemoryError) as e:
                return f'Carve: {e or "not enough memory"}'
        elif left == 'HELD':
            return 'Carve cannot open a hole: ' + (
                'show everything first' if i['hidden'] else 'it needs a sculpt without subdivision levels, layers and morph target'
                if i['levels'] > 1 or i['layers'] or i['morph_level'] >= 0 else 'press Remesh once, then it can')
        return ''

    def boolean(self, cutters, op, res, **how):
        """Remesh together with other objects, as their modifiers show them. res 0: cut exactly, without a remesh."""
        if len(cutters) > 1 and op == 'INTERSECT':
            raise EngineError('Intersect with one object at a time')
        shapes = []
        try:
            for c in cutters:
                shapes.append(self._shape(c))
            me, matrix = shapes[0]
            if len(shapes) > 1:
                for m, x in shapes:
                    m.transform(x)
                    if x.determinant() < 0:
                        m.flip_normals()
                matrix = None
                tool = meshio.create_joined([m for m, _ in shapes])
            else:
                tool = meshio.create_engine(me, flat=True)
        finally:
            for m, _ in shapes:
                bpy.data.meshes.remove(m)
        try:
            if not res:
                return self._cut(lambda maps: self.eng.exact(tool, op, matrix, maps))
            return self._cut(lambda maps: self.eng.boolean(tool, op, res, matrix, maps, **how))
        finally:
            tool.free()

    def _shape(self, cutter):
        """New mesh of an object with its modifiers, and the matrix into the space of the sculpt."""
        o = self.obj
        if cutter == o:
            raise EngineError('Choose another object than the sculpt')
        if bpy.context.view_layer.objects.get(cutter.name) != cutter:
            raise EngineError(f'"{cutter.name}" is not in this scene')
        if abs(o.matrix_world.determinant()) < 1e-30:
            raise EngineError('The scale of the sculpt is zero')
        hidden = cutter.hide_get(), cutter.hide_viewport
        cutter.hide_viewport = False  # Blender does not evaluate the modifiers of hidden objects
        cutter.hide_set(False)
        try:
            if not cutter.visible_get():
                raise EngineError(f'"{cutter.name}" is hidden by its collection: show it first')
            graph = bpy.context.evaluated_depsgraph_get()
            shape = cutter.evaluated_get(graph)
            matrix = o.matrix_world.inverted() @ shape.matrix_world
            me = bpy.data.meshes.new_from_object(shape, depsgraph=graph)
        finally:
            cutter.hide_set(hidden[0])
            cutter.hide_viewport = hidden[1]
        if not me.polygons:
            bpy.data.meshes.remove(me)
            raise EngineError(f'"{cutter.name}" has no faces')
        return me, matrix

    def use_alpha(self, image):
        """Give the engine the image as an alpha, unless it has it already."""
        key = None if image is None else (image.session_uid, tuple(image.size), image.filepath, image.is_dirty)
        if key == self.alpha and not (image and image.is_dirty):
            return
        self.eng.set_alpha(None if image is None else meshio.alpha(image))
        self.alpha = key

    def morph_here(self):
        i = self.eng.info
        return i['morph_level'] == i['level']

    def others(self):
        """Selected objects besides the sculpt."""
        return [o for o in bpy.context.view_layer.objects.selected if o.session_uid != self.uid]

    def touched(self, message='Sculpt', later=False):
        """Call after every edit. later: from a slider, whose drag becomes one undo step (see tick)."""
        self.last_edit = time.monotonic()
        if self.attached():
            self.fit()
        # Blender only warns about unsaved work when something marked the file as changed.
        if not later and (self.tag() != self.pushed or not bpy.data.is_dirty):
            self.push(message)

    def recover(self):
        """The object was deleted: put the sculpt into a new one."""
        me = bpy.data.meshes.new(self.name)
        o = bpy.data.objects.new(self.name, me)
        meshio.write_base_topology(self.eng, me)
        bpy.context.scene.collection.objects.link(o)
        o.matrix_world = self.world
        self.uid, self.name, self.orphan = o.session_uid, o.name, False
        me.native_sculpt.stack = self.key()
        o.native_sculpt_write_level = self.limit
        bpy.context.view_layer.objects.active = o
        self.flush(force=True)
        enter(self)
        self.push('Recover Sculpt')
        return o


# ---------------------------------------------------------------------- lifecycle

def copy_settings(a, b):
    """What the user can change on the mesh while sculpting."""
    b.use_mirror_x, b.use_mirror_y, b.use_mirror_z = a.use_mirror_x, a.use_mirror_y, a.use_mirror_z


def restore(o, keep=False):
    """Replace a stand-in by the real mesh. Returns whether there was one. keep: do not remove it."""
    me = o.data
    real = me.native_sculpt.real if o.type == 'MESH' else None
    if real is None:
        return False
    copy_settings(me, real)
    now = list(me.materials)
    if now != list(real.materials):
        while len(real.materials) > len(now):
            real.materials.pop()
        for i, m in enumerate(now):
            if i < len(real.materials):
                real.materials[i] = m
            else:
                real.materials.append(m)
    o.data = real
    if me.users == 0 and not keep:
        bpy.data.meshes.remove(me)
    return True


def pending(o):
    """Has the object sculpt booleans that are not applied yet?"""
    return o is not None and o.type == 'MESH' and len(o.native_sculpt_booleans) > 0


def holds(o):
    """Does the object want a session in Object Mode?"""
    return pending(o) and o.mode == 'OBJECT' and bpy.context.scene.native_sculpt.enabled and why_not(o) is None


def enter(s, sculpt=True):
    """Sculpt Mode with the stand-in, or only that."""
    o = s.obj
    s.hide()
    s.sculpting = sculpt
    if sculpt and o.mode != 'SCULPT':
        bpy.context.view_layer.objects.active = o
        bpy.ops.object.mode_set(mode='SCULPT')


def start(obj, auto=False, sculpt=True, push=True):
    global current, hold
    if current is not None:
        leave()
    restore(obj)
    s = next((x for x in asleep if x.uid == obj.session_uid and why_not(obj) is None and x.wakes(obj)), None)
    if s:
        asleep.remove(s)
        s.renderer = draw.Renderer(s.eng)
        s.limit = obj.native_sculpt_write_level
    else:
        s = Session(obj)
    trim()
    hold = False
    s.auto = auto
    current = s
    from . import held, ops, tools  # which import this module
    ops.keys()  # to come before those of add-ons enabled later
    enter(s, sculpt)
    if sculpt:
        tools.show()
    held.rest()  # when the last session ended with a key held
    if push:
        s.push('NativeSculpt')
    sync_layers()
    redraw()
    return s


def rest(s, keep=False):
    """Put an ended session to sleep. keep: at least this one, however large, since redo needs it."""
    s.renderer.free()
    s.preview.free()
    asleep.append(s)
    trim(keep)


def trim(keep=0):
    # Coming back to a session is a lot faster than to start again, and keeps the lattice that booleans are cut into.
    def full():
        return len(asleep) > keep and sum(x.memory() for x in asleep) > max(KEEP, free_memory())
    for x in asleep[:len(asleep) - keep]:
        if full() and x.eng.info['undo']:  # what came before is still in the mesh, as it was last written
            x.forgot = x.eng.info['state']
            x.eng.forget()
    while full():
        asleep.pop(0).eng.free()


def forget():
    for s in asleep:
        s.eng.free()
    asleep.clear()


def end(recover=False):
    """Finish the session. The sculpt is always written back first. The mode stays as it is."""
    global current
    s = current
    if s is None:
        return
    if s.stroking:
        s.stroke_end()
        s.stroking = False
    if s.obj is None and recover:
        s.recover()
    s.flush()
    s.show()
    s.clean()  # an undo step follows
    s.links.clear()
    o = s.obj
    if o:
        o.native_sculpt_step = s.tag()
    current = None
    from . import tools
    tools.hide()
    rest(s)
    sync_layers()
    redraw()


def leave(mode='OBJECT'):
    """End the session and go to another mode, also when Blender is there already."""
    s = current
    o = s.obj
    if o is None:
        return end()
    with bpy.context.temp_override(active_object=o, object=o):
        if o.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        end()
        bpy.ops.ed.undo_push(message='Leave Sculpt Mode' if s.sculpting else 'Leave Sculpt Booleans')
        if mode != 'OBJECT':
            bpy.ops.object.mode_set(mode=mode)
            bpy.ops.ed.undo_push(message='Change Mode')


def park():
    """Give the object its real, current mesh for a moment. tick() takes it back."""
    s = current
    if s and not s.parked and not s.stroking and s.attached():
        s.flush()
        s.show()
        s.parked = True


def exporting():
    """Is a file browser open that will export something?"""
    for w in bpy.context.window_manager.windows:
        for a in w.screen.areas:
            if a.type == 'FILE_BROWSER':
                op = a.spaces.active.active_operator
                if op and 'export' in op.bl_idname.lower():
                    return True
    return False


def redraw():
    for w in bpy.context.window_manager.windows:
        for a in w.screen.areas:
            if a.type == 'VIEW_3D':
                a.tag_redraw()


def repair():
    """Objects left with a stand-in by an autosave or a crash, or hidden by a version before 0.8."""
    for o in bpy.data.objects:
        if current and o.session_uid == current.uid:
            continue
        restore(o)
        if o.native_sculpt_active:
            o.native_sculpt_active = False
            if o.name in bpy.context.view_layer.objects:
                o.hide_set(False)


def sync_layers():
    """Mirror engine layers into properties the UI can show."""
    global _syncing
    _syncing = True
    try:
        wm = bpy.context.window_manager
        items = wm.native_sculpt_layers
        L = current.eng.layers() if current else []
        while len(items) > len(L):
            items.remove(len(items) - 1)
        while len(items) < len(L):
            items.add()
        for it, (uid, name, strength, visible) in zip(items, L):
            if it.uid != uid: it.uid = uid
            if it.name != name: it.name = name
            if it.strength != strength: it.strength = strength
            if it.visible != visible: it.visible = visible
    finally:
        _syncing = False
    for w in wm.windows:  # the panels for levels and layers
        for a in w.screen.areas:
            if a.type == 'PROPERTIES':
                a.tag_redraw()


def syncing():
    return _syncing


# ---------------------------------------------------------------------- callbacks

def silhouette_box(ctx, st):
    """Region pixels of the silhouette, clear of the panels that lie over the view."""
    W, H = ctx.region.width, ctx.region.height
    k = st.silhouette_size / 100
    w, h, gap = max(16, int(W * k)), max(16, int(H * k)), 12
    side = {'TOOLS': 0, 'UI': 0, 'HEADER': 0, 'TOOL_HEADER': 0, 'ASSET_SHELF': 0}
    if ctx.preferences.system.use_region_overlap:
        for r in ctx.area.regions:
            if r.type in side and r.width > 1 and r.height > 1:
                side[r.type] = r.width if r.type in {'TOOLS', 'UI'} else r.height
    x = side['TOOLS'] + gap if st.silhouette_corner[1] == 'L' else W - side['UI'] - w - gap
    y = side['ASSET_SHELF'] + gap if st.silhouette_corner[0] == 'B' else H - side['HEADER'] - side['TOOL_HEADER'] - h - gap
    x, y = x + st.silhouette_shift[0], y + st.silhouette_shift[1]  # dragged there
    return min(max(0, x), max(0, W - w)), min(max(0, y), max(0, H - h)), w, h


def surface_color(ctx, o):
    """The color Solid shading gives the object."""
    kind = ctx.space_data.shading.color_type
    m = o.active_material
    c = (ctx.space_data.shading.single_color if kind == 'SINGLE' else o.color if kind == 'OBJECT' else
         m.diffuse_color if m else (0.8, 0.8, 0.8))
    return tuple(c[:3])


def wire_color(ctx, o):
    """Color and opacity of the wireframe as set in Blender's overlays, or None when it is off."""
    v = ctx.space_data
    if v.shading.type != 'WIREFRAME' and not (v.overlay.show_overlays and (v.overlay.show_wireframes or o.show_wire)):
        return None
    return *ctx.preferences.themes[0].view_3d.wire[:3], v.overlay.wireframe_opacity


def face_set_opacity(overlay):
    return overlay.sculpt_mode_face_sets_opacity if overlay.show_overlays and overlay.show_sculpt_face_sets else 0.0


def draw_selected(ctx, o, s):
    """Blender draws its outline around the stand-in, where there is nothing to see. This is the box around the sculpt."""
    v = ctx.space_data.overlay
    if not (v.show_overlays and v.show_outline_selected and o.select_get()):
        return
    c = s.box(s.eng.bounds())[:8]
    lines = [c[i] for k in (1, 2, 4) for i in sum(((i, i | k) for i in range(8) if not i & k), ())]
    theme = ctx.preferences.themes[0].view_3d
    sh = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    with gpu.matrix.push_pop():
        gpu.matrix.multiply_matrix(s.world)
        sh.bind()
        sh.uniform_float('viewportSize', (ctx.region.width, ctx.region.height))
        sh.uniform_float('lineWidth', 1.5 * ctx.preferences.system.pixel_size)
        sh.uniform_float('color', (*(theme.object_active if o == ctx.view_layer.objects.active else theme.object_selected), 1.0))
        gpu.state.depth_test_set('LESS_EQUAL')
        batch_for_shader(sh, 'LINES', {'pos': [tuple(map(float, p)) for p in lines]}).draw(sh)
        gpu.state.depth_test_set('NONE')


def cage_color(ctx, o):
    """As Blender draws the wires of the object, or None when it is not shown."""
    if not ctx.space_data.overlay.show_overlays or o.display_type != 'BOUNDS' or not o.visible_in_viewport_get(ctx.space_data):
        return None
    theme = ctx.preferences.themes[0].view_3d
    c = theme.wire if not o.select_get() else theme.object_active if o == ctx.view_layer.objects.active else theme.object_selected
    return (*Color(c[:3]).from_srgb_to_scene_linear(), 1.0)


def on_draw():
    s = current
    if s is None or s.orphan:
        return
    ctx = bpy.context
    o = s.obj
    if o is None or not s.attached() or not o.visible_in_viewport_get(ctx.space_data):
        return
    s.world = o.matrix_world.copy()
    r = ctx.region_data
    now, view = ctx.region.as_pointer(), r.perspective_matrix.copy()
    if s.views.get(now) != view:
        s.moved = time.monotonic() if now in s.views else s.moved
        s.views[now] = view
    s.renderer.spare = 0 if s.stroking or s.moving() else draw.SPARE
    try:
        st = ctx.scene.native_sculpt
        s.renderer.preview = s.preview if s.preview.ready() else None
        s.renderer.use_lights(draw.lights(ctx.space_data.shading, o.active_material))
        size = ctx.region.width, ctx.region.height
        path = s.eng.swath() if s.stroking and s.cutting == now else ()
        if len(path):  # what is about to be cut away is gone from this view already
            draw.block(path, size, 0)
        s.renderer.draw(r.perspective_matrix, r.view_matrix, s.world, surface_color(ctx, o), size,
                        face_set_opacity(ctx.space_data.overlay) if o.mode == 'SCULPT' else 0.0, wire_color(ctx, o))
        if s.renderer.preview:
            s.renderer.draw_cages(r.perspective_matrix, r.view_matrix, size, 1.5 * ctx.preferences.system.pixel_size, lambda c: cage_color(ctx, c))
        if o.mode == 'OBJECT':
            draw_selected(ctx, o, s)
        if len(path):
            draw.block(path, size, 1)
        if st.silhouette and o.mode == 'SCULPT':
            s.renderer.silhouette(r.perspective_matrix, s.world, r.view_matrix, silhouette_box(ctx, st),
                                  (0.0, 0.0, 0.0), (0.8, 0.8, 0.8))
        # Bring the rest to the graphics card while nothing else happens, so turning the view is smooth.
        if s.renderer.waiting and s.renderer.spare and not bpy.app.timers.is_registered(redraw):
            bpy.app.timers.register(redraw, first_interval=0.005)
    except Exception:
        traceback.print_exc()


def prefs():
    a = bpy.context.preferences.addons.get(__package__)
    return a.preferences if a else None


BUSY = ('SCULPT_OT', 'PAINT_OT', 'BRUSH_OT', 'WM_OT_radial', 'VIEW3D_OT', 'TRANSFORM_OT')


def hands_off():
    """Seconds since the mouse, the pen or a key was last used, in any program."""
    class Info(ctypes.Structure):
        _fields_ = [('size', ctypes.c_uint), ('time', ctypes.c_uint)]
    i = Info(ctypes.sizeof(Info), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(i)):
        return 0
    return ((ctypes.windll.kernel32.GetTickCount() - i.time) & 0xffffffff) / 1000


def busy():
    """Is something running that works on the mesh right now?"""
    return any(op.bl_idname.startswith(BUSY) for w in bpy.context.window_manager.windows for op in w.modal_operators)


def ready(o):
    """Can a session start on this object, in Sculpt Mode or for its booleans?"""
    return holds(o) or (o is not None and o.type == 'MESH' and o.mode == 'SCULPT' and bpy.context.scene.native_sculpt.enabled
            and why_not(o) is None)


def rival(s):
    """Is another object active that needs the session? There is only one."""
    a = bpy.context.view_layer.objects.active
    return a is not None and a.session_uid != s.uid and ready(a)


def joined():
    ops = bpy.context.window_manager.operators
    return len(ops) > 0 and ops[-1].bl_idname == 'OBJECT_OT_join'


def refuse(text):
    """Take back what Blender did to the stand-in, since it would lose the sculpt."""
    again('UNDO')
    if not bpy.app.background:
        wm = bpy.context.window_manager
        with bpy.context.temp_override(window=wm.windows[0]):
            wm.popup_menu(lambda m, _: m.layout.label(text=text), title='NativeSculpt', icon='ERROR')
    print('NativeSculpt:', text)


def gone(s):
    """The object is no longer there in Object Mode. Its mesh was written, and undo brings both back."""
    global current
    current = None
    rest(s, 1)
    if joined():
        refuse('Apply or remove the sculpt booleans before joining this object')
    sync_layers()
    redraw()


def strays(s):
    """Copies of the object made in Object Mode have its stand-in: give them the sculpt."""
    if len(bpy.data.objects) == s.objects:
        return
    s.objects = len(bpy.data.objects)
    for o in bpy.data.objects:
        if o.type == 'MESH' and o.session_uid != s.uid and o.data.native_sculpt.real:
            shared, real = o.data == s.obj.data, o.data.native_sculpt.real
            me = o.data
            o.data = real if shared else real.copy()
            if not shared and me.users == 0:
                s.discard(me)


def settle_mode(s):
    """Follow the object between Sculpt Mode and Object Mode, and take over what Blender's tools do to it there.
    Returns whether something changed."""
    from . import tools
    o = s.obj
    if s.sculpting != (o.mode == 'SCULPT'):
        s.sculpting = not s.sculpting
        if s.sculpting:
            tools.show()
        else:
            tools.hide()
            s.fit_again()  # exactly, for drift()
            s.flush()
            s.push('Leave Sculpt Mode')
        return True
    if s.sculpting:
        return False
    m = s.drift()
    if m is False:
        refuse('Apply or remove the sculpt booleans first: this would change the sculpt while the engine holds it')
        return True
    if m is not None:
        end()
        me = o.data
        me.transform(m)
        if m.determinant() < 0:
            me.flip_normals()
        me.update()
        start(o, sculpt=False, push=False).push('Apply Transform')
        return True
    strays(s)
    return False


def refresh():
    """Bring the preview of the booleans up to date."""
    s = current
    if s and not s.orphan and not s.stroking and s.obj and pending(s.obj) and s.preview.update():
        redraw()


def soon():
    refresh()  # as a timer, which must not return anything


@persistent
def on_change(scene, graph):
    """A cutter got another shape, maybe while something is dragged: do not wait for tick()."""
    global _undone
    s, undone, _undone = current, _undone, False
    if s is None or not s.preview.known:
        return
    changed = {u.id.original.session_uid for u in graph.updates if u.is_updated_geometry and isinstance(u.id, bpy.types.Object)}
    changed &= s.preview.known.keys()
    if undone:  # it names every object then
        s.preview.maybe |= changed
    elif changed:
        s.preview.dirty |= changed
        if not bpy.app.timers.is_registered(soon):
            bpy.app.timers.register(soon, first_interval=0)


def tick():
    """Background checks several times per second."""
    global hold, _wanted
    try:
        s = current
        refresh()
        if _wanted == 'ASKED':
            _wanted = 'WORKING'
            try:
                if s and s.stroking:
                    s.stroke_end()
                    s.stroking = False
                park()
            finally:
                _wanted = ''
        elif bpy.app.is_job_running('RENDER'):
            pass
        elif s is None:
            o = bpy.context.view_layer.objects.active
            if o is None or o.mode != 'SCULPT' and not holds(o):
                hold = False
            elif not hold and ready(o) and not busy():
                start(o, auto=True, sculpt=o.mode == 'SCULPT')
        elif not s.stroking:
            o = s.obj
            if o is None and not s.sculpting:
                gone(s)
            elif o is None:
                if not s.orphan:
                    s.orphan = True
                    redraw()
            else:
                if s.orphan:
                    s.orphan = False
                    s.flushed = -1
                    redraw()
                if o.mode != 'SCULPT' and not holds(o):
                    leave(o.mode)
                elif o.mode == 'OBJECT' and not busy() and rival(s):
                    leave()
                elif not s.parked and s.attached() and not busy() and settle_mode(s):
                    redraw()
                elif exporting():
                    park()
                elif s.parked or not s.attached():
                    s.hide()
                    if s.tag() != s.pushed:
                        s.push('Write Sculpt')
                    redraw()
                else:
                    now, p = time.monotonic(), prefs()
                    every = (p.write_back_minutes if p else 3) * 60
                    if s.tag() != s.pushed and now - s.last_edit > 0.3:
                        s.push()
                    if s.renderer.waiting and not s.moving():
                        redraw()
                    # Writing takes a moment with a dense sculpt, so it waits until nobody is working. But not forever.
                    late = now - s.last_flush - every
                    if every and late > 0 and not s.moving() and not busy() and now - s.last_edit > 3 and (hands_off() > 5 or late > 2 * every) and s.flush():
                        s.push('Write Sculpt')
    except Exception:
        traceback.print_exc()
    return 0.1


@persistent
def on_save_pre(*_):
    from . import held
    held.rest()  # Ctrl+S: the file should have the chosen brush
    if current and current.obj:
        # As an undo step, or Blender would not know that the mesh differs from the one in older steps.
        if current.flush():
            current.push('Write Sculpt')
        current.show()


@persistent
def on_save_post(*_):
    if current and current.obj:
        current.hide()


@persistent
def on_render(*_):
    """Before a render reads the scene. F12 renders in another thread, where changing Blender's data crashes: let the
    main thread do it and wait for that."""
    global _wanted
    if threading.current_thread() is threading.main_thread():
        park()
    elif current and not current.parked:
        _wanted, t = 'ASKED', time.monotonic()
        # Not answered: Blender itself waits for the render to stop.
        while _wanted == 'WORKING' or _wanted == 'ASKED' and time.monotonic() - t < 2:
            time.sleep(0.005)
        _wanted = ''


@persistent
def on_load_pre(*_):
    # The old file is being replaced; nothing of it can be written any more.
    global current, hold
    s, current, hold = current, None, False
    brush.forget()
    if s:
        from . import tools
        tools.hide()
        s.renderer.free()
        s.eng.free()
    forget()


@persistent
def on_load_post(*_):
    from . import tools
    tools.leave()  # the file may have been saved during a session
    repair()
    sync_layers()


def again(step):
    """The step that was reached means nothing to the user: go one further."""
    def go():
        try:
            with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
                (bpy.ops.ed.undo if step == 'UNDO' else bpy.ops.ed.redo)()
        except RuntimeError:
            pass  # there is none
    global chained
    chained = go
    bpy.app.timers.register(go, first_interval=0)


def follow(step):
    """Blender undid or redid something: bring the session to the state of that step."""
    global current, hold, _undone
    _undone = True
    from . import tools
    s = current
    held = [o for o in bpy.data.objects if o.type == 'MESH' and o.data.native_sculpt.real]
    o = next((o for o in held if s and o.session_uid == s.uid), held[0] if held else None)
    if o:
        tag = o.native_sculpt_step
        x = next((x for x in ([s] if s else []) + asleep if tag.startswith(x.token + ':') and int(tag.split(':')[1]) >= x.forgot), None)
        if x is not s and s:
            current = None
            rest(s, 1)
        if x is None:  # its engine was given up to save memory
            print('NativeSculpt: this undo step shows the sculpt as it was last written')
            restore(o)
            hold = True
            tools.hide()
        else:
            before = x.pushed if x is s else ''
            if x is not s:
                asleep.remove(x)
                x.renderer = draw.Renderer(x.eng)
                current = x
                tools.show()
            x.orphan = x.parked = False
            x.goto(tag)
            x.bounds = None
            x.sculpting = o.mode == 'SCULPT'
            (tools.show if x.sculpting else tools.hide)()
            x.objects = 0
            x.preview.maybe.update(x.preview.known)  # Blender does not tell what the step changed
            # Reached the moment between leaving the mode and the end of the session, or a mere writing back.
            # Or one that tick() would change right away: another object needs the session, or a tool changed the stand-in.
            if o.mode != 'SCULPT' and (not holds(o) or rival(x) or x.drift() is not None) or before != tag and before.rpartition(':')[0] == tag.rpartition(':')[0]:
                again(step)
    else:
        if s:
            current = None
            rest(s, 1)
            tools.hide()
        o = bpy.context.view_layer.objects.active
        if ready(o):
            hold = True
            if any(x.auto and x.uid == o.session_uid for x in asleep):
                again(step)
    sync_layers()
    redraw()


_carve = None  # as it is set, while Blender undoes


@persistent
def on_undo_pre(*_):
    global _carve
    st = bpy.context.scene.native_sculpt if current and bpy.context.scene else None
    _carve = st and (st.carve, st.carve_mode)
    if current:
        current.unlink()


def _keep_carve():
    """Like Blender's settings of brushes, it stays as it is when a stroke is undone."""
    c = bpy.context.scene
    st = c and c.native_sculpt
    if _carve and st and (st.carve, st.carve_mode) != _carve:
        st.carve, st.carve_mode = _carve


@persistent
def on_undo_post(*_):
    _keep_carve()
    follow('UNDO')


@persistent
def on_redo_post(*_):
    _keep_carve()
    follow('REDO')


HANDLERS = (('save_pre', on_save_pre), ('save_post', on_save_post), ('save_post_fail', on_save_post),
            ('load_pre', on_load_pre), ('load_post', on_load_post), ('load_post_fail', on_load_post),
            ('undo_pre', on_undo_pre), ('redo_pre', on_undo_pre), ('undo_post', on_undo_post), ('redo_post', on_redo_post), ('render_init', on_render),
            ('depsgraph_update_post', on_change))


def register():
    global _draw_handle
    for name, fn in HANDLERS:
        getattr(bpy.app.handlers, name).append(fn)
    _draw_handle = bpy.types.SpaceView3D.draw_handler_add(on_draw, (), 'WINDOW', 'POST_VIEW')
    bpy.app.timers.register(tick, first_interval=0.1, persistent=True)


def unregister():
    global _draw_handle
    from . import held
    held.rest()
    if current:
        end(recover=True)
        try:
            bpy.ops.ed.undo_push(message='Leave NativeSculpt')
        except RuntimeError:
            pass  # Blender is closing
    forget()
    bpy.types.SpaceView3D.draw_handler_remove(_draw_handle, 'WINDOW')
    _draw_handle = None
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    for name, fn in HANDLERS:
        h = getattr(bpy.app.handlers, name)
        if fn in h:
            h.remove(fn)
