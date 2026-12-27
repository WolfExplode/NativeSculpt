// NativeSculpt - GPL-3.0-or-later
// Topology and geometry of one subdivision level.
//
// Faces are ordered so that any aligned contiguous range is spatially compact, and vertices are
// numbered by first use. A chunk is a face range; it owns the contiguous vertex range first used
// by its faces, so strokes, undo, layers and uploads all work on plain sub-arrays.
#pragma once
#include "common.h"

constexpr int CHUNK_FACES = 8192;
constexpr int LODS = 4;  // index buffers: every face, then 4, 16 and 64 faces drawn as one

struct Edge {
  int v0, v1, f0, f1;  // f1: -1 boundary, -2 non-manifold
};

struct Chunk {
  int f0 = 0, f1 = 0, v0 = 0, v1 = 0;
  int ntri = 0;
  std::vector<int> foreign;  // drawn vertices owned by other chunks, earlier ones unless the level is loose
  std::vector<int> owners;   // the chunks those belong to
  std::vector<std::pair<int, int>> outer;  // own vertex, face of another chunk that uses it
  int r0 = 0, room = 0;      // where the rows of its vertices are in vf. Only once Level::vn is there
  int deadF = 0, deadV = 0;  // places without a face or vertex, see Level::loose
  bool owns(int v) const { return v >= v0 && v < v1; }
  V3 lo{}, hi{};             // bounds of all drawn vertices
  V3 axis{0, 0, 1};          // cone containing all face normals
  float cutoff = 1;          // sine of its half angle, 1 when wider than a hemisphere
  float edge = 0;            // mean face width
};

struct Box {
  V3 lo, hi;
  void add(const Box &b) {
    lo = {std::min(lo.x, b.lo.x), std::min(lo.y, b.lo.y), std::min(lo.z, b.lo.z)};
    hi = {std::max(hi.x, b.hi.x), std::max(hi.y, b.hi.y), std::max(hi.z, b.hi.z)};
  }
};

struct Dyna;

struct Level {
  int nv = 0, nf = 0, nc = 0;
  bool quads = true;
  Buf<int> fv;    // corner -> vertex
  Buf<int> foff;  // only when !quads
  Buf<int> vfo, vf;
  // Once a part of the level was replaced (see patch.h) it is loose: chunks keep their place, and have places without
  // a face or vertex in them. Such a face has four times the same corner, such a vertex no faces and vn 0. The rows in
  // vf then no longer follow each other, so vn has their lengths. nv and nf count all places. Most operations need a
  // packed level: see pack().
  bool loose = false, roomy = false;  // roomy: arrays get room to grow
  Buf<uint8_t> vn;
  int liveV = 0, liveF = 0;       // only when loose
  int vfEnd = 0;                  // end of the rows in vf
  bool numbered = true;           // orig* are up to date. Of a loose level: the number without the empty places, or -1
  bool mixed = false;             // the vertices have other numbers than by place, which Blender's mesh may have already
  std::vector<uint8_t> since;     // per chunk: something may have moved since the last remesh
  std::vector<uint8_t> topo;      // per chunk: other faces than when it was last drawn with OpenGL
  int ve(int v) const { return vn.empty() ? vfo[v + 1] : vfo[v] + vn[v]; }
  bool dead(int f) const { return loose && fv[(size_t)f * 4] == fv[(size_t)f * 4 + 1]; }
  bool gone(int64_t v) const { return loose && !vn[v]; }
  int verts() const { return loose ? liveV : nv; }
  int faces() const { return loose ? liveF : nf; }
  size_t more(size_t n) const { return roomy ? n / 8 + 65536 : 0; }
  // Numbers for Blender, which knows no empty places.
  void number() {
    if (numbered) return;
    numbered = true;
    origV.grow(nv); origF.grow(nf); origC.grow((size_t)nf * 4);
    size_t k = ch.size();
    std::vector<int> v(k + 1, 0), f(k + 1, 0);
    for (size_t c = 0; c < k; c++) { v[c + 1] = v[c] + ch[c].v1 - ch[c].v0 - ch[c].deadV; f[c + 1] = f[c] + ch[c].f1 - ch[c].f0 - ch[c].deadF; }
    pfor((int)k, 1, [&](int c) {
      int a = v[c], b = f[c];
      for (int i = ch[c].v0; i < ch[c].v1; i++) origV[i] = gone(i) ? -1 : a++;
      for (int i = ch[c].f0; i < ch[c].f1; i++) {
        bool no = dead(i);
        origF[i] = no ? -1 : b;
        for (int j = 0; j < 4; j++) origC[(size_t)i * 4 + j] = no ? -1 : b * 4 + j;
        b += !no;
      }
    });
  }
  // How the neighbours of a vertex are found. 0: they are the next corner in each of its faces.
  // 1: they need the full search in ring(). 2: same, on an open rim (more neighbours than faces).
  Buf<uint8_t> vk;
  Buf<int> eo;    // first edge owned by vertex (edges with v == min endpoint)
  Buf<Edge> e;
  Buf<int> bn;    // two boundary neighbours per vertex, or -1 (only when subdivided)
  Buf<uint32_t> src;  // child vertex -> parent entity (2 bit type, 30 bit index)
  Buf<int> cV;        // parent vertex -> this level's vertex
  Buf<int> origF;     // levels 0 and 1: face -> base face in Blender order
  Buf<int> origV;     // level 0: vertex -> Blender vertex
  Buf<int> origC;     // level 0: corner -> Blender corner
  std::vector<int> tri;  // level 0 ngons: triangle corners, by face
  std::vector<int> trio;
  std::vector<std::pair<int, int>> sharp;  // level 0: edges that are to look sharp in Blender, lower vertex first

  Buf<V3> P, N, D, inj;
  Buf<float> M;
  std::vector<Chunk> ch;
  // Bounds again, close together in memory, and of every 32 chunks in a row: each dab asks for them.
  std::vector<Box> box, group;
  std::vector<uint8_t> regroup;  // groups with a changed chunk
  std::vector<uint8_t> draw;    // needs normals + upload
  std::vector<uint8_t> up;      // vertices changed since the last upload to OpenGL
  std::vector<uint8_t> refield; // and since the last distanceField()
  std::vector<uint8_t> dirtyD;  // D no longer matches P
  float edgeLen = 0;
  bool closed = false;
  int lods = 1;  // index buffers available, up to LODS

  // P must be rebuilt from the level below. PART: only where `moved` says that level changed.
  enum { FRESH, ALL, PART };
  int stale = FRESH;
  std::vector<uint8_t> moved;  // per chunk: P changed since the level above was last in step with it
  bool touched = false;    // P changed since it was last in sync with the level below
  bool maskStale = false, maskTouched = false;
  std::shared_ptr<Dyna> dyn;  // made by a remesh: what the next one needs
  // Per chunk, empty where it is all 0: for each vertex the number of the step that sculpted it last * 256, + 128 when it
  // was polished since then, + how much it was blurred since then. A remesh smooths by it.
  std::vector<Buf<uint32_t>> hist;
  uint32_t histAt(int v) const {
    if (hist.empty()) return 0;
    thread_local int last = 0;
    if (last >= (int)ch.size() || v < ch[last].v0 || v >= ch[last].v1) last = chunkOf(v);
    return hist[last].empty() ? 0 : hist[last][v - ch[last].v0];
  }
  Buf<uint32_t> &histOf(int c) {  // hist has a place for each chunk already
    if (hist[c].empty()) hist[c].zalloc(ch[c].v1 - ch[c].v0);
    return hist[c];
  }
  void setHist(const Buf<uint32_t> &h) {
    hist.clear();
    hist.resize(ch.size());
    pfor((int)ch.size(), 1, [&](int c) { for (int v = ch[c].v0; v < ch[c].v1; v++) if (h[v]) histOf(c)[v - ch[c].v0] = h[v]; });
  }

  int fbeg(int f) const { return quads ? f * 4 : foff[f]; }
  int fend(int f) const { return quads ? f * 4 + 4 : foff[f + 1]; }
  int chunkOf(int v) const {
    int a = 0, b = (int)ch.size() - 1;
    while (a < b) {
      int m = (a + b + 1) / 2;
      if (ch[m].v0 <= v) a = m; else b = m - 1;
    }
    return a;
  }
  size_t bytes() const {
    size_t s = 0;
    for (auto &h : hist) s += h.bytes();
    return s + fv.bytes() + foff.bytes() + vfo.bytes() + vf.bytes() + vk.bytes() + vn.bytes() + origF.bytes() + eo.bytes() + e.bytes() +
           bn.bytes() + src.bytes() + cV.bytes() + P.bytes() + N.bytes() + D.bytes() + inj.bytes() + M.bytes();
  }

  void buildVertexFaces() {
    vn.clear();
    vfo.zalloc(nv + 1, more(nv));
    if (nc > 1 << 18) {  // the same on several threads
      pblocks(nf, 65536, [&](int64_t a, int64_t b) { for (int c = fbeg((int)a), e = fend((int)b - 1); c < e; c++) _InterlockedIncrement((long *)&vfo[fv[c] + 1]); });
      for (int v = 0; v < nv; v++) vfo[v + 1] += vfo[v];
      vf.alloc(nc, more(nc));
      Buf<int> pos(nv);
      pcopy(pos.p, vfo.p, nv * sizeof(int));
      pblocks(nf, 65536, [&](int64_t a, int64_t b) { for (int f = (int)a; f < b; f++) for (int c = fbeg(f), e = fend(f); c < e; c++) vf[_InterlockedExchangeAdd((long *)&pos[fv[c]], 1)] = f; });
      pblocks(nv, 65536, [&](int64_t a, int64_t b) {
        for (int64_t v = a; v < b; v++) if (!std::is_sorted(vf.p + vfo[v], vf.p + vfo[v + 1])) std::sort(vf.p + vfo[v], vf.p + vfo[v + 1]);
      });
      return;
    }
    for (int c = 0; c < nc; c++) vfo[fv[c] + 1]++;
    for (int v = 0; v < nv; v++) vfo[v + 1] += vfo[v];
    vf.alloc(nc, more(nc));
    Buf<int> pos(nv);
    std::memcpy(pos.p, vfo.p, nv * sizeof(int));
    for (int f = 0; f < nf; f++)
      for (int c = fbeg(f), e2 = fend(f); c < e2; c++) vf[pos[fv[c]]++] = f;
  }

  // Unique neighbours of v, in face order. Returns count.
  template <class Vec> void ring(int v, Vec &out) const {
    out.clear();
    for (int k = vfo[v]; k < ve(v); k++) {
      int f = vf[k], b = fbeg(f), n = fend(f) - b;
      for (int i = 0; i < n; i++)
        if (fv[b + i] == v) {
          int a = fv[b + (i + 1) % n], c = fv[b + (i + n - 1) % n];
          if (std::find(out.begin(), out.end(), a) == out.end()) out.push_back(a);
          if (std::find(out.begin(), out.end(), c) == out.end()) out.push_back(c);
        }
    }
  }

  bool rim(int v) const { return vk[v] == 2; }
  int nextCorner(int f, int v) const {
    if (quads) {
      const int *q = fv.p + (size_t)f * 4;
      return q[q[0] == v ? 1 : q[1] == v ? 2 : q[2] == v ? 3 : 0];
    }
    int b = fbeg(f), n = fend(f) - b, i = 0;
    while (fv[b + i] != v) i++;
    return fv[b + (i + 1) % n];
  }
  // Calls f(w) once for every vertex that shares an edge with v.
  template <class F> void eachNb(int v, F &&f) const {
    if (!vk[v]) {
      for (int k = vfo[v]; k < ve(v); k++) f(nextCorner(vf[k], v));
      return;
    }
    std::vector<int> r;
    ring(v, r);
    for (int w : r) f(w);
  }
  void buildVertexKinds() {
    vk.alloc(nv, more(nv));
    pblocks(nv, 65536, [&](int64_t a, int64_t b) {
      std::vector<int> r;
      for (int v = (int)a; v < b; v++) vertexKind(v, r);
    });
  }
  void vertexKind(int v, std::vector<int> &r) {
      int nx[8], pv[8];
      {
        int n = ve(v) - vfo[v];
        bool plain = n <= 8;
        for (int k = 0; k < n && plain; k++) {
          int f = vf[vfo[v] + k], s = fbeg(f), m = fend(f) - s, i = 0;
          while (fv[s + i] != v) i++;
          nx[k] = fv[s + (i + 1) % m];
          pv[k] = fv[s + (i + m - 1) % m];
          for (int j = 0; j < k; j++) plain &= nx[j] != nx[k] && pv[j] != pv[k];
        }
        for (int k = 0; k < n && plain; k++) plain = std::find(pv, pv + n, nx[k]) != pv + n;
        if (plain) { vk[v] = 0; return; }
        ring(v, r);
        vk[v] = (int)r.size() == n ? 1 : 2;
      }
  }

  // eo: first edge owned by each vertex. The edges of v go to its higher neighbours, in eachNb order.
  void buildEdgeOffsets() {
    if (!eo.empty()) return;
    eo.zalloc((size_t)nv + 1);
    pblocks(nv, 65536, [&](int64_t a, int64_t b) {
      for (int v = (int)a; v < b; v++) {
        int n = 0;
        eachNb(v, [&](int w) { n += w > v; });
        eo[v + 1] = n;
      }
    });
    for (int v = 0; v < nv; v++) eo[v + 1] += eo[v];
  }
  void buildEdges() {
    if (!e.empty()) return;
    buildEdgeOffsets();
    e.alloc(eo[nv]);
    pblocks(nv, 65536, [&](int64_t a, int64_t b) {
      for (int v = (int)a; v < b; v++) {
        int id = eo[v];
        eachNb(v, [&](int w) {
          if (w <= v) return;
          Edge ed{v, w, -1, -1};
          int cnt = 0;
          for (int q = vfo[v]; q < ve(v); q++) {
            int f = vf[q], fb = fbeg(f), n = fend(f) - fb;
            for (int i = 0; i < n; i++) {
              int x = fv[fb + i], y = fv[fb + (i + 1) % n];
              if ((x == v && y == w) || (x == w && y == v)) {
                if (cnt == 0) ed.f0 = f;
                else if (cnt == 1) ed.f1 = f;
                cnt++;
              }
            }
          }
          if (cnt > 2) ed.f1 = -2;
          e[id++] = ed;
        });
      }
    });
  }
  void dropEdges() { e.clear(); eo.clear(); bn.clear(); }
  int findEdge(int a, int b) const {
    if (a > b) std::swap(a, b);
    for (int k = eo[a]; k < eo[a + 1]; k++)
      if (e[k].v1 == b) return k;
    return -1;
  }
  void buildBoundary() {
    if (!bn.empty()) return;
    bn.alloc((size_t)nv * 2);
    pblocks((int64_t)nv * 2, 1 << 20, [&](int64_t a, int64_t b) { std::fill(bn.p + a, bn.p + b, -1); });
    // bn = {-1,-1}: interior. {-2,-2}: fixed point. Otherwise two boundary neighbours.
    auto add = [&](int v, int w) {
      int *q = bn.p + 2 * (size_t)v;
      if (q[0] == -1) q[0] = w;
      else if (q[0] >= 0 && q[1] == -1) q[1] = w;
      else q[0] = q[1] = -2;
    };
    for (size_t i = 0; i < e.size(); i++)
      if (e[i].f1 < 0) { add(e[i].v0, e[i].v1); add(e[i].v1, e[i].v0); }
    for (int v = 0; v < nv; v++)
      if (bn[2 * (size_t)v] >= 0 && bn[2 * (size_t)v + 1] == -1) bn[2 * (size_t)v] = bn[2 * (size_t)v + 1] = -2;
  }

  // Renumber vertices by first use over the face order. Returns newIndex[old]; unused go last.
  Buf<int> renumber(int total) {
    Buf<int> m;
    m.alloc(total, more(total));
    if (nc > 1 << 18) {  // the same on several threads: a vertex gets its number at the first corner that uses it
      constexpr int BLOCK = 1 << 17;
      Buf<int> first(total);
      pblocks(total, 1 << 18, [&](int64_t a, int64_t b) { std::fill(first.p + a, first.p + b, INT32_MAX); });
      pblocks(nc, BLOCK, [&](int64_t a, int64_t b) {
        for (int c = (int)a; c < b; c++) {
          long *x = (long *)&first[fv[c]], o = *(volatile long *)x;
          while (c < o) { long g = _InterlockedCompareExchange(x, c, o); if (g == o) break; o = g; }
        }
      });
      std::vector<int> n(nc / BLOCK + 2);
      pblocks(nc, BLOCK, [&](int64_t a, int64_t b) { int k = 0; for (int64_t c = a; c < b; c++) k += first[fv[c]] == c; n[a / BLOCK + 1] = k; });
      for (size_t i = 1; i < n.size(); i++) n[i] += n[i - 1];
      pblocks(nc, BLOCK, [&](int64_t a, int64_t b) { int k = n[a / BLOCK]; for (int64_t c = a; c < b; c++) if (first[fv[c]] == c) m[fv[c]] = k++; });
      pblocks(nc, BLOCK, [&](int64_t a, int64_t b) { for (int64_t c = a; c < b; c++) fv[c] = m[fv[c]]; });
      int k = n.back();
      if (k < total) for (int v = 0; v < total; v++) if (first[v] == INT32_MAX) m[v] = k++;
      nv = total;
      return m;
    }
    pblocks(total, 1 << 20, [&](int64_t a, int64_t b) { std::fill(m.p + a, m.p + b, -1); });
    int k = 0;
    for (int c = 0; c < nc; c++) {
      int &x = m[fv[c]];
      if (x < 0) x = k++;
      fv[c] = x;
    }
    for (int v = 0; v < total; v++)
      if (m[v] < 0) m[v] = k++;
    nv = total;
    return m;
  }

  void buildChunks(const std::vector<int> &bounds) {
    int n = (int)bounds.size() - 1;
    ch.clear();
    ch.resize(n);
    box.assign(n, {});
    group.assign((n + 31) / 32, {});
    regroup.assign(group.size(), 1);
    Buf<int> maxv(n);
    pfor(n, 1, [&](int i) {
      Chunk &c = ch[i];
      c.f0 = bounds[i];
      c.f1 = bounds[i + 1];
      int m = -1, nt = 0;
      for (int k = fbeg(c.f0); k < fend(c.f1 - 1); k++) m = std::max(m, fv[k]);
      if (tri.empty()) nt = (fend(c.f1 - 1) - fbeg(c.f0)) - 2 * (c.f1 - c.f0);
      else nt = trio[c.f1] - trio[c.f0];
      c.ntri = nt;
      maxv[i] = m;
    });
    int v = 0;
    for (int i = 0; i < n; i++) {
      ch[i].v0 = v;
      v = std::max(v, maxv[i] + 1);
      ch[i].v1 = v;
    }
    ch[n - 1].v1 = nv;  // loose vertices
    pfor(n, 1, [&](int i) {
      Chunk &c = ch[i];
      for (int k = fbeg(c.f0); k < fend(c.f1 - 1); k++)
        if (fv[k] < c.v0) c.foreign.push_back(fv[k]);
      std::sort(c.foreign.begin(), c.foreign.end());
      c.foreign.erase(std::unique(c.foreign.begin(), c.foreign.end()), c.foreign.end());
      for (int v : c.foreign) if (c.owners.empty() || v >= ch[c.owners.back()].v1) c.owners.push_back(chunkOf(v));
    });
    pfor(n, 1, [&](int i) {
      Chunk &c = ch[i];
      for (int v = c.v0; v < c.v1; v++)
        for (int k = vfo[v]; k < ve(v); k++) if (vf[k] < c.f0 || vf[k] >= c.f1) c.outer.push_back({v, vf[k]});
    });
    moved.assign(n, 0);
    since.assign(n, 1);
    topo.assign(n, 0);
    draw.assign(n, 1);
    up.assign(n, 1);
    refield.assign(n, 1);
    std::atomic<bool> open{false};
    pblocks(nv, 65536, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) if (rim((int)v)) { open = true; return; }
    });
    closed = !open;
    dirtyD.assign(n, 0);
  }

  V3 faceNormal(int f) const {
    if (quads) {
      const int *q = fv.p + (size_t)f * 4;
      return cross(P[q[2]] - P[q[0]], P[q[3]] - P[q[1]]);
    }
    int s = foff[f], n = foff[f + 1] - s;
    V3 o = P[fv[s]], sum{0, 0, 0};
    for (int i = 1; i + 1 < n; i++) sum += cross(P[fv[s + i]] - o, P[fv[s + i + 1]] - o);
    return sum;
  }
  // Calls f(first, last) for the groups of chunks that pass test(box).
  template <class Test, class F> void eachGroup(Test &&test, F &&f) {
    for (size_t g = 0; g < group.size(); g++) {
      if (regroup[g]) {
        regroup[g] = 0;
        group[g] = box[g * 32];
        for (size_t i = g * 32 + 1; i < std::min(ch.size(), g * 32 + 32); i++) group[g].add(box[i]);
      }
      if (test(group[g])) f((int)g * 32, (int)std::min(ch.size(), g * 32 + 32));
    }
  }
  void chunkBounds(int i) {
    Chunk &c = ch[i];
    __m128 lo = _mm_set1_ps(1e30f), hi = _mm_set1_ps(-1e30f);
    auto ext = [&](const V3 &q) { __m128 p = load3(q); lo = _mm_min_ps(p, lo); hi = _mm_max_ps(p, hi); };
    if (c.deadV) { for (int v = c.v0; v < c.v1; v++) if (vn[v]) ext(P[v]); }
    else for (int v = c.v0; v < c.v1; v++) ext(P[v]);
    for (int v : c.foreign) ext(P[v]);
    c.lo = get3(lo);
    c.hi = get3(hi);
    box[i] = {c.lo, c.hi};
    regroup[i / 32] = 1;
  }
  // Normals, bounds and facing of one chunk, from positions only.
  void chunkNormals(int i) {
    Chunk &c = ch[i];
    int f0 = c.f0, n = c.f1 - c.f0;
    int m = c.v1 - c.v0;
    thread_local Buf<__m128> FN, sum;
    if ((int)FN.n < n + 4) FN.alloc(n + 4);
    if ((int)sum.n < m + 4) sum.alloc(m + 4);
    std::memset(sum.p, 0, (m + 4) * sizeof(__m128));
    __m128 s = _mm_setzero_ps();
    for (int f = 0; f < n; f++) {
      __m128 q;
      if (quads) {  // the same as faceNormal
        const int *i4 = fv.p + (size_t)(f0 + f) * 4;
        __m128 a = _mm_sub_ps(load3(P[i4[2]]), load3(P[i4[0]])), b = _mm_sub_ps(load3(P[i4[3]]), load3(P[i4[1]]));
        constexpr int YZX = _MM_SHUFFLE(3, 0, 2, 1);
        q = _mm_sub_ps(_mm_mul_ps(a, _mm_shuffle_ps(b, b, YZX)), _mm_mul_ps(_mm_shuffle_ps(a, a, YZX), b));
        q = _mm_shuffle_ps(q, q, YZX);
        for (int k = 0; k < 4; k++) if (c.owns(i4[k])) sum[i4[k] - c.v0] = _mm_add_ps(sum[i4[k] - c.v0], q);
      } else {
        q = set3(faceNormal(f0 + f));
        for (int k = fbeg(f0 + f), e2 = fend(f0 + f); k < e2; k++) if (c.owns(fv[k])) sum[fv[k] - c.v0] = _mm_add_ps(sum[fv[k] - c.v0], q);
      }
      FN[f] = q;
      s = _mm_add_ps(s, q);
    }
    c.axis = norm(get3(s));
    __m128 ax = _mm_set1_ps(c.axis.x), ay = _mm_set1_ps(c.axis.y), az = _mm_set1_ps(c.axis.z);
    __m128 areas = _mm_setzero_ps(), least = _mm_set1_ps(1), zero = _mm_setzero_ps(), one = _mm_set1_ps(1);
    for (int f = n; f < ((n + 3) & ~3); f++) FN[f] = zero;
    for (int f = 0; f < n; f += 4) {
      __m128 x = FN[f], y = FN[f + 1], z = FN[f + 2], w = FN[f + 3];
      _MM_TRANSPOSE4_PS(x, y, z, w);
      __m128 l = _mm_sqrt_ps(_mm_add_ps(_mm_add_ps(_mm_mul_ps(x, x), _mm_mul_ps(y, y)), _mm_mul_ps(z, z)));
      __m128 d = _mm_add_ps(_mm_add_ps(_mm_mul_ps(x, ax), _mm_mul_ps(y, ay)), _mm_mul_ps(z, az));
      __m128 some = _mm_cmpgt_ps(l, zero);
      areas = _mm_add_ps(areas, l);
      least = _mm_min_ps(least, _mm_blendv_ps(one, _mm_div_ps(d, _mm_blendv_ps(one, l, some)), some));
    }
    alignas(16) float a4[4], m4[4];
    _mm_store_ps(a4, areas);
    _mm_store_ps(m4, least);
    float area = a4[0] + a4[1] + a4[2] + a4[3], mn = std::min(std::min(m4[0], m4[1]), std::min(m4[2], m4[3]));
    c.cutoff = mn <= 0.05f ? 1.0f : std::sqrt(1 - mn * mn);
    c.edge = std::sqrt(0.5f * area / std::max(1, n - c.deadF));
    for (auto &o : c.outer) sum[o.first - c.v0] = _mm_add_ps(sum[o.first - c.v0], set3(faceNormal(o.second)));
    __m128 tiny = _mm_set1_ps(1e-37f);
    int v = 0;
    for (; v + 4 < m; v += 4) {  // stores reach into the next vertex, so the last ones are done singly
      __m128 x = sum[v], y = sum[v + 1], z = sum[v + 2], w = sum[v + 3];
      _MM_TRANSPOSE4_PS(x, y, z, w);
      __m128 l2 = _mm_add_ps(_mm_add_ps(_mm_mul_ps(x, x), _mm_mul_ps(y, y)), _mm_mul_ps(z, z));
      __m128 ok = _mm_cmpgt_ps(l2, tiny), i = _mm_div_ps(one, _mm_sqrt_ps(_mm_blendv_ps(one, l2, ok)));
      x = _mm_and_ps(ok, _mm_mul_ps(x, i));
      y = _mm_and_ps(ok, _mm_mul_ps(y, i));
      z = _mm_blendv_ps(one, _mm_mul_ps(z, i), ok);
      w = zero;
      _MM_TRANSPOSE4_PS(x, y, z, w);
      float *o = &N[c.v0 + v].x;
      _mm_storeu_ps(o, x); _mm_storeu_ps(o + 3, y); _mm_storeu_ps(o + 6, z); _mm_storeu_ps(o + 9, w);
    }
    for (; v < m; v++) N[c.v0 + v] = norm(get3(sum[v]));
    chunkBounds(i);
  }
  void allNormals() {
    if (N.empty()) N.alloc(nv, more(nv));
    pfor((int)ch.size(), 1, [&](int i) { chunkNormals(i); });
  }
  // Adds the chunks that use vertices of the marked ones.
  std::vector<uint8_t> withUsers(const std::vector<uint8_t> &in) const {
    std::vector<uint8_t> r = in;
    for (size_t c = 0; c < ch.size(); c++)
      if (!r[c]) for (int o : ch[c].owners) if (in[o]) { r[c] = 1; break; }
    return r;
  }
  // Positions changed in the marked chunks: flag every chunk whose normals or bounds follow from
  // them (1), and those that only draw such a vertex (2). now: bring normals up to date here.
  void surfaceChanged(const std::vector<uint8_t> &hit, bool now) {
    std::vector<uint8_t> use = withUsers(hit), nrm = use;
    for (size_t c = 0; c < ch.size(); c++) if (use[c]) for (int o : ch[c].owners) nrm[o] = 1;
    std::vector<uint8_t> all = withUsers(nrm);
    if (now) pfor((int)ch.size(), 1, [&](int c) { if (nrm[c]) chunkNormals(c); });
    for (size_t c = 0; c < ch.size(); c++) {
      if (nrm[c]) draw[c] = now ? 2 : 1;
      else if (all[c] && !draw[c]) draw[c] = 2;
    }
  }
  void redrawAll() { for (auto &d : draw) if (!d) d = 2; }  // same normals
  bool hasMask() const {
    std::atomic<bool> any{false};
    pblocks((int64_t)M.n, 1 << 18, [&](int64_t a, int64_t b) {
      if (any) return;
      for (int64_t i = a; i < b; i++) if (M.p[i] != 0) { any = true; return; }
    });
    return any;
  }
  void measureEdge() {
    double s = 0;
    int64_t k = 0, step = std::max(1, nf / 20000);
    for (int64_t f = 0; f < nf; f += step) {
      if (dead((int)f)) continue;
      int b = fbeg((int)f);
      s += len(P[fv[b + 1]] - P[fv[b]]);
      k++;
    }
    edgeLen = (float)(s / std::max<int64_t>(1, k));
  }
};

struct Frame {
  V3 t, b, n;
  V3 toLocal(V3 d) const { return {dot(d, t), dot(d, b), dot(d, n)}; }
  V3 toWorld(V3 d) const { return t * d.x + b * d.y + n * d.z; }
};

inline V3 faceCenter(const Level &A, const V3 *P, int f) {
  int b = A.fbeg(f), n = A.fend(f) - b;
  V3 s{0, 0, 0};
  for (int i = 0; i < n; i++) s += P[A.fv[b + i]];
  return s * (1.0f / n);
}

// Catmull-Clark position of a child vertex. FC: optional precomputed parent face centres.
inline V3 evalS(const Level &A, const V3 *P, const V3 *FC, uint32_t src) {
  auto fc = [&](int f) { return FC ? FC[f] : faceCenter(A, P, f); };
  uint32_t type = src >> 30;
  int i = (int)(src & 0x3fffffffu);
  if (type == 2) return fc(i);
  if (type == 1) {
    const Edge &e = A.e[i];
    V3 m = P[e.v0] + P[e.v1];
    if (e.f1 < 0) return m * 0.5f;
    return (m + fc(e.f0) + fc(e.f1)) * 0.25f;
  }
  const int *q = A.bn.p + 2 * (size_t)i;
  if (q[0] == -2) return P[i];
  if (q[0] >= 0) return P[i] * 0.75f + (P[q[0]] + P[q[1]]) * 0.125f;
  int nf = A.ve(i) - A.vfo[i];
  if (nf < 3 || A.rim(i)) return P[i];
  V3 F{0, 0, 0}, R{0, 0, 0};
  for (int k = A.vfo[i]; k < A.ve(i); k++) F += fc(A.vf[k]);
  A.eachNb(i, [&](int w) { R += P[w]; });
  float n = (float)nf, inv = 1.0f / n;
  // (F + 2E + (n-3)v)/n with E the mean edge midpoint = (v + R/n)/2
  return (F * inv + R * inv + P[i] * (n - 2)) * inv;
}

inline Frame evalFrame(const Level &A, const V3 *P, const V3 *N, uint32_t src) {
  uint32_t type = src >> 30;
  int i = (int)(src & 0x3fffffffu);
  V3 n, t;
  if (type == 2) {
    int b = A.fbeg(i), k = A.fend(i) - b;
    n = {0, 0, 0};
    for (int j = 0; j < k; j++) n += N[A.fv[b + j]];
    t = P[A.fv[b + 1]] - P[A.fv[b]];
  } else if (type == 1) {
    const Edge &e = A.e[i];
    n = N[e.v0] + N[e.v1];
    t = P[e.v1] - P[e.v0];
  } else {
    n = N[i];
    t = A.ve(i) > A.vfo[i] ? P[A.nextCorner(A.vf[A.vfo[i]], i)] - P[i] : V3{1, 0, 0};
  }
  Frame f;
  f.n = norm(n);
  V3 b = cross(f.n, t);
  if (!(len2(b) > 1e-12f * len2(t)) || !(len2(b) > 1e-37f)) b = cross(f.n, std::fabs(f.n.x) < 0.7f ? V3{1, 0, 0} : V3{0, 1, 0});
  f.b = norm(b);
  f.t = cross(f.b, f.n);
  return f;
}
