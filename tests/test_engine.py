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
    e = fresh(5); n = e.info['chunks']; assert e.lods() == 3
    v = e.chunk_sizes(); off = np.concatenate([[0], np.cumsum(v)]).astype(np.int64)
    buf = np.empty((off[-1], 4), np.float32); e.fill_verts(np.arange(n, dtype=np.int32), off, buf)
    for lod in (1, 2):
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
    for b in ('DRAW', 'CLAY', 'MOVE', 'INFLATE', 'CREASE', 'SMOOTH'):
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
        out = {'DRAW': 1, 'CLAY': 1, 'INFLATE': 1, 'CREASE': -1}.get(b)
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


def test_symmetry():
    for b in ('DRAW', 'CLAY', 'MOVE', 'INFLATE', 'CREASE', 'SMOOTH', 'MASK'):
        for pts in (((350, 330), (420, 360)), ((300, 330), (310, 330)), ((280, 300), (330, 340))):
            e = fresh(2); p0 = snap(e)
            # Pair each vertex with its mirror through the undeformed sphere.
            a = np.arange(len(p0))
            m = np.concatenate([((p0[i:i + 256, None] * [-1, 1, 1] - p0[None]) ** 2).sum(-1).argmin(1)
                                for i in range(0, len(p0), 256)])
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


def test_random_soak():
    """Random operations; undoing everything returns to the start, redoing returns to the end."""
    for seed in range(6):
        r = np.random.default_rng(seed); e = fresh(2); start = snap(e); base_undo = e.info['undo']
        for _ in range(60):
            view(e); o = r.integers(0, 12); L = e.layers()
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
            assert np.isfinite(e.positions()).all()
        e.set_level(e.info['levels'] - 1); end = snap(e)
        while e.undo(): 
            if e.info['undo'] == base_undo: break
        e.set_level(e.info['levels'] - 1); close(snap(e), start, 2e-5)
        while e.redo(): pass
        e.set_level(e.info['levels'] - 1); close(snap(e), end, 2e-5)


def main():
    names = [n for n in globals() if n.startswith('test_')]
    pick = sys.argv[1:]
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
