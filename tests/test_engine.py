"""Engine tests without Blender. Run: python tests/test_engine.py"""
import ctypes, os, sys, time
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'native_sculpt'))
import engine as E

RNG = np.random.default_rng(1)


def cube_sphere(n):
    """Closed all-quad sphere from an n x n x 6 cube, exactly symmetric in X."""
    ids, co, quads = {}, [], []
    def vid(i, j, k):
        key = (i, j, k)
        if key not in ids:
            p = np.array([2 * i - n, 2 * j - n, 2 * k - n], float) / n
            ids[key] = len(co)
            co.append(p / np.linalg.norm(p))
        return ids[key]
    for ax in range(3):
        for side in (0, n):
            for a in range(n):
                for b in range(n):
                    q = []
                    for da, db in ((0, 0), (1, 0), (1, 1), (0, 1)):
                        c = [0, 0, 0]
                        c[ax] = side; c[(ax + 1) % 3] = a + da; c[(ax + 2) % 3] = b + db
                        q.append(vid(*c))
                    quads.append(q if side else q[::-1])
    return np.array(co, np.float32), np.array(quads, np.int32)


def make(co, faces):
    cv = np.concatenate([np.asarray(f) for f in faces]).astype(np.int32)
    off = np.concatenate([[0], np.cumsum([len(f) for f in faces])]).astype(np.int32)
    return E.Engine.create(co, len(co), cv, off, len(faces))


# Orthographic view down -Z over [-1.5, 1.5], 600x600 px: pixel = 300 + 200 * coordinate.
MVP = np.diag([1 / 1.5, 1 / 1.5, -1 / 3, 1.0])


def view(e, m=MVP):
    e.set_view(m, 600, 600)


def stroke(e, brush, pts=((240, 330), (330, 330)), n=12, **k):
    k.setdefault('size', 40)
    e.stroke_begin(brush, **k)
    a, b = np.array(pts[0], float), np.array(pts[-1], float)
    d = 0
    for t in np.linspace(0, 1, n):
        p = a + (b - a) * t
        d += e.stroke_sample(p[0], p[1])
    e.stroke_end()
    e.update_draw(e.info['chunks'])
    return d


def fresh(level=3, n=8):
    e = make(*cube_sphere(n))
    for _ in range(level): e.divide()
    view(e)
    return e


def snap(e): return e.positions().copy()


def close(a, b, tol=2e-6): 
    d = np.abs(a - b).max()
    assert d <= tol, d


def ref_normals(e):
    """Independent normals via Blender-order topology."""
    i = e.info
    ne = e.edge_count()
    cv, ce, ev, of = (np.empty(s, np.int32) for s in (i['corners'], i['corners'], 2 * ne, i['faces']))
    e.topology(cv, ce, ev, of)
    q, P = cv.reshape(-1, 4), e.positions().astype(float)
    fn = np.cross(P[q[:, 2]] - P[q[:, 0]], P[q[:, 3]] - P[q[:, 1]])
    N = np.zeros_like(P)
    for k in range(4): np.add.at(N, q[:, k], fn)
    return N / np.linalg.norm(N, axis=1, keepdims=True)


def test_topology():
    e = fresh(3)
    i = e.info
    assert i['faces'] == 384 * 64 and i['verts'] == i['faces'] + 2, i
    ne = e.edge_count()
    assert i['verts'] - ne + i['faces'] == 2
    cv, ce, ev, of = (np.empty(s, np.int32) for s in (i['corners'], i['corners'], 2 * ne, i['faces']))
    e.topology(cv, ce, ev, of)
    ev = ev.reshape(-1, 2); q = cv.reshape(-1, 4); c = ce.reshape(-1, 4)
    for k in range(4):
        assert (np.sort(ev[c[:, k]], 1) == np.sort(np.stack([q[:, k], q[:, (k + 1) % 4]], 1), 1)).all()
    assert (np.bincount(ce) == 2).all()
    # Consistent winding: every directed edge appears once.
    de = np.concatenate([np.stack([q[:, k], q[:, (k + 1) % 4]], 1) for k in range(4)])
    assert len(np.unique(de, axis=0)) == len(de)
    assert (e.normals() * e.positions()).sum(1).min() > 0.9
    close(e.normals(), ref_normals(e), 1e-4)


def test_catmull_clark():
    # Reference: a cube's first subdivision has known positions.
    co = np.array([[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], np.float32)
    f = [[0, 1, 3, 2], [4, 6, 7, 5], [0, 4, 5, 1], [2, 3, 7, 6], [0, 2, 6, 4], [1, 5, 7, 3]]
    e = make(co, f); e.divide()
    got = np.sort(np.round(np.abs(e.positions()), 4), 1)
    want = {(0, 0, 1), (0, .75, .75), (.5556, .5556, .5556)}
    assert {tuple(np.round(r, 4).tolist()) for r in np.unique(got, axis=0).astype(float)} == want
    assert len(got) == 26


def test_ngon_tri_open():
    # Open strip with a triangle, a quad and a pentagon, plus a loose vertex.
    co = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [2, .5, 0], [0, 2, 0], [1, 2, 0], [.5, 2.5, 0], [9, 9, 9]], np.float32)
    e = make(co, [[0, 1, 2, 3], [1, 4, 2], [3, 2, 6, 7, 5]])
    out = np.empty_like(co); e.get_positions(out); close(out, co, 0)
    e.divide(); e.divide()
    i = e.info
    assert i['faces'] == 12 * 4
    assert np.isfinite(e.positions()).all() and np.abs(e.positions()[:, 2][:-1]).max() < 10
    v = e.chunk_sizes(); tr, t = e.chunk_tris()
    assert t.sum() == i['faces'] * 2 and tr.max() < v.max()


def test_draw_chunks_cover_mesh():
    e = fresh(5)  # several chunks
    n = e.info['chunks']; assert n > 8
    v = e.chunk_sizes(); tr, t = e.chunk_tris()
    off = np.concatenate([[0], np.cumsum(v)]).astype(np.int64)
    buf = np.empty((off[-1], 4), np.float32)
    e.fill_verts(np.arange(n, dtype=np.int32), off, buf)
    toff = np.concatenate([[0], np.cumsum(t)])
    area = 0
    for c in range(n):
        p = buf[off[c]:off[c + 1], :3][tr[toff[c]:toff[c + 1]]].astype(float)
        area += np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1).sum() / 2
    r = np.linalg.norm(e.positions(), axis=1).mean()
    assert abs(area / (4 * np.pi * r * r) - 1) < .01, area
    assert np.isfinite(buf[:, 3]).all()


def test_lods_and_culling():
    e = fresh(5); n = e.info['chunks']; assert e.lods() == 4
    v = e.chunk_sizes(); off = np.concatenate([[0], np.cumsum(v)]).astype(np.int64)
    buf = np.empty((off[-1], 4), np.float32); e.fill_verts(np.arange(n, dtype=np.int32), off, buf)
    for lod in (1, 2, 3):
        tr, k = e.chunk_tris(lod); a = 0; to = np.concatenate([[0], np.cumsum(k)])
        for c in range(n):
            p = buf[off[c]:off[c + 1], :3][tr[to[c]:to[c + 1]]].astype(float)
            x = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]); a += np.linalg.norm(x, axis=1).sum() / 2
            assert ((x * p.mean(1)).sum(1) > 0).all()
        r = np.linalg.norm(e.positions(), axis=1).mean(); assert abs(a / (4 * np.pi * r * r) - 1) < .02
    vis, _ = e.visible(MVP, (0, 0, 1, 0), 600, 600, n)
    own = [False] * n
    # Every chunk with a face towards the viewer must be kept.
    tr, t = e.chunk_tris(); to = np.concatenate([[0], np.cumsum(t)])
    for c in range(n):
        p = buf[off[c]:off[c + 1], :3][tr[to[c]:to[c + 1]]].astype(float)
        if (np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])[:, 2] > 0).any(): assert c in vis
    assert len(vis) < n * .75


def test_lod_mix_is_watertight():
    """Any mix of detail levels must leave every edge used once in each direction."""
    for e in (fresh(5), fresh(4, 21)):
        n = e.info['chunks']; v = e.chunk_sizes(); off = np.concatenate([[0], np.cumsum(v)]).astype(np.int64)
        buf = np.empty((off[-1], 4), np.float32); e.fill_verts(np.arange(n, dtype=np.int32), off, buf)
        _, ids = np.unique(buf[:, :3].copy().view('V12').ravel(), return_inverse=True)  # weld by exact position
        L = [e.chunk_tris(l) for l in range(e.lods())]; O = [np.concatenate([[0], np.cumsum(k)]) for _, k in L]
        for seed in range(4):
            pick = np.random.default_rng(seed).integers(0, len(L), n)
            t = np.concatenate([ids[L[l][0][O[l][c]:O[l][c + 1]] + off[c]] for c, l in enumerate(pick)]).astype(np.int64)
            d = np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]]); a = d[:, 0] << 32 | d[:, 1]; b = d[:, 1] << 32 | d[:, 0]
            assert len(np.unique(a)) == len(a) and np.array_equal(np.sort(a), np.sort(b))


def test_every_brush_changes_and_undoes():
    for b in ('DRAW', 'CLAY', 'MOVE', 'INFLATE', 'CREASE', 'SMOOTH', 'BUILDUP', 'FLATTEN', 'TRIM', 'PINCH', 'HOOK', 'LAYER'):
        e = fresh(3)
        if b == 'SMOOTH':
            e.positions()[:] += RNG.normal(0, .004, e.positions().shape).astype(np.float32)
        p0 = snap(e)
        assert stroke(e, b, strength=.7) > 0
        p1 = snap(e)
        moved = np.abs(p1 - p0).max(1) > 0
        assert moved.any(), b
        assert np.abs(p1 - p0).max() < .6 and np.isfinite(p1).all(), b
        assert (p0[moved][:, 2] > 0).all(), b + ' touched the far side'
        out = {'DRAW': 1, 'CLAY': 1, 'INFLATE': 1, 'CREASE': -1, 'BUILDUP': 1, 'LAYER': 1}.get(b)
        if out:
            d = ((p1 - p0) * p0).sum(1)[moved].sum()
            assert d * out > 0, (b, d)
            e.undo(); view(e)
            stroke(e, b, strength=.7, invert=True)
            assert ((snap(e) - p0) * p0).sum() * out < 0, b + ' inverted'
        if b == 'SMOOTH':
            rough = lambda p: np.std(np.linalg.norm(p[moved], axis=1))
            assert rough(p1) < rough(p0) * .8
        if b != 'SMOOTH': close(e.normals(), ref_normals(e), 2e-2)
        e.undo(); assert (snap(e) == p0).all(), b
        e.redo(); assert not (snap(e) == p0).all()
        e.undo(); assert (snap(e) == p0).all(), b


def test_normals_after_stroke():
    e = fresh(4)
    for b in ('DRAW', 'MOVE', 'CLAY'):
        stroke(e, b, strength=1.0, size=70)
        close(e.normals(), ref_normals(e), 5e-3)


def test_smooth_decreases_with_strength_zero():
    e = fresh(3); p = snap(e)
    stroke(e, 'SMOOTH', strength=0.0); assert (snap(e) == p).all()


def test_edges_dropped_by_export_come_back():
    e = fresh(3); stroke(e, 'CLAY'); top = snap(e); e.set_level(2); e.delete_higher()
    i = e.info; n = e.edge_count(); cv, ce = np.empty((2, i['corners']), np.int32); ev = np.empty((n, 2), np.int32); of = np.empty(i['faces'], np.int32)
    e.topology(cv, ce, ev, of); assert len(np.unique(ev, axis=0)) == n and (ev[:, 0] < ev[:, 1]).all()
    q = cv.reshape(-1, 4); assert (np.sort(ev[ce].reshape(-1, 4, 2), 2) == np.sort(np.stack([q, np.roll(q, -1, 1)], 2), 2)).all()
    assert (np.bincount(of) == 16).all()
    e.undo(); assert e.info['levels'] == 4; e.set_level(3); assert np.abs(snap(e) - top).max() < 2e-6
    e.set_level(0); e.set_level(3); assert np.abs(snap(e) - top).max() < 2e-6; e.free()


def open_patch(n):
    """Wavy sheet with a hole: rims, corners and strongly uneven quads."""
    x, y = np.meshgrid(np.linspace(-1, 1, n + 1), np.linspace(-1, 1, n + 1), indexing='ij'); co = np.stack([x, y, .2 * np.sin(4 * x) * np.cos(3 * y)], -1).reshape(-1, 3).astype(np.float32)
    f = [(i * (n + 1) + j, (i + 1) * (n + 1) + j, (i + 1) * (n + 1) + j + 1, i * (n + 1) + j + 1) for i in range(n) for j in range(n) if not (n // 3 < i < n // 2 and n // 3 < j < n // 2)]
    used = np.unique(np.array(f)); m = np.full(len(co), -1); m[used] = np.arange(len(used)); return co[used], [tuple(int(m[v]) for v in q) for q in f]


def mixed_patch(n):
    """The same sheet with some quads cut into triangles."""
    co, f = open_patch(n); return co, [t for k, q in enumerate(f) for t in ([q] if k % 5 else [(q[0], q[1], q[2]), (q[0], q[2], q[3])])]


def local_levels(mesh, levels, seed, ops=45):
    """The same random session twice: recalculating what changed, and recalculating everything."""
    whole = E.lib().ns_test_whole; two = [make(*mesh), make(*mesh)]
    def both(f):
        r = []
        for w, e in enumerate(two): whole(w); r.append(f(e))
        whole(0); return r
    def paint(e, b, pts, n, **k):  # stroke() would swallow the list of changed chunks
        e.stroke_begin(b, **k); [e.stroke_sample(*(np.array(pts[0]) + (np.array(pts[1]) - pts[0]) * q)) for q in np.linspace(0, 1, n)]; e.stroke_end()
    def drawn(e):  # what the graphics card would hold after uploading only the chunks reported as changed
        n = e.info['chunks']; k = e.chunk_sizes(); off = np.concatenate([[0], np.cumsum(k)]).astype(np.int64); a = np.empty((off[-1], 4), np.float32)
        e.fill_verts(np.arange(n, dtype=np.int32), off[:-1].copy(), a); return a, off
    both(lambda e: [e.divide() for _ in range(levels)]); both(view); rng = np.random.default_rng(seed); size = float(np.abs(two[0].positions()).max()); kept = {}
    def look(e):
        c = e.update_draw(e.info['chunks']); a, off = drawn(e); key = e.info['level'], e.info['levels']
        if key in kept:
            b = kept[key]; same = np.ones(len(off) - 1, bool); d = (a.view(np.uint32) != b.view(np.uint32)).any(1); ch = np.searchsorted(off, np.nonzero(d)[0], 'right') - 1
            miss = ~np.isin(ch, c)
            if miss.any(): r = np.nonzero(d)[0][miss]; raise AssertionError(f'changed chunks not reported after {done[-3:]}: {len(r)} vertices, position off by {np.abs(a[r, :3] - b[r, :3]).max():.1e}')
        kept[key] = a.copy()
    done = []
    def check():
        i, j = two[0].info, two[1].info; assert i['level'] == j['level'] and i['levels'] == j['levels']
        d = np.abs(two[0].positions() - two[1].positions()).max(); assert d < 2e-5 * size, d
        both(lambda e: e.update_draw(e.info['chunks'])); d = np.abs(two[0].normals() - two[1].normals()).max(1); assert np.percentile(d, 99.9) < .02, np.percentile(d, 99.9)
    def saved():  # the stored detail alone must give the same surface
        def off(e):
            b = np.empty(e.serialized_size(), np.uint8); e.serialize(b.ctypes.data); q = E.Engine.deserialize(b.ctypes.data, len(b)); d = np.abs(q.positions() - e.positions()).max(); q.free(); return d
        a, b = both(off); assert a < max(2 * b, 1e-6 * size), (a, b, done[-3:])
    for k in range(ops):
        a = int(rng.integers(0, 12)); x, y = rng.uniform(170, 430, 2); v = float(rng.uniform(.2, 1)); b = ('DRAW', 'CLAY', 'SMOOTH', 'MOVE', 'INFLATE', 'CREASE')[int(rng.integers(0, 6))]; L = two[0].info
        if a < 4: both(lambda e: paint(e, b, ((x, y), (x + 25, y + 15)), n=4, size=14 + 20 * v, strength=v))
        elif a < 8: l = int(rng.integers(0, L['levels'])); both(lambda e: e.set_level(l))
        elif a == 8: both(lambda e: e.undo())
        elif a == 9: both(lambda e: e.redo())
        elif a == 10:
            if L['layers'] < 2: both(lambda e: e.layer_add('x'))
            else: u = two[0].layers()[k % 2][0]; both(lambda e: e.layer_strength(u, v) if k % 3 else e.layer_record(u, k % 2 == 0))
        else: both(lambda e: paint(e, 'MASK', ((x, y), (x + 20, y)), n=3, size=20, strength=1))
        done.append((a, b)); assert two[0].info['undo'] == two[1].info['undo']; look(two[0]); check()
        if k % 5 == 4: saved()
    for l in (two[0].info['levels'] - 1, *range(two[0].info['levels'])): both(lambda e: e.set_level(l)); check(); saved()
    both(lambda e: e.free())


def test_local_levels_sphere(): local_levels(cube_sphere(8), 5, 1)
def test_local_levels_sphere_2(): local_levels(cube_sphere(8), 5, 2)
def test_local_levels_open(): local_levels(open_patch(20), 5, 3)
def test_local_levels_open_2(): local_levels(open_patch(20), 5, 4)
def test_local_levels_triangles(): local_levels(mixed_patch(20), 4, 5)
def test_local_levels_triangles_2(): local_levels(mixed_patch(20), 4, 6)


def test_morph_switch_and_slider_undo():
    e = fresh(5); p0 = snap(e); e.morph_store(); stroke(e, 'CLAY'); p1 = snap(e); n = e.info['undo']
    e.morph_switch(); assert (snap(e) == p0).all(); e.set_level(2); e.set_level(5); e.undo(); assert np.abs(snap(e) - p1).max() < 2e-6; e.redo(); assert np.abs(snap(e) - p0).max() < 2e-6; e.undo()
    p1 = snap(e)
    for t in (.3, .9, -.5, .5): e.morph_by(t, 5)
    assert e.info['undo'] == n + 1 and np.abs(snap(e) - (p0 + p1) / 2).max() < 1e-6; e.morph_by(1, 5); q = snap(e); e.undo(); assert (snap(e) == p1).all(); e.redo(); assert (snap(e) == q).all(); e.undo()
    e.set_level(3); e.set_level(5); assert np.abs(snap(e) - p1).max() < 2e-6; e.free()


def test_symmetry():
    first = None
    for b in ('DRAW', 'CLAY', 'MOVE', 'INFLATE', 'CREASE', 'SMOOTH', 'MASK'):
        for pts in (((350, 330), (420, 360)), ((300, 330), (310, 330)), ((280, 300), (330, 340))):
            e = fresh(2); p0 = snap(e)
            # Pair each vertex with its mirror through the undeformed sphere.
            a = np.arange(len(p0))
            if first is None:
                first = p0
                m = np.concatenate([((p0[i:i + 256, None] * [-1, 1, 1] - p0[None]) ** 2).sum(-1).argmin(1)
                                    for i in range(0, len(p0), 256)])
            assert (p0 == first).all()
            assert np.abs(p0[a] - p0[m] * [-1, 1, 1]).max() < 1e-5
            stroke(e, b, pts, sym_x=True, strength=.8)
            if b == 'MASK':
                mv = e.mask_values(); assert mv.max() > .3; close(mv[a], mv[m], 1e-3)
            else:
                p = snap(e); assert np.abs(p - p0).max() > 1e-4 or b in ('SMOOTH', 'MOVE')
                close(p[a], p[m] * [-1, 1, 1], 1e-4)


def test_mask_protects():
    e = fresh(3)
    e.stroke_begin('MASK', size=300, strength=1, falloff='SPHERE')
    for _ in range(20): e.stroke_sample(300, 300); e.stroke_sample(300, 340)
    e.stroke_end()
    m = e.mask_values().copy(); full = m == 1; assert full.any()
    p = snap(e); stroke(e, 'DRAW', strength=1)
    assert (snap(e)[full] == p[full]).all()
    e.undo(); e.mask('INVERT'); close(e.mask_values(), 1 - m, 1e-6)
    e.mask('CLEAR'); assert e.mask_values().max() == 0
    e.undo(); e.undo(); assert (e.mask_values() == m).all()
    e.undo(); assert e.mask_values().max() == 0


def test_mask_by_base_vertices():
    co, q = cube_sphere(6); perm = RNG.permutation(len(co)); inv = np.argsort(perm); e = make(co[perm], inv[q]); w = np.clip(co[perm][:, 0] * 2, 0, 1)
    assert e.set_mask_base(w) and not e.set_mask_base(w); close(e.mask_base(), w, 0); e.undo(); assert not e.has_mask(); e.redo(); close(e.mask_base(), w, 0)
    e.divide(); e.divide(); view(e); e.mask('CLEAR'); n = e.info['undo']; assert e.set_mask_base(w) and e.info['undo'] == n + 1; close(e.mask_base(), w, 0)
    m, x = e.mask_values().copy(), e.positions()[:, 0]; assert m[x > .75].min() > .9 and m[x < -.2].max() == 0
    e.set_level(0); close(e.mask_base(), w, 0); e.set_level(2); assert (e.mask_values() == m).all()
    e.mask('CLEAR'); e.hide_shape([(300, 0), (600, 0), (600, 600), (300, 600)]); e.set_mask_base(np.ones(len(co))); m = e.mask_values(); assert m[x > .1].min() == 1 and m[x < -.4].max() == 0, 'hidden parts keep theirs'
    e.set_mask_base(np.full(len(co), np.nan)); assert not e.mask_values().any()


def test_pressure():
    d = []
    for pr in (.25, 1):
        e = fresh(3); p = snap(e)
        e.stroke_begin('DRAW', size=40, strength=.8, pressure_strength=1.0)
        e.stroke_sample(300, 300, pr); e.stroke_end()
        d.append(np.abs(snap(e) - p).max())
    assert abs(d[0] / d[1] - .25) < .02, d
    n = []
    for pr in (.4, 1):
        e = fresh(4); p = snap(e)
        e.stroke_begin('DRAW', size=60, strength=.8, pressure_size=1.0)
        e.stroke_sample(300, 300, pr); e.stroke_end()
        n.append((np.abs(snap(e) - p).max(1) > 0).sum())
    assert abs(n[0] / n[1] - .16) < .05, n


def test_cancel():
    e = fresh(3); p = snap(e)
    e.stroke_begin('MOVE', size=80); e.stroke_sample(300, 300); e.stroke_sample(350, 350)
    assert not (snap(e) == p).all()
    e.stroke_end(cancel=True); assert (snap(e) == p).all() and e.info['undo'] == 3


def test_levels_roundtrip():
    e = fresh(4)
    for s in range(4): stroke(e, 'CLAY', ((200 + 40 * s, 250), (250 + 40 * s, 380)), strength=1)
    p = snap(e)
    for lo in (3, 0, 2):
        e.set_level(lo); e.set_level(4); close(snap(e), p)


def test_low_edit_keeps_detail():
    e = fresh(4)
    base = snap(e)
    stroke(e, 'DRAW', strength=1, size=20)
    bump = snap(e)
    e.set_level(1); view(e)
    e.stroke_begin('MOVE', size=400, strength=1, falloff='SPHERE')
    e.stroke_sample(300, 330); e.stroke_sample(300, 420); e.stroke_end()
    e.set_level(4)
    after = snap(e)
    moved = np.linalg.norm(after - bump, axis=1)
    assert moved.max() > .2
    # The bump still stands out: compare with the same low edit on a bump-free mesh.
    e2 = fresh(4); e2.set_level(1); view(e2)
    e2.stroke_begin('MOVE', size=400, strength=1, falloff='SPHERE')
    e2.stroke_sample(300, 330); e2.stroke_sample(300, 420); e2.stroke_end(); e2.set_level(4)
    h0 = np.linalg.norm(bump - base, axis=1); h1 = np.linalg.norm(after - snap(e2), axis=1)
    k = h0 > h0.max() * .7
    assert .6 < (h1[k] / h0[k]).mean() < 1.5, (h1[k] / h0[k]).mean()
    e.undo(); e.set_level(4); close(snap(e), bump, 5e-6)


def test_delete_higher_and_undo():
    e = fresh(3); stroke(e, 'DRAW', strength=1); p = snap(e)
    e.set_level(1); e.delete_higher(); assert e.info['levels'] == 2
    e.undo(); assert e.info['levels'] == 4 and e.info['level'] == 1; e.set_level(3); close(snap(e), p)
    e.redo(); assert e.info['levels'] == 2; e.undo()
    e.undo(); e.undo(); assert e.info['levels'] == 3
    e.redo(); e.redo(); e.set_level(3); close(snap(e), p)


def test_layers():
    e = fresh(3); p0 = snap(e)
    stroke(e, 'DRAW', ((200, 250), (260, 250)), strength=.5); pb = snap(e)
    a = e.layer_add('A'); stroke(e, 'CLAY', strength=1); pa = snap(e)
    assert np.abs(pa - pb).max() > .001
    b = e.layer_add('B'); stroke(e, 'INFLATE', ((300, 250), (300, 380)), strength=1); pab = snap(e)
    e.layer_record(b, False)
    e.layer_visible(b, False); close(snap(e), pa)
    e.layer_strength(a, .5); close(snap(e), (pa + pb) / 2)
    e.layer_strength(a, -1); close(snap(e), 2 * pb - pa, 4e-6)
    e.layer_strength(a, 0); close(snap(e), pb)
    e.layer_strength(a, 1); e.layer_visible(b, True); close(snap(e), pab)
    e.layer_move(a, 1); assert [l[0] for l in e.layers()] == [b, a]; close(snap(e), pab)
    e.layer_move(a, -1)
    e.layer_strength(b, .5); half = snap(e); e.layer_merge_down(b); close(snap(e), half)
    assert len(e.layers()) == 1
    e.layer_visible(a, False); close(snap(e), pb); e.undo()
    e.undo(); assert len(e.layers()) == 2; close(snap(e), half)
    e.layer_visible(a, False); e.layer_visible(b, False); close(snap(e), pb, 4e-6)
    e.layer_visible(a, True); e.layer_visible(b, True)
    e.layer_delete(a); e.undo(); close(snap(e), half, 4e-6)
    # Bake the bottom layer into the base, survive level changes, undo.
    e.layer_merge_down(a); close(snap(e), half, 4e-6)
    e.set_level(1); e.set_level(3); close(snap(e), half, 6e-6)
    e.undo(); close(snap(e), half, 6e-6)
    e.layer_visible(a, False); e.layer_visible(b, False); close(snap(e), pb, 8e-6)
    while e.undo(): pass
    assert e.info['levels'] == 1
    while e.redo(): pass
    close(snap(e), pb, 1e-5)


def test_layer_off_after_level_trip():
    e = fresh(3); p0 = snap(e)
    a = e.layer_add('A'); stroke(e, 'DRAW', strength=1, size=90); p1 = snap(e)
    e.set_level(0); e.set_level(3); close(snap(e), p1, 4e-6)
    e.layer_strength(a, 0); close(snap(e), p0, 2e-5)


def test_layer_multi_level():
    e = fresh(3); p0 = snap(e)
    a = e.layer_add('A'); stroke(e, 'DRAW', strength=1)
    e.set_level(1); view(e); stroke(e, 'MOVE', ((300, 300), (300, 380)), size=200, strength=1)
    e.set_level(3); on = snap(e)
    e.layer_visible(a, False); off = snap(e)
    assert np.abs(on - off).max() > .1
    e.layer_visible(a, True); close(snap(e), on, 6e-6)
    e.set_level(1); e.layer_visible(a, False); e.set_level(3); close(snap(e), off, 6e-6)


def test_serialize():
    e = fresh(3); stroke(e, 'CLAY', strength=1)
    a = e.layer_add('Läyer'); stroke(e, 'DRAW', strength=1); e.layer_strength(a, .7)
    stroke(e, 'MASK', strength=1); p, m = snap(e), e.mask_values().copy()
    for lvl in (3, 1):
        e.set_level(lvl)
        buf = np.empty(e.serialized_size(), np.uint8); e.serialize(buf)
        f = E.Engine.deserialize(buf, len(buf))
        assert f.info['level'] == lvl and f.layers()[0][1] == 'Läyer'
        close(snap(f), snap(e))
        f.set_level(3); close(snap(f), p, 4e-6); close(f.mask_values(), m, 0)
        f.layer_visible(a, False); e.set_level(3); e.layer_visible(a, False); close(snap(f), snap(e), 4e-6); e.undo()
        f.free()
    for cut in (0, 10, 100, len(buf) // 2, len(buf) - 1):
        try: E.Engine.deserialize(buf, cut); assert False
        except E.EngineError: pass
    bad = buf.copy(); bad[4] = 99
    try: E.Engine.deserialize(bad, len(bad)); assert False
    except E.EngineError: pass


def test_sync_outside_edit():
    e = fresh(3); p = snap(e).copy(); p[100:200] += .01
    assert e.sync_positions(p, 1e-6) == 100
    e.set_level(0); e.set_level(3); close(snap(e), p)


def test_undo_limit():
    e = fresh(4); lib = E.lib(); lib.ns_set_undo_limit(e.h, 1 << 20)
    for _ in range(12): stroke(e, 'DRAW', size=150)
    assert e.info['undo'] < 12 and e.info['undo_memory'] <= 3 << 20


def restore(e, n=60, **k):
    """Paint the morph brush over the front until it settles."""
    k = {'size': 300, 'strength': 1, 'falloff': 'SPHERE', **k}
    e.stroke_begin('MORPH', **k)
    for _ in range(n): e.stroke_sample(300, 300); e.stroke_sample(300, 380)
    e.stroke_end()


def fails(f, *a):
    try: f(*a)
    except E.EngineError: return True
    return False


def test_morph_brush():
    e = fresh(3); p0 = snap(e)
    assert fails(e.stroke_begin, 'MORPH') and not e.info['active']
    e.morph_store(); assert e.info['morph_level'] == 3
    stroke(e, 'DRAW', strength=1); p1 = snap(e); d1 = np.linalg.norm(p1 - p0, axis=1); hit = d1 > 1e-4
    stroke(e, 'MORPH', strength=.2); d = np.linalg.norm(snap(e) - p0, axis=1)
    assert (d <= d1 + 1e-7).all() and d[hit].mean() < d1[hit].mean() * .9
    e.undo(); assert (snap(e) == p1).all()
    restore(e); assert (snap(e) == p0).all(), 'not an exact restore'
    e.undo(); assert (snap(e) == p1).all(); e.redo(); assert (snap(e) == p0).all(); e.undo()
    # Alt pushes away along the same line, and leaves unchanged points alone.
    stroke(e, 'MORPH', strength=.5, invert=True); p2 = snap(e); d2 = np.linalg.norm(p2 - p0, axis=1)
    assert (d2 >= d1 - 1e-7).all() and d2.max() > d1.max() * 1.05 and (p2[p1.tolist() == p0.tolist()] == p1[p1.tolist() == p0.tolist()]).all()
    cosine = ((p2 - p0)[hit] * (p1 - p0)[hit]).sum(1) / d1[hit] / d2[hit]; assert cosine.min() > .999
    e.undo()
    e.mask('FILL'); restore(e); assert (snap(e) == p1).all(), 'mask ignored'
    e.mask('CLEAR'); restore(e, sym_x=True); assert (snap(e) == p0).all()


def test_morph_level_and_lifetime():
    e = fresh(3); e.set_level(2); view(e); e.morph_store(); e.set_level(3)
    assert fails(e.stroke_begin, 'MORPH') and fails(e.morph_switch) and fails(e.morph_by, .5) and fails(e.difference_mesh)
    e.set_level(2); p = snap(e); stroke(e, 'CLAY', strength=1); restore(e); assert (snap(e) == p).all()
    e.divide(); e.set_level(2); assert e.info['morph_level'] == 2
    e.set_level(1); e.delete_higher(); assert e.info['morph_level'] == -1
    e.undo(); assert e.info['morph_level'] == 2
    e.morph_delete(); assert e.info['morph_level'] == -1; e.undo(); assert e.info['morph_level'] == 2
    e.set_level(4); e.morph_store(); assert e.info['morph_level'] == 4; e.undo(); assert e.info['morph_level'] == 2


def test_morph_switch_and_slider():
    e = fresh(3); p0 = snap(e); e.morph_store(); stroke(e, 'DRAW', strength=1); p1 = snap(e); n = e.info['undo']
    e.morph_switch(); assert (snap(e) == p0).all()
    stroke(e, 'INFLATE', ((300, 200), (330, 200)), strength=1); q0 = snap(e)
    e.morph_switch(); assert (snap(e) == p1).all(); e.morph_switch(); assert (snap(e) == q0).all()
    for _ in range(4): e.undo()
    assert e.info['undo'] == n and (snap(e) == p1).all()
    e.morph_switch(); e.undo(); e.morph_switch(); assert (snap(e) == p0).all(); e.undo()
    for t in (.1, .9, .25): e.morph_by(t, 7)
    assert e.info['undo'] == n + 1; close(snap(e), p1 + (p0 - p1) * .25, 1e-6)
    e.morph_by(-1, 7); close(snap(e), 2 * p1 - p0, 1e-6)
    e.morph_by(1, 7); assert (snap(e) == p0).all(); e.morph_by(0, 7); assert (snap(e) == p1).all() and e.info['undo'] == n


def test_morph_with_layers():
    e = fresh(3); stroke(e, 'DRAW', strength=1); base = snap(e); e.morph_store()
    a = e.layer_add('A'); stroke(e, 'CLAY', strength=1, size=90); on = snap(e)
    restore(e); assert (snap(e) == base).all()
    e.layer_visible(a, False); close(snap(e), base, 4e-6); e.layer_visible(a, True); close(snap(e), base, 4e-6)
    for _ in range(3): e.undo()
    close(snap(e), on, 4e-6); e.layer_record(a, False)
    e.morph_switch(); e.layer_visible(a, False); assert np.abs(snap(e) - base).max() > 1e-3; e.undo(); e.undo(); close(snap(e), on, 4e-6)
    e.set_level(0); e.set_level(3); e.layer_visible(a, False); close(snap(e), base, 1e-5)


def test_difference_mesh():
    e = fresh(3); e.morph_store(); stroke(e, 'DRAW', strength=1); co, cv, n = e.difference_mesh()
    off = np.concatenate([[0], np.cumsum(n)]); d = {}
    vol = 0
    for i in range(len(n)):
        f = cv[off[i]:off[i + 1]]
        for a, b in zip(f, np.roll(f, -1)): d[a, b] = d.get((a, b), 0) + 1
        for k in range(1, len(f) - 1): vol += np.dot(co[f[0]], np.cross(co[f[k]], co[f[k + 1]])) / 6
    assert all(d.get((b, a), 0) == c for (a, b), c in d.items()), 'shell is open'
    assert vol > 1e-4 and np.isfinite(co).all()
    # A piece of an open sheet needs side walls.
    g = make(*grid(6)); g.divide(); g.morph_store(); p = g.positions(); p[:, 2] += .1
    co, cv, n = g.difference_mesh(); assert np.minimum(np.abs(co[:, 2]), np.abs(co[:, 2] - .1)).max() < 1e-6 and np.ptp(co[:, 2]) > .09
    off = np.concatenate([[0], np.cumsum(n)]); ed = np.concatenate([np.stack([cv[off[i]:off[i + 1]], np.roll(cv[off[i]:off[i + 1]], -1)], 1) for i in range(len(n))])
    u = {tuple(x) for x in ed.tolist()}; assert len(u) == len(ed) and all((b, a) in u for a, b in u)


def grid(n):
    co = np.array([[x / n * 2 - 1, y / n * 2 - 1, 0] for y in range(n + 1) for x in range(n + 1)], np.float32)
    f = [[y * (n + 1) + x, y * (n + 1) + x + 1, (y + 1) * (n + 1) + x + 1, (y + 1) * (n + 1) + x] for y in range(n) for x in range(n)]
    return co, np.array(f, np.int32)


def blender_co(e):
    a = np.empty((e.info['verts'], 3), np.float32); e.get_positions(a); return a


def test_divide_like_zbrush():
    co, f = cube_sphere(6); e = make(co, f); cage0 = blender_co(e); e.divide(); e.divide(); top = snap(e)
    pts = {tuple(x) for x in np.round(top, 5).tolist()}
    for l in (1, 0):  # lower levels lie on the smoothed surface
        e.set_level(l); assert all(tuple(x) in pts for x in np.round(snap(e), 5).tolist())
    assert np.abs(blender_co(e) - cage0).max() > .002
    e.cage(); close(blender_co(e), cage0, 5e-6); e.set_level(2); close(snap(e), top, 4e-6)
    e.set_level(0); e.undo(); e.set_level(2); close(snap(e), top, 4e-6)
    assert e.info['undo'] == 2; e.undo(); e.undo(); assert e.info['levels'] == 1; close(blender_co(e), cage0, 5e-7)
    e.redo(); e.redo(); e.set_level(2); close(snap(e), top, 4e-6)
    # Smoothing off: the shape stays faceted.
    g = make(co, f); g.divide(smooth=False); p = blender_co(g); g.set_level(0); assert (blender_co(g) == cage0).all()
    q = co[f]; want = np.concatenate([co, q.mean(1), (q + np.roll(q, -1, 1)).reshape(-1, 3) / 2])
    assert max(np.abs(want - x).max(1).min() for x in p) < 1e-6
    g.set_level(1); assert (blender_co(g) == p).all()


def test_low_edit_after_divide_is_smooth():
    """Reshaping a low level must not leave facets or ripples on the high one."""
    def bend(e):
        e.set_level(1); view(e); e.stroke_begin('MOVE', size=400, strength=1, falloff='SPHERE')
        e.stroke_sample(300, 330); e.stroke_sample(300, 430); e.stroke_end(); e.set_level(4)
        n = e.normals().copy(); ne = e.edge_count(); i = e.info
        cv, ce, ev, of = (np.empty(s, np.int32) for s in (i['corners'], i['corners'], 2 * ne, i['faces']))
        e.topology(cv, ce, ev, of); ev = ev.reshape(-1, 2); return np.degrees(np.arccos(np.clip((n[ev[:, 0]] * n[ev[:, 1]]).sum(1), -1, 1)))
    a = fresh(4); b = fresh(4); b.set_level(0); b.cage()
    x, y = bend(a), bend(b); assert np.percentile(x, 99) < np.percentile(y, 99) * 1.5 and x.max() < y.max() * 2, (np.percentile(x, 99), np.percentile(y, 99), x.max(), y.max())


def test_delete_lower():
    e = fresh(4); a = e.layer_add('A'); stroke(e, 'DRAW', strength=1)
    e.set_level(1); view(e); stroke(e, 'MOVE', ((300, 300), (300, 350)), size=150, strength=1)
    e.set_level(3); b = e.layer_add('B'); view(e); stroke(e, 'CLAY', ((200, 250), (260, 250)), strength=1); e.layer_strength(b, .5)
    e.morph_store(); m3 = snap(e); e.set_level(4); top = snap(e)
    e.layer_visible(a, False); off = snap(e); e.undo(); e.set_level(2); p2 = snap(e); sid = e.info['stack']
    e.delete_lower(); i = e.info; assert i['levels'] == 3 and i['level'] == 0 and i['morph_level'] == 1 and i['stack'] != sid
    close(snap(e), p2, 4e-6); close(blender_co(e), snap(e), 0); e.set_level(2); close(snap(e), top, 6e-6)
    e.layer_visible(a, False); close(snap(e), off, 2e-3); e.undo(); close(snap(e), top, 6e-6)
    e.set_level(1); restore(e); assert np.abs(snap(e)[:, 2] - m3[:, 2]).max() < .2
    e.divide(); stroke(e, 'DRAW', strength=.5)
    buf = np.empty(e.serialized_size(), np.uint8); p = snap(e); e.serialize(buf); f = E.Engine.deserialize(buf, len(buf)); close(snap(f), p, 4e-6)
    for _ in range(3): e.undo()
    assert e.info['stack'] != sid; e.undo(); assert e.info['stack'] == sid and e.info['levels'] == 5 and e.info['level'] == 2
    e.set_level(4); close(snap(e), top, 8e-6); e.redo(); assert e.info['levels'] == 3; e.undo(); e.set_level(4)
    close(snap(e), top, 8e-6); e.layer_visible(a, False); close(snap(e), off, 1e-5)
    while e.undo(): pass
    assert e.info['levels'] == 1


def shuffled(e, seed=0):
    """The current level as a new flat mesh with random vertex order, face order and first corners."""
    r = np.random.default_rng(seed); i = e.info; ne = e.edge_count()
    cv, ce, ev, of = (np.empty(s, np.int32) for s in (i['corners'], i['corners'], 2 * ne, i['faces']))
    e.topology(cv, ce, ev, of); m = r.permutation(i['verts']); co = np.empty_like(e.positions()); co[m] = e.positions()
    q = m[cv.reshape(-1, 4)]; q = np.stack([np.roll(x, r.integers(4)) for x in q])[r.permutation(len(q))]
    return co, q.astype(np.int32)


def test_reconstruct():
    ngon = (np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [2, .5, 0], [0, 2, 0], [1, 2, 0], [.5, 2.5, 0]], np.float32), [[0, 1, 2, 3], [1, 4, 2], [3, 2, 6, 7, 5]])
    for (co, f), n in ((cube_sphere(3), 3), (grid(3), 2), (ngon, 2)):
        src = make(co, f)
        for _ in range(n): src.divide()
        co1, q1 = shuffled(src); e = make(co1, q1); assert (blender_co(e) == co1).all()
        for k in range(n):
            e.reconstruct(); i = e.info; assert i['levels'] == k + 2 and i['level'] == k + 1
            v, c, g = e.reconstruct_map(); cv, off = e.base_topology(); assert (np.diff(off) >= 3).all()
            e.set_level(0); b = blender_co(e); e.set_level(k + 1); got = snap(e)
            if k == 0: close(b, co1[v], 0); assert (q1.ravel()[c] == v[cv]).all() and (q1[g] == v[cv[off[:-1]]][:, None]).any(1).all()
            assert sorted(np.round(got, 5).tolist()) == sorted(np.round(co1, 5).tolist())
        assert e.info['faces'] == len(q1); e.set_level(0); assert e.info['faces'] == len(f) and e.info['verts'] == len(co)
        assert fails(e.reconstruct) or len(f) != 9
        e.cage(); x = blender_co(e); assert max(np.abs(co - y).max(1).min() for y in x) < 1e-4, 'original cage not recovered'
        while e.undo(): pass
        assert e.info['levels'] == 1 and (blender_co(e) == co1).all()
        while e.redo(): pass
        assert e.info['levels'] == n + 1
    e = make(*cube_sphere(5)); assert fails(e.reconstruct) and e.info['levels'] == 1 and e.info['undo'] == 0
    e = make(*ngon); assert fails(e.reconstruct)


def test_reconstruct_keeps_layers_mask_morph():
    src = fresh(1); co, q = shuffled(src); e = make(co, q); e.divide(); view(e)
    a = e.layer_add('A'); stroke(e, 'DRAW', strength=1); e.morph_store(); stroke(e, 'CLAY', ((250, 250), (300, 260)), strength=1); stroke(e, 'MASK', strength=1)
    e.set_level(0); view(e); stroke(e, 'INFLATE', size=90, strength=1); e.set_level(1)
    key = lambda p, m: np.array(sorted(np.round(np.c_[p, m], 4).tolist()))
    p, m = snap(e), e.mask_values().copy(); e.layer_visible(a, False); off = snap(e); e.undo()
    e.reconstruct(); assert e.info['levels'] == 3 and e.info['level'] == 2 and e.info['morph_level'] == 2
    close(key(snap(e), e.mask_values()), key(p, m), 3e-4); p2 = snap(e)
    m = np.concatenate([((p2[i:i + 256, None] - p[None]) ** 2).sum(-1).argmin(1) for i in range(0, len(p2), 256)])
    # Detail hangs on other edges of the new base, so a layer over several levels differs slightly.
    e.layer_visible(a, False); d = np.linalg.norm(snap(e) - off[m], axis=1); size = np.linalg.norm(p - off, axis=1); assert d.max() < .1 * size.max() and d.mean() < .01 * size.mean(), (d.max(), d.mean(), size.max(), size.mean())
    e.undo(); close(snap(e), p2, 6e-6)
    stroke(e, 'DRAW', strength=.6); e.undo(); e.undo(); close(snap(e), p, 8e-6)


def test_format_1_files():
    e = fresh(2); stroke(e, 'CLAY'); p = snap(e); buf = np.empty(e.serialized_size(), np.uint8); e.serialize(buf)
    old = buf[:-4].copy(); old[4] = 1; old[8:16] = np.array([len(old)], np.uint64).view(np.uint8)
    f = E.Engine.deserialize(old, len(old)); close(snap(f), p); assert f.info['morph_level'] == -1
    e.morph_store(); stroke(e, 'DRAW'); buf = np.empty(e.serialized_size(), np.uint8); e.serialize(buf)
    f = E.Engine.deserialize(buf, len(buf)); view(f); assert f.info['morph_level'] == 2; restore(f); close(snap(f), p, 1e-6)


def test_random_soak():
    """Random operations; undoing everything returns to the start, redoing returns to the end."""
    for seed in range(16):
        r = np.random.default_rng(seed); e = fresh(2); start = snap(e); base_undo = e.info['undo']
        for _ in range(60):
            view(e); o = r.integers(0, 17); L = e.layers()
            if o < 5:
                b = r.choice(['DRAW', 'CLAY', 'MOVE', 'INFLATE', 'CREASE', 'SMOOTH', 'MASK'])
                stroke(e, b, r.uniform(200, 400, (2, 2)), n=4, strength=r.uniform(.1, .6), sym_x=bool(r.integers(2)))
            elif o == 5: e.set_level(int(r.integers(0, e.info['levels'])))
            elif o == 6 and e.info['levels'] < 5: e.divide()
            elif o == 7: e.layer_add('L')
            elif o == 8 and L: e.layer_strength(L[r.integers(len(L))][0], float(r.uniform(-1, 1)))
            elif o == 9 and L: e.layer_visible(L[r.integers(len(L))][0], bool(r.integers(2)))
            elif o == 10 and L: getattr(e, r.choice(['layer_delete', 'layer_merge_down']))(L[r.integers(len(L))][0])
            elif o == 11 and r.random() < .3: e.delete_higher()
            elif o == 12: e.morph_store() if r.random() < .8 else e.morph_delete()
            elif o == 13 and e.info['morph_level'] == e.info['level']:
                r.choice([e.morph_switch, lambda: e.morph_by(float(r.uniform(-.5, 1))), lambda: stroke(e, 'MORPH', r.uniform(200, 400, (2, 2)), n=4)])()
            elif o == 14 and r.random() < .3: e.cage()
            elif o == 15 and r.random() < .4: e.delete_lower()
            elif o == 16 and r.random() < .5:
                try: e.reconstruct()
                except E.EngineError: pass
            assert np.isfinite(e.positions()).all()
        e.set_level(e.info['levels'] - 1); end = snap(e); st = e.info['stack']
        while e.undo(): 
            if e.info['undo'] == base_undo: break
        e.set_level(e.info['levels'] - 1); close(snap(e), start, 2e-5)
        while e.redo(): pass
        e.set_level(e.info['levels'] - 1); assert e.info['stack'] == st; close(snap(e), end, 2e-5)


# ---------------------------------------------------------------- hiding and cutting

RECT = [(250.2, 210), (421, 210), (421, 380.5), (250.2, 380.5)]


def shown(e): return e.info['faces'] - e.info['hidden']


def volume(e, strict=True):
    """Volume of the current base mesh, after checking that it is closed. Not strict: parts may touch."""
    cv, off = e.base_topology(); P = np.empty((e.info['verts'], 3), np.float32); e.get_positions(P); P = P.astype(float); n = np.diff(off)
    nx = np.arange(len(cv)) + 1; nx[off[1:] - 1] = off[:-1]; a, b = cv, cv[nx]; assert n.min() > 2 and (a != b).all()
    k, r = a.astype(np.int64) * len(P) + b, b.astype(np.int64) * len(P) + a
    if strict: assert len(np.unique(k)) == len(k) and np.isin(r, k).all(), 'not closed'
    else: assert (np.unique(np.minimum(k, r), return_counts=True)[1] > 1).all(), 'not closed'
    s = off[:-1][np.repeat(np.arange(len(n)), n)]
    return (P[cv[s]] * np.cross(P[a], P[b])).sum() / 6


def single(level=3, n=8): e = fresh(level, n); e.delete_lower(); return e


def test_hide_shapes():
    e = fresh(3); n = e.info['faces']; assert e.hide_shape(RECT); k = shown(e); assert 0 < k < n and e.info['undo'] == 4
    p = e.positions(); hid, _ = e.hide_state(e.info['chunks']); assert hid
    assert e.hide_shape([(300, 250), (350, 250), (350, 300), (300, 300)], keep=False) and 0 < shown(e) < k; e.undo(); assert shown(e) == k
    assert e.hide_invert() and shown(e) == n - k; assert e.hide_shape(RECT) is None and shown(e) == n - k  # only hidden parts there
    assert e.show_all() and e.info['hidden'] == 0 and not e.show_all() and not e.hide_invert()
    assert e.hide_shape([(5, 5), (20, 5), (20, 20)]) is None and e.info['hidden'] == 0
    assert not e.hide_shape([(0, 0), (600, 0), (600, 600), (0, 600)], keep=False), 'never hides everything'
    # Symmetry: the mirrored half stays as well.
    r = [(400, 200), (560, 200), (560, 400), (400, 400)]; e.hide_shape(r); one = shown(e); e.show_all(); e.hide_shape(r, sym=True); assert shown(e) == 2 * one
    # A rectangle within one large face.
    c = make(*cube_sphere(1)); view(c); assert c.hide_shape([(290, 290), (310, 290), (310, 310), (290, 310)]) and 0 < shown(c) < 6


def test_hide_across_levels():
    e = fresh(4); e.set_level(2); e.hide_shape(RECT); k = shown(e)
    e.set_level(4); assert shown(e) == k * 16; e.set_level(0); assert shown(e) >= k / 16; e.set_level(3); assert shown(e) == k * 4
    e.set_level(4); e.show_all(); e.hide_shape(RECT); k = shown(e); e.set_level(1); assert shown(e) * 64 >= k; e.set_level(4); assert shown(e) == k
    e.divide(); assert shown(e) == 4 * k; e.set_level(3); e.delete_higher(); c = shown(e); assert 0 < c < e.info['faces']; e.set_level(2); d = shown(e)
    e.delete_lower(); assert shown(e) == d; e.set_level(1); assert shown(e) == c
    while e.undo(): assert 0 <= e.info['hidden'] < e.info['faces']
    # The same on a mesh with ngons below.
    co = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [2, .5, 0], [0, 2, 0], [1, 2, 0], [.5, 2.5, 0]], np.float32)
    g = make(co, [[0, 1, 2, 3], [1, 4, 2], [3, 2, 6, 7, 5]]); view(g); g.divide(); g.divide(); g.set_level(0)
    assert g.hide_shape([(320, 320), (400, 320), (400, 400), (320, 400)]) and shown(g) == 1; g.set_level(2); assert shown(g) == 16; g.set_level(1); assert shown(g) == 4


def test_hidden_parts_are_protected():
    e = fresh(3); view(e); e.hide_shape(RECT); hid = lambda: e.hide_state(e.info['chunks'])
    for b in ('DRAW', 'CLAY', 'SMOOTH', 'MOVE', 'INFLATE', 'CREASE', 'MASK'):
        p, m = snap(e), e.mask_values().copy(); stroke(e, b, ((300, 300), (430, 300)), strength=1, size=90); d = np.abs(snap(e) - p).max(1) + np.abs(e.mask_values() - m) > 0
        x = 300 + 200 * p[d]; assert d.any() and x[:, 0].min() > 225 and x[:, 0].max() < 445, b
    e.mask('CLEAR'); e.mask('FILL'); m = e.mask_values(); assert 0 < m.sum() < len(m)
    assert e.raycast(150, 300) is None and e.raycast(300, 300) is not None; back = e.raycast(300, 300)[2]; e.hide_invert(); far = e.raycast(300, 300); assert far is None and back > 0


def test_hide_click_uses_connected_parts():
    a, f = cube_sphere(6); b = a * .5 + np.float32([1.2, 0, 0]); a = a * .5 - np.float32([.3, 0, 0]); e = make(np.concatenate([a, b]), np.concatenate([f, f + len(a)]))
    e.divide(); e.divide(); view(e); n = e.info['faces']; x = (240, 300), (520, 300)
    assert e.hide_click(5, 5) is None and e.hide_click(*x[0]) and shown(e) == n // 2 and e.raycast(*x[0]) is not None and e.raycast(*x[1]) is None
    assert e.hide_click(*x[0]) and shown(e) == n // 2 and e.raycast(*x[0]) is None   # the last visible part: change places
    e.show_all(); one = fresh(2); assert not one.hide_click(300, 300)


def test_visible_triangles():
    e = fresh(4); e.hide_shape(RECT); s, st = e.hide_state(e.info['chunks']); full = e.chunk_tris()[1]
    k = sum(len(e.visible_tris(c)) if v == 1 else full[c] if v == 0 else 0 for c, v in enumerate(st)); assert k == 2 * shown(e) and (st == 1).any()
    vis, lod = e.visible(MVP, (0, 0, 1, 0), 30, 30, len(st)); assert (st[vis] < 2).all() and (lod[st[vis] == 1] == 0).all()


def test_cuts_are_closed_and_exact():
    c, s = np.cos(.7), np.sin(.7); turn = np.array([[c, 0, s, 0], [0, 1, 0, 0], [-s, 0, c, 0], [0, 0, 0, 1.]]); side = np.array([[0, 0, -1., 0], [0, 1, 0, 0], [1, 0, 0, 0], [0, 0, 0, 1]])
    persp = np.array([[2., 0, 0, 0], [0, 2., 0, 0], [0, 0, -1.02, 3.9], [0, 0, -1, 4]]); t = np.linspace(0, 2 * np.pi, 60, endpoint=False)
    shapes = dict(line=[(100, 320), (500, 350)], rect=RECT, beyond=[(-50, 310), (900, 310), (900, 900), (-50, 900)],
                  star=np.stack([330 + (90 + 37 * np.sin(5 * t)) * np.cos(t), 300 + (60 + 25 * np.sin(5 * t)) * np.sin(t)], 1),
                  eight=np.stack([300 + 100 * np.sin(t), 300 + 70 * np.sin(2 * t)], 1), knot=np.stack([300 + 150 * np.sin(3 * t + 1), 300 + 140 * np.sin(4 * t)], 1))
    e = single(2); whole = volume(e)
    for m in (MVP, MVP @ turn, persp, persp @ side):
        view(e, m)
        for name, p in shapes.items():
            for sym in (False, True):
                v = []
                for mode in ('KEEP', 'REMOVE', 'SLICE'): assert e.cut(p, mode, sym) == 1; v.append(volume(e)); e.undo()
                assert min(v) > .05 and abs(v[0] + v[1] - whole) < 3e-3 and abs(v[2] - whole) < 3e-3, (name, sym, v, whole)
                assert volume(e) == whole


def test_cut_follows_the_outline():
    e = single(3); assert e.cut(RECT, 'KEEP') == 1; p = snap(e) * 200 + 300; lo, hi = np.array(RECT).min(0), np.array(RECT).max(0)
    assert np.abs(p[:, :2].min(0) - lo).max() < .01 and np.abs(p[:, :2].max(0) - hi).max() < .01
    # The caps are dense enough to sculpt on: as many points per area as the sphere.
    cap = np.abs(p[:, 0] - hi[0]) < .01; i = e.info; assert cap.sum() > 150, cap.sum()
    e.undo(); assert e.cut([(5, 5), (30, 5), (30, 30)], 'REMOVE') == 0 and e.info['undo'] == 4
    for p, w in (([(5, 5), (30, 5), (30, 30)], 'KEEP'), ([(0, 0), (600, 0), (600, 600), (0, 600)], 'REMOVE')):
        k = volume(e); assert fails(e.cut, p, w) and volume(e) == k
    assert fails(e.cut, [(5, 5), (5, 5)]) and fails(e.cut, [(5, 5), (6, 5), (6, 6)])
    e.divide(); assert fails(e.cut, RECT); e.undo(); e.hide_shape(RECT); assert fails(e.cut, RECT)


def test_cut_twice_in_the_same_place():
    e = single(3); l = [(100, 320), (500, 350)]; e.cut(l, 'KEEP'); v = volume(e); r = e.cut(l, 'KEEP'); assert abs(volume(e) - v) < 1e-5
    e.cut([(330, 100), (330, 500)], 'KEEP'); volume(e); e.cut([(100, 320.001), (500, 350.001)], 'KEEP'); volume(e)


def test_cut_keeps_layers_mask_morph():
    e = single(3); a = e.layer_add('A'); stroke(e, 'DRAW', strength=1); on = snap(e); e.layer_record(a, False); stroke(e, 'MASK', ((200, 250), (420, 250)), strength=1)
    e.layer_visible(a, False); off = snap(e); e.morph_store(); e.layer_visible(a, True); line = [(100, 300), (500, 301)]; assert e.cut(line, 'KEEP') == 1
    p, m = snap(e), e.mask_values().copy(); old = {tuple(q): i for i, q in enumerate(on.tolist())}; e.layer_visible(a, False); q = snap(e)
    hit = [(i, old[tuple(x)]) for i, x in enumerate(p.tolist()) if tuple(x) in old]; assert len(hit) > len(on) / 3; i, j = np.array(hit).T; close(q[i], off[j], 2e-6)
    e.layer_visible(a, True); close(snap(e), p, 2e-6); assert e.info['morph_level'] == 0; e.layer_visible(a, False); e.morph_switch(); close(snap(e)[i], off[j], 2e-6)
    f = E.Engine.deserialize(*(lambda b: (e.serialize(b), (b, len(b)))[1])(np.empty(e.serialized_size(), np.uint8))); close(snap(f), snap(e)); volume(f)
    e.divide(); view(e); stroke(e, 'CLAY'); e.set_level(0)
    while e.info['levels'] > 1 or len(snap(e)) != len(on): assert e.undo()
    close(snap(e), on, 4e-6)


def test_delete_hidden():
    e = single(3); e.hide_shape(RECT); k = shown(e); assert e.delete_hidden(); assert e.info['faces'] == k and e.info['hidden'] == 0 and not e.delete_hidden()
    e.divide(); assert fails(e.delete_hidden); e.undo(); e.undo(); assert shown(e) == k and e.info['faces'] > k


def test_cut_maps():
    """Where new points and corners come from: their old values must blend to their new positions."""
    e = single(2); co, _ = np.empty((e.info['verts'], 3), np.float32), 0; e.get_positions(co); cv, off = e.base_topology(); view(e)
    for mode in ('KEEP', 'SLICE'):
        assert e.cut(RECT, mode, maps=True) == 1; new = np.empty((e.info['verts'], 3), np.float32); e.get_positions(new); nc, no = e.base_topology(); v, c, f = e.reconstruct_map()
        assert len(v) == len(new) and len(c) == len(nc) and len(f) == len(no) - 1 and f.min() >= 0
        for pick, src, kind, want in ((v, co, 0, new), (c, co[cv], 1, new[nc])):
            got = src[pick]; to, ids, w = e.cut_mix(kind); got[to] = sum(src[ids[:, k]] * np.where(ids[:, k] < 0, 0, w[:, k])[:, None] for k in range(3)); known = pick >= 0
            assert known.mean() > .2 and np.abs(got - want)[known].max() < 1e-5, kind
        e.undo()


def test_cut_difficult_meshes():
    """Sculpts that run through themselves, coarse cubes and open sheets, with random outlines."""
    co = np.array([[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], np.float32) * .8; cube = [[0, 1, 3, 2], [4, 6, 7, 5], [0, 4, 5, 1], [2, 3, 7, 6], [0, 2, 6, 4], [1, 5, 7, 3]]
    for seed in range(120):
        r = np.random.default_rng(seed); kind = seed % 3
        if kind == 0:
            e = fresh(2)
            for _ in range(5): stroke(e, 'MOVE', r.uniform(150, 450, (2, 2)), size=float(r.uniform(40, 140)), strength=1); stroke(e, 'INFLATE', r.uniform(200, 400, (2, 2)), size=60, strength=1)
            e.delete_lower()
        else: e = make(co, cube) if kind == 1 else make(*grid(20))
        a = r.uniform(0, 6) * (kind < 2); view(e, MVP @ np.array([[np.cos(a), 0, np.sin(a), 0], [0, 1, 0, 0], [-np.sin(a), 0, np.cos(a), 0], [0, 0, 0, 1.]]))
        x, y = r.uniform(180, 420, 2); w, h = r.uniform(20, 200, 2); p = ([(x, y), (x + w, y + h)], [(x, y), (x + w, y), (x + w, y + h), (x, y + h)], r.uniform(150, 450, (9, 2)))[r.integers(3)]
        try: done = e.cut(p, ('KEEP', 'REMOVE', 'SLICE')[r.integers(3)], bool(r.integers(2)))
        except E.EngineError as x: assert 'whole mesh' in str(x), x; continue
        if kind < 2: volume(e, strict=False)
        assert np.isfinite(e.positions()).all(); e.divide(); assert np.isfinite(e.positions()).all()


def test_raycast_against_all_triangles():
    """The quick ray test must find what testing every triangle finds."""
    rng = np.random.default_rng(5); proj = np.array([[1.2, 0, 0, 0], [0, 1.2, 0, 0], [0, 0, -1.02, 1.9], [0, 0, -1, 2.2]])
    far = MVP.copy(); far[0, 3] = 40; moved = np.array([40 * 1.5, 0, 0])
    for m, shift in ((MVP, 0), (proj, 0), (far, moved)):
        e = fresh(3); p0 = snap(e); e.sync_positions((p0 * (1 + .15 * np.sin(7 * p0[:, [1, 2, 0]])) - shift).astype(np.float32), 0); e.refresh(); e.set_view(m, 600, 600)
        q = quads(e); P = e.positions().astype(float); T = P[np.concatenate([q[:, :3], q[:, [0, 2, 3]]])]; inv = np.linalg.inv(m); hits = 0
        for x, y in rng.uniform(60, 540, (60, 2)):
            a, b = (inv @ [x / 300 - 1, y / 300 - 1, z, 1] for z in (-1, .99)); o = a[:3] / a[3]; d = b[:3] / b[3] - o; d /= np.linalg.norm(d)
            e1, e2, s = T[:, 1] - T[:, 0], T[:, 2] - T[:, 0], o - T[:, 0]; p = np.cross(d, e2); det = (e1 * p).sum(1); det[det == 0] = np.nan
            u = (s * p).sum(1) / det; w = np.cross(s, e1); v = (w @ d) / det; t = (e2 * w).sum(1) / det; ok = (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 0); h = e.raycast(x, y)
            if not ok.any(): continue  # rays along the very edge may differ
            hits += 1; assert h is not None and np.linalg.norm(h[:3] - (o + d * t[ok].min())) < 2e-3 * max(1, np.abs(o).max() * .05), (x, y, h, o + d * t[ok].min())
        assert hits > 20, hits


# ---------------------------------------------------------------- 0.6: brushes, alpha, mask tools, polygroups

def test_flatten_and_trim():
    e = fresh(4); e.positions()[:] *= 1 + .02 * np.sin(e.positions()[:, :1] * 40); e.refresh(); p0 = snap(e)
    near = np.hypot(p0[:, 0], p0[:, 1]) < .1; near &= p0[:, 2] > 0
    def bumps(p): q = p[near]; a = np.c_[q[:, :2], np.ones(len(q))]; return np.std(q[:, 2] - a @ np.linalg.lstsq(a, q[:, 2], rcond=None)[0])
    for b in ('FLATTEN', 'TRIM'):
        stroke(e, b, ((290, 300), (310, 300)), 12, size=80, strength=1); p = snap(e); assert bumps(p) < bumps(p0) * .6, (b, bumps(p), bumps(p0))
        if b == 'TRIM': assert ((p - p0) * p0).sum(1).max() < 1e-3, 'trim must not raise the surface'
        e.undo(); assert (snap(e) == p0).all()


def test_pinch_gathers():
    e = fresh(4); p0 = snap(e); d = lambda p, on: np.abs(p[on][:, 1]).mean(); on = (np.abs(p0[:, 1]) < .08) & (np.abs(p0[:, 0]) < .1) & (p0[:, 2] > 0)
    line = ((240, 300), (360, 300)); stroke(e, 'PINCH', line, 30, strength=1); assert d(snap(e), on) < d(p0, on) * .9; e.undo()
    stroke(e, 'PINCH', line, 30, strength=1, invert=True); assert d(snap(e), on) > d(p0, on) * 1.02


def test_layer_brush_has_one_height():
    e = fresh(4); p0 = snap(e); h = lambda: np.linalg.norm(snap(e) - p0, axis=1).max()
    stroke(e, 'LAYER', ((260, 300), (340, 300)), 10, strength=1); once = h()
    e.undo(); e.stroke_begin('LAYER', size=40, strength=1)
    for i in range(80): e.stroke_sample(300 + 40 * np.sin(i), 300)
    e.stroke_end(); assert once * .8 < h() < once * 1.4, (once, h())


def test_snake_hook_follows():
    for sym in (False, True):
        e = fresh(4); p0 = snap(e); stroke(e, 'HOOK', ((400, 400), (560, 560)), 20, size=50, strength=1, sym_x=sym); p = snap(e)
        assert np.isfinite(p).all() and p[:, 0].max() > p0[:, 0].max() + .1, p[:, 0].max()
        m = np.abs(p - p0).max(1) > 0; assert (p0[m][:, 0] < -.1).any() == sym
        if sym: assert abs(p[:, 0].max() + p[:, 0].min()) < 1e-3
        close(e.normals(), ref_normals(e), 5e-2); e.undo(); assert (snap(e) == p0).all()


def test_alpha_angle():
    """An alpha that is on in its right half only: turned by a quarter it works in the upper half."""
    a = np.zeros((64, 64), np.float32); a[:, 32:] = 1
    for angle, axis, sign in ((0, 0, 1), (np.pi / 2, 1, 1), (np.pi, 0, -1), (3 * np.pi / 2, 1, -1)):
        e = fresh(4); p0 = snap(e); e.set_alpha(a); e.turn_alpha(angle); stroke(e, 'DRAW', ((300, 300), (300, 300)), 1, size=100, strength=1)
        m = p0[np.abs(snap(e) - p0).max(1) > 1e-6]; up = m[:, axis] * sign; assert len(m) and up.min() > -.05 and up.max() > .1, (angle, up.min(), up.max())


def test_alpha():
    e = fresh(4); p0 = snap(e); a = np.zeros((32, 32), np.float32); a[16:, 16:] = 1  # upper right quarter only
    e.set_alpha(a); stroke(e, 'DRAW', ((300, 300), (300, 300)), 1, size=100, strength=1); m = np.abs(snap(e) - p0).max(1) > 1e-6
    assert m.any() and p0[m][:, 0].min() > -.03 and p0[m][:, 1].min() > -.03; e.undo()
    stroke(e, 'DRAW', ((400, 300), (400, 300)), 1, size=60, strength=1, sym_x=True); m = np.abs(snap(e) - p0).max(1) > 1e-6; x = np.sort(p0[m][:, 0]); assert abs(x[0] + x[-1]) < 1e-3; e.undo()
    stroke(e, 'SMOOTH', strength=1); e.undo(); e.set_alpha(None); stroke(e, 'DRAW', ((300, 300), (300, 300)), 1, size=100); assert p0[np.abs(snap(e) - p0).max(1) > 0][:, 0].min() < -.1


def test_mask_shape():
    e = fresh(3); p = snap(e); box = lambda x0, y0, x1, y1: [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    assert e.mask_shape(box(310, 250, 420, 350)); m = e.mask_values().copy(); on = m == 1
    s = p * 200 + 300; want = (s[:, 0] > 310) & (s[:, 0] < 420) & (s[:, 1] > 250) & (s[:, 1] < 350); assert (on == want).mean() > .999 and set(np.unique(m)) == {0, 1}
    assert e.mask_shape(box(310, 250, 420, 350)) is False and e.mask_shape(box(1, 1, 20, 20)) is None and e.info['undo'] == 4
    assert e.mask_shape(box(350, 200, 500, 400), False); assert e.mask_values().sum() < m.sum(); e.undo(); assert (e.mask_values() == m).all(); e.undo(); assert not e.has_mask()
    e.mask_shape(box(350, 250, 420, 350), True, True); m = e.mask_values(); assert m[p[:, 0] < 0].sum() == m[p[:, 0] > 0].sum() > 0
    e.mask('CLEAR'); e.hide_shape([(300, 0), (600, 0), (600, 600), (300, 600)], True); e.mask_shape(box(200, 200, 400, 400)); assert e.mask_values()[p[:, 0] < -.1].max() == 0, 'hidden parts stay free'


def test_mask_filters():
    e = fresh(4); e.mask_shape([(260, 260), (340, 260), (340, 340), (260, 340)]); m = e.mask_values().copy()
    def after(op): e.mask(op); r = e.mask_values().copy(); e.undo(); assert (e.mask_values() == m).all(), op; return r
    g, s, b = after('GROW'), after('SHRINK'), after('BLUR'); assert (g >= m).all() and g.sum() > m.sum() and (s <= m).all() and s.sum() < m.sum()
    assert ((b > 0) & (b < 1)).any() and b.min() >= 0 and b.max() <= 1; n = e.info['undo']; e.mask('SHARPEN'); assert e.info['undo'] == n, 'nothing to sharpen'
    e.mask('BLUR'); soft = ((e.mask_values() > .05) & (e.mask_values() < .95)).sum(); e.mask('SHARPEN'); assert ((e.mask_values() > .05) & (e.mask_values() < .95)).sum() < soft
    # Growing by one ring, against a plain calculation.
    e = fresh(1); q = quads(e); v = q[5][0]; e.mask_values()[v] = 1; e.mask('GROW'); want = {int(v)}
    for f in q:
        for j in range(4):
            if f[j] == v: want |= {int(f[j - 1]), int(f[(j + 1) % 4])}
    assert set(np.nonzero(e.mask_values())[0].tolist()) == want


def quads(e):
    i = e.info; a = [np.empty(n, np.int32) for n in (i['corners'], i['corners'], 2 * e.edge_count(), i['faces'])]
    e.topology(*a); return a[0].reshape(-1, 4)


HALF = [(300, 0), (600, 0), (600, 600), (300, 600)]
def centers(e): q = quads(e); return snap(e)[q].mean(1)


def test_polygroups():
    e = fresh(3); assert e.groups() is None and not e.info['grouped'] and not e.group_clear()
    e.mask_shape(HALF); n = e.info['undo']; assert e.group_new(); assert e.info['undo'] == n + 1 and not e.has_mask(), 'grouping clears the mask in the same step'
    g = e.groups(); x = centers(e)[:, 0]; assert (g[x > .05] == 2).all() and (g[x < -.05] == 1).all()
    e.undo(); assert e.groups() is None and e.has_mask(); e.redo(); assert (e.groups() == g).all() and not e.has_mask()
    assert e.hide_click(400, 300); assert e.info['hidden'] == (g == 1).sum()  # isolates the group
    e.show_all(); e.hide_click(200, 300); assert e.info['hidden'] == (g == 2).sum(); assert e.group_new(); assert set(np.unique(e.groups())) == {2, 3}; e.show_all()
    # Levels: finer ones inherit, coarser ones follow, and grouping on a low level keeps the rest.
    g = e.groups().copy(); e.divide(); assert (e.groups() == np.repeat(g, 4)).all(); e.set_level(1); c = e.groups().copy(); assert len(c) == e.info['faces'] and (c == g.reshape(-1, 16)[:, 0]).all()
    e.mask_shape([(0, 300), (600, 300), (600, 600), (0, 600)]); e.group_new(); low = e.groups().copy(); assert set(np.unique(low)) == {2, 3, 4}; e.set_level(4); assert (e.groups().reshape(-1, 64) == low[:, None]).mean() > .99
    top = e.groups().copy(); e.set_level(2); e.delete_higher(); assert (e.groups() == top.reshape(-1, 16)[:, 0]).all(); e.undo(); e.set_level(4); assert (e.groups() == top).all()
    b = np.empty(e.serialized_size(), np.uint8); e.serialize(b); f = E.Engine.deserialize(b, len(b)); assert (f.groups() == top).all() and f.info['grouped']
    e.set_level(2); g2 = e.groups().copy(); e.delete_lower(); assert (e.groups() == g2).all(); e.set_level(2); assert (e.groups() == top).all()
    e.undo(); e.set_level(4); assert (e.groups() == top).all(); e.group_clear(); assert e.groups() is None; e.undo(); assert (e.groups() == top).all()


def boxy(n, power=None, at=(0, 0, 0)):
    """A cube of n x n faces per side, or with a power one with round edges."""
    co, q = cube_sphere(n); a = np.abs(co.astype(float)); r = a.max(1) if power is None else (a ** power).sum(1) ** (1 / power)
    return (co / r[:, None] + at).astype(np.float32), q


def test_polygroups_by_normals():
    side = lambda c: np.abs(c).argmax(1) * 2 + (c[np.arange(len(c)), np.abs(c).argmax(1)] < 0)
    def sets(e): o = np.empty(e.info['faces'], np.int32); assert e.get_face_sets(o); return o  # in the order of centers_any
    def same(g, s): return len(set(zip(g.tolist(), s.tolist()))) == len(set(g.tolist())) == len(set(s.tolist()))
    for n in (1, 12):  # the sides of a cube, in one undo step
        e = make(*boxy(n)); view(e); u = e.info['undo']; assert e.group_normals(45); g = e.groups().copy(); assert same(sets(e), side(centers_any(e))) and e.info['undo'] == u + 1
        e.undo(); assert e.groups() is None; e.redo(); assert (e.groups() == g).all()
    # Round edges of a dense mesh, where neighbours hardly differ, are divided in the middle. The same on every density.
    for n in (24, 80):
        e = make(*boxy(n, 10)); view(e); assert e.group_normals(50); g = sets(e); c = centers_any(e); a = np.sort(np.abs(c), 1); mid = a[:, 2] - a[:, 1] > .06; assert len(np.unique(g)) == 6 and same(g[mid], side(c)[mid]), n
    # Every face is within the angle of its group, about, and smaller angles make more groups.
    e = fresh(4); last = 0
    for angle in (80, 45, 20):
        assert e.group_normals(angle); g = e.groups(); c = centers(e); c /= np.linalg.norm(c, axis=1)[:, None]; ids = np.unique(g); assert len(ids) > last; last = len(ids)
        for i in ids: m = c[g == i].mean(0); assert np.degrees(np.arccos((c[g == i] @ (m / np.linalg.norm(m))).min())) < angle * 1.25 + 4, (angle, i)
    # Parts that do not touch have their own, also when they face the same way.
    p, q = boxy(6); two = np.concatenate([p, p + np.float32([4, 0, 0])]), np.concatenate([q, q + len(p)]); e = make(*two); assert e.group_normals(45); assert len(np.unique(e.groups())) == 12
    # Hidden faces keep theirs.
    e = make(*boxy(12)); view(e); e.mask_shape(HALF); e.group_new(); g = e.groups().copy(); e.hide_shape(HALF, keep=True); h = e.info['hidden']; assert 0 < h < len(g)
    assert e.group_normals(45); k = e.groups(); assert (k > 2).sum() == len(g) - h and (k[k <= 2] == g[k <= 2]).all()
    # Noise makes no specks. On a low level the finer ones follow.
    p, q = boxy(80); p = p + RNG.normal(0, .004, p.shape).astype(np.float32); e = make(p, q); assert e.group_normals(45); n = np.bincount(e.groups()); assert n[n > 0].min() >= len(q) // 10000 and np.sort(n)[-6:].min() > len(q) / 6 * .9
    e = make(*boxy(4)); e.divide(); e.divide(); e.set_level(0); assert e.group_normals(45); g = e.groups().copy(); e.set_level(2); assert (e.groups() == np.repeat(g, 16)).all()
    # Triangles, an open sheet, a face without area, and an edge with three faces.
    co = np.array([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1), (0, 0, 0)], np.float32); e = make(co, [(0, 1, 2), (0, 2, 3), (0, 3, 4, 5), (0, 5, 6)]); assert e.group_normals(45)
    g = e.groups(); assert len(np.unique(g)) in (2, 3)
    co = np.array([(0, 0, 0), (0, 1, 0), (1, 0, 0), (-1, 0, 0), (0, 0, 1)], np.float32); e = make(co, [(0, 2, 1), (0, 1, 3), (0, 1, 4)]); assert e.group_normals(45) and len(np.unique(e.groups())) == 2


def test_polygroups_grow():
    e = fresh(4); assert e.group_grow(400, 300) is False, 'no groups'; e.mask_shape(HALF); e.group_new(); g = e.groups().copy(); n = e.info['undo']; assert e.group_grow(1, 1) is None and e.info['undo'] == n
    assert e.group_grow(400, 300); a = e.groups().copy(); assert (a[g == 2] == 2).all() and 0 < ((a == 2) & (g == 1)).sum() < (g == 2).sum() / 2 and e.info['undo'] == n + 1
    assert e.group_grow(400, 300, False); b = e.groups().copy(); assert (b == 2).sum() < (a == 2).sum() and set(np.unique(b)) == {1, 2}; e.undo(); assert (e.groups() == a).all(); e.undo(); assert (e.groups() == g).all()
    e.group_grow(200, 300); assert (e.groups() == 1).sum() > (g == 1).sum(), 'the faces in no group grow too'; e.undo(); e.set_level(2); assert e.group_grow(400, 300); e.set_level(4); assert (e.groups() == 2).sum() > (g == 2).sum()


def test_face_set_brush():
    """A new group per stroke, inverted the one under the pointer, with the rule of Blender's brush. One undo step each."""
    def paint(e, *pts, **k):
        e.stroke_begin('FACE_SET', **{'size': 60, 'strength': 1.0, **k})
        for x, y in pts: e.stroke_sample(x, y)
        return e.stroke_end()
    e = fresh(4); p = snap(e); n = e.info['undo']; assert paint(e, (400, 300)); g = e.groups().copy(); assert set(np.unique(g)) == {1, 2} and e.info['undo'] == n + 1; close(snap(e), p, 0)
    e.undo(); assert e.groups() is None and e.info['undo'] == n; e.redo(); assert (e.groups() == g).all()
    assert paint(e, (420, 300), (460, 300)); h = e.groups().copy(); assert set(np.unique(h)) == {1, 2, 3} and (h[h != 3] == g[h != 3]).all()
    assert paint(e, (460, 300), (400, 300), invert=True); i = e.groups().copy(); assert (i == 3).sum() > (h == 3).sum() and i.max() == 3
    for want in (h, g): e.undo(); assert (e.groups() == want).all()
    e.undo(); assert e.groups() is None
    for want in (g, h, i): e.redo(); assert (e.groups() == want).all()
    e.stroke_begin('FACE_SET', size=60, strength=1.0); e.stroke_sample(300, 300); e.stroke_end(True); assert (e.groups() == i).all(), 'cancelled'
    e.group_clear(); u = e.info['undo']; e.stroke_begin('FACE_SET', size=60, strength=1.0); e.stroke_sample(300, 300); e.stroke_end(True); assert e.groups() is None and e.info['undo'] == u
    assert not paint(e, (400, 300), strength=.2) and e.groups() is None and e.info['undo'] == u, 'too weak, as in Blender'
    count = lambda e: 0 if e.groups() is None else int((e.groups() > 1).sum())
    r = []
    for m, s in ((0, 1), (.5, 1), (.9, 1), (0, .5)):  # measured in Blender 5.2: 0.864, 0.802, 0.48 and 0.704 of the radius
        f = fresh(5); f.mask_values()[:] = m; paint(f, (300, 300), size=100, strength=s); r.append(count(f) ** .5)
    close(np.array(r[1:]) / r[0], np.array([.802, .48, .704]) / .864, .03)
    # Mirrored, hidden and on every level.
    f = fresh(4); paint(f, (400, 300), sym_x=True); c = centers(f)[:, 0]; k = f.groups() == 2; assert (k & (c > .1)).sum() == (k & (c < -.1)).sum() > 0
    f = fresh(4); f.hide_shape([(0, 0), (300, 0), (300, 600), (0, 600)], keep=False); paint(f, (310, 300)); a = f.groups().copy(); f.show_all(); assert (centers(f)[a == 2, 0] > -.05).all()
    f = fresh(4); paint(f, (300, 300)); top = f.groups().copy(); f.set_level(2); low = f.groups().copy(); paint(f, (400, 300)); now = f.groups().copy(); assert (now == 3).any()
    f.set_level(4); fine = f.groups().copy(); assert (fine.reshape(-1, 16)[now == 3] == 3).all() and (fine.reshape(-1, 16)[now != 3] == top.reshape(-1, 16)[now != 3]).all()
    f.undo(); assert (f.groups() == top).all(); f.set_level(2); assert (f.groups() == low).all(); f.redo(); f.set_level(4); assert (f.groups() == fine).all()
    f = fresh(3); f.set_level(1); paint(f, (300, 300)); f.set_level(3); coarse = f.groups().copy(); paint(f, (400, 300), size=20); assert set(np.unique(f.groups())) == {1, 2, 3}; f.undo(); assert (f.groups() == coarse).all()
    f = single(3); x = np.ones(f.info['faces'], np.int32); x[0] = 65535; f.sync_face_sets(x); paint(f, (300, 300)); assert set(np.unique(f.groups())) - {65535} == {1, 2}, 'the highest number is taken'
    # Mixed with everything else that has its own undo.
    e = fresh(3); states = [None]; rng = np.random.default_rng(3)
    see = lambda: (e.info['level'], None if e.groups() is None else e.groups().copy())
    states = [see()]; act = [lambda: paint(e, tuple(rng.uniform(150, 450, 2)), tuple(rng.uniform(150, 450, 2))), lambda: e.group_parts(), lambda: e.group_clear(), lambda: (e.mask_shape(HALF), e.group_new()), lambda: e.divide() if e.info['levels'] < 5 else None, lambda: e.delete_higher() if e.info['level'] < e.info['levels'] - 1 else None, lambda: e.set_level(int(rng.integers(1, e.info['levels']))), lambda: stroke(e, 'DRAW')]
    marks = {e.info['state']: see()}
    for _ in range(60): act[rng.integers(len(act))](); marks[e.info['state']] = see()
    for go in (e.undo, e.redo, e.undo):
        while go():
            m = marks.get(e.info['state'])
            if m and m[0] == e.info['level']: assert (m[1] is None) == (e.groups() is None) and (m[1] is None or (m[1] == e.groups()).all())


def test_polygroups_reconstruct():
    e = single(3); e.mask_shape(HALF); e.group_new(); g = e.groups().copy(); e.reconstruct()
    assert e.info['levels'] == 2; y = centers(e)[:, 0]; h = e.groups(); assert (h == 2).sum() == (g == 2).sum() and (h[y > .05] == 2).all() and (h[y < -.05] == 1).all(); e.undo(); assert (e.groups() == g).all()


def test_polygroups_cut():
    e = single(3); e.mask_shape(HALF); e.group_new(); assert e.cut([(0, 300), (600, 306)], 'KEEP'); c = centers_any(e); g = e.groups(); up = c[:, 1] > .05  # the cap has one group
    assert (g[up & (c[:, 0] > .05)] == 2).all() and (g[up & (c[:, 0] < -.05)] == 1).all()
    e.undo(); assert len(e.groups()) == e.info['faces']; assert e.cut([(0, 300), (600, 306)], 'SLICE'); g = e.groups(); c = centers_any(e); assert set(np.unique(g)) == {1, 2, 3, 4}
    up = c[:, 1] > .05; down = c[:, 1] < -.05; assert not set(np.unique(g[up])) & set(np.unique(g[down]))
    e.group_parts(); assert set(np.unique(e.groups())) == {1, 2}; view(e); assert e.hide_click(300, 400) and 0 < e.info['hidden'] < e.info['faces']


def centers_any(e):
    cv, off = e.base_topology(); o = np.empty((e.info['verts'], 3), np.float32); e.get_positions(o); return np.add.reduceat(o[cv], off[:-1]) / np.diff(off)[:, None]


def solid(e):
    """Checks a remeshed level: quads, closed, manifold, one way round. Returns quads, positions, volume."""
    cv, off = e.base_topology(); assert (np.diff(off) == 4).all(); q = cv.reshape(-1, 4); n = e.info['verts']; assert (np.bincount(cv, minlength=n) > 2).all()
    a, b = q.ravel().astype(np.int64), np.roll(q, -1, 1).ravel(); assert (a != b).all() and (q[:, 0] != q[:, 2]).all() and (q[:, 1] != q[:, 3]).all()
    d = a * n + b; assert len(np.unique(d)) == len(d); assert (np.sort(d) == np.sort(b.astype(np.int64) * n + a)).all()
    p = e.positions().astype(float).copy(); assert np.isfinite(p).all()
    t = p[q]; v = ((t[:, 0] * np.cross(t[:, 1], t[:, 2])).sum() + (t[:, 0] * np.cross(t[:, 2], t[:, 3])).sum()) / 6
    return q, p, v


def parts(q, n):
    r = np.arange(n)
    while True:
        m = r[q].min(1); x = r.copy(); np.minimum.at(x, q.ravel(), np.repeat(m, 4))
        if (x == r).all(): return len(np.unique(r))
        r = x


CUBE = np.array([[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], np.float32), [[0, 1, 3, 2], [4, 6, 7, 5], [0, 4, 5, 1], [2, 3, 7, 6], [0, 2, 6, 4], [1, 5, 7, 3]]


def test_face_sets():
    """Exchange with Blender: numbers in its face order, 1 for the rest."""
    for e, level in ((single(3), 0), (fresh(3), 3)):
        n = e.info['faces']; out = np.full(n, 7, np.int32); assert not e.get_face_sets(out) and (out == 7).all()
        x = np.random.default_rng(1).integers(1, 9, n).astype(np.int32); k = (x != 1).sum(); u = e.info['undo']
        assert e.sync_face_sets(x, apply=False) == k and not e.info['grouped']; assert e.sync_face_sets(x) == k and e.info['undo'] == u
        assert e.get_face_sets(out) and (out == x).all() and e.sync_face_sets(x) == 0 and e.sync_face_sets(None, apply=False) == k
        if level:  # changes on a low level leave the rest of the finer one alone
            e.set_level(1); y = np.empty(e.info['faces'], np.int32); e.get_face_sets(y); assert e.sync_face_sets(y) == 0; y[0] = 50; assert e.sync_face_sets(y) == 1
            e.set_level(3); z = np.empty(n, np.int32); e.get_face_sets(z); assert (z[:16] == 50).all() and (z[16:] == x[16:]).all(); e.sync_face_sets(x)
        x[:5] = 0, -3, 1, 2, 70000; e.sync_face_sets(x); e.get_face_sets(out); assert out[0] == out[2] == 1 and out.max() < 10, 'large numbers are replaced'
        old = np.abs(x); old[0] = 1; assert len(np.unique(old)) == len(np.unique(out)) == len(np.unique(old * 1000 + out)); assert e.sync_face_sets(x) == 0, 'the same way every time'
        e.sync_face_sets(None); assert e.groups() is None
    # Blender's order differs from the engine's on the base mesh: follow a face by its position.
    e = single(3); cv, off = e.base_topology(); p = np.empty((e.info['verts'], 3), np.float32); e.get_positions(p); right = p[cv].reshape(-1, 4, 3).mean(1)[:, 0] > 0
    e.sync_face_sets(np.where(right, 2, 1).astype(np.int32)); assert ((e.groups() == 2) == (centers_any(e)[:, 0] > 0)).all()
    # Everything visible and no mask: all get the default. Files from before were numbered from 0.
    e = fresh(3); assert not e.group_new(); e.mask_shape(HALF); e.group_new(); g = e.groups().copy(); b = np.empty(e.serialized_size(), np.uint8); e.serialize(b)
    assert b[4] == 4; b[4] = 3; b[-2 * len(g):] = (g - 1).view(np.uint8); assert (E.Engine.deserialize(b, len(b)).groups() == g).all()
    assert e.group_new() and e.groups() is None; e.undo(); assert (e.groups() == g).all()


def test_remesh_shapes():
    S, Q = cube_sphere(16); ball = 4 / 3 * np.pi; two = np.concatenate([S, S * .8 + [.9, .3, 0]]).astype(np.float32), np.concatenate([Q, Q + len(S)])
    e = make(*CUBE); assert e.remesh(64) == 1; q, p, v = solid(e); assert abs(v - 8) < .02 and np.abs(p).max() < 1.00001  # corners stay corners
    e = make(S, Q); e.remesh(100); q, p, v = solid(e); assert abs(v - ball) < .05
    n = np.linalg.norm(p[q] - np.roll(p[q], 1, 1), axis=2); assert n.max() / n.min() < 3 and n.max() < 2 * 2 / 100, 'even faces'
    d = np.abs(p[:, None, :1]); assert (np.abs(np.linalg.norm(p, axis=1) - 1) < .004).all()
    a = np.sort(np.round(p[p[:, 0] > .1][:, 1], 3)); b = np.sort(np.round(p[p[:, 0] < -.1][:, 1], 3)); assert len(a) == len(b) and np.abs(a - b).max() < .003, 'mirrored'
    e = make(*two); e.remesh(120); q, p, v = solid(e); assert parts(q, len(p)) == 1, 'overlapping parts become one'
    o = np.linalg.norm(p, axis=1), np.linalg.norm((p - [.9, .3, 0]) / .8, axis=1); assert min(o[0].min(), o[1].min()) > .95 and np.minimum(o[0], o[1]).max() < 1.02, 'nothing left inside'
    e = make(np.concatenate([S, S * .5]).astype(np.float32), np.concatenate([Q, Q[:, ::-1] + len(S)])); e.remesh(80); q, p, v = solid(e); assert parts(q, len(p)) == 2 and abs(v - ball * 7 / 8) < .05, 'a hollow stays'
    e = make(S, Q[:, ::-1]); e.remesh(60); assert solid(e)[2] > 4, 'inside out'
    c = S[Q].mean(1); e = make(S, Q[c[:, 2] < .5]); e.remesh(100); q, p, v = solid(e); assert parts(q, len(p)) == 1 and 3 < v < 4, 'holes are closed'
    f = Q.copy(); k = c[:, 2] > .8; f[k] = f[k][:, ::-1]; e = make(S, f); e.remesh(60); assert abs(solid(e)[2]) > 3, 'some faces the wrong way'
    e = make(S, [t for a, b, c, d in Q.tolist() for t in ((a, b, c), (a, c, d))]); e.remesh(60); assert abs(solid(e)[2] - ball) < .1, 'triangles'


def test_remesh_repairs():
    """What DynaMesh is used for on broken meshes: whatever comes in, one closed mesh with the same shape comes out."""
    S, Q = cube_sphere(16); n = len(S); ball = 4 / 3 * np.pi; c = S[Q].mean(1); r = np.random.default_rng(1); loose = S[Q].reshape(-1, 3); each = np.arange(len(loose)).reshape(-1, 4); J = lambda *a: np.concatenate(a).astype(np.float32); K = lambda *a: np.concatenate(a)
    k = c[:, 2] < .8; f = Q.copy(); z = r.random(len(f)) < .1; f[z] = f[z][:, ::-1]; i = [int(np.argmin(np.linalg.norm(S - d, axis=1))) for d in ([1, 0, 0], [0, 1, 0], [-1, 0, 0], [0, -1, 0])]
    for name, co, faces, want, count in (
            ('no face joined to another', loose, each, ball, 1), ('nor quite touching', J(loose + r.normal(0, .0008, loose.shape)), each, ball, 1), ('and a hole', J(S[Q[k]].reshape(-1, 3)), np.arange(k.sum() * 4).reshape(-1, 4), ball - .12, 1),
            ('two halves', J(S, S), K(Q[c[:, 0] > 0], Q[c[:, 0] < 0] + n), ball, 1), ('several holes', S, Q[(abs(c) < .9).all(1)], ball - .2, 1), ('faces the wrong way', S, f, ball, 1),
            ('a part inside out', J(S, S * .5 + [3, 0, 0]), K(Q, Q[:, ::-1] + n), ball * 9 / 8, 2), ('one that overlaps', J(S, S * .5 + [1.2, 0, 0]), K(Q, Q[:, ::-1] + n), ball * 1.105, 1), ('a hollow stays', J(S, S * .5), K(Q, Q[:, ::-1] + n), ball * 7 / 8, 2),
            ('a part hidden inside', J(S, S * .5), K(Q, Q + n), ball, 1), ('everything twice', J(S, S), K(Q, Q + n), ball, 1), ('a wall inside', S, K(Q, [i]), ball, 1), ('a loose point', J(S, [[2, 2, 2]]), Q, ball, 1)):
        e = make(np.ascontiguousarray(co), faces); assert e.remesh(80) == 1; q, p, v = solid(e); assert abs(v - want) < .06 and parts(q, len(p)) == count, (name, v, want, parts(q, len(p)))
    e = make(*cube_sphere(24)); m = np.diag([.5, .5, .5, 1.]); m[0, 3] = 1; e.boolean(make(loose, each), 'SUBTRACT', 80, m); q, p, v = solid(e); assert np.linalg.norm(p - [1, 0, 0], axis=1).min() > .47, 'the other object too'


def test_remesh_welds():
    S, Q = cube_sphere(16); n = len(S); C, K = np.array(CUBE[0]), np.array(CUBE[1])
    def pair(gap, co=S, f=Q): return make(np.concatenate([co + [1 + gap / 2, 0, 0], co * [-1, 1, 1] - [1 + gap / 2, 0, 0]]).astype(np.float32), np.concatenate([f, f[:, ::-1] + len(co)]))
    count = lambda e: (lambda q, p, v: parts(q, len(p)))(*solid(e))
    for res in (64, 150):
        for gap in (.1, .3):
            for shape in ((S, Q), (C, K)):
                x = gap / (4 + gap); off = 1.6 / res  # to within about a face
                e = pair(gap, *shape); e.remesh(res); v0 = solid(e)[2]; assert count(e) == 2, 'apart without it'
                if x > off: e = pair(gap, *shape); e.remesh(res, merge=x - off); assert count(e) == 2, 'too far'
                e = pair(gap, *shape); e.remesh(res, merge=x + off); q, p, v = solid(e); assert parts(q, len(p)) == 1 and v0 < v < v0 + 4 * gap + 5 / res and np.abs(p[:, 1:]).max() < 1 + 3 / res, ('no bulge', res, gap, len(shape[0]), v0, v, np.abs(p[:, 1:]).max())
    # Large welds are smooth, without bubbles.
    e = pair(.3); e.remesh(200, merge=.14); q, p, v = solid(e); assert parts(q, len(p)) == 1; r = np.linalg.norm(p[np.abs(p[:, 0]) < .02][:, 1:], axis=1); assert r.min() > .4 and np.ptp(r) < .03
    # A crease between two sides of the same part stays open.
    y = np.array([[0, 0], [3, 0], [3, 1], [.5, 1], [.5, 1.2], [3, 1.2], [3, 2.2], [0, 2.2]], float); m = len(y); u = np.concatenate([np.c_[y, 0 * y[:, 0]], np.c_[y, 0 * y[:, 0] + 1]]).astype(np.float32)
    f = [[0, 3, 2, 1], [0, 7, 4, 3], [4, 7, 6, 5]]; f += [[a + m for a in x[::-1]] for x in f]; f += [[a, (a + 1) % m, (a + 1) % m + m, a + m] for a in range(m)]
    e = make(u, f); e.remesh(100); a = solid(e)[2]; e = make(u, f); e.remesh(100, merge=.12); assert solid(e)[2] == a and abs(a - 6.1) < .1
    # Again on the same lattice: a larger distance is something to do, the same or a smaller one is not.
    e = pair(.3); assert e.remesh(100) == 1 and e.remesh(100, merge=.03) == 0 and count(e) == 2; b = snap(e); assert e.remesh(100, merge=.1) == 2 and count(e) == 1; x = snap(e); assert e.remesh(100, merge=.1) == 0 and e.remesh(100, merge=.05) == 0
    old = {tuple(q) for q in b.tolist()}; assert all(tuple(q) in old for q in x[np.abs(x[:, 0]) > .5].tolist()), 'points far from the weld stay exactly'
    e.undo(); assert (snap(e) == b).all(); e.redo(); assert (snap(e) == x).all(); view(e, np.diag([.4, .4, -.2, 1])); stroke(e, 'DRAW', size=30); assert e.remesh(100, merge=.1) == 2 and count(e) == 1
    # Mask and polygroups go on from either side.
    e = pair(.3); view(e, np.diag([.4, .4, -.2, 1])); half = [(300, 0), (600, 0), (600, 600), (300, 600)]; e.mask_shape(half); e.group_new(); e.mask_shape(half); e.remesh(100, merge=.1); q, p, v = solid(e); g = e.groups(); c = p[q].mean(1)[:, 0]; k = e.mask_values()
    assert parts(q, len(p)) == 1 and (g[c > .1] == 2).all() and (g[c < -.1] == 1).all() and k[p[:, 0] > .1].min() == 1 and k[p[:, 0] < -.1].max() == 0
    # With another object: only where it is added.
    m = np.diag([.5, .5, .5, 1.]); m[0, 3] = 1.6; e = make(S, Q); e.boolean(make(S, Q), 'UNION', 80, m); assert count(e) == 2; e = make(S, Q); e.boolean(make(S, Q), 'UNION', 80, m, merge=.08); assert count(e) == 1
    m = np.diag([.05, 3, 3, 1.]); e = make(S, Q); e.boolean(make(C.astype(np.float32), K), 'SUBTRACT', 80, m, merge=.2); assert count(e) == 2, 'a cut stays open'
    e = pair(.3); b = snap(e); assert fails(e.remesh, 1000, False, .1) and (snap(e) == b).all()


def test_remesh_blur_and_polish():
    S, Q = cube_sphere(16); n = len(S); wide = np.diag([.4, .4, -.2, 1])
    def rough(**k):
        e = fresh(4); p = snap(e).astype(float); d = p * np.random.default_rng(1).normal(0, .004, (len(p), 1)); e.sync_positions((p + d).astype(np.float32), 0); e.update_draw(e.info['chunks']); e.remesh(150, **k)
        q, p, v = solid(e); m = p[q]; w = np.cross(m[:, 2] - m[:, 0], m[:, 3] - m[:, 1]); w /= np.linalg.norm(w, axis=1)[:, None]; c = m.mean(1); return np.linalg.norm(w - c / np.linalg.norm(c, axis=1)[:, None], axis=1).mean(), v
    def cube(**k): e = make(*CUBE); e.remesh(100, **k); return np.linalg.norm(np.abs(solid(e)[1]) - 1, axis=1).min()
    r = [rough(blur=b) for b in (0, 2, 10, 50)]; assert r[0][0] > r[1][0] > r[2][0] > r[3][0] and r[2][0] < r[0][0] / 3, r; assert abs(r[3][1] - r[0][1]) < .02, 'keeps the volume'
    p = rough(polish=True); assert p[0] < r[0][0] / 3 and abs(p[1] - r[0][1]) < .02; k = [cube(), cube(polish=True), cube(blur=30)]; assert k[1] < k[0] + .008 and k[2] > k[0] + .02, ('polish keeps edges, blur does not', k)
    # Only what is new is smoothed: the rest stays exactly, however often. More smoothing than before is for everything.
    for how in ({'blur': 20}, {'polish': True}, {'blur': 100, 'polish': True}):
        e = fresh(4); assert e.remesh(100, **how) == 1 and e.remesh(100, **how) == 0 and e.remesh(100) == 0; r = np.random.default_rng(2)
        for i in range(8):
            view(e, wide if i % 2 else MVP); a = snap(e); c = r.uniform(250, 350, 2); stroke(e, str(r.choice(['DRAW', 'HOOK', 'CLAY'])), (c, c + r.normal(0, 30, 2)), size=30, strength=1); b = snap(e); hit = b[(a != b).any(1)]; assert len(hit)
            assert e.remesh(100, **how) == 2; q, p, v = solid(e); f = p.astype(np.float32); old = {tuple(x) for x in b.tolist()}; new = np.array([x for x in f.tolist() if tuple(x) not in old]); lo, hi = hit.min(0) - .16, hit.max(0) + .16
            assert ((new > lo) & (new < hi)).all() and np.linalg.norm(p[q] - np.roll(p[q], 1, 1), axis=2).max() < 4 * 2 / 100; assert e.remesh(100, **how) == 0
        x = snap(e); e.undo(); assert (snap(e) == b).all(); e.redo(); assert (snap(e) == x).all()
    e = fresh(4); e.remesh(100); a = snap(e); assert e.remesh(100, blur=5) == 1 and e.remesh(100, blur=5) == 0 and e.remesh(100, blur=3) == 0 and e.remesh(100, blur=5, polish=True) == 1; solid(e); assert len(snap(e)) and e.undo() and e.undo() and (snap(e) == a).all()
    # The mask protects, and mask, polygroups and welds come out as without smoothing.
    half = [(300, 0), (600, 0), (600, 600), (300, 600)]; got = []
    for how in ({}, {'blur': 60, 'polish': True}):
        e = make(np.concatenate([S + [1.15, 0, 0], S * [-1, 1, 1] - [1.15, 0, 0]]).astype(np.float32), np.concatenate([Q, Q[:, ::-1] + n])); view(e, wide); e.mask_shape(half); e.group_new(); e.mask_shape(half); e.remesh(100, merge=.1, **how); q, p, v = solid(e); assert parts(q, len(p)) == 1
        g = e.groups(); c = p[q].mean(1)[:, 0]; k = e.mask_values(); kept = k[p[:, 0] > .3].min(), k[p[:, 0] < -.3].max(); assert (g[c > .3] == 2).all() and (g[c < -.3] == 1).all() and kept == (1, 0); got.append({tuple(x) for x in snap(e)[p[:, 0] > .4].tolist()})
    assert got[0] == got[1], 'masked points are not smoothed'
    m = np.diag([.5, .5, .5, 1.]); m[0, 3] = 1; e = make(S, Q); e.boolean(make(S, Q), 'SUBTRACT', 80, m, blur=20, polish=True); q, p, v = solid(e); assert parts(q, len(p)) == 1 and 3.6 < v < 4.1; assert e.remesh(80, blur=20, polish=True) == 0


def test_remesh_history():
    """Blur and Polish fade with the age of what was sculpted, and leave all else exactly as it is."""
    S, Q = cube_sphere(16); big = dict(blur=100, polish=True); moved = lambda e, b: len({tuple(x) for x in snap(e).tolist()} - b)
    # Five strokes, then one remesh: the newer, the lower.
    def tops(**k):
        e = fresh(5); e.remesh(300); view(e); at = []
        for x in range(220, 381, 40): a = snap(e); stroke(e, 'DRAW', ((x, 300), (x + 1, 300)), size=9, strength=1); b = snap(e); at.append(b[np.linalg.norm(b - a, axis=1).argmax()])
        assert e.remesh(300, **k) == 2; e.check(); solid(e); q = snap(e); return np.array([np.linalg.norm(q[np.linalg.norm(q - x, axis=1) < .03], axis=1).max() for x in at])
    d = tops() - tops(blur=60, history=5); assert (np.diff(d) > 0).all() and d[0] > 1e-4, d; d = tops() - tops(blur=60, history=2); assert (d[:3] == 0).all() and 0 < d[3] < d[4], d
    # Hard edges: far from the strokes nothing moves, not even with a plain remesh in between, and no step works twice.
    e = make(*boxy(40)); e.remesh(150); view(e); states = [snap(e)]; far = states[0][states[0][:, 0] < -.5]
    for how in (big, {}, big, big): stroke(e, 'DRAW', ((360, 300), (400, 320)), size=30, strength=1); states.append(snap(e)); assert e.remesh(150, history=10, **how) == 2 and e.remesh(150, history=10, **how) == 0; e.check(); solid(e); states.append(snap(e))
    p = snap(e); assert {tuple(x) for x in far.tolist()} <= {tuple(x) for x in p.tolist()}
    for s in states[-2::-1]: e.undo(); e.check(); assert (snap(e) == s).all()
    for s in states[1:]: e.redo(); e.check(); assert (snap(e) == s).all()
    assert not e.remesh(150, history=10, **big); e.mask('FILL'); e.mask('CLEAR'); assert not e.remesh(150, history=10, **big), 'the mask is not sculpting'
    # Undo takes the history back too: the same again gives the same.
    e.undo(); e.undo(); e.undo(); a = [e.remesh(150, history=3, **big), snap(e)]; e.undo(); assert e.remesh(150, history=3, **big) == a[0] and (snap(e) == a[1]).all()
    # A boolean is one step: its seam is smoothed, now or by a later remesh, until it is too old.
    m = np.diag([.5, .5, .5, 1.]); m[0, 3] = 1
    def cut(**k): e = make(*boxy(40)); e.remesh(150); view(e); e.boolean(make(S, Q), 'SUBTRACT', 150, m, **k); return e
    e = cut(); b = {tuple(x) for x in snap(e).tolist()}; e = cut(blur=30, history=10); assert 1000 < moved(e, b) < .2 * len(b) and e.remesh(150, blur=30, history=10) == 0; e.check()
    e = cut(); assert e.remesh(150, blur=30, history=10) == 2 and 1000 < moved(e, b) < .2 * len(b); e = cut()
    for x in (150, 170): stroke(e, 'DRAW', ((x, 300), (x + 5, 300)), size=8, strength=1)
    b = {tuple(x) for x in snap(e).tolist()}; e.remesh(150, blur=30, history=2); assert 0 < moved(e, b) < 1000
    # Moving all of it with the gizmo is not sculpting.
    e = make(*boxy(40)); e.remesh(150); k = np.eye(4); k[0, 3] = 2 / 150 * 10; e.transform_begin((0, 0, 0)); e.transform_to(k); assert e.stroke_end() > 0; a = snap(e); e.remesh(150, history=10, blur=100); assert np.abs(np.abs(snap(e) - k[:3, 3]).max(1) - 1).max() < .02


def test_remesh_noise_is_manifold():
    S, Q = cube_sphere(16); r = np.random.default_rng(3)
    for res in (8, 21, 64, 200):
        for k in range(4): e = make((S * (1 + .4 * r.random((len(S), 1))) + r.normal(0, .1, S.shape)).astype(np.float32), Q); assert e.remesh(res) == 1; solid(e)


def test_remesh_keeps_detail():
    e = fresh(6); d = snap(e).astype(float); d /= np.linalg.norm(d, axis=1)[:, None]; wave = lambda d: .01 * np.sin(40 * d).prod(1); e.sync_positions((d * (1 + wave(d))[:, None]).astype(np.float32), 0); e.update_draw(e.info['chunks'])
    e.remesh(300); q, p, v = solid(e); r = np.linalg.norm(p, axis=1); w = wave(p / r[:, None]); assert ((r - 1) * w).sum() / (w * w).sum() > .98 and np.abs(r - 1 - w).max() < 5e-4


def test_remesh_only_what_changed():
    e = fresh(3); assert e.remesh(128) == 1; view(e); assert e.remesh(128) == 0; u = e.info['undo']; a = snap(e); stroke(e, 'DRAW', size=40, strength=1); b = snap(e); moved = b[(a != b).any(1)]; assert e.remesh(128) == 2 and e.info['undo'] == u + 2
    q, p, v = solid(e); old = {tuple(x) for x in b.tolist()}; new = np.array([x for x in p.astype(np.float32).tolist() if tuple(x) not in old]); assert 50 < len(new) < len(p) / 5
    lo, hi = moved.min(0) - .06, moved.max(0) + .06; assert ((new > lo) & (new < hi)).all(), 'points far from the stroke stay exactly'
    x = snap(e); e.undo(); assert (snap(e) == b).all(); e.redo(); assert (snap(e) == x).all() and e.remesh(128) == 0; assert e.remesh(100) == 1; solid(e)
    e.undo(); view(e); stroke(e, 'HOOK', ((300, 300), (560, 420)), size=50, strength=1); assert e.remesh(128) == 2; q, p, v = solid(e); assert p[:, 0].max() > 1.1
    n = np.linalg.norm(p[q] - np.roll(p[q], 1, 1), axis=2); assert n.max() < 3 * 2 / 128, 'the stretched part gets new faces'


def test_remesh_many_times():
    r = np.random.default_rng(5); e = fresh(2); e.remesh(64); local = 0
    for k in range(60):
        a, b = r.uniform(0, 6.28, 2); A = np.array([[np.cos(a), 0, np.sin(a), 0], [0, 1, 0, 0], [-np.sin(a), 0, np.cos(a), 0], [0, 0, 0, 1]]); B = np.array([[1, 0, 0, 0], [0, np.cos(b), -np.sin(b), 0], [0, np.sin(b), np.cos(b), 0], [0, 0, 0, 1]])
        view(e, np.diag([.4, .4, -.2, 1]) @ A @ B); c = r.uniform(200, 400, 2); d = r.normal(0, 60, 2); stroke(e, str(r.choice(['DRAW', 'HOOK', 'MOVE', 'PINCH', 'BUILDUP', 'SMOOTH'])), (c, c + d), size=float(r.uniform(10, 80)), strength=1, invert=bool(r.random() < .3))
        b = snap(e); x = e.remesh(64); local += x == 2; solid(e)
        if x and k % 9 == 0: y = snap(e); e.undo(); assert (snap(e) == b).all(); e.redo(); assert (snap(e) == y).all()
    assert local > 40


def ordered(e): p = np.empty((e.info['verts'], 3), np.float32); e.get_positions(p); return p


def surface(e):
    """The faces by the places of their corners, in an order that does not depend on how they are numbered."""
    cv, _ = e.base_topology(); f = ordered(e)[cv.reshape(-1, 4)]
    first = np.lexsort((f[..., 2], f[..., 1], f[..., 0]), axis=1)[:, 0]; f = f[np.arange(len(f))[:, None], (first[:, None] + np.arange(4)) % 4].reshape(-1, 12); return f[np.lexsort(f.T[::-1])]


def patched(maps=False, group=False):
    """Remeshed, sculpted and remeshed again in some places. maps: the way that makes a new mesh each time."""
    e = make(*cube_sphere(48)); e.remesh(150); view(e)
    if group: e.mask_shape(HALF); e.group_new()
    for brush, a, b, k in (('DRAW', (250, 300), (330, 320), {'invert': True}), ('HOOK', (350, 350), (520, 420), {}), ('CLAY', (300, 250), (350, 200), {'sym_x': 1})):
        stroke(e, brush, (a, b), size=30, strength=1, **k); assert e.remesh(150, maps=maps) == 2; e.check()
    return e


def drawn(e):
    """What is drawn: the triangles of all chunks, as places."""
    n = e.chunk_sizes(); off = np.concatenate([[0], np.cumsum(n)]).astype(np.int64); a = np.empty((off[-1], 4), np.float32); e.update_draw(len(n)); e.fill_verts(np.arange(len(n), dtype=np.int32), off[:-1].copy(), a)
    t, k = e.chunk_tris(0); return a[:, :3][t + np.repeat(off[:-1], k)[:, None]]


def test_remesh_local_is_the_same():
    """In place or as a new mesh: the same surface, and all of it is drawn."""
    a, b = patched(), patched(True); assert len(surface(a)) == len(surface(b)); assert abs(solid(a)[2] - solid(b)[2]) < 1e-5
    D = np.array([.5377, .6181, .5734]); p, q = (x[np.argsort(x @ D)] for x in (ordered(a), ordered(b))); i = np.searchsorted(q @ D, p @ D); d = np.full(len(p), 9.)
    for k in range(-60, 60): d = np.minimum(d, np.linalg.norm(p - q[np.clip(i + k, 0, len(q) - 1)], axis=1))
    far = p[d > 1e-4]; assert len(far) < 1e-3 * len(p) and all(np.linalg.norm(q - x, axis=1).min() < 1 / 150 for x in far), 'all but a few have the same place: two can be equally near'
    t = drawn(a).astype(float); assert len(t) == a.info['faces'] * 2; v = np.einsum('ij,ij->i', t[:, 0], np.cross(t[:, 1], t[:, 2])).sum() / 6; assert abs(v - solid(a)[2]) < 1e-4
    c, k, _ = a.wire(MVP, (0, 0, 1, 0), 9000, 9000, a.info['chunks']); assert len(c) and sum(len(a.wire_lines(i, 0)[0]) for i in range(a.info['chunks'])) == a.info['faces'] * 2
    close(a.normals(), dense_normals(a), 2e-3)


def dense_normals(e):
    cv, _ = e.base_topology(); q, P = cv.reshape(-1, 4), ordered(e).astype(float); fn = np.cross(P[q[:, 2]] - P[q[:, 0]], P[q[:, 3]] - P[q[:, 1]]); N = np.zeros_like(P)
    for k in range(4): np.add.at(N, q[:, k], fn)
    return N / np.linalg.norm(N, axis=1, keepdims=True)


def test_remesh_local_undo():
    """Every state comes back exactly, over many remeshes and strokes in between."""
    e = make(*cube_sphere(48)); e.remesh(150); view(e); r = np.random.default_rng(3); states = [surface(e)]; ids = [e.info['state']]
    for k in range(6):
        c = r.uniform(230, 370, 2); stroke(e, ['HOOK', 'DRAW', 'MOVE'][k % 3], (c, c + r.normal(0, 60, 2)), size=35, strength=1); states.append(surface(e)); ids.append(e.info['state']); assert e.remesh(150) == 2; states.append(surface(e)); ids.append(e.info['state'])
    for turn_ in range(2):
        for i in range(len(states) - 2, -1, -1): assert e.undo(); e.check(); assert (surface(e) == states[i]).all() and e.info['state'] == ids[i]
        for i in range(1, len(states)): assert e.redo(); e.check(); assert (surface(e) == states[i]).all() and e.info['state'] == ids[i]
    for _ in range(5): e.undo()
    stroke(e, 'INFLATE', size=40, strength=1); assert e.remesh(150) == 2; e.check(); solid(e)


def test_remesh_local_then_others():
    """What needs a tidy mesh gets one, and undo leads back through it."""
    box = [(280, 280), (320, 280), (320, 320), (280, 320)]
    def layer(e): e.layer_add('A'); view(e); stroke(e, 'DRAW', size=40, strength=1)
    for f in (lambda e: e.divide(), lambda e: e.cut(box, 'REMOVE'), lambda e: e.hide_shape(box, False), lambda e: e.group_normals(), layer, lambda e: e.morph_store(),
              lambda e: e.group_parts(), lambda e: e.boolean(make(*cube_sphere(12)), 'SUBTRACT', 150, turn(0, move=(1, 0, 0), scale=.4)), lambda e: e.remesh(90), lambda e: e.remesh(150, blur=20)):
        e = patched(); before, state = surface(e), e.info['state']; f(e); view(e)
        while e.info['levels'] > 1 or e.info['layers']: assert e.undo()
        while e.info['state'] > state: assert e.undo()
        assert e.info['state'] == state and (surface(e) == before).all(); e.check(); assert e.undo(); e.check(); assert e.redo() and (surface(e) == before).all()
        while e.redo(): pass
        assert e.info['state'] > state
    e = patched(); e.divide(); assert e.info['faces'] == 4 * len(surface(patched())); e = patched(); e.group_parts(); view(e); stroke(e, 'DRAW', size=30, strength=1); assert e.remesh(150) == 2; e.check(), solid(e)


def test_remesh_local_is_stored():
    e = patched(group=True); view(e); e.mask_shape(HALF); b = np.empty(e.serialized_size(), np.uint8); e.serialize(b); f = E.Engine.deserialize(b, len(b)); assert (surface(f) == surface(e)).all() and (f.mask_base() == e.mask_base()).all()
    g, h = (np.empty(e.info['faces'], np.int32) for _ in range(2)); assert e.get_face_sets(g) and f.get_face_sets(h) and (g == h).all() and set(g) == {1, 2}
    p = ordered(e); p[7] += .01; assert e.sync_positions(p, 1e-5) == 1 and (ordered(e) == p).all() and e.sync_face_sets(g, apply=False) == 0


def test_remesh_local_leaves_the_grid():
    """Far beyond the lattice of the first remesh, and through to the other side."""
    e = make(*cube_sphere(48)); e.remesh(150); view(e, np.diag([.2, .2, -.1, 1])); stroke(e, 'MOVE', ((330, 300), (570, 300)), size=30, strength=1); assert e.remesh(150) == 2; e.check(); assert solid(e)[1][:, 0].max() > 3
    e.undo(); e.undo(); view(e); stroke(e, 'MOVE', ((110, 300), (590, 300)), size=40, strength=1, n=30); assert e.remesh(150) == 2; e.check(); q, p, v = solid(e); assert len(p) - len(np.unique(np.sort(np.stack([q, np.roll(q, -1, 1)], -1).reshape(-1, 2), 1), axis=0)) + len(q) == 0, 'a tunnel'


def wall(res, thick=.4):
    p, q = cube_sphere(48); e = make(p * np.array([1, 1, thick], np.float32), q); view(e)
    if res: e.remesh(res)
    return e
def euler(e):
    q = e.base_topology()[0].reshape(-1, 4); k, n = np.unique(np.sort(np.stack([q, np.roll(q, -1, 1)], -1).reshape(-1, 2), 1), axis=0, return_counts=True); assert (n == 2).all(); return e.info['verts'] - len(k) + len(q)
def dig(e, brush, n, carve=1, at=(300, 300), cancel=False, **k):
    e.stroke_begin(brush, carve=carve, **{'size': 50, 'strength': 1, 'invert': brush != 'CREASE', **k})
    for i in range(n): e.stroke_sample(at[0] + 10 * np.sin(i * 2.4), at[1] + 10 * np.cos(i * 2.4))
    e.stroke_end(cancel); e.check()


def test_carve():
    """A brush that digs opens a clean hole and leaves the far side where it is. One step for undo, also when it was cancelled."""
    for brush in ('DRAW', 'CLAY', 'BUILDUP', 'INFLATE', 'CREASE', 'LAYER'):
        e = wall(120, .045 if brush == 'LAYER' else .12 if brush == 'CREASE' else .3); p = surface(e); low = ordered(e)[:, 2].min(); n = e.info['undo']
        dig(e, brush, 90); dig(e, brush, 90); assert e.carved() == '' and euler(e) == 0, (brush, e.carved(), euler(e)); assert ordered(e)[:, 2].min() > low - .01, brush
        assert e.info['undo'] <= n + 2; q = surface(e)
        while e.info['undo'] > n: assert e.undo()
        e.check(); assert (surface(e) == p).all(), brush
        while e.redo(): pass
        e.check(); assert (surface(e) == q).all(), brush
    e = wall(120, .3); p = surface(e); n = e.info['undo']; dig(e, 'DRAW', 90, cancel=True); assert e.info['undo'] == n and (surface(e) == p).all() and not e.redo()
    dig(e, 'DRAW', 90, sym_x=1, at=(380, 300)); assert euler(e) == -2, 'one on each side'


def test_carve_is_the_same_brush():
    """While the far side is not reached nothing is different, for brushes that dig. The others do not care at all."""
    for brush, inv in (('DRAW', 1), ('CLAY', 1), ('BUILDUP', 1), ('INFLATE', 1), ('CREASE', 0), ('LAYER', 1), ('DRAW', 0), ('CLAY', 0), ('SMOOTH', 0), ('FLATTEN', 1), ('PINCH', 1), ('MOVE', 0)):
        a, b = (wall(120, 1) for _ in range(2)); n = a.info['undo']
        for e, c in ((a, 0), (b, 1)): dig(e, brush, 12, carve=c, invert=bool(inv))
        assert (a.positions() == b.positions()).all() and a.info['undo'] == b.info['undo'] == n + 1, brush
    # Where the brush reaches both sides, only the near one moves.
    e = wall(120, .2); p = e.positions().copy(); nz = e.normals()[:, 2].copy(); dig(e, 'DRAW', 2); d = np.abs(e.positions() - p).max(1); assert d[nz < -.5].max() == 0 and d[nz > .5].max() > .01


def test_carve_without_a_hole():
    """A mesh that was not remeshed, or has levels, is held back at the far side. With data to carry over, the hole comes at the end."""
    for e in (wall(0, .15), wall(120, .15)):
        if e.info['undo'] > 1 or e.info['faces'] > 20000: e.divide()
        f = e.info['faces']; dig(e, 'DRAW', 90); assert e.carved() == 'HELD' and e.info['faces'] == f; p = e.positions(); r = np.hypot(p[:, 0], p[:, 1]) < .2; assert p[r, 2].min() > -.153 and p[r & (e.normals()[:, 2] > 0), 2].min() < -.1
    e = wall(120, .15); p = surface(e); n = e.info['undo']; dig(e, 'DRAW', 60, carve=2); assert e.carved() == 'HOLE' and e.carve(True) and e.carved() == '' and euler(e) == 0 and e.info['undo'] == n + 1; assert e.undo() and (surface(e) == p).all() and e.redo() and euler(e) == 0


def test_carve_through():
    """Everything under the brush goes, along the view, at the end of the stroke. In place and as a boolean the same."""
    path = [(200 + 4 * i, 300 + 30 * np.sin(i * .2)) for i in range(50)]; A, B = np.array(path)[:-1], np.array(path)[1:]; per = np.array([[1.8, 0, .6, 0], [.2, 1.9, -.5, 0], [-.3, .2, .9, 2.4], [-.3, .2, .95, 2.6]])
    def off(e, m):  # pixels to the path
        p = np.c_[ordered(e), np.ones(e.info['verts'])] @ m.T; p = (p[:, :2] / p[:, 3:] + 1) * 300; d = np.full(len(p), 1e9)
        for a, b in zip(A, B): t = np.clip((p - a) @ (b - a) / ((b - a) ** 2).sum(), 0, 1); d = np.minimum(d, np.linalg.norm(p - a - t[:, None] * (b - a), axis=1))
        return d
    for m in (MVP, per):
        sizes = []
        for carve in (3, 4):
            e = wall(150, 1); view(e, m); old = surface(e); n = e.info['undo']; e.stroke_begin('CLAY', size=25, strength=.01, invert=True, carve=carve)
            for i, p in enumerate(path): e.stroke_sample(*p); assert e.info['faces'] == len(old)
            s = e.swath(); assert 5 < len(s) < 50 and (s[:, 2] == 25).all() and np.allclose(s[-1, 3:5], path[-1]); e.stroke_end(); assert e.carved() == ('HOLE' if carve == 4 else ''); assert carve == 3 or e.carve(True) == 2
            e.check(); q, p, v = solid(e); d = off(e, m); assert d.min() > 22.5 and euler(e) == 0; inner = np.linalg.norm(p, axis=1) < .97; assert inner.sum() > 1000 and np.percentile(np.abs(d[inner] - 25), 99) < 1.2
            sizes.append(v); new = surface(e); assert e.info['undo'] == n + 1; e.undo(); e.check(); assert (surface(e) == old).all(); e.redo(); e.check(); assert (surface(e) == new).all()
        assert abs(sizes[0] - sizes[1]) < .003 * sizes[0]
    # Cancelled, mirrored, beside the sculpt, on one that cannot be cut, and with nothing left.
    e = wall(100, 1); p = surface(e); e.stroke_begin('DRAW', size=30, invert=True, carve=3); e.stroke_sample(300, 300); e.stroke_end(True); assert (surface(e) == p).all() and e.carved() == '' and e.info['undo'] == 1
    e.stroke_begin('DRAW', size=20, invert=True, carve=3, sym_x=3); e.stroke_sample(360, 350); assert len(e.swath()) == 4; e.stroke_end(); e.check(); assert euler(e) == -6, 'four holes'
    n = e.info['undo']; e.stroke_begin('DRAW', size=20, invert=True, carve=3); e.stroke_sample(20, 20); e.stroke_end(); assert e.info['undo'] == n and e.carved() == ''
    e.stroke_begin('DRAW', size=900, invert=True, carve=3); e.stroke_sample(300, 300); e.stroke_end(); assert e.carved() == 'HOLE'
    try: e.carve(); assert False
    except E.EngineError as x: assert 'left' in str(x)
    e.check(); f = wall(0, 1); f.stroke_begin('DRAW', size=30, invert=True, carve=3); f.stroke_sample(300, 300); f.stroke_end(); assert f.carved() == 'HELD' and not f.info['undo']
    # Strokes before it that were not remeshed yet, and a brush that builds up instead.
    e = wall(150, 1); stroke(e, 'HOOK', ((350, 350), (520, 420)), size=30, strength=1); dig(e, 'DRAW', 3, carve=3); assert e.carved() == '' and euler(e) == 0
    e = wall(100, 1); dig(e, 'DRAW', 5, carve=3, invert=False); assert euler(e) == 2 and ordered(e)[:, 2].max() > 1.05


def test_undo_keeps_the_numbers():
    """Blender's mesh is only made again for another set of levels, so with the same number all vertices have to be the same."""
    e = fresh(4); e.remesh(100); view(e); known = {}
    def look():
        now = ordered(e), e.base_topology()[0]; was = known.setdefault(e.info['stack'], now); assert (was[1] == now[1]).all()
        return now[0]
    def step(f): f(); e.check(); states.append((e.info['undo'], look()))
    states = [(e.info['undo'], look())]
    for k in range(3):
        step(lambda: stroke(e, 'DRAW', ((300 + 20 * k, 250), (330, 300 + 20 * k)))); step(lambda: e.remesh(100))
        step(lambda: e.hide_shape([(300, 0), (600, 0), (600, 600), (300, 600)])); step(e.show_all); step(lambda: stroke(e, 'CLAY')); step(lambda: e.remesh(100, blur=30, history=3))
    e.stroke_begin('DRAW', size=5, invert=True, carve=3); [e.stroke_sample(380, y) for y in np.linspace(20, 580, 20)]; step(e.stroke_end); step(lambda: e.hide_click(420, 300)); step(e.delete_hidden); step(lambda: stroke(e, 'DRAW', ((420, 300), (425, 320)))); step(lambda: e.remesh(100))
    for turn in range(2):
        for f, order in ((e.undo, states[-2::-1]), (e.redo, states[1:])):
            for u, p in order:
                while e.info['undo'] != u: assert f()
                e.check(); assert (look() == p).all()


def test_delete_pieces_in_place():
    """Whole pieces go without a trace: the rest stays as it is, and can be carved again without a remesh."""
    S, Q = cube_sphere(16); rows = lambda a: {x.tobytes() for x in np.ascontiguousarray(a)}
    def slit(e, x, size, n=20): e.stroke_begin('DRAW', size=size, invert=True, carve=3); [e.stroke_sample(x, y) for y in np.linspace(20, 580, n)]; e.stroke_end(); return e.carved()
    def start(size=6, res=100, x=380): e = fresh(4); e.remesh(res); view(e); assert slit(e, x, size) == ''; return e
    def go(e, **k):  # deletes, and checks undo
        a, n, u, hid = surface(e), shown(e), e.info['undo'], e.info['hidden']; assert hid and e.delete_hidden(**k); e.check(); b = surface(e); assert not e.info['hidden'] and rows(b) <= rows(a); solid(e)
        while e.info['undo'] > u: e.undo()
        e.check(); assert (surface(e) == a).all() and e.info['hidden'] == hid
        while e.redo(): pass
        e.check(); assert (surface(e) == b).all() and not e.info['hidden']; return n - len(b)
    for size in (6, 1.5):  # the thin one leaves cells that both sides have something in
        for flip in (False, True):
            for when in ('', 'before', 'between'):
                e = fresh(4); e.remesh(100); view(e)
                if when == 'before': stroke(e, 'DRAW')
                assert slit(e, 380, size) == ''
                if when == 'between': stroke(e, 'DRAW', ((350, 300), (372, 310)), size=30)
                e.hide_click(420, 300)
                if flip: e.hide_invert()
                assert go(e) == 0; assert when or e.remesh(100) == 0; view(e); assert slit(e, 420 if not flip else 300, 6) == '' and parts(*(lambda s: (s[0], len(s[1])))(solid(e))) == 2, 'cut once more'; e.remesh(100); e.check(); solid(e)
    # A hollow goes with what is around it, and one that is deleted by itself is filled up. Part of a surface leaves a border.
    small = np.diag([.3, .3, .3, 1.]); small[0, 3] = -.5; e = fresh(4); e.remesh(100); e.boolean(make(S, Q), 'SUBTRACT', 100, small); view(e); assert slit(e, 380, 6) == ''
    e.hide_click(300, 300); e.hide_invert(); assert go(e) > 100 and solid(e)[2] < 1; assert slit(e, 420, 6) == ''
    e = fresh(4); e.remesh(100); e.boolean(make(S, Q), 'SUBTRACT', 100, small); view(e); e.hide_click(300, 300); w = solid(e)[2]; assert go(e) == 0 and solid(e)[2] > w + .08; assert slit(e, 380, 6) == ''
    e = start(); e.hide_shape([(300, 0), (600, 0), (600, 600), (300, 600)]); assert e.delete_hidden() and slit(e, 420, 6) == 'HELD'
    # Mask, polygroups and the numbers in the mesh before.
    e = start(1.5); e.mask_shape([(0, 0), (600, 0), (600, 300), (0, 300)]); m = {x.tobytes(): y for x, y in zip(snap(e), e.mask_values().tolist())}; e.hide_click(420, 300); c0, p0 = e.base_topology()[0], ordered(e); assert go(e, maps=True) == 0
    e.undo(); e.undo() if not e.info['hidden'] else None; e.delete_hidden(maps=True); p = ordered(e); v, c, f = e.reconstruct_map(); assert (p0[v] == p).all() and (v[e.base_topology()[0]] == c0[c]).all() and (c.reshape(-1, 4) // 4 == f[:, None]).all(); assert all(m[x.tobytes()] == y for x, y in zip(snap(e), e.mask_values().tolist()))


def test_remesh_carries_mask_groups_levels():
    e = fresh(3); shape = [(300, 0), (600, 0), (600, 600), (300, 600)]; e.mask_shape(shape); e.group_new(); e.mask_shape(shape); top = snap(e); a = e.layer_add('A'); e.morph_store(); e.set_level(1); n = e.info['faces']; assert e.remesh(100) == 1
    q, p, v = solid(e); m = e.mask_values(); g = e.groups(); c = p[q].mean(1)[:, 0]; i = e.info; assert i['levels'] == 1 and i['layers'] == 0 and i['morph_level'] < 0
    for x, y in ((m[p[:, 0] > .1], 1), (m[p[:, 0] < -.1], 0), (g[c > .1], 2), (g[c < -.1], 1)): assert (x == y).all()
    view(e); stroke(e, 'INFLATE', strength=1); e.mask('CLEAR'); g = e.groups(); assert e.remesh(100) == 2; c = solid(e)[1][solid(e)[0]].mean(1)[:, 0]; h = e.groups(); assert (h[c > .1] == 2).all() and (h[c < -.1] == 1).all()
    f = E.Engine.deserialize(*(lambda b: (e.serialize(b), (b, len(b)))[1])(np.empty(e.serialized_size(), np.uint8))); close(ordered(f), ordered(e)); f.remesh(100); solid(f)
    e.divide(); view(e); stroke(e, 'CLAY'); e.set_level(0); assert e.info['levels'] == 2
    while e.info['levels'] != 4: assert e.undo()
    assert e.info['level'] == 1 and e.info['faces'] == n; e.set_level(3); close(snap(e), top); assert e.info['layers'] == 1


def test_remesh_refuses():
    e = fresh(2); p = snap(e); view(e); e.hide_shape(RECT); assert fails(e.remesh, 64); e.show_all(); e.stroke_begin('DRAW'); assert fails(e.remesh, 64); e.stroke_end()
    e = fresh(2); e.set_level(1); C, K = np.array(CUBE[0], np.float32), np.array(CUBE[1]); many = make(np.concatenate([C * [1, 1, .05] + [0, 0, k / 4] for k in range(-3, 4)]).astype(np.float32), np.concatenate([K + 8 * k for k in range(7)]))
    try: many.remesh(4096); assert False
    except E.EngineError as x: assert 'million faces' in str(x) and many.info['faces'] == 42
    f = make(np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], np.float32), [[0, 1, 2, 3]]); assert fails(f.remesh, 64) and f.info['faces'] == 1, 'a flat sheet has no volume'


def lens(r, d): return np.pi * (1 + r - d) ** 2 * (d * d + 2 * d * r - 3 * r * r + 2 * d + 6 * r - 3) / (12 * d)  # what two balls share


def ball_with(op, r, at, flip=False, scale=1):
    S, Q = cube_sphere(48); e = make(S, Q[:, ::-1] if flip == 'sculpt' else Q); f = make(S, Q[:, ::-1] if flip is True else Q); m = np.eye(4); m[:3, :3] *= r; m[0, 0] *= scale; m[:3, 3] = at
    assert e.boolean(f, op, 120, m) == 1; q, p, v = solid(e); return q, p, abs(v) if flip == 'sculpt' else v


def test_field():
    """Distances to the surface, for the preview of booleans: of coarse, dense, open, mirrored, turned and just carved meshes."""
    def check(e, want, near, far, n=96):
        a, at, h = e.field(n); z, y, x = np.mgrid[:n, :n, :n]; d = want(np.stack([x, y, z], -1) * h + at) / h; k = np.abs(d) < 1.2; off = np.abs(a - d)
        assert off[k].max() < near and off.max() < far, (off[k].max(), off.max()); k = np.abs(d) > near; assert ((a < 0) == (d < 0))[k].all()
    ball = lambda p: np.linalg.norm(p, axis=-1) - 1
    def box(p): q = np.abs(p) - 1; return np.linalg.norm(np.maximum(q, 0), axis=-1) + np.minimum(q.max(-1), 0)
    S, Q = cube_sphere(48); C, K = np.array(CUBE[0]), np.array(CUBE[1]); check(make(S, Q), ball, .1, 1); check(make(S, Q[:, ::-1]), ball, .1, 1); check(make(C, K), box, .05, 1)
    e = make(*cube_sphere(12)); [e.divide() for _ in range(5)]; p = e.positions(); r = np.linalg.norm(p, axis=1).mean(); check(e, lambda q: np.linalg.norm(q, axis=-1) - r, .25, 1.1)
    c = S[Q].mean(1); check(make(S, Q[c[:, 2] < .9]), lambda p: np.maximum(ball(p), p[..., 2] - .9), .9, 1.6)
    two = make(np.concatenate([S, S + [3, 0, 0]]).astype(np.float32), np.concatenate([Q, Q[:, ::-1] + len(S)])); check(two, lambda p: np.minimum(ball(p), ball(p - [3, 0, 0])), .15, 1)
    e = fresh(4); assert e.remesh(100) == 1; a = e.field(64)[0]; view(e); stroke(e, 'CLAY', strength=1); assert e.remesh(100) == 2; b, at, h = e.field(64); assert np.isfinite(b).all() and b.min() < -20 and b.max() < 200 and np.abs(a - b).max() < 12
    assert fails(e.field, 4)


def test_field_in_part():
    """After an edit only its surroundings are worked out again, with the same result as all of it."""
    def whole(e): e.field(64); return e.field(96)  # another size forgets the last one
    def same(a, b): assert np.array_equal(a[1], b[1]) and a[2] == b[2], 'lattice'; assert np.array_equal(a[0], b[0]), (np.abs(a[0] - b[0]).max(), (a[0] != b[0]).sum())
    at = ((390, 390), (420, 400))  # where the sphere does not reach furthest, so the lattice stays
    for kind in ('levels', 'dynamesh', 'coarse'):
        e = fresh(2 if kind == 'coarse' else 5); e.refresh()
        if kind == 'dynamesh': assert e.remesh(220) == 1; e.refresh()
        first = whole(e); same(e.field(96), first); steps = [first]
        for k, brush in enumerate(('INFLATE', 'CLAY', 'SMOOTH', 'INFLATE')):
            stroke(e, brush, at, size=25 + 10 * k, strength=1)
            if k % 2: e.refresh()  # it was drawn in between, or not
            if kind == 'dynamesh' and k: assert e.remesh(220) == 2
            a = e.field(96); assert not np.array_equal(a[0], steps[-1][0]) or brush == 'SMOOTH' or kind == 'coarse'
            same(a, whole(e)); steps.append(a)
        n = 0
        while e.undo():
            n += 1; a = e.field(96)
            if kind != 'dynamesh' and n <= 4: same(a, steps[4 - n])
            if n % 3 == 0: same(a, whole(e))
            if n == 6 or kind != 'dynamesh' and n == 4: break
        while e.redo(): pass
        same(e.field(96), steps[-1])
    # Out of the lattice and back: it gets a larger one, which then stays.
    e = fresh(5); e.refresh(); first = whole(e); p = snap(e)
    for _ in range(12): stroke(e, 'INFLATE', ((300, 300), (310, 300)), size=60, strength=1)
    a = e.field(96); r = np.abs(e.positions()).max(); assert r > 1.07, r
    assert a[2] > first[2]
    for _ in range(12): assert e.undo()
    b = e.field(96); assert np.array_equal(snap(e), p) and np.array_equal(a[1], b[1]); z, y, x = np.mgrid[:96, :96, :96]; want = np.linalg.norm(np.stack([x, y, z], -1) * b[2] + b[1], axis=-1) - np.linalg.norm(p, axis=1).mean()
    assert np.abs(b[0] * b[2] - want).max() < 1.25 * b[2]
    for _ in range(12): assert e.redo()
    same(e.field(96), a)
    # Another level, and one that changes with it
    e = fresh(4); e.refresh(); e.field(96); e.set_level(3); view(e); e.field(96); stroke(e, 'INFLATE', at, strength=1); e.set_level(4); same(e.field(96), whole(e))


def test_boolean_volumes(): boolean_volumes(.8, .9)
def test_boolean_volumes_large_tool(): boolean_volumes(1.5, 1.5)
def test_boolean_volumes_small_tool(): boolean_volumes(.5, 1.2)


def boolean_volumes(*sizes):
    ball = 4 / 3 * np.pi; go = ball_with
    for r, d in [sizes]:
        c = lens(r, d); a = np.array([d, 0, 0]) @ np.linalg.qr(np.random.default_rng(2).normal(size=(3, 3)))[0]
        for flip in (False, True, 'sculpt'):
            for op, want in (('UNION', ball * (1 + r ** 3) - c), ('SUBTRACT', ball - c), ('INTERSECT', c)):
                q, p, v = go(op, r, a, flip); assert abs(v - want) < .012 * ball * max(1, r ** 3), (op, r, flip, v, want); assert parts(q, len(p)) == 1
                x, y = np.linalg.norm(p, axis=1), np.linalg.norm(p - a, axis=1) / r; assert np.minimum(abs(x - 1), abs(y - 1) * r).max() < .02, 'on one of the two surfaces'
                if op == 'SUBTRACT': assert y.min() > .97 and x.max() < 1.01
                if op == 'INTERSECT': assert y.max() < 1.03 and x.max() < 1.01


def test_boolean_shapes():
    S, Q = cube_sphere(48); ball = 4 / 3 * np.pi; C, K = CUBE; go = ball_with
    assert abs(go('SUBTRACT', .8, [.9, 0, 0], scale=-1)[2] - ball + lens(.8, .9)) < .05, 'mirrored tool'
    q, p, v = go('SUBTRACT', .5, [0, 0, 0]); assert parts(q, len(p)) == 2 and abs(v - ball * 7 / 8) < .05, 'a hollow'
    q, p, v = go('UNION', .5, [3, 0, 0]); assert parts(q, len(p)) == 2 and abs(v - ball * 9 / 8) < .05, 'apart'
    for size in (3, 500):  # a cube with one side through the middle, far out of the grid
        e = make(S, Q); m = np.eye(4); m[:3, :3] *= size; m[2, 3] = size; assert e.boolean(make(C, K), 'SUBTRACT', 100, m) == 1; q, p, v = solid(e); assert abs(v - ball / 2) < .03 and p[:, 2].max() < 1e-5
        e = make(S, Q); m[2, 3] = -size; e.boolean(make(C, K), 'INTERSECT', 100, m); q, p, v = solid(e); assert abs(v - ball / 2) < .03 and p[:, 2].max() < 1e-5
    e = make(C, K); m = np.diag([.5, .5, 2, 1]); e.boolean(make(C, K), 'SUBTRACT', 80, m); q, p, v = solid(e); assert parts(q, len(p)) == 1 and abs(v - 6) < .03, 'a square hole'
    c = S[Q].mean(1); f = make(S, Q[c[:, 2] < .8]); e = make(S, Q); m = np.eye(4); m[0, 3] = 1; e.boolean(f, 'SUBTRACT', 80, m); solid(e); assert abs(solid(e)[2] - ball + lens(.9999, 1)) < .15, 'an open tool is closed first'


def test_boolean_again():
    S, Q = cube_sphere(24); f = make(S, Q); e = fresh(4); assert e.remesh(100) == 1; a = snap(e); m = np.diag([.3, .3, .3, 1.]); m[0, 3] = 1; n = e.info['undo']
    assert e.boolean(f, 'SUBTRACT', 100, m) == 2 and e.info['undo'] == n + 1; q, p, v = solid(e); b = snap(e); old = {tuple(x) for x in a.tolist()}
    far = np.linalg.norm(b - [1, 0, 0], axis=1) > .4; assert far.sum() > 1000 and all(tuple(x) in old for x in b[far].tolist()), 'points far from the tool stay exactly'
    assert e.undo() and (snap(e) == a).all() and e.redo() and (snap(e) == b).all(); assert e.remesh(100) == 0; view(e); stroke(e, 'DRAW', size=40); assert e.remesh(100) == 2; solid(e)
    r = np.random.default_rng(9); e = fresh(4); e.remesh(64)
    for k in range(40):  # carve and add at random, as a sculptor would
        m = np.eye(4); m[:3, :3] = np.linalg.qr(r.normal(size=(3, 3)))[0] * r.uniform(.05, .5, 3); d = r.normal(size=3); m[:3, 3] = d / np.linalg.norm(d); before = solid(e)[2]; op = ('UNION', 'SUBTRACT')[k % 2]
        try: assert e.boolean(make(*CUBE) if k % 3 else f, op, 64, m) == 2
        except E.EngineError as x: assert 'overlap' in str(x); continue
        now = solid(e)[2]; assert (now > before - .02) if op == 'UNION' else (now < before + .02)
    m = np.eye(4); m[0, 3] = 1; before = solid(e)[2]; assert e.boolean(f, 'INTERSECT', 64, m) == 2; q, p, v = solid(e); assert 0 < v < before and np.linalg.norm(p - [1, 0, 0], axis=1).max() < 1.05


def test_boolean_in_place():
    """Only what is around the cut is made anew, and comes out as if all of it was. Also with strokes before, mask, polygroups and history."""
    S, Q = cube_sphere(24); ball, box = make(S, Q), make(*CUBE); r = np.random.default_rng(4); D = np.array([.5377, .6181, .5734])
    def same(a, b):  # a few points on the seam have two equally near places to go to
        p, q = (x[np.argsort(x @ D)] for x in (ordered(a), ordered(b))); assert len(p) == len(q) and a.info['faces'] == b.info['faces']; i = np.searchsorted(q @ D, p @ D); d = np.full(len(p), 9.)
        for k in range(-60, 60): d = np.minimum(d, np.linalg.norm(p - q[np.clip(i + k, 0, len(q) - 1)], axis=1))
        far = p[d > 2e-3]; assert len(far) < 150 and all(np.linalg.norm(q - x, axis=1).min() < .02 for x in far), len(far); assert abs(solid(a)[2] - solid(b)[2]) < 2e-3
        g, h = a.groups(), b.groups(); assert (g is None) == (h is None)
        if g is not None: assert (np.bincount(g, minlength=9) - np.bincount(h, minlength=9)).max() <= .02 * len(g) and set(np.unique(g)) == set(np.unique(h)); assert abs(a.mask_values().sum() - b.mask_values().sum()) < .01 * len(p)
    for k in range(9):
        op = ('SUBTRACT', 'UNION', 'INTERSECT')[k % 3]; m = np.eye(4); m[:3, :3] = np.linalg.qr(r.normal(size=(3, 3)))[0] * r.uniform(.1, .8, 3); d = r.normal(size=3); m[:3, 3] = d / np.linalg.norm(d); two = []
        for maps in (True, False):  # with data to carry over it is done the other way
            e = fresh(4); e.remesh(100); view(e)
            if k > 2: e.mask_shape(HALF); e.group_new(); e.mask_shape(HALF)
            if k > 5: stroke(e, 'HOOK', ((350, 350), (520, 420)), size=30, strength=1); stroke(e, 'CLAY')
            old, n = surface(e), e.info['undo']; assert e.boolean(box if k % 2 else ball, op, 100, m, maps=maps) == 2 and e.info['undo'] == n + 1; e.check(); new = surface(e)
            assert e.undo(); e.check(); assert (surface(e) == old).all(); assert e.redo(); e.check(); assert (surface(e) == new).all(); two.append(e)
        same(*two); moved = []
        for e in two:  # smoothing what was just made: the walls and a little around them
            a = {x.tobytes() for x in ordered(e)}; e.remesh(100, blur=20, history=1); e.check(); moved.append(sum(x.tobytes() not in a for x in ordered(e)))
        assert 0 < moved[0] < e.info['verts'] and abs(moved[0] - moved[1]) < .03 * moved[0] + 20, moved


def test_boolean_in_place_blocks():
    S, Q = cube_sphere(24); ball, box = make(S, Q), make(*CUBE); b = make(S, Q); b.remesh(200); V = solid(b)[2]  # Whole blocks inside and outside, and a cutter that reaches far out on every side.
    for op, size, at, v in (('SUBTRACT', .5, 0, lambda w: w - V / 8), ('UNION', .5, 3, lambda w: w + V / 8), ('UNION', 1.7, 0, lambda w: 1.7 ** 3 * V), ('INTERSECT', .5, 0, lambda w: V / 8), ('SUBTRACT', 500, 500, lambda w: w / 2), ('INTERSECT', 500, 500, lambda w: w / 2)):
        m = np.eye(4); m[:3, :3] *= size; m[2, 3] = at; e = fresh(5); e.remesh(200); old = surface(e); w = solid(e)[2]; assert e.boolean(box if size == 500 else ball, op, 200, m) == 2; e.check(); assert abs(solid(e)[2] - v(w)) < .004 * max(w, v(w)), (op, size, solid(e)[2], v(w)); e.undo(); e.check(); assert (surface(e) == old).all()
        e.redo(); e.check(); view(e); stroke(e, 'CLAY'); e.remesh(200); e.check(); solid(e)
    # What cannot be done changes nothing, and what makes no difference is no step.
    e = fresh(4); e.remesh(100); view(e); stroke(e, 'CLAY'); a, i = surface(e), e.info; far = np.eye(4); far[0, 3] = 5
    for op, m, why in (('SUBTRACT', far, 'overlap'), ('INTERSECT', far, 'overlap'), ('SUBTRACT', np.diag([3, 3, 3, 1.]), 'left')):
        try: e.boolean(ball, op, 100, m); assert False
        except E.EngineError as x: assert why in str(x)
        e.check(); assert (surface(e) == a).all() and e.info['undo'] == i['undo']
    e.remesh(100); a, n = surface(e), e.info['undo']; assert e.boolean(ball, 'UNION', 100, np.diag([.3, .3, .3, 1.])) == 0 and e.info['undo'] == n and (surface(e) == a).all()
    # A hollow that is filled again and opened again, with blocks that change sides more than once.
    m = np.diag([.45, .45, .45, 1.]); states = [surface(e)]
    for op in ('SUBTRACT', 'UNION', 'SUBTRACT', 'UNION'): assert e.boolean(ball, op, 100, m) == 2; e.check(); states.append(surface(e))
    for f, l in ((e.undo, states[-2::-1]), (e.redo, states[1:])) * 2:
        for x in l: assert f(); e.check(); assert (surface(e) == x).all()


def whole(e, bent=False):
    """Checks any closed mesh: every edge once each way. Returns volume, places and corners per face."""
    cv, off = e.base_topology(); n = np.diff(off); f = np.repeat(np.arange(len(n)), n); x = np.arange(len(cv)) + 1; x[off[1:] - 1] = off[:-1]; N = e.info['verts']; a, b = cv.astype(np.int64), cv[x].astype(np.int64); assert (a != b).all()
    d = np.sort(a * N + b); assert (d == np.sort(b * N + a)).all(), 'open'; assert len(np.unique(d)) == len(d), 'an edge twice'; e.check()
    p = ordered(e).astype(float); assert np.isfinite(p).all(); i = np.nonzero((np.arange(len(cv)) > off[f]) & (np.arange(len(cv)) + 1 < off[f + 1]))[0]; return np.einsum('ij,ij->i', p[cv[off[f][i]]], np.cross(p[cv[i]], p[cv[i + 1]])).sum() / 6, p, n


def at(size=1, place=(0, 0, 0), rot=None): m = np.eye(4); m[:3, :3] = (np.eye(3) if rot is None else rot) @ np.diag(np.broadcast_to(size, 3)); m[:3, 3] = place; return m
def flat_ball(n=16, s=1, place=(0, 0, 0)): S, Q = cube_sphere(n); f = np.concatenate([Q[:, :3], Q[:, [0, 2, 3]]]); return (S * s + np.array(place)).astype(np.float32), f
def several(*m): o = np.cumsum([0] + [len(p) for p, _ in m]); return make(np.concatenate([p for p, _ in m]).astype(np.float32), [list(np.array(f) + k) for (_, q), k in zip(m, o) for f in q])


def test_exact_flat_against_flat():
    """Boxes that share sides, edges and corners: volumes are exact, and nothing without thickness is left."""
    box = lambda: make(*CUBE)
    for m, both in ((at(.5, (0, 0, .5)), 1), (at((.5, .5, 1)), 2), (at(.5, (.5, .5, .5)), 1), (at(1, (1, 0, 0)), 4), (at(1, (0, 0, 2)), 0), (at(1, (2, 2, 0)), 0), (at(.5, (.25, .25, .25)), 1), (at(1), 8), (at((1, 1, .5)), 4), (at((-1, .5, .5), (0, .5, .5)), 2)):
        tool = 8 * abs(np.linalg.det(m[:3, :3]))
        for op, want in (('SUBTRACT', 8 - both), ('UNION', 8 + tool - both), ('INTERSECT', both)):
            e = box(); n = e.info['undo']
            try: r = e.exact(box(), op, m)
            except E.EngineError as x: assert op != 'UNION' and (want == 0 or both == 0), (op, str(x)); assert e.info['undo'] == n and whole(e)[0] == 8; continue
            v, p, _ = whole(e); assert abs(v - want) < 1e-5, (op, v, want); assert np.abs(p).max() < 3.001 and e.info['undo'] == n + r


def test_exact_keeps_both_surfaces():
    """Points away from the seam are those of the sculpt and of the tool, bit by bit. Undo and redo give back the same."""
    S, Q = cube_sphere(100); e = fresh(4); e.remesh(150); a = surface(e); old = {x.tobytes() for x in ordered(e)}; m = at(.5, (.9, 0, 0)); assert e.exact(make(S, Q), 'SUBTRACT', m) == 1; v, p, n = whole(e)
    T = (S * .5 + np.array([.9, 0, 0], np.float32)).astype(np.float32); T = S.astype(np.float32) * np.float32(.5) + np.array([.9, 0, 0], np.float32); tool = {x.tobytes() for x in T}; now = {x.tobytes() for x in ordered(e)}
    deep = np.linalg.norm(T, axis=1) < .97; far = np.linalg.norm(ordered(make(S, Q)) * 0 + 0, axis=1); assert deep.sum() > 1000 and len({x.tobytes() for x in T[deep]} & now) > .999 * deep.sum(); assert len(old & now) > .6 * len(old); rest = [np.frombuffer(x, np.float32) for x in now - old - tool]; assert len(rest) and max(min(abs(np.linalg.norm(x - [.9, 0, 0]) - .5), 1) for x in rest) < 1e-3, 'all others are on the seam'
    b = surface_any(e); assert e.undo() and (surface(e) == a).all() and e.redo() and (surface_any(e) == b).all(); view(e); stroke(e, 'CLAY'); e.check(); assert e.remesh(150) and solid(e)[2] < v + .1


def surface_any(e): cv, off = e.base_topology(); return np.c_[ordered(e)[cv], np.repeat(np.diff(off), np.diff(off))]


def test_exact_random():
    """Balls and boxes at any place: what is taken away and what is left add up. Many cuts in a row stay closed."""
    r = np.random.default_rng(1); turn_ = lambda: np.linalg.qr(r.normal(size=(3, 3)))[0]; P, F = flat_ball(); ball, box = lambda: make(P, F), lambda: make(CUBE[0], [t for q in CUBE[1] for t in (q[:3], [q[0], q[2], q[3]])]); V = {ball: whole(ball())[0], box: 8}
    for k in range(40):
        a, b = (ball, box)[k % 2], (ball, box)[k // 2 % 2]; m = at(r.uniform(.2, 1, 3), r.uniform(-.8, .8, 3), turn_()); v = {}
        for op in ('UNION', 'SUBTRACT', 'INTERSECT'): e = a(); e.exact(b(), op, m); v[op] = whole(e)[0]
        assert abs(v['SUBTRACT'] + v['INTERSECT'] - V[a]) < 1e-5 and abs(v['UNION'] + v['INTERSECT'] - V[a] - V[b] * abs(np.linalg.det(m[:3, :3]))) < 1e-5, k
    e = make(*cube_sphere(24))
    for k in range(40): d = r.normal(size=3); e.exact((ball, box)[k % 2](), ('SUBTRACT', 'UNION')[k // 2 % 2], at(r.uniform(.1, .4, 3), d / np.linalg.norm(d), turn_())); whole(e)


def test_exact_fills_crowded_faces():
    """A flat side with many points nearly on one circle: filling it once went on forever."""
    e = make(*cube_sphere(19)); e.remesh(47); m = np.array([[0, .75, 0, .75], [1, 0, 0, -.125], [0, 0, .875, .375], [0, 0, 0, 1]])
    a = whole(e)[0]; assert e.exact(make(*CUBE), 'UNION', m) == 1; v = whole(e)[0]; assert max(a, 5.25) < v < a + 5.25


def test_exact_on_a_lattice():
    """Remeshed sculpts have their points in rows: tools that run along them, between them, and the same sculpt again."""
    def grid(at_=60): e = make(*CUBE); e.remesh(at_); return e
    w = whole(grid())[0]
    for tool, m in ((make(*CUBE), at(.5, (0, 0, .5))), (make(*CUBE), at(.5, (1 / 60, 1 / 30, .5))), (grid(), at(1, (1 / 30, 1 / 15, .1))), (grid(), at(1, (.013, 0, 0))), (grid(40), at(1)), (grid(), at((1, 1, .5), (0, 0, 1)))):
        v = {}
        for op in ('SUBTRACT', 'INTERSECT', 'UNION'): e = grid(); e.exact(tool, op, m); v[op] = whole(e)[0]
        assert abs(v['SUBTRACT'] + v['INTERSECT'] - w) < 2e-4 and abs(v['UNION'] - v['SUBTRACT'] - whole(tool)[0] * abs(np.linalg.det(m[:3, :3]))) < 2e-4, v
    e = grid(); assert fails(e.exact, grid(), 'SUBTRACT') and e.exact(grid(), 'INTERSECT') in (0, 1)


def test_exact_tools_of_all_kinds():
    """Parts that reach into each other, hollows, open, mirrored and inside out tools, ngons, and one that crosses itself."""
    box = lambda: make(*CUBE); P, F = flat_ball(24); V = whole(make(P, F))[0]; m = at(.5); cut = lambda t, m=m: (lambda e: (e.exact(t, 'SUBTRACT', m), 8 - whole(e)[0])[1])(box())
    assert abs(cut(make(P, F)) - V / 8) < 1e-5 and abs(cut(make(P, F[:, ::-1])) - V / 8) < 1e-5 and abs(cut(make(P, F), at((-.5, .5, .5))) - V / 8) < 1e-5; assert abs(cut(several((P, F), flat_ball(8, .3))) - V / 8) < 1e-5, 'one within the other'
    eyes = several((P, F), flat_ball(10, .3, (.4, .3, .9)), flat_ball(10, .3, (-.4, .3, .9))); one = make(P, F); one.exact(make(*flat_ball(10, .3, (.4, .3, .9))), 'UNION'); one.exact(make(*flat_ball(10, .3, (-.4, .3, .9))), 'UNION'); assert abs(cut(eyes) - whole(one)[0] / 8) < 1e-5
    p, q = flat_ball(8, .5); assert abs(cut(several((P, F), (p, q[:, ::-1]))) - V / 8 + whole(make(p, q))[0] / 8) < 1e-5, 'a hollow'
    z = P[F].mean(1)[:, 2]; a = cut(make(P, F[z < .8]), at(.5, (0, 0, 1))); assert abs(a - V / 16) < 1e-4, 'the open side is away'; assert .9 < cut(make(P, F[z < .8])) / (V / 8) < 1
    ring = np.array([[np.cos(t), np.sin(t), z] for z in (-1, 1) for t in np.arange(6) * np.pi / 3], np.float32); ngon = lambda: make(ring, [[5, 4, 3, 2, 1, 0], [6, 7, 8, 9, 10, 11]] + [[i, (i + 1) % 6, (i + 1) % 6 + 6, i + 6] for i in range(6)]); assert abs(cut(ngon(), at((.5, .5, 1))) - .5 * 2.598076) < 1e-5
    e = ngon(); e.exact(make(*CUBE), 'SUBTRACT', at(.3, (0, 0, 1))); assert abs(whole(e)[0] - 2 * 2.598076 + .3 ** 3 * 4) < 1e-5
    t = np.arange(40) / 40 * 2 * np.pi; c = np.c_[np.sin(t), np.sin(2 * t), 0 * t]; d = np.gradient(c, axis=0); d /= np.linalg.norm(d, axis=1)[:, None]; s = np.cross(d, [0, 0, 1]); tube = np.concatenate([c + .15 * (s * np.cos(u) + np.array([0, 0, 1]) * np.sin(u)) for u in np.arange(8) * np.pi / 4]).astype(np.float32)
    knot = make(tube, [[j * 40 + i, j * 40 + (i + 1) % 40, (j + 1) % 8 * 40 + (i + 1) % 40, (j + 1) % 8 * 40 + i] for j in range(8) for i in range(40)]); e = box(); n = e.info['undo']
    try: e.exact(knot, 'SUBTRACT', at(.8, (0, 0, 1))); assert False
    except E.EngineError as x: assert 'crosses itself' in str(x) and e.info['undo'] == n


def test_exact_carries():
    """Mask, polygroups, the numbers of the old mesh, values between them, and the sharp seam. Levels become one."""
    S, Q = cube_sphere(24); ball = make(S, Q); e = fresh(3); e.mask_shape(HALF); e.group_new(); e.mask_shape(HALF); old = e.positions().copy(); c0 = e.base_topology()[0]; assert e.exact(ball, 'SUBTRACT', at(.4, (0, 0, 1)), maps=True) == 1 and e.info['levels'] == 1; whole(e)
    g = e.groups(); assert set(np.unique(g)) == {1, 2, 3}; k = e.mask_values(); assert k.min() == 0 and k.max() == 1; assert e.undo() and e.info['levels'] == 4; assert (e.positions() == old).all()
    p0, q0 = cube_sphere(20); e = make(p0, q0); p0, c0 = ordered(e), e.base_topology()[0]; e.exact(ball, 'SUBTRACT', at(.4, (0, 0, 1)), maps=True); p = ordered(e); v, c, f = e.reconstruct_map(); to, ids, w = e.cut_mix(0); plain = np.ones(len(p), bool); plain[to] = False; plain &= v >= 0; assert (p0[v[plain]] == p[plain]).all() and (v < 0).sum() > 100 and (f < 0).sum() > 100
    mix = sum(p0[ids[:, i]] * np.where(ids[:, i] < 0, 0, w[:, i])[:, None] for i in range(3)); assert len(to) > 20 and np.abs(mix - p[to]).max() < 1e-5; cv = e.base_topology()[0]; to, ids, w = e.cut_mix(1); mix = sum(p0[c0[ids[:, i]]] * np.where(ids[:, i] < 0, 0, w[:, i])[:, None] for i in range(3)); assert np.abs(mix - p[cv[to]]).max() < 1e-5
    whole_ = c >= 0; whole_[to] = False; assert (p0[c0[c[whole_]]] == p[cv[whole_]]).all(); n = e.get_sharp(); assert n > 20; e.set_sharp(np.array([[0, 1]])); assert e.get_sharp() == 1


def test_boolean_carries_and_refuses():
    S, Q = cube_sphere(24); f = make(S, Q); m = np.diag([.5, .5, .5, 1.]); m[0, 3] = 1
    e = fresh(3); shape = [(300, 0), (600, 0), (600, 600), (300, 600)]; e.mask_shape(shape); e.group_new(); e.mask_shape(shape); e.layer_add('A'); assert e.boolean(f, 'SUBTRACT', 100, m, maps=True) == 1
    q, p, v = solid(e); g = e.groups(); c = p[q].mean(1); d = np.linalg.norm(c - [1, 0, 0], axis=1); assert e.info['levels'] == 1 and set(np.unique(g)) == {1, 2, 3} and (g[d < .505] == 3).mean() > .95 and (g[d > .54] < 3).all()
    k = e.mask_values(); y = np.linalg.norm(p - [1, 0, 0], axis=1); assert (k[(y > .54) & (p[:, 0] > .1)] == 1).all() and (k[p[:, 0] < -.1] == 0).all()
    e = fresh(3); p = snap(e); view(e); i = e.info; far = np.eye(4); far[0, 3] = 5; huge = np.diag([1e7, 1e7, 1e7, 1]); flat = make(np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], np.float32), [[0, 1, 2, 3]])
    for x in ((f, 'SUBTRACT', 64, far), (f, 'INTERSECT', 64, far), (f, 'SUBTRACT', 64, np.diag([3, 3, 3, 1.])), (f, 'UNION', 64, huge), (f, 'SUBTRACT', 64, huge), (flat, 'SUBTRACT', 64), (f, 'SUBTRACT', 64, np.zeros((4, 4))), (f, 'UNION', 64, np.full((4, 4), np.nan)), (e, 'UNION', 64)):
        assert fails(e.boolean, *x), x[1:]; assert (snap(e) == p).all() and e.info['undo'] == i['undo'] and e.info['level'] == i['level']


def test_wire_lines():
    """Every level of the wireframe is the edges of that coarser level, each drawn once."""
    co, q = cube_sphere(5); e = make(co, q)
    for _ in range(4): e.divide()
    def globals_():  # chunk vertices -> positions, which are unique
        n = e.chunk_sizes(); off = np.concatenate([[0], np.cumsum(n)]).astype(np.int64); a = np.empty((off[-1], 4), np.float32)
        e.update_draw(len(n)); e.fill_verts(np.arange(len(n), dtype=np.int32), off[:-1].copy(), a)
        _, inv = np.unique(a[:, :3], axis=0, return_inverse=True); return off, inv.reshape(-1)
    off, ids = globals_(); chunks = len(off) - 1; base = len(q) * 2  # edges of a closed quad mesh
    def pairs(level, part):
        r = [np.sort(ids[off[c] + p[part]], 1) for c in range(chunks) for p in [e.wire_lines(c, level)]]
        return np.concatenate(r)
    for k in range(5):
        piece = 1 << max(0, k - 1); total = np.concatenate([pairs(k, i) for i in range(5 - k)]); assert len(np.unique(total, axis=0)) == len(total), 'a line is drawn twice'
        for i in range(5 - k):  # lines of level l are 2^l edges long and drawn in pieces
            l = 4 - i; n = lambda l: base * 4 ** (4 - l) * 2 ** l if l < 5 else 0
            assert len(pairs(k, i)) == (n(l) - n(l + 1)) // piece, (k, l)
    for d in (300, 600, 2400):  # more pixels: finer level
        c, k, w = e.wire(MVP, (0, 0, 1, 0), d, d, chunks); gap = w * 2.0 ** k; assert len(c) and (gap > 4).all() and ((gap <= 8) | (k == 0)).all()
    # A matrix stored in columns, as Blender's are, means the same.
    P = np.array([[1.4, 0, 0, 0], [0, 0, 2.3, 0], [0, 1, 0, 3.9], [0, 1, 0, 4]]); cam = (0, -4, 0, 1)
    for f in (e.wire, e.visible):
        x, y = (f(m, cam, 600, 600, chunks) for m in (P, np.asfortranarray(P))); assert len(x[0]) and all((i == j).all() for i, j in zip(x, y))
    assert len(e.wire(MVP, (0, 0, 1, 0), 20, 20, chunks)[0]) == 0, 'too small for lines'
    # Hidden faces take their lines with them, and the border keeps its own.
    e.set_view(MVP, 600, 600); assert e.hide_shape([(150, 150), (420, 150), (420, 420), (150, 420)], keep=False); _, state = e.hide_state(chunks)
    see = [c for c in range(chunks) if state[c] < 2]; assert (state == 1).any()
    key = lambda x: set(map(tuple, np.sort(x, 1).tolist())); lines = np.concatenate([ids[off[c] + np.concatenate(e.wire_lines(c, 0))] for c in see])
    tris = np.concatenate([ids[off[c] + e.visible_tris(c)] for c in see]); edges = key(np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]]))
    assert len(key(lines)) == len(lines) == len(edges) - len(tris) // 2 and key(lines) <= edges  # all but the diagonals


def test_wire_lines_of_other_faces():
    """Triangles, ngons and open borders: all edges, once."""
    co = np.array([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (2, 0, 0), (2, 1, 0), (1.5, 2, 0)], np.float32)
    faces = [(0, 1, 2, 3), (1, 4, 2), (4, 5, 6, 2)]; e = make(co, faces); a, = e.wire_lines(0, 0)
    assert len(a) == len({frozenset((f[i], f[i - 1])) for f in faces for i in range(len(f))}) == 9


def turn(deg, axis=2, at=(0, 0, 0), move=(0, 0, 0), scale=1):
    """4x4: rotate and scale around a point, then move."""
    a, m = np.radians(deg), np.eye(4); i, j = [k for k in range(3) if k != axis]
    m[i, i] = m[j, j] = np.cos(a); m[i, j] = -np.sin(a); m[j, i] = np.sin(a)
    m[:3, :3] *= scale; m[:3, 3] = np.array(at) - m[:3, :3] @ at + move
    return m


def apply(m, p): return p @ m[:3, :3].T + m[:3, 3]


def test_transform():
    e = fresh(3); p = snap(e); m = turn(30, 1, (.2, 0, 0), (.1, .2, .3), 1.2); undo = e.info['undo']
    assert e.transform_begin((.2, 0, 0)); e.transform_to(turn(80)); e.refresh(); e.transform_to(m); e.refresh(); assert e.stroke_end() > 0
    q = snap(e); close(q, apply(m, p), 1e-6); close(e.normals(), ref_normals(e), 2e-3); assert e.info['undo'] == undo + 1
    e.undo(); assert (snap(e) == p).all(); e.redo(); assert (snap(e) == q).all(); e.undo()
    e.transform_begin((0, 0, 0)); e.transform_to(m); e.stroke_end(True); assert (snap(e) == p).all() and e.info['undo'] == undo; e.transform_to(m); assert (snap(e) == p).all(), 'only while one runs'
    # Lower levels follow, and the higher ones keep their detail.
    e.set_level(1); a = snap(e); e.transform_begin((0, 0, 0)); e.transform_to(m); e.stroke_end(); close(snap(e), apply(m, a), 1e-6); e.set_level(3); close(snap(e), apply(m, p), 2e-3)


def test_transform_mask_and_hidden():
    e = fresh(3); e.mask_shape([(300, 0), (600, 0), (600, 600), (300, 600)]); [e.mask('BLUR') for _ in range(3)]; p, k = snap(e), e.mask_values().copy(); assert ((k > .01) & (k < .99)).any()
    m = turn(40, 1, move=(-.5, 0, 0)); assert e.transform_begin((-.5, 0, 0)); e.transform_to(m); e.stroke_end(); q = snap(e)
    close(q, p + (apply(m, p) - p) * (1 - k[:, None]), 1e-6); assert (q[k == 1] == p[k == 1]).all(); e.undo()
    c = e.free_center(); f = p[k < .5]; close(c, (f.min(0) + f.max(0)) / 2)
    e.mask('CLEAR'); close(e.free_center(), np.zeros(3), 1e-6); e.hide_shape([(300, 0), (600, 0), (600, 600), (300, 600)], False); assert e.info['hidden']; assert e.free_center()[0] < -.4
    e.transform_begin((-.5, 0, 0)); e.transform_to(m); e.stroke_end(); moved = np.abs(snap(e) - p).max(1) > 1e-7; assert moved.any() and p[moved][:, 0].max() < .1 and not moved[p[:, 0] > .1].any()
    e.undo(); e.mask('FILL'); assert not e.transform_begin((0, 0, 0)) and e.free_center() is None; assert (snap(e) == p).all() and e.stroke_end() == 0


def test_transform_symmetry():
    for sym, f in ((1, (-1, 1, 1)), (2, (1, -1, 1)), (4, (1, 1, -1))):
        e = fresh(2); p = snap(e); ax = sym >> 1 if sym < 4 else 2; m = turn(20, (ax + 1) % 3, move=(.05, .06, .07)); at = np.zeros(3); at[ax] = -.5
        e.transform_begin(at, sym); e.transform_to(m); e.stroke_end(); q = snap(e); near = p[:, ax] < -1e-3; far = p[:, ax] > 1e-3; mid = ~near & ~far
        close(q[near], apply(m, p[near]), 1e-6); close(q[far], apply(m, p[far] * f) * f, 1e-6); assert mid.any() and (q[mid, ax] == p[mid, ax]).all()


def test_transform_into_a_layer():
    e = fresh(3); p = snap(e); uid = e.layer_add('A'); e.transform_begin((0, 0, 0)); m = turn(25, 0, move=(0, .2, 0)); e.transform_to(m); e.stroke_end(); q = snap(e); close(q, apply(m, p), 1e-6)
    e.layer_visible(uid, False); close(snap(e), p, 1e-6); e.layer_visible(uid, True); close(snap(e), q, 2e-6); e.layer_strength(uid, .5); close(snap(e), (p + q) / 2, 2e-6)


def test_edge_at():
    co = np.array([(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], np.float32)
    e = make(co, [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]); view(e)
    ends = lambda a: sorted(map(tuple, np.round(a, 3).tolist()))
    assert ends(e.edge_at(495, 320, 14, 30)) == [(1, -1, 1), (1, 1, 1)] and ends(e.edge_at(505, 320, 14, 30)) == [(1, -1, 1), (1, 1, 1)], 'inside, and just beside it'
    assert e.edge_at(300, 300, 14, 30) is None and e.edge_at(560, 300, 14, 30) is None
    # On a dense mesh plain edges do not count, borders do.
    e = fresh(4, 6); assert e.edge_at(300, 300, 14, 30) is None
    e.mask_shape([(300, 0), (600, 0), (600, 600), (300, 600)]); a = e.edge_at(306, 340, 14, 30); assert a is not None and np.abs(a[:, 0]).max() < .1 and (a[:, 2] > .8).all(), a
    e.group_new(); assert not e.has_mask(); a = e.edge_at(306, 340, 14, 30); assert a is not None and np.abs(a[:, 0]).max() < .1; assert e.edge_at(400, 300, 14, 30) is None


def main():
    names = [n for n in globals() if n.startswith('test_')]
    pick = sys.argv[1:]
    if not pick:  # six processes, each with every sixth test
        import subprocess
        ps = [subprocess.Popen([sys.executable, __file__, *names[i::6]], env={**os.environ, 'NS_THREADS': '4'}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for i in range(6)]
        out = [p.communicate()[0] for p in ps]
        bad = sum(p.returncode != 0 for p in ps)
        print('\n'.join(l for o in out for l in o.splitlines() if not l.startswith('ENGINE TESTS')))
        ran = sum(l.startswith(('PASS', 'FAIL')) for o in out for l in o.splitlines())
        bad = bad or ran != len(names)
        print(f'ENGINE TESTS: {"FAILED" if bad else "all passed"} ({ran} of {len(names)} ran)')
        return bad
    bad = 0
    for n in names:
        if pick and n not in pick: continue
        t = time.perf_counter()
        try: globals()[n](); r = 'PASS'
        except Exception as ex:
            import traceback
            r = 'FAIL'; bad += 1
            tb = traceback.extract_tb(ex.__traceback__)
            r += f' {type(ex).__name__}: {ex} @ ' + ' < '.join(f'{f.lineno}' for f in reversed(tb))
        print(f'{r[:4]} {n} {time.perf_counter() - t:.2f}s {r[4:]}')
    print(f'ENGINE TESTS: {"FAILED " + str(bad) if bad else "all passed"}')
    return bad


if __name__ == '__main__':
    sys.exit(1 if main() else 0)
