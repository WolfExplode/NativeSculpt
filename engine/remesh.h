// NativeSculpt - GPL-3.0-or-later
// DynaMesh-style remeshing: a new mesh of even quads around the volume of the old one.
//
// Space is divided by a lattice of points, each inside or outside the sculpt. A point is inside where
// the surface winds around it, so parts that overlap become one. Every lattice edge with one end inside
// makes one quad, and every cell such edges surround gets a point: one per sheet of surface through it,
// which keeps the mesh closed and manifold. The points are then laid onto the old surface.
//
// The lattice is remembered. When the sculpt is remeshed again at the same resolution, the lattice only
// changes near the points that were sculpted, and all other points and faces stay exactly as they are.
//
// A second mesh, the tool, can be added, subtracted or intersected on the way: each lattice point is
// tested against both, and the new surface is laid onto whichever of the two is there.
#pragma once
#include <array>

// What a level made by a remesh remembers about it. Never changed once made.
struct Dyna {
  int res = 0;
  float h = 0;             // distance between lattice points, which lie at (i + 0.5) * h
  int o[3]{}, n[3]{};      // the grid of blocks: first block, and number of blocks
  Buf<int> top;            // block -> its number, or -1 when all outside, -2 when all inside
  Buf<uint64_t> S;         // 8 words per block, one per z, bit y * 8 + x: point is inside
  Buf<int> base;           // first vertex of each block
  Buf<uint16_t> first;     // and of each cell, from there
  Buf<int> id;             // in that order: the vertices of the level
  Buf<V3> P;               // positions right after the remesh
  size_t bytes() const { return top.bytes() + S.bytes() + base.bytes() + first.bytes() + id.bytes() + P.bytes(); }
};

// How the surface runs through a cell, by which of its corners are inside (bit x + 2y + 4z).
// Edge a * 4 + u + 2v runs along axis a; u and v are its place on the next two axes.
struct CellTable {
  uint8_t n[256]{};        // sheets
  uint8_t of[256][12]{};   // edge -> sheet
  uint8_t twice[256]{};    // sides (axis * 2 + end) where one sheet passes two times
  V3 mid[256][4]{};        // middle of each sheet, in cells
  static int corner(int a, int along, int u, int v) { return along << a | u << (a + 1) % 3 | v << (a + 2) % 3; }
  CellTable() {
    for (int c = 0; c < 256; c++) {
      auto in = [&](int k) { return c >> k & 1; };
      int up[12];
      for (int i = 0; i < 12; i++) up[i] = i;
      auto root = [&](int i) { while (up[i] != i) i = up[i]; return i; };
      auto cut = [&](int a, int u, int v) { return in(corner(a, 0, u, v)) != in(corner(a, 1, u, v)); };
      int pair[6][2][2], np[6]{};
      for (int a = 0; a < 3; a++)
        for (int s = 0; s < 2; s++) {
          // The side of the cell across axis a. Its edges run along b (at both ends of d) and d.
          int b = (a + 1) % 3, d = (a + 2) % 3, side = a * 2 + s;
          // Edge along b: next axes are d, a. Along d: a, b.
          auto eb = [&](int atd) { return b * 4 + atd + 2 * s; };
          auto ed = [&](int atb) { return d * 4 + s + 2 * atb; };
          bool cb[2] = {cut(b, 0, s), cut(b, 1, s)}, cd[2] = {cut(d, s, 0), cut(d, s, 1)};
          int e[4], n = 0;
          for (int k = 0; k < 2; k++) { if (cb[k]) e[n++] = eb(k); if (cd[k]) e[n++] = ed(k); }
          auto join = [&](int x, int y) { up[root(x)] = root(y); pair[side][np[side]][0] = x; pair[side][np[side]++][1] = y; };
          if (n == 2) join(e[0], e[1]);
          if (n == 4)  // two corners inside, across from each other: keep them connected
            for (int q = 0; q < 4; q++) {
              int y = q & 1, z = q >> 1;  // corner at y on b, z on d
              if (!in(s << a | y << b | z << d)) join(eb(z), ed(y));
            }
        }
      int num[12];
      for (int &x : num) x = -1;
      int cnt[4]{};
      for (int e = 0; e < 12; e++) {
        int a = e / 4, u = e & 1, v = e >> 1 & 1;
        if (!cut(a, u, v)) continue;
        int r = root(e);
        if (num[r] < 0) num[r] = n[c]++;
        int k = of[c][e] = (uint8_t)num[r];
        float p[3];
        p[a] = 0.5f; p[(a + 1) % 3] = (float)u; p[(a + 2) % 3] = (float)v;
        mid[c][k] += V3{p[0], p[1], p[2]};
        cnt[k]++;
      }
      for (int k = 0; k < n[c]; k++) mid[c][k] = mid[c][k] * (1.0f / cnt[k]);
      for (int s = 0; s < 6; s++) if (np[s] == 2 && root(pair[s][0][0]) == root(pair[s][1][0])) twice[c] |= 1 << s;
    }
  }
};

struct Remesher {
  static constexpr int MARGIN = 2;  // lattice steps around the surface that get blocks
  static constexpr double FINE = 2048;
  Session &s;
  Level &B;
  const CellTable &T;
  std::shared_ptr<Dyna> d = std::make_shared<Dyna>();
  std::shared_ptr<Dyna> old;  // the lattice so far, when only a part changes
  float h, inv;
  int nb = 0;
  std::vector<int> at;       // block number -> place in the grid
  Buf<uint8_t> uni;          // grid place without a block: is it inside
  struct Cap { int v[2]; int mid, face; };
  std::vector<Cap> cap;      // triangles closing the holes of the old mesh
  std::vector<V3> capP;
  Buf<int> tface, tfirst;    // only when !B.quads: triangle -> face, and its number within that
  int nt = 0;                // triangles without caps
  bool flip = false;
  // The tool, in the space of the sculpt. Its triangles come after the caps, its vertices after theirs.
  enum Op { NONE = -1, UNION, SUBTRACT, INTERSECT };
  Op op = NONE;
  std::vector<V3> toolP;
  std::vector<int> toolT;    // three per triangle, facing the way the new surface does there
  Buf<uint64_t> inTool;      // like S, for the tool

  Remesher(Session &s, const CellTable &t) : s(s), B(s.L()), T(t) {}

  // ---------------------------------------------------------------- the old surface
  void listTris() {
    if (B.quads) { nt = B.nf * 2; return; }
    Buf<int> k(B.nf + 1);
    k[0] = 0;
    for (int f = 0; f < B.nf; f++) k[f + 1] = k[f] + (B.tri.empty() ? B.fend(f) - B.fbeg(f) - 2 : B.trio[f + 1] - B.trio[f]);
    nt = k[B.nf];
    tface.alloc(nt);
    tfirst.alloc(nt);
    pblocks(B.nf, 16384, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b; f++) for (int t = k[f]; t < k[f + 1]; t++) { tface[t] = (int)f; tfirst[t] = t - k[f]; } });
  }
  int own() const { return nt + (int)cap.size(); }
  int tris() const { return own() + (int)(toolT.size() / 3); }
  int faceOf(int t) const { return t >= own() ? -1 : t >= nt ? cap[t - nt].face : B.quads ? t >> 1 : tface[t]; }
  void corners(int t, int v[3]) const { corners(B.P.p, t, v); }
  void corners(const V3 *P, int t, int v[3]) const {  // from nv on: middle of a cap, then the tool
    if (t >= own()) { for (int i = 0; i < 3; i++) v[i] = B.nv + (int)capP.size() + toolT[(size_t)(t - own()) * 3 + i]; return; }
    if (t >= nt) { auto &c = cap[t - nt]; v[0] = c.v[0]; v[1] = c.v[1]; v[2] = B.nv + c.mid; return; }
    if (B.quads) {
      const int *q = B.fv.p + (size_t)(t >> 1) * 4;
      int k = len2(P[q[2]] - P[q[0]]) <= len2(P[q[3]] - P[q[1]]) ? 0 : 1;  // the shorter diagonal, as a mirror image does
      v[0] = q[k]; v[1] = q[1 + k + (t & 1)]; v[2] = q[(2 + k + (t & 1)) & 3];
      return;
    }
    int f = tface[t], k = tfirst[t];
    if (!B.tri.empty()) { for (int i = 0; i < 3; i++) v[i] = B.tri[(size_t)(B.trio[f] + k) * 3 + i]; return; }
    const int *q = B.fv.p + B.fbeg(f);
    v[0] = q[0]; v[1] = q[1 + k]; v[2] = q[2 + k];
  }
  V3 at3(const V3 *P, int v) const { if (v < B.nv) return P[v];
    size_t i = (size_t)(v - B.nv);
    return i < capP.size() ? capP[i] : toolP[i - capP.size()];
  }
  // Close holes. All open edges of one hole, or of a tangle of them, get a triangle to their middle.
  void closeHoles() {
    B.buildEdges();
    struct Rim { int a, b, face; };
    std::vector<Rim> r;
    for (size_t i = 0; i < B.e.size(); i++) {
      const Edge &e = B.e[i];
      int net = 0, face = e.f0;
      for (int k = B.vfo[e.v0]; k < B.vfo[e.v0 + 1]; k++) {
        int f = B.vf[k], b = B.fbeg(f), n = B.fend(f) - b;
        for (int j = 0; j < n; j++) {
          int x = B.fv[b + j], y = B.fv[b + (j + 1) % n];
          if (x == e.v0 && y == e.v1) net++;
          if (x == e.v1 && y == e.v0) net--;
        }
      }
      for (; net > 0; net--) r.push_back({e.v1, e.v0, face});
      for (; net < 0; net++) r.push_back({e.v0, e.v1, face});
    }
    B.dropEdges();
    std::unordered_map<int, int> up;
    std::function<int(int)> root = [&](int v) {
      auto i = up.find(v);
      if (i == up.end()) { up[v] = v; return v; }
      while (i->second != i->first) i = up.find(i->second);
      return i->first;
    };
    for (auto &e : r) { int a = root(e.a), b = root(e.b); up[a] = b; }
    std::unordered_map<int, int> num;
    std::vector<int> cnt;
    for (auto &e : r) {
      int g = root(e.a);
      auto i = num.find(g);
      if (i == num.end()) { i = num.emplace(g, (int)capP.size()).first; capP.push_back({0, 0, 0}); cnt.push_back(0); }
      capP[i->second] += B.P[e.a] + B.P[e.b];
      cnt[i->second] += 2;
      cap.push_back({{e.a, e.b}, i->second, e.face});
    }
    for (size_t i = 0; i < capP.size(); i++) capP[i] = capP[i] * (1.0f / cnt[i]);
  }

  // m: from the space of the tool to that of the sculpt, three rows of four. After flip and h are known.
  void loadTool(Session &from, const float *m, Op o) {
    Remesher c(from, T);
    c.listTris();
    c.closeHoles();
    size_t n = (size_t)c.tris();
    if (n + own() > INT32_MAX / 4) throw std::runtime_error("the other object is too dense");
    op = o;
    toolP.resize((size_t)c.B.nv + c.capP.size());
    V3 lo{1e30f, 1e30f, 1e30f}, hi = lo * -1.0f;
    for (size_t i = 0; i < toolP.size(); i++) {
      V3 p = c.at3(c.B.P.p, (int)i);
      p = {m[0] * p.x + m[1] * p.y + m[2] * p.z + m[3], m[4] * p.x + m[5] * p.y + m[6] * p.z + m[7], m[8] * p.x + m[9] * p.y + m[10] * p.z + m[11]};
      if (!(std::fabs(p.x * inv) < 2e5f && std::fabs(p.y * inv) < 2e5f && std::fabs(p.z * inv) < 2e5f))  // keeps winding() within 64 bits
        throw std::runtime_error("the other object is too large or too far away for this resolution");
      toolP[i] = p;
      lo = {std::min(lo.x, p.x), std::min(lo.y, p.y), std::min(lo.z, p.z)};
      hi = {std::max(hi.x, p.x), std::max(hi.y, p.y), std::max(hi.z, p.z)};
    }
    toolT.resize(n * 3);
    double vol = 0, sum = 0;
    for (size_t t = 0; t < n; t++) {
      int *v = &toolT[t * 3];
      c.corners((int)t, v);
      V3 x = (toolP[v[0]] - toolP[0]) * inv, y = (toolP[v[1]] - toolP[0]) * inv, z = (toolP[v[2]] - toolP[0]) * inv, k = cross(y - x, z - x);
      vol += (double)dot(x, k) / 6;
      sum += ((double)std::fabs(k.x) + std::fabs(k.y) + std::fabs(k.z)) * 0.5;
    }
    double size = (double)std::max(hi.x - lo.x, std::max(hi.y - lo.y, hi.z - lo.z)) * inv;
    if (!(std::fabs(vol) > size * size * size * 1e-9)) throw std::runtime_error("the other object has no volume");
    if (op == UNION && sum > 60000000) throw std::runtime_error("this would make too many faces: choose a lower resolution");
    if ((vol < 0) != toolTurned()) for (size_t t = 0; t < n; t++) std::swap(toolT[t * 3 + 1], toolT[t * 3 + 2]);
  }
  bool toolTurned() const { return flip != (op == SUBTRACT); }

  // ---------------------------------------------------------------- the lattice
  // In lattice steps from the first point of the grid.
  V3 grid(V3 p) const { return {p.x * inv - 0.5f - d->o[0] * 8, p.y * inv - 0.5f - d->o[1] * 8, p.z * inv - 0.5f - d->o[2] * 8}; }
  size_t place(int x, int y, int z) const { return ((size_t)z * d->n[1] + y) * d->n[0] + x; }
  // Calls f(place) for the blocks within m steps of a triangle, more or less.
  template <class F> void blocksAt(V3 a, V3 b, V3 c, float m, F &&f) const {
    int lo[3], hi[3];
    int64_t n = 1;
    for (int k = 0; k < 3; k++) {
      float x = (&a.x)[k], y = (&b.x)[k], z = (&c.x)[k];
      lo[k] = std::max(0, (int)std::floor((std::min(x, std::min(y, z)) - m) * 0.125f));
      hi[k] = std::min(d->n[k] - 1, (int)std::floor((std::max(x, std::max(y, z)) + m) * 0.125f));
      n *= std::max(0, hi[k] - lo[k] + 1);
    }
    V3 N{0, 0, 0};
    float D = 0, R = 0;
    if (n > 8) {
      N = cross(b - a, c - a);
      D = dot(N, a);
      R = (std::fabs(N.x) + std::fabs(N.y) + std::fabs(N.z)) * (4 + m) * 1.001f;
    }
    for (int z = lo[2]; z <= hi[2]; z++)
      for (int y = lo[1]; y <= hi[1]; y++)
        for (int x = lo[0]; x <= hi[0]; x++) {
          if (n > 8 && std::fabs(N.x * (x * 8 + 4) + N.y * (y * 8 + 4) + N.z * (z * 8 + 4) - D) > R) continue;
          f(place(x, y, z));
        }
  }
  template <class F> void eachTri(const V3 *P, F &&f) const { eachTri(P, nullptr, f); }
  // mv: only triangles with a vertex marked there.
  template <class F> void eachTri(const V3 *P, const uint8_t *mv, F &&f) const { eachTri(P, mv, 0, tris(), f); }
  template <class F> void eachTri(const V3 *P, const uint8_t *mv, int first, int end, F &&f) const {
    pblocks(end - first, 8192, [&](int64_t a, int64_t b) {
      for (int64_t t = a + first; t < b + first; t++) {
        int v[3];
        if (mv && tris() > nt) { corners(P, (int)t, v); if (v[2] < B.nv && !mv[v[0]] && !mv[v[1]] && !mv[v[2]]) continue; }
        else if (mv) {
          const int *q = B.fv.p + (size_t)(t >> 1) * 4;  // a remeshed level has only quads
          if (!mv[q[0]] && !mv[q[1]] && !mv[q[2]] && !mv[q[3]]) continue;
        }
        corners(P, (int)t, v);
        f((int)t, grid(at3(P, v[0])), grid(at3(P, v[1])), grid(at3(P, v[2])));
      }
    });
  }
  static void mark(uint8_t &x) { if (!x) x = 1; }  // several threads may do this at once: all write 1
  void makeBlocks(const uint8_t *mv) {  // mv: vertices that moved since the old lattice was made
    Dyna &D = *d;
    V3 lo{1e30f, 1e30f, 1e30f}, hi = lo * -1.0f;
    auto ext = [&](const V3 *P, int n) {
      std::mutex m;
      pblocks(n, 1 << 17, [&](int64_t a, int64_t b) {
        V3 l{1e30f, 1e30f, 1e30f}, g = l * -1.0f;
        for (int64_t v = a; v < b; v++) {
          V3 p = P[v];
          l = {std::min(l.x, p.x), std::min(l.y, p.y), std::min(l.z, p.z)};
          g = {std::max(g.x, p.x), std::max(g.y, p.y), std::max(g.z, p.z)};
        }
        std::lock_guard<std::mutex> k(m);
        lo = {std::min(l.x, lo.x), std::min(l.y, lo.y), std::min(l.z, lo.z)};
        hi = {std::max(g.x, hi.x), std::max(g.y, hi.y), std::max(g.z, hi.z)};
      });
    };
    ext(B.P.p, B.nv);
    if (old) ext(old->P.p, B.nv);
    if (op == UNION) ext(toolP.data(), (int)toolP.size());  // otherwise nothing is made outside the sculpt
    double all = 1;
    for (int k = 0; k < 3; k++) {
      double a = std::floor(((double)(&lo.x)[k] * inv - 5) / 8), b = std::floor(((double)(&hi.x)[k] * inv + 5) / 8);
      if (!(std::fabs(a) < 1e6 && std::fabs(b) < 1e6)) throw std::runtime_error("this resolution is too high for the size of the sculpt");
      D.o[k] = (int)a;
      D.n[k] = (int)(b - a) + 1;
      all *= D.n[k];
    }
    if (all > 1.3e8 || std::max({D.n[0], D.n[1], D.n[2]}) > 1000) throw std::runtime_error("this resolution is too high for the size of the sculpt");
    Buf<uint8_t> used;
    used.zalloc((size_t)all);
    for (const V3 *P : {(const V3 *)B.P.p, old ? (const V3 *)old->P.p : nullptr}) {
      if (!P) continue;
      eachTri(P, mv, [&](int, V3 a, V3 b, V3 c) { blocksAt(a, b, c, MARGIN, [&](size_t i) { mark(used[i]); }); });
    }
    if (old) {
      eachOld([&](int, size_t i) { used[i] = 1; });
    }
    // Neighbours in space get numbers close to each other: the faces of the new mesh follow this order.
    std::vector<std::pair<uint64_t, int>> l;
    for (size_t i = 0; i < used.n; i++)
      if (used[i]) {
        uint64_t x = i % D.n[0], y = i / D.n[0] % D.n[1], z = i / D.n[0] / D.n[1], k = 0;
        for (int b = 0; b < 10; b++) k |= (x >> b & 1) << (3 * b) | (y >> b & 1) << (3 * b + 1) | (z >> b & 1) << (3 * b + 2);
        l.push_back({k, (int)i});
      }
    std::sort(l.begin(), l.end());
    nb = (int)l.size();
    D.top.alloc(used.n);
    pblocks((int64_t)used.n, 1 << 20, [&](int64_t a, int64_t b) { std::fill(D.top.p + a, D.top.p + b, -1); });
    at.resize(nb);
    for (int i = 0; i < nb; i++) { at[i] = l[i].second; D.top[l[i].second] = i; }
  }
  // Calls f(block of the old lattice, its place in the new one).
  template <class F> void eachOld(F &&f) const {
    const Dyna &O = *old, &D = *d;
    pfor(O.n[2], 1, [&](int z) {
      for (int y = 0; y < O.n[1]; y++)
        for (int x = 0; x < O.n[0]; x++) {
          int i = O.top[((size_t)z * O.n[1] + y) * O.n[0] + x], p[3] = {x + O.o[0] - D.o[0], y + O.o[1] - D.o[1], z + O.o[2] - D.o[2]};
          if (i < 0 || p[0] < 0 || p[1] < 0 || p[2] < 0 || p[0] >= D.n[0] || p[1] >= D.n[1] || p[2] >= D.n[2]) continue;
          f(i, place(p[0], p[1], p[2]));
        }
    });
  }
  bool oldInside(size_t i) const {  // a place without a block of its own in the old lattice
    const Dyna &O = *old, &D = *d;
    int x = (int)(i % D.n[0]) + D.o[0] - O.o[0], y = (int)(i / D.n[0] % D.n[1]) + D.o[1] - O.o[1], z = (int)(i / D.n[0] / D.n[1]) + D.o[2] - O.o[2];
    return x >= 0 && y >= 0 && z >= 0 && x < O.n[0] && y < O.n[1] && z < O.n[2] && O.top[((size_t)z * O.n[1] + y) * O.n[0] + x] == -2;
  }

  // Which points the surface P winds around: rays along z count how often they pass in and out. The
  // points are put between those of a finer lattice first, so that no ray hits a corner, and a ray
  // through an edge belongs to exactly one of its triangles. False when some ray does not come out.
  // tool: that of the tool instead, which may reach out of the grid.
  bool winding(const V3 *P, Buf<uint64_t> &F, Buf<uint8_t> &in, bool tool = false) {
    const Dyna &D = *d;
    const bool turn = tool ? toolTurned() : flip;
    const int nx = D.n[0] * 8, ny = D.n[1] * 8, nz = D.n[2] * 8;
    Buf<int8_t> under;  // passes below the grid: 64 per column of blocks
    if (tool) under.zalloc((size_t)nx * ny);
    Buf<int8_t> step;
    step.alloc((size_t)nb * 512);
    pfor(nb, 64, [&](int b) { std::memset(step.p + (size_t)b * 512, 0, 512); });
    eachTri(P, nullptr, tool ? own() : 0, tool ? tris() : own(), [&](int, V3 a, V3 b, V3 c) {
      constexpr int64_t ONE = (int64_t)FINE * 2;
      auto fix = [](float x) { return (int64_t)std::floor((double)x * FINE) * 2 + 1; };
      int64_t ax = fix(a.x), ay = fix(a.y), bx = fix(b.x), by = fix(b.y), cx = fix(c.x), cy = fix(c.y);
      int x0 = (int)(std::min(ax, std::min(bx, cx)) / ONE) + 1, x1 = (int)(std::max(ax, std::max(bx, cx)) / ONE);
      int y0 = (int)(std::min(ay, std::min(by, cy)) / ONE) + 1, y1 = (int)(std::max(ay, std::max(by, cy)) / ONE);
      if (tool) {
        if (std::max(ax, std::max(bx, cx)) < 0 || std::max(ay, std::max(by, cy)) < 0) return;
        if (std::min(ax, std::min(bx, cx)) < 0) x0 = 0;
        if (std::min(ay, std::min(by, cy)) < 0) y0 = 0;
        x1 = std::min(x1, nx - 1);
        y1 = std::min(y1, ny - 1);
      }
      if (x0 > x1 || y0 > y1) return;
      int64_t A = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
      if (!A) return;
      int8_t w = A > 0 ? -1 : 1;
      if (A < 0) { std::swap(bx, cx); std::swap(by, cy); std::swap(b.z, c.z); A = -A; }
      if (turn) w = -w;
      auto side = [](int64_t px, int64_t py, int64_t qx, int64_t qy, int64_t x, int64_t y, int64_t &e) {
        int64_t dx = qx - px, dy = qy - py;
        e = dx * (y - py) - dy * (x - px);
        return e > 0 || (e == 0 && (dy > 0 || (dy == 0 && dx < 0)));
      };
      for (int y = y0; y <= y1; y++)
        for (int x = x0; x <= x1; x++) {
          int64_t u, v, t;
          if (!side(bx, by, cx, cy, x * ONE, y * ONE, u) || !side(cx, cy, ax, ay, x * ONE, y * ONE, v) || !side(ax, ay, bx, by, x * ONE, y * ONE, t)) continue;
          double z = ((double)u * a.z + (double)v * b.z + (double)t * c.z) / (double)A;
          int k = std::max(0, (int)std::ceil(z));
          if (tool && k >= nz) continue;
          if (tool && !k) { _InterlockedExchangeAdd8((char *)&under[(size_t)((y >> 3) * D.n[0] + (x >> 3)) * 64 + (y & 7) * 8 + (x & 7)], w); continue; }
          int i = D.top[place(x >> 3, y >> 3, k >> 3)];
          if (i >= 0) _InterlockedExchangeAdd8((char *)&step[(size_t)i * 512 + (k & 7) * 64 + (y & 7) * 8 + (x & 7)], w);
        }
    });
    F.alloc((size_t)nb * 8);
    in.alloc(D.top.n);
    std::atomic<bool> whole{true};
    pfor(D.n[0] * D.n[1], 8, [&](int c) {
      __m256i lo = _mm256_setzero_si256(), hi = lo, zero = lo;
      if (tool) { lo = _mm256_loadu_si256((const __m256i *)&under[(size_t)c * 64]); hi = _mm256_loadu_si256((const __m256i *)&under[(size_t)c * 64 + 32]); }
      auto bits = [&] { return (uint64_t)(uint32_t)_mm256_movemask_epi8(_mm256_cmpgt_epi8(lo, zero)) | (uint64_t)(uint32_t)_mm256_movemask_epi8(_mm256_cmpgt_epi8(hi, zero)) << 32; };
      for (int z = 0; z < D.n[2]; z++) {
        size_t p = (size_t)z * D.n[1] * D.n[0] + c;
        int i = D.top[p];
        if (i < 0) { in[p] = bits() == ~0ull; continue; }
        in[p] = 0;
        for (int k = 0; k < 8; k++) {
          const int8_t *q = step.p + (size_t)i * 512 + k * 64;
          lo = _mm256_adds_epi8(lo, _mm256_loadu_si256((const __m256i *)q));
          hi = _mm256_adds_epi8(hi, _mm256_loadu_si256((const __m256i *)(q + 32)));
          F[(size_t)i * 8 + k] = bits();
        }
      }
      if (!_mm256_testz_si256(lo, lo) || !_mm256_testz_si256(hi, hi)) whole = false;
    });
    return whole;
  }

  // F, uni: inside the sculpt before, inside the result after.
  void combine(const V3 *P, Buf<uint64_t> &F) {
    Buf<uint8_t> in;
    winding(P, inTool, in, true);
    std::atomic<bool> both{false};
    pblocks((int64_t)F.n, 1 << 14, [&](int64_t a, int64_t b) {
      uint64_t any = 0;
      for (int64_t i = a; i < b; i++) {
        uint64_t t = inTool[i];
        any |= F[i] & t;
        F[i] = op == UNION ? F[i] | t : op == SUBTRACT ? F[i] & ~t : F[i] & t;
      }
      if (any) both = true;
    });
    for (size_t i = 0; i < uni.n; i++) {
      if (d->top[i] >= 0) continue;
      bool a = uni[i] != 0, t = in[i] != 0;
      if (a && t) both = true;
      uni[i] = op == UNION ? a || t : op == SUBTRACT ? a && !t : a && t;
    }
    if (!both && op != UNION) throw std::runtime_error("the two objects do not overlap");
  }

  Buf<uint64_t> Q;  // points of the lattice whose surroundings are made anew
  void setBit(Buf<uint64_t> &X, int i, int x, int y, int z) { _InterlockedOr64((long long *)&X[(size_t)i * 8 + z], 1ll << (y * 8 + x)); }
  // The old lattice, except where the surface changed.
  void changedPart(Buf<uint64_t> &F, const Buf<uint8_t> &mv) {
    const Dyna &D = *d;
    Buf<uint64_t> F0;
    Buf<uint8_t> in0;
    winding(old->P.p, F0, in0);
    auto &S = d->S;
    S.alloc((size_t)nb * 8);
    Q.zalloc((size_t)nb * 8);
    pfor(nb, 64, [&](int b) { uint64_t x = oldInside(at[b]) ? ~0ull : 0; for (int k = 0; k < 8; k++) S[(size_t)b * 8 + k] = x; });
    eachOld([&](int o, size_t p) { std::memcpy(S.p + (size_t)D.top[p] * 8, old->S.p + (size_t)o * 8, 64); });
    for (const V3 *P : {(const V3 *)old->P.p, (const V3 *)B.P.p})
      eachTri(P, mv.p, [&](int, V3 a, V3 b, V3 c) {
        blocksAt(a, b, c, 1, [&](size_t p) {
          int i = D.top[p], lo[3], hi[3], o[3] = {(int)(p % D.n[0]) * 8, (int)(p / D.n[0] % D.n[1]) * 8, (int)(p / D.n[0] / D.n[1]) * 8};
          if (i < 0) return;
          for (int k = 0; k < 3; k++) {
            float x = (&a.x)[k], y = (&b.x)[k], z = (&c.x)[k];
            lo[k] = std::max(0, (int)std::floor(std::min(x, std::min(y, z))) - 1 - o[k]);
            hi[k] = std::min(7, (int)std::ceil(std::max(x, std::max(y, z))) + 1 - o[k]);
          }
          if (lo[0] > hi[0] || lo[1] > hi[1] || lo[2] > hi[2]) return;
          uint64_t row = ((1ull << (hi[0] - lo[0] + 1)) - 1) << lo[0], w = 0;
          for (int y = lo[1]; y <= hi[1]; y++) w |= row << (8 * y);
          for (int z = lo[2]; z <= hi[2]; z++) {
            uint64_t &q = Q[(size_t)i * 8 + z];
            if ((q & w) != w) _InterlockedOr64((long long *)&q, (long long)w);
          }
        });
      });
    // A vertex may lie a little outside its cell.
    eachOld([&](int o, size_t p) {
      int n = old->base[o + 1] - old->base[o];
      if (!n) return;
      const uint16_t *f = old->first.p + (size_t)o * 512;
      int c = 0;
      for (int k = 0; k < n; k++) {
        if (!mv[old->id[old->base[o] + k]]) continue;
        while (c < 511 && f[c + 1] <= k) c++;
        setBit(Q, D.top[p], c & 7, c >> 3 & 7, c >> 6);
      }
    });
    pfor(nb, 64, [&](int b) {
      for (size_t k = (size_t)b * 8; k < (size_t)b * 8 + 8; k++) {
        uint64_t use = Q[k] | (F[k] ^ F0[k]);
        if (op != NONE) use |= op == INTERSECT ? ~inTool[k] : inTool[k];  // the tool decides there
        uint64_t to = (S[k] & ~use) | (F[k] & use);
        Q[k] |= to ^ S[k];
        S[k] = to;
      }
    });
    pblocks((int64_t)D.top.n, 1 << 16, [&](int64_t a, int64_t b) {
      for (int64_t i = a; i < b; i++) if (D.top[i] < 0 && uni[i] == in0[i]) uni[i] = oldInside(i);
    });
  }

  // ---------------------------------------------------------------- cells
  // One bit of each corner of the 512 cells of block b, from the points X; w: value where no block is.
  template <class W> void gather(const Buf<uint64_t> &X, int b, uint8_t *c, W &&w) const {
    const Dyna &D = *d;
    int p = at[b], bx = p % D.n[0], by = p / D.n[0] % D.n[1], bz = p / D.n[0] / D.n[1];
    const uint64_t *q[8];
    static const uint64_t none[8] = {}, full[8] = {~0ull, ~0ull, ~0ull, ~0ull, ~0ull, ~0ull, ~0ull, ~0ull};
    for (int k = 0; k < 8; k++) {
      int x = bx + (k & 1), y = by + (k >> 1 & 1), z = bz + (k >> 2);
      q[k] = none;
      if (x >= D.n[0] || y >= D.n[1] || z >= D.n[2]) continue;
      size_t g = place(x, y, z);
      q[k] = D.top[g] >= 0 ? X.p + (size_t)D.top[g] * 8 : w(g) ? full : none;
    }
    uint32_t row[9][9], any = 0, all = 511;
    for (int z = 0; z < 9; z++)
      for (int y = 0; y < 9; y++) {
        int k = (z >> 3) * 4 + (y >> 3) * 2, sh = (y & 7) * 8;
        uint32_t r = (uint32_t)(q[k][z & 7] >> sh & 255) | (uint32_t)(q[k + 1][z & 7] >> sh & 1) << 8;
        row[z][y] = r;
        any |= r;
        all &= r;
      }
    if (!any) { std::memset(c, 0, 512); return; }
    if (all == 511) { std::memset(c, 255, 512); return; }
    for (int z = 0; z < 8; z++)
      for (int y = 0; y < 8; y++) {
        uint32_t r0 = row[z][y], r1 = row[z][y + 1], r2 = row[z + 1][y], r3 = row[z + 1][y + 1];
        for (int x = 0; x < 8; x++, c++)
          *c = (uint8_t)((r0 >> x & 3) | (r1 >> x & 3) << 2 | (r2 >> x & 3) << 4 | (r3 >> x & 3) << 6);
      }
  }
  Buf<uint8_t> cfg;  // 512 per block
  // Drop what is only a few points large: crumbs that float beside the sculpt, and bubbles inside it.
  void dropSpecks() {
    constexpr int MOST = 20;
    std::mutex m;
    std::vector<std::array<int, 3>> flip;  // block, point, new value
    auto get = [&](int b, int x, int y, int z, int &i, int &c) { return cellAt(b, x, y, z, i, c) ? (int)(d->S[(size_t)i * 8 + (c >> 6)] >> (c & 63) & 1) : -1; };
    pfor(nb, 16, [&](int b) {
      const uint64_t *w = d->S.p + (size_t)b * 8;
      uint64_t any = 0, all = ~0ull;
      for (int z = 0; z < 8; z++) { any |= w[z]; all &= w[z]; }
      if (!any || !~all) return;
      for (int in = 1; in >= 0; in--)
        for (int z = 0; z < 8; z++) {
          uint64_t x = in ? w[z] : ~w[z], below = z ? (in ? w[z - 1] : ~w[z - 1]) : 0;
          // The first point of a speck on every axis. Few others are.
          for (uint64_t k = x & ~(x << 1 & 0xFEFEFEFEFEFEFEFEull) & ~(x << 8) & ~below; k; k &= k - 1) {
            int c = (int)_tzcnt_u64(k), i, j;
            std::array<int, 3> at[MOST + 1] = {{c & 7, c >> 3, z}};
            int n = 1;
            for (int q = 0; q < n && n <= MOST; q++)
              for (int e = 0; e < 27 && n <= MOST; e++) {
                int dx = e % 3 - 1, dy = e / 3 % 3 - 1, dz = e / 9 - 1, far = std::abs(dx) + std::abs(dy) + std::abs(dz);
                if (!far || far > (in ? 2 : 1)) continue;  // inside, points across a square are connected
                std::array<int, 3> g = {at[q][0] + dx, at[q][1] + dy, at[q][2] + dz};
                if (g[0] < -8 || g[1] < -8 || g[2] < -8 || g[0] > 15 || g[1] > 15 || g[2] > 15) { n = MOST + 1; break; }
                int v = get(b, g[0], g[1], g[2], i, j);
                if (v < 0) { n = MOST + 1; break; }
                if (v == in && std::find(at, at + n, g) == at + n) at[n++] = g;
              }
            if (n > MOST) continue;
            std::lock_guard<std::mutex> l(m);
            for (int q = 0; q < n; q++) { get(b, at[q][0], at[q][1], at[q][2], i, j); flip.push_back({i, j, !in}); }
          }
        }
    });
    for (auto &f : flip) {
      uint64_t bit = 1ull << (f[1] & 63), &x = d->S[(size_t)f[0] * 8 + (f[1] >> 6)];
      if (f[2]) x |= bit; else x &= ~bit;
      if (!Q.empty()) Q[(size_t)f[0] * 8 + (f[1] >> 6)] |= bit;
    }
  }
  bool cellAt(int b, int x, int y, int z, int &i, int &c) const {  // x, y, z: -8..15 from block b
    const Dyna &D = *d;
    int p = at[b], bx = p % D.n[0] + (x >> 3), by = p / D.n[0] % D.n[1] + (y >> 3), bz = p / D.n[0] / D.n[1] + (z >> 3);
    if (bx < 0 || by < 0 || bz < 0 || bx >= D.n[0] || by >= D.n[1] || bz >= D.n[2]) return false;
    i = D.top[place(bx, by, bz)];
    c = (z & 7) * 64 + (y & 7) * 8 + (x & 7);
    return i >= 0;
  }
  void makeCells() {
    auto in = [&](size_t g) { return uni[g] != 0; };
    cfg.alloc((size_t)nb * 512);
    pfor(nb, 16, [&](int b) { gather(d->S, b, cfg.p + (size_t)b * 512, in); });
    // Two sheets that meet on both sides of a cell wall would share an edge there. Filling one of the
    // points outside joins them. That can only happen again a limited number of times.
    for (int pass = 0; pass < 64; pass++) {
      std::mutex m;
      std::vector<std::array<int, 4>> fill;
      pfor(nb, 16, [&](int b) {
        for (int c = 0; c < 512; c++) {
          int t = T.twice[cfg[(size_t)b * 512 + c]];
          if (!(t & 0b101010)) continue;
          int p[3] = {c & 7, c >> 3 & 7, c >> 6};
          for (int a = 0; a < 3; a++) {
            if (!(t >> (a * 2 + 1) & 1)) continue;
            int q[3] = {p[0], p[1], p[2]}, i, k;
            q[a]++;
            if (!cellAt(b, q[0], q[1], q[2], i, k) || !(T.twice[cfg[(size_t)i * 512 + k]] >> (a * 2) & 1)) continue;
            // On the wall, one of these is outside.
            int u = (a + 1) % 3;
            if (cfg[(size_t)b * 512 + c] >> (1 << a) & 1) q[u]++;
            std::lock_guard<std::mutex> l(m);
            fill.push_back({b, q[0], q[1], q[2]});
          }
        }
      });
      if (fill.empty()) return;
      std::vector<int> redo;
      for (auto &f : fill) {
        int i, k;
        if (!cellAt(f[0], f[1], f[2], f[3], i, k)) throw std::runtime_error("the sculpt could not be remeshed at this resolution");
        d->S[(size_t)i * 8 + (k >> 6)] |= 1ull << (k & 63);
        if (!Q.empty()) Q[(size_t)i * 8 + (k >> 6)] |= 1ull << (k & 63);
        for (int n = 0; n < 8; n++) if (cellAt(i, -(n & 1), -(n >> 1 & 1), -(n >> 2), k, f[0])) redo.push_back(k);
      }
      std::sort(redo.begin(), redo.end());
      redo.erase(std::unique(redo.begin(), redo.end()), redo.end());
      pfor((int)redo.size(), 1, [&](int i) { gather(d->S, redo[i], cfg.p + (size_t)redo[i] * 512, in); });
    }
    throw std::runtime_error("the sculpt could not be remeshed at this resolution");
  }

  // ---------------------------------------------------------------- finding places on the old surface
  struct Src { int tri = -1; float w[3]{}; };  // tri < 0: old vertex -2 - tri, or -1 for none
  Buf<int> lfirst, list;   // per block: triangles nearby
  void listNear(const std::vector<uint8_t> &want) {
    const Dyna &D = *d;
    std::vector<std::atomic<int>> n(nb);
    auto each = [&](auto &&f) {
      eachTri(B.P.p, [&](int t, V3 a, V3 b, V3 c) { blocksAt(a, b, c, 1.5f, [&](size_t p) { int i = D.top[p]; if (i >= 0 && want[i]) f(i, t); }); });
    };
    each([&](int i, int) { n[i].fetch_add(1, std::memory_order_relaxed); });
    lfirst.alloc(nb + 1);
    int64_t k = 0;
    for (int i = 0; i < nb; i++) { lfirst[i] = (int)k; k += n[i]; n[i] = lfirst[i]; }
    if (k > INT32_MAX) throw std::runtime_error("the mesh is too dense for this resolution");
    lfirst[nb] = (int)k;
    list.alloc(k);
    each([&](int i, int t) { list[n[i].fetch_add(1, std::memory_order_relaxed)] = t; });
    pfor(nb, 16, [&](int i) { std::sort(list.p + lfirst[i], list.p + lfirst[i + 1]); });  // the same result every time
  }
  static V3 nearest(V3 p, V3 a, V3 b, V3 c, float w[3]) {
    V3 ab = b - a, ac = c - a, ap = p - a;
    float d1 = dot(ab, ap), d2 = dot(ac, ap);
    auto r = [&](float x, float y, float z) { w[0] = x; w[1] = y; w[2] = z; return a * x + b * y + c * z; };
    if (d1 <= 0 && d2 <= 0) return r(1, 0, 0);
    V3 bp = p - b;
    float d3 = dot(ab, bp), d4 = dot(ac, bp);
    if (d3 >= 0 && d4 <= d3) return r(0, 1, 0);
    float vc = d1 * d4 - d3 * d2;
    if (vc <= 0 && d1 >= 0 && d3 <= 0) { float v = d1 / (d1 - d3); return r(1 - v, v, 0); }
    V3 cp = p - c;
    float d5 = dot(ab, cp), d6 = dot(ac, cp);
    if (d6 >= 0 && d5 <= d6) return r(0, 0, 1);
    float vb = d5 * d2 - d1 * d6;
    if (vb <= 0 && d2 >= 0 && d6 <= 0) { float v = d2 / (d2 - d6); return r(1 - v, 0, v); }
    float va = d3 * d6 - d5 * d4;
    if (va <= 0 && d4 - d3 >= 0 && d5 - d6 >= 0) { float v = (d4 - d3) / ((d4 - d3) + (d5 - d6)); return r(0, 1 - v, v); }
    float s = va + vb + vc;
    if (!(s > 0)) return r(1, 0, 0);
    return r(va / s, vb / s, vc / s);
  }
  // How far the old surface may be taken as round at a vertex: not at all at sharp edges.
  float round(int v) const {
    if (v >= B.nv || B.rim(v)) return 0;
    float m = 1;
    for (int k = B.vfo[v]; k < B.vfo[v + 1]; k++) m = std::min(m, dot(norm(B.faceNormal(B.vf[k]), B.N[v]), B.N[v]));
    float t = std::clamp((m - 0.85f) / 0.09f, 0.0f, 1.0f);
    return t * t * (3 - 2 * t);
  }
  struct Near { std::vector<float> x, y, z, r, nx, ny, nz, low; };
  void load(int b, Near &q) const {
    int k = lfirst[b + 1] - lfirst[b], m = (k + 7) & ~7;
    for (auto *v : {&q.x, &q.y, &q.z, &q.r, &q.nx, &q.ny, &q.nz, &q.low}) if ((int)v->size() < m) v->resize(m);
    float sg = flip ? -1.0f : 1.0f;
    for (int i = 0; i < k; i++) {
      int v[3];
      corners(list[lfirst[b] + i], v);
      V3 a = at3(B.P.p, v[0]), e = at3(B.P.p, v[1]), c = at3(B.P.p, v[2]), g = (a + e + c) * (1.0f / 3), n = cross(e - a, c - a) * sg;
      q.x[i] = g.x; q.y[i] = g.y; q.z[i] = g.z;
      q.r[i] = std::sqrt(std::max(len2(a - g), std::max(len2(e - g), len2(c - g)))) * 1.0001f;
      q.nx[i] = n.x; q.ny[i] = n.y; q.nz[i] = n.z;
    }
    for (int i = k; i < m; i++) q.x[i] = q.y[i] = q.z[i] = q.r[i] = q.nx[i] = q.ny[i] = q.nz[i] = 0;  // no normal: never used
  }
  // The nearest place that faces the same way as n.
  V3 onto(int b, Near &q, V3 p, V3 n, Src &src) const {
    int k = lfirst[b + 1] - lfirst[b];
    __m256 px = _mm256_set1_ps(p.x), py = _mm256_set1_ps(p.y), pz = _mm256_set1_ps(p.z), none = _mm256_set1_ps(1e30f);
    __m256 nx = _mm256_set1_ps(n.x), ny = _mm256_set1_ps(n.y), nz = _mm256_set1_ps(n.z), zero = _mm256_setzero_ps();
    // Start with a triangle that is probably close, so that few others are left to look at.
    __m256 least = none, which = zero;
    for (int i = 0; i < k; i += 8) {
      __m256 x = _mm256_sub_ps(_mm256_loadu_ps(&q.x[i]), px), y = _mm256_sub_ps(_mm256_loadu_ps(&q.y[i]), py), z = _mm256_sub_ps(_mm256_loadu_ps(&q.z[i]), pz);
      __m256 l = _mm256_sqrt_ps(_mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(x, x), _mm256_mul_ps(y, y)), _mm256_mul_ps(z, z)));
      __m256 f = _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(_mm256_loadu_ps(&q.nx[i]), nx), _mm256_mul_ps(_mm256_loadu_ps(&q.ny[i]), ny)), _mm256_mul_ps(_mm256_loadu_ps(&q.nz[i]), nz));
      l = _mm256_blendv_ps(none, l, _mm256_cmp_ps(f, zero, _CMP_GT_OQ));
      _mm256_storeu_ps(&q.low[i], _mm256_sub_ps(l, _mm256_loadu_ps(&q.r[i])));
      __m256 less = _mm256_cmp_ps(l, least, _CMP_LT_OQ);
      least = _mm256_blendv_ps(least, l, less);
      which = _mm256_blendv_ps(which, _mm256_castsi256_ps(_mm256_set1_epi32(i)), less);
    }
    alignas(32) float ls[8];
    alignas(32) int at8[8];
    _mm256_store_ps(ls, least);
    _mm256_store_si256((__m256i *)at8, _mm256_castps_si256(which));
    int start = 0;
    for (int i = 1; i < 8; i++) if (ls[i] < ls[start]) start = i;
    if (!(ls[start] < 1e29f)) return p;
    start += at8[start];
    float best = 2 * h;
    V3 to = p;
    int hit = -1;
    auto test = [&](int i) {
      int v[3], t = list[lfirst[b] + i];
      corners(t, v);
      float w[3];
      V3 x = nearest(p, at3(B.P.p, v[0]), at3(B.P.p, v[1]), at3(B.P.p, v[2]), w);
      float l = len(x - p);
      if (l < best) { best = l; to = x; hit = i; src.tri = t; std::copy(w, w + 3, src.w); }
    };
    test(start);
    for (int i = 0; i < k; i += 8) {
      int m = _mm256_movemask_ps(_mm256_cmp_ps(_mm256_loadu_ps(&q.low[i]), _mm256_set1_ps(best), _CMP_LT_OQ));
      for (; m; m &= m - 1) {
        int j = i + (int)_tzcnt_u32(m);
        if (j != start && q.low[j] < best) test(j);
      }
    }
    if (hit < 0) return p;
    // On faces larger than the new ones, follow the curve that the normals of their corners describe.
    if (q.r[hit] > 0.4f * h && src.tri < nt) {
      int v[3];
      corners(src.tri, v);
      V3 add{0, 0, 0};
      for (int i = 0; i < 3; i++)
        if (src.w[i] > 0) { V3 N = B.N[v[i]]; add += N * (dot(B.P[v[i]] - to, N) * src.w[i] * round(v[i])); }
      add = add * 0.75f;
      float l = len(add);
      if (l < h) to += add;
    }
    return to;
  }

  // ---------------------------------------------------------------- the new mesh
  // 0: nothing changed since the last time, 1: all of it is new, 2: only a part.
  // tool: see loadTool().
  int make(int res, bool maps, int home, Session *tool = nullptr, const float *m44 = nullptr, Op with = NONE) {
    std::vector<int> stale;
    for (int c = 0; c < (int)B.ch.size(); c++) if (B.draw[c] == 1) stale.push_back(c);
    pfor((int)stale.size(), 1, [&](int i) { B.chunkNormals(stale[i]); });
    listTris();
    if (!nt) throw std::runtime_error("there are no faces to remesh");
    const V3 *P = B.P.p;
    Buf<uint8_t> mv;
    if (s.nl() == 1 && B.dyn && B.dyn->res == res) {
      old = B.dyn;
      h = old->h;
      mv.alloc(B.nv);
      std::atomic<bool> any{false};
      float e = h * 1e-4f;
      pblocks(B.nv, 65536, [&](int64_t a, int64_t b) {
        bool x = false;
        for (int64_t v = a; v < b; v++) { V3 q = P[v] - old->P[v]; mv[v] = !(std::fabs(q.x) <= e && std::fabs(q.y) <= e && std::fabs(q.z) <= e); x |= mv[v] != 0; }
        if (x) any = true;
      });
      if (!any && !tool) return 0;
    } else {
      V3 lo = B.ch[0].lo, hi = B.ch[0].hi;
      for (auto &k : B.ch) {
        lo = {std::min(lo.x, k.lo.x), std::min(lo.y, k.lo.y), std::min(lo.z, k.lo.z)};
        hi = {std::max(hi.x, k.hi.x), std::max(hi.y, k.hi.y), std::max(hi.z, k.hi.z)};
      }
      V3 x = hi - lo;
      h = std::max(x.x, std::max(x.y, x.z)) / (float)res;
      if (!(h > 1e-30f) || !std::isfinite(h)) throw std::runtime_error("the sculpt has no size");
    }
    d->res = res;
    d->h = h;
    inv = 1 / h;
    if (!B.closed) closeHoles();
    // The number of faces is known beforehand: the surface seen from each axis, in squares of the lattice.
    std::atomic<int64_t> sum{0}, vol{0};
    double unit = 1e6;
    auto measure = [&] {
      sum = vol = 0;
      V3 o = P[0];
      pblocks(tris(), 65536, [&](int64_t a, int64_t b) {
        double k = 0, w = 0;
        for (int64_t t = a; t < b; t++) {
          int v[3];
          corners((int)t, v);
          V3 x = (at3(P, v[0]) - o) * inv, y = (at3(P, v[1]) - o) * inv, z = (at3(P, v[2]) - o) * inv, n = cross(y - x, z - x);
          k += (std::fabs(n.x) + std::fabs(n.y) + std::fabs(n.z)) * 0.5;
          w += dot(x, n) / 6;
        }
        sum += (int64_t)k;
        vol += (int64_t)std::clamp(w / res * unit / res, -9e15, 9e15);
      });
    };
    measure();
    if (sum > 60000000) throw std::runtime_error("this would make about " + std::to_string(sum / 1000000) + " million faces: choose a lower resolution");
    flip = vol < 0;
    if (tool) loadTool(*tool, m44, with);

    makeBlocks(old ? mv.p : nullptr);
    Buf<uint64_t> F;
    if (!winding(P, F, uni) && cap.empty()) {  // faces that look the wrong way: close the surface around them
      closeHoles();
      makeCapBlocks();
      winding(P, F, uni);
    }
    if (tool) combine(P, F);
    if (old) changedPart(F, mv); else d->S = std::move(F);
    F.clear();
    dropSpecks();
    makeCells();

    // Vertices, numbered by block and cell.
    d->base.alloc(nb + 1);
    d->first.alloc((size_t)nb * 512);
    pfor(nb, 16, [&](int b) {
      const uint8_t *c = cfg.p + (size_t)b * 512;
      uint16_t *f = d->first.p + (size_t)b * 512;
      int k = 0;
      for (int i = 0; i < 512; i++) { f[i] = (uint16_t)k; k += T.n[c[i]]; }
      d->base[b] = k;
    });
    int64_t nv = 0;
    for (int b = 0; b < nb; b++) { int k = d->base[b]; d->base[b] = (int)nv; nv += k; }
    if (nv > 200000000) throw std::runtime_error("the mesh would get too large");
    d->base[nb] = (int)nv;
    // Faces: every lattice edge from a point of this block, where the surface passes.
    Buf<int> nq(nb + 1);
    std::atomic<bool> gap{false};
    auto quads = [&](int b, auto &&f) {
      const uint8_t *cb = cfg.p + (size_t)b * 512;
      for (int c = 0; c < 512; c++) {
        int k = cb[c];
        if (k == 0 || k == 255) continue;
        int in = k & 1;
        for (int a = 0; a < 3; a++) if ((k >> (1 << a) & 1) != in) f(c, a, in);
      }
    };
    pfor(nb, 16, [&](int b) { int n = 0; quads(b, [&](int, int, int) { n++; }); nq[b] = n; });
    int64_t nf = 0;
    for (int b = 0; b < nb; b++) { int k = nq[b]; nq[b] = (int)nf; nf += k; }
    if (!nf && tool) throw std::runtime_error("nothing would be left of the sculpt");
    if (!nf) throw std::runtime_error("nothing is left at this resolution: the sculpt is too thin, choose a higher one");
    if (nf > 200000000) throw std::runtime_error("the mesh would get too large");
    nq[nb] = (int)nf;
    auto t = std::make_unique<Session>();
    t->lv.push_back(std::make_shared<Level>());
    Level &X = *t->lv[0];
    X.nf = t->blF = (int)nf;
    X.nc = t->blC = (int)nf * 4;
    X.fv.alloc(X.nc);
    pfor(nb, 16, [&](int b) {
      int *o = X.fv.p + (size_t)nq[b] * 4;
      quads(b, [&](int c, int a, int in) {
        static constexpr int turn[4][2] = {{1, 1}, {0, 1}, {0, 0}, {1, 0}};
        for (int j = 0; j < 4; j++) {
          int u = turn[in ? j : 3 - j][0], v = turn[in ? j : 3 - j][1], p[3] = {c & 7, c >> 3 & 7, c >> 6}, i, k;
          p[(a + 1) % 3] -= u;
          p[(a + 2) % 3] -= v;
          if (!cellAt(b, p[0], p[1], p[2], i, k)) { gap = true; *o++ = 0; continue; }
          size_t q = (size_t)i * 512 + k;
          *o++ = d->base[i] + d->first[q] + T.of[cfg[q]][a * 4 + u + 2 * v];
        }
      });
    });
    if (gap) throw std::runtime_error("the sculpt could not be remeshed at this resolution");
    d->id = X.renumber((int)nv);
    const Buf<int> &m = d->id;
    t->blV = (int)nv;
    finishBase(*t);

    // Where the new vertices are. Those in cells that did not change are the old ones.
    X.P.alloc(nv);
    Buf<Src> src(nv);
    std::vector<uint8_t> want(nb, 1);
    Buf<int> oldAt;
    if (old) {
      oldAt.alloc(nb);
      std::fill(oldAt.p, oldAt.p + nb, -1);
      eachOld([&](int o, size_t p) { oldAt[d->top[p]] = o; });
    }
    pfor(nb, 16, [&](int b) {
      const uint8_t *c = cfg.p + (size_t)b * 512;
      if (d->base[b] == d->base[b + 1]) { want[b] = 0; return; }
      uint8_t ch[512];
      int o = -1;
      if (old) { gather(Q, b, ch, [](size_t) { return false; }); o = oldAt[b]; want[b] = 0; }
      int p = at[b], n0 = d->n[0], n1 = d->n[1], v = d->base[b];
      V3 org{(float)((p % n0 + d->o[0]) * 8), (float)((p / n0 % n1 + d->o[1]) * 8), (float)((p / n0 / n1 + d->o[2]) * 8)};
      for (int i = 0; i < 512; i++)
        for (int k = 0; k < T.n[c[i]]; k++, v++) {
          int w = m[v];
          src[w] = Src();
          if (o >= 0 && !ch[i]) {
            int q = old->id[old->base[o] + old->first[(size_t)o * 512 + i] + k];
            X.P[w] = P[q];
            src[w].tri = -2 - q;
            continue;
          }
          want[b] = 1;
          X.P[w] = (org + V3{(float)(i & 7), (float)(i >> 3 & 7), (float)(i >> 6)} + T.mid[c[i]][k] + V3{0.5f, 0.5f, 0.5f}) * h;
        }
    });
    {
      Buf<V3> tmp(nv);
      auto relax = [&](float f, bool slide) {
        pblocks(nv, 16384, [&](int64_t a, int64_t b) {
          for (int64_t v = a; v < b; v++) {
            if (src[v].tri < -1) { tmp[v] = X.P[v]; continue; }
            V3 g{0, 0, 0};
            int n = 0;
            X.eachNb((int)v, [&](int w) { g += X.P[w]; n++; });
            V3 e = (g * (1.0f / n) - X.P[v]) * f;
            if (slide) e = e - X.N[v] * dot(e, X.N[v]);
            tmp[v] = X.P[v] + e;
          }
        });
        std::swap(tmp, X.P);
      };
      listNear(want);
      auto lay = [&] {
        X.allNormals();
        pfor(nb, 1, [&](int b) {
          if (!want[b]) return;
          thread_local Near q;
          load(b, q);
          for (int v = d->base[b]; v < d->base[b + 1]; v++) { int w = m[v]; if (src[w].tri >= -1) X.P[w] = onto(b, q, X.P[w], X.N[w], src[w]); }
        });
      };
      relax(0.7f, false);
      relax(0.7f, false);
      lay();
      relax(0.5f, true);
      lay();
    }
    list.clear();
    cfg.clear();
    X.D.alloc(nv);
    X.M.zalloc(nv);
    bool masked = B.hasMask();
    if (masked)
      pblocks(nv, 65536, [&](int64_t a, int64_t b) {
        for (int64_t v = a; v < b; v++) {
          const Src &q = src[v];
          if (q.tri < -1) { X.M[v] = B.M[-2 - q.tri]; continue; }
          if (q.tri < 0 || q.tri >= own()) continue;
          int c[3];
          corners(q.tri, c);
          float x = B.M[c[0]];  // exactly the old value where all corners have the same
          for (int k = 1; k < 3; k++) if (c[k] < B.nv) x += q.w[k] * (B.M[c[k]] - B.M[c[0]]);
          X.M[v] = std::clamp(x, 0.0f, 1.0f);
        }
      });
    X.allNormals();
    X.measureEdge();
    std::fill(X.dirtyD.begin(), X.dirtyD.end(), 1);

    s.recV.clear(); s.recC.clear(); s.recF.clear(); s.mixV.clear(); s.mixC.clear();
    if (s.grp || maps) {
      Buf<uint16_t> g;
      if (s.grp) { g = s.groupsAt(s.cur); t->grp = std::make_shared<Groups>(); t->grp->F.alloc(nf); }
      // Faces that lie on the tool get a polygroup of their own, and no material.
      int fresh = 0;
      if (s.grp && tool) { for (size_t i = 0; i < g.n; i++) fresh = std::max(fresh, (int)g[i]); fresh = std::min(fresh + 1, 65535); }
      if (maps) s.recF.resize(nf);
      // Material of a face: that of the base face it came from.
      int up = s.cur ? 2 * (s.cur - 1) : 0;
      const Buf<int> &of = s.cur ? s.lv[1]->origF : B.origF;
      pblocks(nf, 16384, [&](int64_t a, int64_t b) {
        for (int64_t f = a; f < b; f++) {
          int from[4], n = 0;
          const int *q = X.fv.p + f * 4;
          bool same = true;
          for (int k = 0; k < 4; k++) same = same && src[q[k]].tri < -1;
          if (same) {  // probably an old face
            int o[4];
            for (int k = 0; k < 4; k++) o[k] = -2 - src[q[k]].tri;
            for (int k = B.vfo[o[0]]; k < B.vfo[o[0] + 1] && !n; k++) {
              const int *y = B.fv.p + (size_t)B.vf[k] * 4;
              if (std::find(y, y + 4, o[2]) != y + 4 && std::find(y, y + 4, o[1]) != y + 4 && std::find(y, y + 4, o[3]) != y + 4) from[n++] = B.vf[k];
            }
          }
          for (int k = 0; k < 4 && !(same && n); k++) {
            int y = src[q[k]].tri;
            if (y >= 0) from[n++] = faceOf(y);
            else if (y < -1 && B.vfo[-2 - y] < B.vfo[-1 - y]) from[n++] = B.vf[B.vfo[-2 - y]];
          }
          auto key = [&](int k) { return from[k] < 0 ? (s.grp ? fresh : -1) : s.grp ? (int)g[from[k]] : of[from[k] >> up]; };
          int best = 0, votes = 0;
          for (int i = 0; i < n; i++) { int c = 0; for (int j = 0; j < n; j++) c += key(i) == key(j); if (c > votes) { votes = c; best = i; } }
          if (s.grp) t->grp->F[f] = n ? (uint16_t)key(best) : 1;
          if (maps) s.recF[f] = n && from[best] < 0 ? -1 : of[(n ? from[best] : 0) >> up];
        }
      });
    }
    if (maps) {
      s.recV.assign(nv, -1);
      s.recC.assign(X.nc, -1);
      if (!s.cur)
        for (int v = 0; v < nv; v++) {
          const Src &q = src[v];
          if (q.tri < -1) { s.recV[v] = B.origV[-2 - q.tri]; continue; }
          if (q.tri < 0 || q.tri >= own()) continue;
          int c[3];
          corners(q.tri, c);
          Session::Mix k{v, {-1, -1, -1}, {q.w[0], q.w[1], q.w[2]}};
          for (int i = 0; i < 3; i++) k.id[i] = B.origV[c[i] < B.nv ? c[i] : c[0]];
          s.recV[v] = k.id[0];
          s.mixV.push_back(k);
        }
    }
    for (auto i : {std::make_pair(&X.origF, X.nf), std::make_pair(&X.origV, X.nv), std::make_pair(&X.origC, X.nc)}) {
      i.first->alloc(i.second);
      int *q = i.first->p;
      pblocks(i.second, 1 << 18, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) q[v] = (int)v; });
    }
    for (int i = 0; i < d->top.n; i++) if (d->top[i] < 0) d->top[i] = uni[i] ? -2 : -1;
    d->P.alloc(nv);
    pcopy(d->P.p, X.P.p, X.P.bytes());
    X.dyn = d;
    t->encodeDirty(0);
    int r = old ? 2 : 1;
    if (home != s.cur) s.setLevel(home);  // where undo returns to
    t->id = s.nextStack++;
    Undo u;
    u.kind = Undo::STACK;
    u.stack = std::make_shared<Stack>(std::move(static_cast<Stack &>(*t)));
    std::swap(static_cast<Stack &>(s), *u.stack);
    s.push(std::move(u));
    s.version++;
    return r;
  }
  // The caps found later need blocks as well: number all again.
  void makeCapBlocks() { d->top.clear(); at.clear(); makeBlocks(nullptr); }
};

static int remesh(Session &s, int res, bool maps, Session *tool = nullptr, const float *m = nullptr, int op = -1) {
  static const CellTable T;
  if (s.active) throw std::runtime_error("finish the stroke first");
  if (s.hide) throw std::runtime_error("show everything before remeshing");
  int home = s.cur;
  s.setLevel(s.nl() - 1);  // all detail
  s.freshen();
  Remesher r(s, T);
  try { return r.make(std::clamp(res, 8, 4096), maps, home, tool, m, (Remesher::Op)op); }
  catch (...) { if (s.cur != home) s.setLevel(home); throw; }
}
