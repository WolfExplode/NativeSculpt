# SPDX-License-Identifier: GPL-3.0-or-later
"""The sculpt session: owns the engine while sculpting and keeps Blender's data safe."""
import time
import traceback
import uuid

import bpy
from bpy.app.handlers import persistent

from . import draw, meshio
from .engine import EngineError

current = None          # the running Session, at most one
_draw_handle = None
_syncing = False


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
        return 'Apply the Multires modifier first (Reconstruct Subdiv brings its levels back)'
    if not me.polygons:
        return 'The mesh has no faces'
    return None


class Session:
    def __init__(self, obj):
        reason = why_not(obj)
        if reason:
            raise EngineError(reason)
        if obj.mode != 'OBJECT':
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
        self.stroking = False  # the mouse is busy: no writing back, no other operators
        self.gesture = False
        self.alpha = None  # what the engine's alpha was made from
        self.world = obj.matrix_world.copy()
        self.renderer = draw.Renderer(self.eng)
        self.hide()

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
                        eng.set_level(cur)
                        return eng
                    eng.free()
                except EngineError as e:
                    print('NativeSculpt:', e)
            # Never destroy data we could not use.
            d.blob.use_fake_user = True
            self.note = 'Mesh changed outside NativeSculpt: levels and layers were set aside'
        return meshio.create_engine(me)

    # ---- object access
    @property
    def obj(self):
        o = find_object(self.uid, self.name)
        if o is not None:
            self.name = o.name
        return o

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
            for m in self.obj.data.materials if self.obj else ():
                me.materials.append(m)
            self.bases[key] = me.name
        return me

    def hide(self):
        o = self.obj
        o.native_sculpt_active = True
        if not o.hide_get():
            o.hide_set(True)

    def show(self):
        o = self.obj
        if o is not None:
            unhide(o)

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
        return True

    def _write(self, o, cur):
        info = self.eng.info
        level, me = info['level'], o.data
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
            target.native_sculpt.base = base
            meshio.write_level(self.eng, target, base)
        t = target.native_sculpt
        t.level = level
        t.stack = key
        if level == 0:
            t.base = None
        self.eng.set_level(cur)  # the stored sculpt opens on the level it was left on
        if info['levels'] > 1 or info['layers'] or info['morph_level'] >= 0 or self.eng.has_mask():
            blob = meshio.write_blob(self.eng, old_blob if target == me or me.users == 1 else None, target.name)
            t.blob = blob
            t.topology = meshio.topology_hash(target)
        else:
            blob = None
            t.blob = None
        if target != me:
            d.blob = None
            o.data = target
            if d.level > 0 and me.users == 0:
                bpy.data.meshes.remove(me)
        if old_blob is not None and old_blob != blob and old_blob.users == 0:
            bpy.data.meshes.remove(old_blob)

    def shift_limit(self, by):
        """Levels were renumbered: keep writing the same one."""
        o = self.obj
        if o.native_sculpt_write_level:
            o.native_sculpt_write_level = max(1, o.native_sculpt_write_level + by)

    def delete_lower(self):
        self.flush(force=True, full=True)  # the mesh of this level, with its UVs and materials, becomes the base
        me = self.obj.data
        d = me.native_sculpt
        self.bases[self.mesh_key(me)] = d.base.name
        k = self.eng.info['level']
        self.eng.delete_lower()
        self.shift_limit(-k)
        d.base, d.level, d.stack = None, 0, self.key()
        self.bases[d.stack] = me.name
        self.flushed = -1

    def reconstruct(self):
        me = self.obj.data
        d = me.native_sculpt
        if self.key() != self.mesh_key(me):
            old = self.base_mesh(self.key())  # replaced before, and not written back since
        else:
            old = d.base if d.level > 0 and d.base else me
        self.eng.reconstruct()
        new = meshio.reconstructed_base(self.eng, old)
        self.bases[self.key()] = new.name
        self.shift_limit(1)

    def _cut(self, change):
        """Run change(maps) in the engine. It replaces all levels by a new one; maps tells whether
        to keep track of where everything came from, for a mesh with data to carry over."""
        me = self.obj.data
        d = me.native_sculpt
        if self.key() != self.mesh_key(me):  # replaced before, and not written back since
            old = bpy.data.meshes.get(self.bases.get(self.key(), ''))
        else:
            old = d.base if d.level > 0 and d.base else me
        maps = old is not None and list(self.eng.base_sizes()[:2]) == [len(old.vertices), len(old.polygons)] \
            and meshio.has_attributes(old)
        r = change(maps)
        if r and maps:
            self.bases[self.key()] = meshio.cut_base(self.eng, old).name
        return r

    def cut(self, pts, mode, sym):
        return self._cut(lambda maps: self.eng.cut(pts, mode, sym, maps))

    def delete_hidden(self):
        return self._cut(self.eng.delete_hidden)

    def remesh(self, res):
        return self._cut(lambda maps: self.eng.remesh(res, maps))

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

    def touched(self):
        """Call after every edit."""
        self.last_edit = time.monotonic()
        # Blender only warns about unsaved work when something marked the file as changed.
        if not bpy.data.is_dirty:
            try:
                bpy.ops.ed.undo_push(message='NativeSculpt edit')
            except RuntimeError:
                pass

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
        self.hide()
        return o


# ---------------------------------------------------------------------- lifecycle

def start(obj):
    global current
    if current is not None:
        end()
    current = Session(obj)
    sync_layers()
    redraw()
    return current


def end(recover=False):
    """Finish the session. The sculpt is always written back first."""
    global current
    s = current
    if s is None:
        return
    if s.stroking:
        s.eng.stroke_end()
        s.stroking = False
    if s.obj is None and recover:
        s.recover()
    s.flush()
    s.show()
    current = None
    s.renderer.free()
    s.eng.free()
    sync_layers()
    redraw()


def unhide(o):
    o.native_sculpt_active = False
    if o.name in bpy.context.view_layer.objects:
        o.hide_set(False)
        o.select_set(True)
    else:
        o.hide_viewport = False


def redraw():
    for w in bpy.context.window_manager.windows:
        for a in w.screen.areas:
            if a.type == 'VIEW_3D':
                a.tag_redraw()


def repair_hidden():
    """Objects left hidden by a crash, an autosave or an undo step taken during a session."""
    for o in bpy.data.objects:
        if o.native_sculpt_active and (current is None or o.session_uid != current.uid):
            unhide(o)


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
    return max(0, x), max(0, y), w, h


def on_draw():
    s = current
    if s is None or s.orphan:
        return
    ctx = bpy.context
    o = s.obj
    if o is None:
        return
    s.world = o.matrix_world.copy()
    r = ctx.region_data
    s.renderer.spare = 0 if s.stroking else draw.SPARE
    try:
        st = ctx.scene.native_sculpt
        s.renderer.draw(r.perspective_matrix, r.view_matrix, s.world, st.color, (ctx.region.width, ctx.region.height),
                        st.show_groups)
        if st.silhouette:
            s.renderer.silhouette(r.perspective_matrix, s.world, r.view_matrix, silhouette_box(ctx, st),
                                  (0.0, 0.0, 0.0), (0.8, 0.8, 0.8))
        # Bring the rest to the graphics card while nothing else happens, so turning the view is smooth.
        if s.renderer.waiting and not s.stroking and not bpy.app.timers.is_registered(redraw):
            bpy.app.timers.register(redraw, first_interval=0.005)
    except Exception:
        traceback.print_exc()


def prefs():
    a = bpy.context.preferences.addons.get(__package__)
    return a.preferences if a else None


def tick():
    """Background checks a few times per second."""
    try:
        s = current
        if s is not None and not s.stroking:
            o = s.obj
            if o is None:
                if not s.orphan:
                    s.orphan = True
                    redraw()
            else:
                if s.orphan:
                    s.orphan = False
                    s.flushed = -1
                    s.hide()
                    redraw()
                if o.mode != 'OBJECT':
                    leave_for_mode(o)
                elif o.visible_get():
                    s.hide()  # shown from the outliner: it would be drawn twice
                else:
                    now, p = time.monotonic(), prefs()
                    every = (p.write_back_minutes if p else 3) * 60
                    if every and now - s.last_edit > 3 and now - s.last_flush > every:
                        s.flush()
    except Exception:
        traceback.print_exc()
    return 0.25


def leave_for_mode(o):
    """Another mode was entered on top of a session: give it the current sculpt."""
    mode = o.mode
    with bpy.context.temp_override(active_object=o, object=o):
        bpy.ops.object.mode_set(mode='OBJECT')
        end()
        bpy.ops.object.mode_set(mode=mode)


@persistent
def on_save_pre(*_):
    if current:
        current.flush()
        if current.obj:
            current.show()


@persistent
def on_save_post(*_):
    if current and current.obj:
        current.hide()


@persistent
def on_load_pre(*_):
    # The old file is being replaced; nothing of it can be written any more.
    global current
    if current:
        s, current = current, None
        s.renderer.free()
        s.eng.free()


@persistent
def on_load_post(*_):
    repair_hidden()
    sync_layers()


@persistent
def on_undo_post(*_):
    s = current
    if s is not None:
        if s.obj is None:
            s.orphan = True
        else:
            s.orphan = False
            s.flushed = -1  # Blender's copy is older than the engine's
            s.hide()
    repair_hidden()


HANDLERS = (('save_pre', on_save_pre), ('save_post', on_save_post), ('save_post_fail', on_save_post),
            ('load_pre', on_load_pre), ('load_post', on_load_post), ('load_post_fail', on_load_post),
            ('undo_post', on_undo_post), ('redo_post', on_undo_post))


def register():
    global _draw_handle
    for name, fn in HANDLERS:
        getattr(bpy.app.handlers, name).append(fn)
    _draw_handle = bpy.types.SpaceView3D.draw_handler_add(on_draw, (), 'WINDOW', 'POST_VIEW')
    bpy.app.timers.register(tick, first_interval=0.5, persistent=True)


def unregister():
    global _draw_handle
    end(recover=True)
    bpy.types.SpaceView3D.draw_handler_remove(_draw_handle, 'WINDOW')
    _draw_handle = None
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    for name, fn in HANDLERS:
        h = getattr(bpy.app.handlers, name)
        if fn in h:
            h.remove(fn)
