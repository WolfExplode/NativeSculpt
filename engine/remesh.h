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
//
// Meshes with errors are repaired on the way: borders that touch are joined, holes closed, and separate parts
// that are inside out turned around. Parts that are close but do not touch can be welded, see bridge().
#pragma once
#include <array>

struct Level;
static void enliven(Level &X);

// What a level made by a remesh remembers about it. Never changed once made.
struct Dyna {
  int res = 0;
  float gap = 0;           // how far apart parts were welded, in lattice steps
  float h = 0;             // distance between lattice points, which lie at (i + 0.5) * h
  int o[3]{}, n[3]{};      // the grid of blocks: first block, and number of blocks
  Buf<int> top;            // block -> its number, or -1 when all outside, -2 when all inside
  Buf<uint64_t> S;         // 8 words per block, one per z, bit y * 8 + x: point is inside
  Buf<int> base;           // first vertex of each block
  Buf<uint16_t> first;     // and of each cell, from there
  Buf<int> id;             // in that order: the vertices of the level
  Buf<V3> P;               // positions right after the remesh
  // For patch.h, which changes all of this in place. A block then has cnt vertices from start on in id, with room for
  // some more, and base is no longer used.
  bool live = false;
  int nb = 0, idEnd = 0;
  Buf<int> at, start, cnt, room;  // block -> its place, and where its vertices are
  Buf<uint32_t> cell;             // vertex -> block * 512 + cell
  Buf<int> loc, loc2;             // per block, -1 between patches
  Buf<uint8_t> flag;              // per vertex, 0 between patches
  Buf<uint8_t> seen;              // per place, 0 between patches
  size_t bytes() const {
    return top.bytes() + S.bytes() + base.bytes() + first.bytes() + id.bytes() + P.bytes() + at.bytes() + start.bytes() + cnt.bytes() +
           room.bytes() + cell.bytes() + loc.bytes() + loc2.bytes() + flag.bytes() + seen.bytes();
  }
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

// How much to smooth a point, by its Level::hist: steps ago it is less, and from history steps on nothing. 0: all points the same.
// What was smoothed before is not smoothed again, unless there is more to do now.
struct Fade {
  int clock = 0, history = 0;
  float blur = 0;
  bool polish = false;
  float weight(uint32_t h) const {
    if (history <= 0) return 1;
    const int when = (int)(h >> 8);
    return when ? std::clamp(1 - (float)(clock - when) / history, 0.0f, 1.0f) : 0.0f;
  }
  float blurs(uint32_t h) const { float b = blur * weight(h) - (float)(h & 127); return b < 0.5f ? 0 : b; }
  float polishes(uint32_t h) const { return polish && !(h & 128) ? weight(h) : 0; }
  bool any(uint32_t h) const { return blurs(h) > 0 || polishes(h) > 0; }
  uint32_t after(uint32_t h) const { return (h & ~127u) | std::max(h & 127u, (uint32_t)std::lround(blur * weight(h))) | (polishes(h) > 0 ? 128u : 0u); }
  // How many points of a level there is something to do for.
  int64_t count(const Level &B) const {
    if (!(blur > 0) && !polish) return 0;
    std::atomic<int64_t> n{0};
    pfor((int)B.ch.size(), 4, [&](int c) {
      const Chunk &k = B.ch[c];
      const bool none = B.hist.empty() || B.hist[c].empty();
      if (none && !any(0)) return;
      int m = 0;
      for (int v = k.v0; v < k.v1; v++) m += !B.gone(v) && any(none ? 0 : B.hist[c][v - k.v0]);
      n += m;
    });
    return n;
  }
};

struct Remesher {
  static constexpr int MARGIN = 2;  // lattice steps around the surface that get blocks
  static constexpr float MAXGAP = 48;   // of bridge()
  static constexpr double FINE = 2048;
  static constexpr float TOUCH = 0.25f;  // see touch, in lattice steps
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
  // The old mesh as it is used here: its points, with borders that touch pulled together.
  const V3 *base;
  Buf<V3> joined;            // those points, when they are not simply B.P
  float touch = 0;           // borders this close to each other touch
  std::vector<std::pair<int, int>> seam;  // vertices that became one
  Buf<uint8_t> turned;       // vertices of parts that were inside out

  Remesher(Session &s, const CellTable &t) : s(s), B(s.L()), T(t), base(B.P.p) {}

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
  void corners(int t, int v[3]) const { corners(base, t, v); }
  void corners(const V3 *P, int t, int v[3]) const {
    corners0(P, t, v);
    if (!turned.empty() && t < own() && turned[v[0]]) std::swap(v[1], v[2]);
  }
  void corners0(const V3 *P, int t, int v[3]) const {  // from nv on: middle of a cap, then the tool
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
    constexpr int64_t PIECE = 65536;
    std::vector<std::vector<Rim>> piece((B.e.size() + PIECE - 1) / PIECE);
    pblocks((int64_t)B.e.size(), PIECE, [&](int64_t from, int64_t to) { for (int64_t i = from; i < to; i++) {
      auto &r = piece[from / PIECE];
      const Edge &e = B.e[i];
      int net = 0, face = e.f0;
      for (int k = B.vfo[e.v0]; k < B.ve(e.v0); k++) {
        int f = B.vf[k], b = B.fbeg(f), n = B.fend(f) - b;
        for (int j = 0; j < n; j++) {
          int x = B.fv[b + j], y = B.fv[b + (j + 1) % n];
          if (x == e.v0 && y == e.v1) net++;
          if (x == e.v1 && y == e.v0) net--;
        }
      }
      for (; net > 0; net--) r.push_back({e.v1, e.v0, face});
      for (; net < 0; net++) r.push_back({e.v0, e.v1, face});
    } });
    for (auto &x : piece) r.insert(r.end(), x.begin(), x.end());
    B.dropEdges();
    if (r.empty()) return;
    // Borders that touch become one: each point takes the place of a nearby one. Never of a chain of them,
    // which would pull a finely divided border together.
    std::unordered_map<int, int> to;
    auto of = [&](int v) { auto i = to.find(v); return i == to.end() ? v : i->second; };
    if (touch > 0) {
      std::vector<int> l;
      for (auto &e : r) { l.push_back(e.a); l.push_back(e.b); }
      std::sort(l.begin(), l.end());
      l.erase(std::unique(l.begin(), l.end()), l.end());
      std::unordered_multimap<uint64_t, int> near;
      auto cell = [&](V3 p, int k) { return (int64_t)std::floor((double)(&p.x)[k] / touch); };
      auto key = [](int64_t x, int64_t y, int64_t z) { return (uint64_t)x * 0x9E3779B97F4A7C15ull ^ (uint64_t)y * 0xC2B2AE3D27D4EB4Full ^ (uint64_t)z * 0x165667B19E3779F9ull; };
      for (int v : l) {
        V3 p = B.P[v];
        int best = -1;
        float least = touch * touch;
        for (int i = 0; i < 27; i++) {
          auto [x, end] = near.equal_range(key(cell(p, 0) + i % 3 - 1, cell(p, 1) + i / 3 % 3 - 1, cell(p, 2) + i / 9 - 1));
          for (; x != end; ++x) {
            float d2 = len2(B.P[x->second] - p);
            if (d2 < least || (d2 == least && x->second < best)) { least = d2; best = x->second; }
          }
        }
        if (best < 0) near.emplace(key(cell(p, 0), cell(p, 1), cell(p, 2)), v);
        else { to[v] = best; seam.push_back({v, best}); }
      }
      if (!seam.empty()) {
        joined.alloc(B.nv);
        pcopy(joined.p, B.P.p, B.P.bytes());
        for (auto &k : seam) joined[k.first] = B.P[k.second];
        base = joined.p;
      }
      // Edges that now run along each other both ways are no longer open.
      std::unordered_map<uint64_t, std::vector<Rim>> open;
      std::vector<uint64_t> order;
      for (auto &e : r) {
        int a = of(e.a), b = of(e.b);
        if (a == b) continue;
        uint64_t k = (uint64_t)std::min(a, b) << 32 | (uint32_t)std::max(a, b);
        auto &o = open[k];
        if (o.empty()) order.push_back(k);
        if (!o.empty() && o.back().a == b) o.pop_back(); else o.push_back({a, b, e.face});
      }
      r.clear();
      for (uint64_t k : order) { auto &o = open[k]; r.insert(r.end(), o.begin(), o.end()); o.clear(); }
    }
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

  // Sets of things numbered from 0, joined by several threads at once. The lowest number stands for each set.
  struct Sets {
    std::unique_ptr<std::atomic<int>[]> up;
    explicit Sets(size_t n) : up(new std::atomic<int>[n]) { pblocks((int64_t)n, 1 << 18, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) up[i].store((int)i, std::memory_order_relaxed); }); }
    int root(int i) const {
      for (;;) {
        int p = up[i].load(std::memory_order_relaxed);
        if (p == i) return i;
        int q = up[p].load(std::memory_order_relaxed);
        if (q != p) up[i].compare_exchange_weak(p, q, std::memory_order_relaxed);
        i = q;
      }
    }
    void join(int a, int b) {
      for (;;) {
        a = root(a); b = root(b);
        if (a == b) return;
        if (a < b) std::swap(a, b);
        int e = a;
        if (up[a].compare_exchange_strong(e, b)) return;
      }
    }
  };
  // Turn separate parts that are inside out. One that lies within another part is a hollow, and stays.
  void turnParts() {
    constexpr size_t MOST = 64;
    Sets part(B.nv);
    pblocks(B.nf, 16384, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b; f++) for (int k = B.fbeg((int)f) + 1; k < B.fend((int)f); k++) part.join(B.fv[k - 1], B.fv[k]); });
    for (auto &k : seam) part.join(k.first, k.second);
    std::vector<int> rim(capP.size(), -1);
    for (auto &c : cap) { part.join(c.v[0], c.v[1]); if (rim[c.mid] < 0) rim[c.mid] = c.v[0]; else part.join(rim[c.mid], c.v[0]); }
    int first = part.root(B.fv[0]);
    std::atomic<bool> several{false};
    pblocks(B.nf, 65536, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b && !several; f++) if (part.root(B.fv[B.fbeg((int)f)]) != first) several = true; });
    if (!several) return;
    std::vector<std::atomic<double>> vol(B.nv);
    pblocks(nt + (int64_t)cap.size(), 16384, [&](int64_t a, int64_t b) {
      int last = -1;
      double sum = 0;  // neighbours are mostly of the same part
      for (int64_t t = a; t < b; t++) {
        int v[3];
        corners((int)t, v);
        int r = part.root(v[0]);
        if (r != last) { if (last >= 0) vol[last].fetch_add(sum, std::memory_order_relaxed); last = r; sum = 0; }
        V3 o = base[r], x = at3(base, v[0]) - o, y = at3(base, v[1]) - o, z = at3(base, v[2]) - o;
        sum += (double)dot(x, cross(y, z));
      }
      if (last >= 0) vol[last].fetch_add(sum, std::memory_order_relaxed);
    });
    int main = first;
    for (int v = 0; v < B.nv; v++) if (std::fabs(vol[v]) > std::fabs(vol[main])) main = v;
    std::vector<int> odd;
    for (int v = 0; v < B.nv; v++) if (vol[v] * vol[main] < 0) odd.push_back(v);
    std::stable_sort(odd.begin(), odd.end(), [&](int a, int b) { return std::fabs(vol[a]) > std::fabs(vol[b]); });
    if (odd.size() > MOST) odd.resize(MOST);  // the largest ones: each has to be compared with everything else
    if (odd.empty()) return;
    std::unordered_map<int, int> num;
    for (int v : odd) num.emplace(v, (int)num.size());
    std::vector<std::array<int, 6>> tip(odd.size());  // the points furthest out along each axis
    for (size_t i = 0; i < odd.size(); i++) tip[i].fill(odd[i]);
    for (int v = 0; v < B.nv; v++) {
      auto i = num.find(part.root(v));
      if (i == num.end()) continue;
      for (int k = 0; k < 3; k++) {
        auto &q = tip[i->second];
        if ((&base[v].x)[k] < (&base[q[k * 2]].x)[k]) q[k * 2] = v;
        if ((&base[v].x)[k] > (&base[q[k * 2 + 1]].x)[k]) q[k * 2 + 1] = v;
      }
    }
    turned.zalloc(B.nv);
    std::vector<int> turn;
    for (size_t i = 0; i < odd.size(); i++) {
      std::atomic<int> wind[6]{};
      pblocks(own(), 16384, [&](int64_t a, int64_t b) {
        int w[6]{};
        for (int64_t t = a; t < b; t++) {
          int v[3];
          corners((int)t, v);
          V3 q[3] = {at3(base, v[0]), at3(base, v[1]), at3(base, v[2])};
          int own = -1;
          for (int k = 0; k < 6; k++) {
            // Moved a little to the side, as rays through an edge of the mesh would count twice or not at all.
            double x = base[tip[i][k]].x + 1.234e-3 * h, y = base[tip[i][k]].y + 0.777e-3 * h, z = base[tip[i][k]].z, e[3];
            if (std::max({q[0].x, q[1].x, q[2].x}) < x || std::min({q[0].x, q[1].x, q[2].x}) > x || std::max({q[0].y, q[1].y, q[2].y}) < y || std::min({q[0].y, q[1].y, q[2].y}) > y) continue;
            for (int j = 0; j < 3; j++) { V3 m = q[(j + 1) % 3], n = q[(j + 2) % 3]; e[j] = ((double)n.x - m.x) * (y - m.y) - ((double)n.y - m.y) * (x - m.x); }
            double sum = e[0] + e[1] + e[2];
            if (!((e[0] > 0 && e[1] > 0 && e[2] > 0) || (e[0] < 0 && e[1] < 0 && e[2] < 0)) || (e[0] * q[0].z + e[1] * q[1].z + e[2] * q[2].z) / sum <= z) continue;
            if (own < 0) own = part.root(v[0]) == odd[i];
            if (!own) w[k] += sum > 0 ? 1 : -1;
          }
        }
        for (int k = 0; k < 6; k++) wind[k] += w[k];
      });
      bool within = true;
      for (auto &w : wind) within = within && w != 0;
      if (!within) turn.push_back(odd[i]);
    }
    if (turn.empty()) { turned.clear(); return; }
    std::sort(turn.begin(), turn.end());
    pblocks(B.nv, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) turned[v] = std::binary_search(turn.begin(), turn.end(), part.root((int)v)); });
  }

  // More faces than there can be, or than there is memory for.
  static bool tooMany(int64_t faces) { return faces > 60000000 && (faces > 140000000 || freeMemory() < faces * 220); }
  // m: from the space of the tool to that of the sculpt, three rows of four. After flip and h are known.
  void loadTool(Session &from, const float *m, Op o) {
    Remesher c(from, T);
    c.listTris();
    float size0 = std::cbrt(std::fabs(dot(V3{m[0], m[4], m[8]}, cross(V3{m[1], m[5], m[9]}, V3{m[2], m[6], m[10]}))));
    c.h = size0 > 0 && std::isfinite(h / size0) ? h / size0 : 0;
    c.touch = c.h * TOUCH;
    c.closeHoles();
    if (c.nt) c.turnParts();
    size_t n = (size_t)c.tris();
    if (n + own() > INT32_MAX / 4) throw std::runtime_error("the other object is too dense");
    op = o;
    toolP.resize((size_t)c.B.nv + c.capP.size());
    V3 lo{1e30f, 1e30f, 1e30f}, hi = lo * -1.0f;
    std::atomic<bool> far{false};
    std::mutex mx;
    pblocks((int64_t)toolP.size(), 65536, [&](int64_t a, int64_t b) {
      V3 l{1e30f, 1e30f, 1e30f}, g = l * -1.0f;
      for (int64_t i = a; i < b; i++) {
        V3 p = c.at3(c.base, (int)i);
        p = {m[0] * p.x + m[1] * p.y + m[2] * p.z + m[3], m[4] * p.x + m[5] * p.y + m[6] * p.z + m[7], m[8] * p.x + m[9] * p.y + m[10] * p.z + m[11]};
        if (!(std::fabs(p.x * inv) < 2e5f && std::fabs(p.y * inv) < 2e5f && std::fabs(p.z * inv) < 2e5f)) { far = true; return; }  // keeps winding() within 64 bits
        toolP[i] = p;
        l = {std::min(l.x, p.x), std::min(l.y, p.y), std::min(l.z, p.z)};
        g = {std::max(g.x, p.x), std::max(g.y, p.y), std::max(g.z, p.z)};
      }
      std::lock_guard<std::mutex> k(mx);
      lo = {std::min(l.x, lo.x), std::min(l.y, lo.y), std::min(l.z, lo.z)};
      hi = {std::max(g.x, hi.x), std::max(g.y, hi.y), std::max(g.z, hi.z)};
    });
    if (far) throw std::runtime_error("the other object is too large or too far away for this resolution");
    toolT.resize(n * 3);
    std::vector<std::pair<double, double>> part(n / 65536 + 1, {0, 0});  // added in order: the same result every time
    pblocks((int64_t)n, 65536, [&](int64_t a, int64_t b) {
      double vol = 0, sum = 0;
      for (int64_t t = a; t < b; t++) {
        int *v = &toolT[t * 3];
        c.corners((int)t, v);
        V3 x = (toolP[v[0]] - toolP[0]) * inv, y = (toolP[v[1]] - toolP[0]) * inv, z = (toolP[v[2]] - toolP[0]) * inv, k = cross(y - x, z - x);
        vol += (double)dot(x, k) / 6;
        sum += ((double)std::fabs(k.x) + std::fabs(k.y) + std::fabs(k.z)) * 0.5;
      }
      part[a / 65536] = {vol, sum};
    });
    double vol = 0, sum = 0;
    for (auto &x : part) { vol += x.first; sum += x.second; }
    double size = (double)std::max(hi.x - lo.x, std::max(hi.y - lo.y, hi.z - lo.z)) * inv;
    if (!(std::fabs(vol) > size * size * size * 1e-9)) throw std::runtime_error("the other object has no volume");
    if (op == UNION && tooMany((int64_t)std::min(sum, 1e18))) throw std::runtime_error("this would make too many faces: choose a lower resolution");
    if ((vol < 0) != toolTurned()) pblocks((int64_t)n, 65536, [&](int64_t a, int64_t b) { for (int64_t t = a; t < b; t++) std::swap(toolT[t * 3 + 1], toolT[t * 3 + 2]); });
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
  // When only a part changes: chunks of the old mesh with a vertex that moved, and columns of blocks where the
  // inside has to be found again.
  std::vector<uint8_t> movedCh, col;
  void findMoved(const uint8_t *mv) {
    movedCh.assign(B.ch.size(), 0);
    pfor((int)B.ch.size(), 8, [&](int c) {
      auto &k = B.ch[c];
      bool x = std::memchr(mv + k.v0, 1, (size_t)(k.v1 - k.v0)) != nullptr;
      for (size_t i = 0; i < k.foreign.size() && !x; i++) x = mv[k.foreign[i]] != 0;
      movedCh[c] = x;
    });
  }
  // eachTri() for triangles with a vertex that moved, and those of the tool.
  template <class F> void eachMoved(const V3 *P, const uint8_t *mv, F &&f) const {
    eachIn(P, [&](int c) { return movedCh[c] != 0; }, [&](int t, V3 a, V3 b, V3 c) {
      const int *q = B.fv.p + (size_t)(t >> 1) * 4;
      if (mv[q[0]] || mv[q[1]] || mv[q[2]] || mv[q[3]]) f(t, a, b, c);
    });
    if (tris() > nt) eachTri(P, nullptr, nt, tris(), f);
  }
  // eachTri() for the chunks that pass, without the tool.
  template <class T, class F> void eachIn(const V3 *P, T &&pass, F &&f) const {
    pfor((int)B.ch.size(), 1, [&](int c) {
      if (!pass(c)) return;
      for (int t = B.ch[c].f0 * 2; t < B.ch[c].f1 * 2; t++) {
        int v[3];
        corners(P, t, v);
        f(t, grid(P[v[0]]), grid(P[v[1]]), grid(P[v[2]]));
      }
    });
  }
  // The blocks around a chunk, m steps further than its surface.
  void blocksOf(int c, float m, int lo[3], int hi[3]) const {
    V3 a = grid(B.ch[c].lo), b = grid(B.ch[c].hi);
    for (int k = 0; k < 3; k++) {
      lo[k] = std::max(0, (int)std::floor(((&a.x)[k] - m) * 0.125f));
      hi[k] = std::min(d->n[k] - 1, (int)std::floor(((&b.x)[k] + m) * 0.125f));
    }
  }
  // Blocks with a point in Q, and those around them.
  std::vector<uint8_t> aroundQ() const {
    std::vector<uint8_t> r(nb, 0);
    const Dyna &D = *d;
    pfor(nb, 64, [&](int b) {
      uint64_t any = 0;
      for (int k = 0; k < 8; k++) any |= Q[(size_t)b * 8 + k];
      if (!any) return;
      int x = at[b] % D.n[0], y = at[b] / D.n[0] % D.n[1], z = at[b] / D.n[0] / D.n[1];
      for (int e = 0; e < 27; e++) {
        int i = x + e % 3 - 1, j = y + e / 3 % 3 - 1, k = z + e / 9 - 1;
        if (i < 0 || j < 0 || k < 0 || i >= D.n[0] || j >= D.n[1] || k >= D.n[2]) continue;
        int g = D.top[place(i, j, k)];
        if (g >= 0) mark(r[g]);
      }
    });
    return r;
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
    ext(base, B.nv);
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
    if (all > 1.8e8 || std::max({D.n[0], D.n[1], D.n[2]}) > 1000) throw std::runtime_error("this resolution is too high for the size of the sculpt");
    Buf<uint8_t> used;
    used.zalloc((size_t)all);
    auto use = [&](int, V3 a, V3 b, V3 c) { blocksAt(a, b, c, MARGIN, [&](size_t i) { mark(used[i]); }); };
    if (old) { eachMoved(base, mv, use); eachMoved(old->P.p, mv, use); }
    else eachTri(base, use);
    if (old) {
      eachOld([&](int, size_t i) { used[i] = 1; });
    }
    // Neighbours in space get numbers close to each other: the faces of the new mesh follow this order.
    std::vector<std::pair<uint64_t, int>> l;
    if (old && std::equal(D.o, D.o + 3, old->o)) {  // those of the old lattice are in order
      l.assign(old->base.n - 1, {0, -1});
      eachOld([&](int o, size_t i) { l[o] = {order(i), (int)i}; used[i] = 2; });
      std::erase_if(l, [](auto &k) { return k.second < 0; });  // outside of the new grid
    }
    const size_t kept = l.size();
    for (size_t i = 0; i < used.n; i++)
      if (used[i] == 1) {
        l.push_back({order(i), (int)i});
      }
    std::sort(l.begin() + kept, l.end());
    std::inplace_merge(l.begin(), l.begin() + kept, l.end());
    nb = (int)l.size();
    D.top.alloc(used.n);
    pblocks((int64_t)used.n, 1 << 20, [&](int64_t a, int64_t b) { std::fill(D.top.p + a, D.top.p + b, -1); });
    at.resize(nb);
    for (int i = 0; i < nb; i++) { at[i] = l[i].second; D.top[l[i].second] = i; }
  }
  uint64_t order(size_t i) const {
    uint64_t x = i % d->n[0], y = i / d->n[0] % d->n[1], z = i / d->n[0] / d->n[1], k = 0;
    for (int b = 0; b < 10; b++) k |= (x >> b & 1) << (3 * b) | (y >> b & 1) << (3 * b + 1) | (z >> b & 1) << (3 * b + 2);
    return k;
  }
  // Blocks for more places, once S is there.
  void addBlocks(std::vector<int> l) {
    Dyna &D = *d;
    std::sort(l.begin(), l.end());
    l.erase(std::unique(l.begin(), l.end()), l.end());
    std::erase_if(l, [&](int p) { return D.top[p] >= 0; });
    if (l.empty()) return;
    l.insert(l.end(), at.begin(), at.end());
    std::sort(l.begin(), l.end(), [&](int a, int b) { return order(a) < order(b); });
    nb = (int)l.size();
    Buf<uint64_t> S((size_t)nb * 8), q;
    if (!Q.empty()) q.alloc((size_t)nb * 8);
    pfor(nb, 64, [&](int i) {
      int k = D.top[l[i]];
      if (k >= 0) std::memcpy(S.p + (size_t)i * 8, D.S.p + (size_t)k * 8, 64); else std::memset(S.p + (size_t)i * 8, uni[l[i]] ? 255 : 0, 64);
      if (q.empty()) return;
      if (k >= 0) std::memcpy(q.p + (size_t)i * 8, Q.p + (size_t)k * 8, 64); else std::memset(q.p + (size_t)i * 8, 0, 64);
    });
    for (int i = 0; i < nb; i++) D.top[l[i]] = i;
    at = std::move(l);
    D.S = std::move(S);
    Q = std::move(q);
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
  // tool: that of the tool instead, which may reach out of the grid. With an old lattice only the columns in col are
  // looked at. The others are as they were, and left empty in F.
  bool winding(const V3 *P, Buf<uint64_t> &F, Buf<uint8_t> &in, bool tool = false) {
    const Dyna &D = *d;
    const bool turn = tool ? toolTurned() : flip;
    const int nx = D.n[0] * 8, ny = D.n[1] * 8, nz = D.n[2] * 8;
    Buf<int8_t> under;  // passes below the grid: 64 per column of blocks
    if (tool) under.zalloc((size_t)nx * ny);
    Buf<int8_t> step;
    step.alloc((size_t)nb * 512);
    const size_t nc = (size_t)D.n[0] * D.n[1];
    pfor(nb, 64, [&](int b) { if (!old || col[at[b] % nc]) std::memset(step.p + (size_t)b * 512, 0, 512); });
    auto count = [&](int, V3 a, V3 b, V3 c) {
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
    };
    if (old && !tool)
      eachIn(P, [&](int c) {
        if (movedCh[c]) return true;
        int lo[3], hi[3];
        blocksOf(c, 1, lo, hi);
        for (int y = lo[1]; y <= hi[1]; y++) for (int x = lo[0]; x <= hi[0]; x++) if (col[(size_t)y * D.n[0] + x]) return true;
        return false;
      }, count);
    else eachTri(P, nullptr, tool ? own() : 0, tool ? tris() : own(), count);
    F.alloc((size_t)nb * 8, nb + 32768);
    in.alloc(D.top.n);
    std::atomic<bool> whole{true};
    pfor(D.n[0] * D.n[1], 8, [&](int c) {
      if (old && !col[c]) {
        for (int z = 0; z < D.n[2]; z++) {
          size_t p = (size_t)z * D.n[1] * D.n[0] + c;
          int i = D.top[p];
          in[p] = i < 0 && !tool && oldInside(p);
          if (i >= 0) std::memset(F.p + (size_t)i * 8, 0, 64);
        }
        return;
      }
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
  // Fills Q with what is near something that changed, and col.
  void findChanged(const Buf<uint8_t> &mv) {
    const Dyna &D = *d;
    Q.zalloc((size_t)nb * 8);
    col.assign((size_t)D.n[0] * D.n[1], 0);
    for (const V3 *P : {(const V3 *)old->P.p, base})
      eachMoved(P, mv.p, [&](int t, V3 a, V3 b, V3 c) {
        // Every ray through the triangle, also where it passes no block.
        int x0 = std::max(0, (int)std::floor((std::min(a.x, std::min(b.x, c.x)) - 1) * 0.125f)), x1 = std::min(D.n[0] - 1, (int)std::floor((std::max(a.x, std::max(b.x, c.x)) + 1) * 0.125f));
        int y0 = std::max(0, (int)std::floor((std::min(a.y, std::min(b.y, c.y)) - 1) * 0.125f)), y1 = std::min(D.n[1] - 1, (int)std::floor((std::max(a.y, std::max(b.y, c.y)) + 1) * 0.125f));
        for (int y = y0; y <= y1; y++) for (int x = x0; x <= x1; x++) mark(col[(size_t)y * D.n[0] + x]);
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
    std::vector<uint8_t> by = aroundQ();
    eachOld([&](int o, size_t p) {
      int n = old->base[o + 1] - old->base[o];
      if (!n || !by[D.top[p]]) return;
      const uint16_t *f = old->first.p + (size_t)o * 512;
      int c = 0;
      for (int k = 0; k < n; k++) {
        if (!mv[old->id[old->base[o] + k]]) continue;
        while (c < 511 && f[c + 1] <= k) c++;
        setBit(Q, D.top[p], c & 7, c >> 3 & 7, c >> 6);
      }
    });
    pfor(nb, 64, [&](int b) {
      uint64_t any = 0;
      for (int k = 0; k < 8; k++) any |= Q[(size_t)b * 8 + k];
      if (any) mark(col[at[b] % col.size()]);
    });
  }
  // The old lattice, except where the surface changed.
  void changedPart(Buf<uint64_t> &F) {
    const Dyna &D = *d;
    Buf<uint64_t> F0;
    Buf<uint8_t> in0;
    winding(old->P.p, F0, in0);
    auto &S = d->S;
    S.alloc((size_t)nb * 8, nb + 32768);
    pfor(nb, 64, [&](int b) { uint64_t x = oldInside(at[b]) ? ~0ull : 0; for (int k = 0; k < 8; k++) S[(size_t)b * 8 + k] = x; });
    eachOld([&](int o, size_t p) { std::memcpy(S.p + (size_t)D.top[p] * 8, old->S.p + (size_t)o * 8, 64); });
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
  static bool even(const uint8_t *c) { uint64_t x; std::memcpy(&x, c, 8); return !x || !~x; }  // 8 cells without surface
  // Drop what is only a few points large: crumbs that float beside the sculpt, and bubbles inside it.
  void dropSpecks() {
    constexpr int MOST = 20;
    std::mutex m;
    std::vector<std::array<int, 3>> flip;  // block, point, new value
    auto get = [&](int b, int x, int y, int z, int &i, int &c) { return cellAt(b, x, y, z, i, c) ? (int)(d->S[(size_t)i * 8 + (c >> 6)] >> (c & 63) & 1) : -1; };
    std::vector<uint8_t> by;  // the old lattice has none
    if (old) by = aroundQ();
    pfor(nb, 16, [&](int b) {
      if (old && !by[b]) return;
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

  // ---------------------------------------------------------------- welding parts that do not touch
  Buf<uint64_t> weld;  // points filled between parts
  // Fill the space between separate parts that are at most gap steps apart. A part is never welded to itself, so
  // creases and folds stay open. A point is filled when the ways to the two nearest parts are together short
  // enough, and a ball as large as the gap could not get to it from outside: that leaves no bulge around the weld.
  // on: a cube of n points a side. to: for the points at least R from its sides, the squared distance to the
  // nearest one that is on, or BEYOND when that is more than R along some axis.
  static constexpr uint16_t BEYOND = 30000;
  static void distances(const std::vector<uint8_t> &on, int n, int R, std::vector<uint16_t> &to) {
    thread_local std::vector<uint16_t> a, b;
    const int m = n - 2 * R;
    a.resize((size_t)n * n * m);
    b.resize((size_t)n * m * m);
    to.resize((size_t)m * m * m);
    for (int i = 0; i < n * n; i++) {
      const uint8_t *q = &on[(size_t)i * n];
      uint16_t *o = &a[(size_t)i * m];
      int last = -1000;
      for (int x = 0; x < n; x++) { if (q[x]) last = x; if (x >= R && x < n - R) o[x - R] = x - last <= R ? (uint16_t)((x - last) * (x - last)) : BEYOND; }
      last = 1000;
      for (int x = n - 1; x >= R; x--) { if (q[x]) last = x; if (x < n - R && last - x <= R) o[x - R] = std::min(o[x - R], (uint16_t)((last - x) * (last - x))); }
    }
    auto pass = [&](uint16_t *o, const uint16_t *f, size_t step) {  // one row, from the rows around it
      std::fill(o, o + m, BEYOND);
      for (int e = -R; e <= R; e++) {
        const uint16_t *g = f + (ptrdiff_t)step * e;
        const __m256i add = _mm256_set1_epi16((short)(e * e));
        int x = 0;
        for (; x + 16 <= m; x += 16) _mm256_storeu_si256((__m256i *)(o + x), _mm256_min_epu16(_mm256_loadu_si256((const __m256i *)(o + x)), _mm256_adds_epu16(_mm256_loadu_si256((const __m256i *)(g + x)), add)));
        for (; x < m; x++) o[x] = (uint16_t)std::min<int>(o[x], g[x] + e * e);
      }
    };
    for (int z = 0; z < n; z++) for (int y = 0; y < m; y++) pass(&b[((size_t)z * m + y) * m], &a[((size_t)z * n + y + R) * m], m);
    for (int z = 0; z < m; z++) for (int y = 0; y < m; y++) pass(&to[((size_t)z * m + y) * m], &b[((size_t)(z + R) * m + y) * m], (size_t)m * m);
  }
  bool bridge(float gap) {
    const Dyna &D = *d;
    const float reach = gap + 1.5f;  // from a point inside to one inside: the surfaces are half a step or more away from each
    const int R = (int)reach, n0 = D.n[0], n1 = D.n[1], n2 = D.n[2];
    // Parts within each block, by point: 0 outside, else a number from 1.
    Buf<uint8_t> lab((size_t)nb * 512);
    Buf<int> first(nb + 1);
    pfor(nb, 16, [&](int b) {
      const uint64_t *w = D.S.p + (size_t)b * 8;
      uint8_t *l = lab.p + (size_t)b * 512;
      uint64_t left[8], any = 0, all = ~0ull;
      for (int z = 0; z < 8; z++) { left[z] = w[z]; any |= w[z]; all &= w[z]; }
      std::memset(l, all == ~0ull ? 1 : 0, 512);
      first[b] = any ? 1 : 0;
      if (!any || all == ~0ull) return;
      constexpr uint64_t C0 = 0x0101010101010101ull;
      auto row = [](uint64_t x) { return x | (x << 1 & ~C0) | (x >> 1 & ~(C0 << 7)); };
      int n = 0;
      for (int z0 = 0; z0 < 8; z0++)
        while (left[z0]) {
          uint64_t m[8]{}, x[8];
          m[z0] = left[z0] & (0 - left[z0]);
          for (bool more = true; more;) {  // points across a square are connected, as in the mesh
            more = false;
            for (int z = 0; z < 8; z++) {
              uint64_t r = row(m[z]), k = r | r << 8 | r >> 8;
              for (int e : {z - 1, z + 1}) if (e >= 0 && e < 8) k |= row(m[e]) | m[e] << 8 | m[e] >> 8;
              x[z] = k & w[z];
              more = more || x[z] != m[z];
            }
            std::memcpy(m, x, 64);
          }
          n++;
          for (int z = 0; z < 8; z++) { left[z] &= ~m[z]; for (uint64_t k = m[z]; k; k &= k - 1) l[z * 64 + (int)_tzcnt_u64(k)] = (uint8_t)n; }
        }
      first[b] = n;
    });
    int64_t total = 0;
    for (int b = 0; b < nb; b++) { int k = first[b]; first[b] = (int)total; total += k; }
    first[nb] = (int)total;
    if (total + (int64_t)D.top.n > INT32_MAX) return false;
    Sets sets((size_t)total + D.top.n);
    // Number of the set of a point, or -1 outside. Places without a block come after all others.
    auto node = [&](int x, int y, int z) {
      if (x < 0 || y < 0 || z < 0 || x >= n0 * 8 || y >= n1 * 8 || z >= n2 * 8) return -1;
      size_t p = place(x >> 3, y >> 3, z >> 3);
      int i = D.top[p];
      if (i < 0) return uni[p] ? (int)(total + p) : -1;
      int k = lab[(size_t)i * 512 + (z & 7) * 64 + (y & 7) * 8 + (x & 7)];
      return k ? first[i] + k - 1 : -1;
    };
    pfor(nb, 16, [&](int b) {
      if (first[b] == first[b + 1]) return;
      int p = at[b], ox = p % n0 * 8, oy = p / n0 % n1 * 8, oz = p / n0 / n1 * 8, la = -1, lb = -1;
      for (int c = 0; c < 512; c++) {
        int x = c & 7, y = c >> 3 & 7, z = c >> 6, k = lab[(size_t)b * 512 + c];
        if (!k || (x > 0 && x < 7 && y > 0 && y < 7 && z > 0 && z < 7)) continue;
        int a = first[b] + k - 1;
        for (int e = 0; e < 27; e++) {
          int dx = e % 3 - 1, dy = e / 3 % 3 - 1, dz = e / 9 - 1;
          if (!(((x + dx) | (y + dy) | (z + dz)) & ~7) || std::abs(dx) + std::abs(dy) + std::abs(dz) > 2) continue;
          int o = node(ox + x + dx, oy + y + dy, oz + z + dz);
          if (o < 0 || (a == la && o == lb)) continue;
          sets.join(la = a, lb = o);
        }
      }
    });
    pblocks((int64_t)D.top.n, 1 << 14, [&](int64_t a, int64_t b) {
      for (int64_t p = a; p < b; p++) {
        if (D.top[p] >= 0 || !uni[p]) continue;
        int x = (int)(p % n0), y = (int)(p / n0 % n1), z = (int)(p / n0 / n1);
        for (int k = 0; k < 3; k++) { int o = node((x + (k == 0)) * 8, (y + (k == 1)) * 8, (z + (k == 2)) * 8); if (o >= 0) sets.join((int)(total + p), o); }
      }
    });
    std::atomic<bool> several{false};
    int one = total ? sets.root(0) : -1;
    pblocks(total, 1 << 14, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b && !several; i++) if (sets.root((int)i) != one) several = true; });
    if (!several) return false;
    // Places that have two parts close by: the lowest and the highest number around them differ.
    const int K = (int)((reach - 1) / 8) + 1;
    Buf<int> lo(D.top.n), hi(D.top.n);
    pblocks((int64_t)D.top.n, 1 << 12, [&](int64_t a, int64_t b) {
      for (int64_t p = a; p < b; p++) {
        int i = D.top[p];
        lo[p] = INT32_MAX; hi[p] = -1;
        if (i < 0) { if (uni[p]) lo[p] = hi[p] = sets.root((int)(total + p)); continue; }
        for (int k = first[i]; k < first[i + 1]; k++) { int r = sets.root(k); lo[p] = std::min(lo[p], r); hi[p] = std::max(hi[p], r); }
      }
    });
    for (int ax = 0; ax < 3; ax++) {
      int n = D.n[ax];
      size_t st = ax == 0 ? 1 : ax == 1 ? n0 : (size_t)n0 * n1;
      pblocks((int64_t)(D.top.n / n), 256, [&](int64_t a, int64_t b) {
        std::vector<int> l(n), g(n);
        for (int64_t q = a; q < b; q++) {
          size_t s0 = ax == 0 ? q * n0 : ax == 1 ? q % n0 + q / n0 * n0 * n1 : q;
          for (int i = 0; i < n; i++) { l[i] = lo[s0 + i * st]; g[i] = hi[s0 + i * st]; }
          for (int i = 0; i < n; i++)
            for (int j = std::max(0, i - K); j <= std::min(n - 1, i + K); j++) { lo[s0 + i * st] = std::min(lo[s0 + i * st], l[j]); hi[s0 + i * st] = std::max(hi[s0 + i * st], g[j]); }
        }
      });
    }
    constexpr int TB = 4, W = TB * 8;  // work is done in cubes of TB blocks
    int t0 = (n0 + TB - 1) / TB, t1 = (n1 + TB - 1) / TB, t2 = (n2 + TB - 1) / TB;
    std::vector<uint8_t> use((size_t)t0 * t1 * t2);
    for (size_t p = 0; p < D.top.n; p++)
      if (hi[p] >= 0 && lo[p] != hi[p] && !(D.top[p] < 0 && uni[p])) use[(p / n0 / n1 / TB * t1 + p / n0 % n1 / TB) * t0 + p % n0 / TB] = 1;
    lo.clear(); hi.clear();
    std::vector<int> tiles;
    for (size_t i = 0; i < use.size(); i++) if (use[i]) tiles.push_back((int)i);
    // The nearest points of the two nearest parts, found one axis after the other.
    struct Two {
      int l[2], d[2];
      void add(int m, int e) {
        int k = m == l[0] ? 0 : m == l[1] ? 1 : 2;
        if (e >= d[std::min(k, 1)]) return;
        if (k && e < d[0]) { l[1] = l[0]; d[1] = d[0]; k = 0; }
        k = std::min(k, 1);
        l[k] = m; d[k] = e;
      }
    };
    static constexpr Two NONE2 = {{-1, -1}, {INT32_MAX, INT32_MAX}};
    const int E = W + 2 * R, R2 = (int)(reach * reach);
    std::mutex m;
    std::vector<std::array<int, 3>> fill;
    pfor((int)tiles.size(), 1, [&](int i) {
      int o[3] = {tiles[i] % t0 * W, tiles[i] / t0 % t1 * W, tiles[i] / t0 / t1 * W};
      thread_local std::vector<Two> A, C;
      thread_local std::vector<uint8_t> some;
      A.resize((size_t)E * E * W);
      C.resize((size_t)E * W * W);
      some.assign((size_t)E * E, 0);
      std::vector<int> line(E);
      for (int z = 0; z < E; z++)
        for (int y = 0; y < E; y++) {
          bool any = false;
          int last = -2, is = -1;
          for (int x = 0; x < E; x++) {
            int k = node(o[0] + x - R, o[1] + y - R, o[2] + z - R);
            if (k != last) { last = k; is = k < 0 ? -1 : sets.root(k); }
            line[x] = is;
            any = any || is >= 0;
          }
          if (!any) continue;
          some[(size_t)z * E + y] = 1;
          Two *q = &A[((size_t)z * E + y) * W];
          std::fill(q, q + W, NONE2);
          for (int dir = -1; dir <= 1; dir += 2) {
            int l[2] = {-1, -1}, at[2]{};  // the last two parts passed
            for (int j = 0; j < E; j++) {
              int x = dir < 0 ? j : E - 1 - j;
              if (line[x] >= 0) { if (line[x] != l[0]) { l[1] = l[0]; at[1] = at[0]; l[0] = line[x]; } at[0] = x; }
              if (x < R || x >= R + W) continue;
              for (int k = 0; k < 2; k++) if (l[k] >= 0 && std::abs(at[k] - x) <= R) q[x - R].add(l[k], (at[k] - x) * (at[k] - x));
            }
          }
        }
      for (int z = 0; z < E; z++)
        for (int y = 0; y < W; y++) {
          Two *q = &C[((size_t)z * W + y) * W];
          std::fill(q, q + W, NONE2);
          for (int e = -R; e <= R; e++) {
            if (!some[(size_t)z * E + y + R + e]) continue;
            const Two *f = &A[((size_t)z * E + y + R + e) * W];
            for (int x = 0; x < W; x++) for (int k = 0; k < 2; k++) if (f[x].l[k] >= 0 && f[x].d[k] + e * e <= R2) q[x].add(f[x].l[k], f[x].d[k] + e * e);
          }
        }
      std::vector<std::array<int, 3>> mine;
      bool wide = false;
      Two q[W];
      for (int z = 0; z < W; z++)
        for (int y = 0; y < W; y++) {
          std::fill(q, q + W, NONE2);
          for (int e = -R; e <= R; e++) {
            const Two *f = &C[((size_t)(z + R + e) * W + y) * W];
            for (int x = 0; x < W; x++) for (int k = 0; k < 2; k++) if (f[x].l[k] >= 0 && f[x].d[k] + e * e <= R2) q[x].add(f[x].l[k], f[x].d[k] + e * e);
          }
          for (int x = 0; x < W; x++) {
            const Two &t = q[x];
            if (t.l[1] < 0 || !t.d[0]) continue;
            float l = std::sqrt((float)t.d[0]) + std::sqrt((float)t.d[1]);
            if (l > reach || o[0] + x >= n0 * 8 || o[1] + y >= n1 * 8 || o[2] + z >= n2 * 8) continue;
            mine.push_back({x, y, z});
            wide = wide || l > 3.5f;
          }
        }
      if (mine.empty()) return;
      if (wide) {  // where the middle of a ball can be, and from there what it reaches
        const int n = W + 4 * R;
        thread_local std::vector<uint8_t> on;
        thread_local std::vector<uint16_t> to;
        on.resize((size_t)n * n * n);
        for (int z = 0, j = 0; z < n; z++) for (int y = 0; y < n; y++) for (int x = 0; x < n; x++) on[j++] = node(o[0] + x - 2 * R, o[1] + y - 2 * R, o[2] + z - 2 * R) >= 0;
        distances(on, n, R, to);
        on.resize(to.size());
        for (size_t j = 0; j < to.size(); j++) on[j] = to[j] > R2;
        distances(on, E, R, to);
        size_t left = 0;
        for (auto g : mine) if (to[((size_t)g[2] * W + g[1]) * W + g[0]] > R2) mine[left++] = g;
        mine.resize(left);
      }
      for (auto &g : mine) for (int k = 0; k < 3; k++) g[k] += o[k];
      std::lock_guard<std::mutex> k(m);
      fill.insert(fill.end(), mine.begin(), mine.end());
    });
    if (fill.empty()) return false;
    std::vector<int> need;
    for (auto &f : fill)
      for (int k = 0; k < 8; k++) {
        int x = (f[0] + (k & 1 ? 2 : -2)) >> 3, y = (f[1] + (k & 2 ? 2 : -2)) >> 3, z = (f[2] + (k & 4 ? 2 : -2)) >> 3;
        if (x < 0 || y < 0 || z < 0 || x >= n0 || y >= n1 || z >= n2) continue;
        int p = (int)place(x, y, z);
        if (D.top[p] < 0 && (need.empty() || need.back() != p)) need.push_back(p);
      }
    addBlocks(std::move(need));
    weld.zalloc((size_t)nb * 8);
    for (auto &f : fill) {
      size_t k = (size_t)D.top[place(f[0] >> 3, f[1] >> 3, f[2] >> 3)] * 8 + (f[2] & 7);
      uint64_t bit = 1ull << ((f[1] & 7) * 8 + (f[0] & 7));
      weld[k] |= bit;
      d->S[k] |= bit;
      if (!Q.empty()) Q[k] |= bit;
    }
    return true;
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
          if (!(c & 7) && even(&cfg[(size_t)b * 512 + c])) { c += 7; continue; }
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
    std::vector<uint8_t> use;  // chunks, when only a part changes
    if (old) {
      use.assign(B.ch.size(), 0);
      pfor((int)B.ch.size(), 8, [&](int c) {
        int lo[3], hi[3];
        blocksOf(c, 2, lo, hi);
        for (int z = lo[2]; z <= hi[2] && !use[c]; z++) for (int y = lo[1]; y <= hi[1]; y++) for (int x = lo[0]; x <= hi[0]; x++) { int i = D.top[place(x, y, z)]; if (i >= 0 && want[i]) use[c] = 1; }
      });
    }
    std::vector<std::atomic<int>> n(nb);
    // Calls f(block, first triangle, how many).
    auto each = [&](auto &&f) {
      auto g = [&](int t, V3 a, V3 b, V3 c) { blocksAt(a, b, c, 1.5f, [&](size_t p) { int i = D.top[p]; if (i >= 0 && want[i]) f(i, t, 1); }); };
      if (!B.quads) { eachTri(base, g); return; }
      pfor((int)B.ch.size(), 1, [&](int c) {
        if (old && !use[c]) return;
        for (int q = B.ch[c].f0; q < B.ch[c].f1; q++) {  // both halves at once
          const int *v = B.fv.p + (size_t)q * 4;
          V3 a = base[v[0]], b = a;
          for (int k = 1; k < 4; k++) { V3 x = base[v[k]]; a = {std::min(a.x, x.x), std::min(a.y, x.y), std::min(a.z, x.z)}; b = {std::max(b.x, x.x), std::max(b.y, x.y), std::max(b.z, x.z)}; }
          a = grid(a); b = grid(b);
          int lo[3], hi[3];
          int64_t many = 1;
          for (int k = 0; k < 3; k++) {
            lo[k] = std::max(0, (int)std::floor(((&a.x)[k] - 1.5f) * 0.125f));
            hi[k] = std::min(D.n[k] - 1, (int)std::floor(((&b.x)[k] + 1.5f) * 0.125f));
            many *= std::max(0, hi[k] - lo[k] + 1);
          }
          if (many > 8) {  // a large face: only the blocks it really comes near
            for (int t = q * 2; t < q * 2 + 2; t++) { int w[3]; corners(t, w); g(t, grid(base[w[0]]), grid(base[w[1]]), grid(base[w[2]])); }
            continue;
          }
          for (int z = lo[2]; z <= hi[2]; z++) for (int y = lo[1]; y <= hi[1]; y++) for (int x = lo[0]; x <= hi[0]; x++) { int i = D.top[place(x, y, z)]; if (i >= 0 && want[i]) f(i, q * 2, 2); }
        }
      });
      if (tris() > nt) eachTri(base, nullptr, nt, tris(), g);
    };
    each([&](int i, int, int k) { n[i].fetch_add(k, std::memory_order_relaxed); });
    lfirst.alloc(nb + 1);
    int64_t k = 0;
    for (int i = 0; i < nb; i++) { lfirst[i] = (int)k; k += n[i]; n[i] = lfirst[i]; }
    if (k > INT32_MAX) throw std::runtime_error("the mesh is too dense for this resolution");
    lfirst[nb] = (int)k;
    list.alloc(k);
    each([&](int i, int t, int k) { int o = n[i].fetch_add(k, std::memory_order_relaxed); for (int j = 0; j < k; j++) list[o + j] = t + j; });
    pfor(nb, 16, [&](int i) { if (!std::is_sorted(list.p + lfirst[i], list.p + lfirst[i + 1])) std::sort(list.p + lfirst[i], list.p + lfirst[i + 1]); });  // the same result every time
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
    for (int k = B.vfo[v]; k < B.ve(v); k++) m = std::min(m, dot(norm(B.faceNormal(B.vf[k]), B.N[v]), B.N[v]));
    float t = std::clamp((m - 0.85f) / 0.09f, 0.0f, 1.0f);
    return t * t * (3 - 2 * t);
  }
  // The triangles near a block, eight at a time: triangles that follow each other are close to each other.
  struct Near {
    struct Eight { __m256 a[3], ab[3], ac[3], n[3], iab, iac, ibc, in, dab, dac, dot; };
    std::vector<Eight> t;
    std::vector<float> box[6], away;
    int n = 0;
  };
  void load(int b, Near &q) const {
    int k = lfirst[b + 1] - lfirst[b];
    q.n = (k + 7) / 8;
    if ((int)q.t.size() < q.n) q.t.resize(q.n);
    for (auto &v : q.box) if ((int)v.size() < q.n + 8) v.resize(q.n + 8);
    if ((int)q.away.size() < q.n + 8) q.away.resize(q.n + 8);
    const __m256 zero = _mm256_setzero_ps(), one = _mm256_set1_ps(1), sg = _mm256_set1_ps(flip ? -1.0f : 1.0f);
    for (int g = 0; g < q.n; g++) {
      alignas(32) float f[9][8]{};  // three corners. Empty places have no area, and are never used
      float lo[3] = {1e18f, 1e18f, 1e18f}, hi[3] = {-1e18f, -1e18f, -1e18f};
      for (int i = 0; i < 8 && g * 8 + i < k; i++) {
        int v[3];
        corners(list[lfirst[b] + g * 8 + i], v);
        for (int c = 0; c < 3; c++) {
          V3 x = at3(base, v[c]);
          for (int a = 0; a < 3; a++) { float y = (&x.x)[a]; f[c * 3 + a][i] = y; lo[a] = std::min(lo[a], y); hi[a] = std::max(hi[a], y); }
        }
      }
      for (int a = 0; a < 3; a++) { q.box[a][g] = lo[a]; q.box[a + 3][g] = hi[a]; }
      auto &e = q.t[g];
      __m256 bc[3];
      for (int a = 0; a < 3; a++) {
        e.a[a] = _mm256_load_ps(f[a]);
        e.ab[a] = _mm256_sub_ps(_mm256_load_ps(f[3 + a]), e.a[a]);
        e.ac[a] = _mm256_sub_ps(_mm256_load_ps(f[6 + a]), e.a[a]);
        bc[a] = _mm256_sub_ps(e.ac[a], e.ab[a]);
      }
      for (int a = 0; a < 3; a++) {
        int x = (a + 1) % 3, y = (a + 2) % 3;
        e.n[a] = _mm256_mul_ps(sg, _mm256_sub_ps(_mm256_mul_ps(e.ab[x], e.ac[y]), _mm256_mul_ps(e.ab[y], e.ac[x])));
      }
      auto inverse = [&](__m256 x) { return _mm256_and_ps(_mm256_cmp_ps(x, zero, _CMP_GT_OQ), _mm256_div_ps(one, x)); };
      e.dab = dot8(e.ab, e.ab); e.dac = dot8(e.ac, e.ac); e.dot = dot8(e.ab, e.ac);
      e.iab = inverse(e.dab); e.iac = inverse(e.dac); e.ibc = inverse(dot8(bc, bc)); e.in = inverse(dot8(e.n, e.n));
    }
    for (auto &v : q.box) std::fill(v.begin() + q.n, v.begin() + q.n + 8, 1e18f);
  }
  static __m256 dot8(const __m256 *a, const __m256 *b) { return _mm256_add_ps(_mm256_add_ps(_mm256_mul_ps(a[0], b[0]), _mm256_mul_ps(a[1], b[1])), _mm256_mul_ps(a[2], b[2])); }
  // Squared distances of a point from eight triangles.
  static __m256 away8(const Near::Eight &e, const __m256 *p) {
    const __m256 zero = _mm256_setzero_ps(), one = _mm256_set1_ps(1);
    __m256 w[3], bc[3], wb[3];
    for (int a = 0; a < 3; a++) { w[a] = _mm256_sub_ps(p[a], e.a[a]); bc[a] = _mm256_sub_ps(e.ac[a], e.ab[a]); wb[a] = _mm256_sub_ps(w[a], e.ab[a]); }
    __m256 x = dot8(w, e.ab), y = dot8(w, e.ac), h = dot8(w, e.n);
    auto edge = [&](const __m256 *o, const __m256 *d, __m256 t) {
      t = _mm256_min_ps(one, _mm256_max_ps(zero, t));
      __m256 r[3];
      for (int a = 0; a < 3; a++) r[a] = _mm256_sub_ps(o[a], _mm256_mul_ps(t, d[a]));
      return dot8(r, r);
    };
    __m256 l = _mm256_min_ps(edge(w, e.ab, _mm256_mul_ps(x, e.iab)), _mm256_min_ps(edge(w, e.ac, _mm256_mul_ps(y, e.iac)), edge(wb, bc, _mm256_mul_ps(dot8(wb, bc), e.ibc))));
    __m256 u = _mm256_mul_ps(e.in, _mm256_sub_ps(_mm256_mul_ps(e.dac, x), _mm256_mul_ps(e.dot, y)));
    __m256 v = _mm256_mul_ps(e.in, _mm256_sub_ps(_mm256_mul_ps(e.dab, y), _mm256_mul_ps(e.dot, x)));
    __m256 in = _mm256_and_ps(_mm256_and_ps(_mm256_cmp_ps(u, zero, _CMP_GE_OQ), _mm256_cmp_ps(v, zero, _CMP_GE_OQ)), _mm256_cmp_ps(_mm256_add_ps(u, v), one, _CMP_LE_OQ));
    return _mm256_blendv_ps(l, _mm256_mul_ps(_mm256_mul_ps(h, h), e.in), in);
  }
  // The nearest place that faces the same way as n.
  V3 onto(int b, Near &q, V3 p, V3 n, Src &src) const {
    const __m256 P[3] = {_mm256_set1_ps(p.x), _mm256_set1_ps(p.y), _mm256_set1_ps(p.z)}, N[3] = {_mm256_set1_ps(n.x), _mm256_set1_ps(n.y), _mm256_set1_ps(n.z)};
    const __m256 zero = _mm256_setzero_ps(), none = _mm256_set1_ps(1e30f);
    float best = 4 * h * h;
    int hit = -1;
    auto look = [&](int g) {
      auto &e = q.t[g];
      __m256 l = _mm256_blendv_ps(none, away8(e, P), _mm256_cmp_ps(dot8(e.n, N), zero, _CMP_GT_OQ));
      if (!_mm256_movemask_ps(_mm256_cmp_ps(l, _mm256_set1_ps(best), _CMP_LT_OQ))) return;
      alignas(32) float f[8];
      _mm256_store_ps(f, l);
      for (int i = 0; i < 8; i++) if (f[i] < best) { best = f[i]; hit = g * 8 + i; }
    };
    // The closest box first, so that few others are left to look at.
    int first = -1;
    float least = best;
    for (int g = 0; g < q.n; g += 8) {
      __m256 r[3];
      for (int a = 0; a < 3; a++) r[a] = _mm256_max_ps(zero, _mm256_max_ps(_mm256_sub_ps(_mm256_loadu_ps(&q.box[a][g]), P[a]), _mm256_sub_ps(P[a], _mm256_loadu_ps(&q.box[a + 3][g]))));
      __m256 l = dot8(r, r);
      _mm256_storeu_ps(&q.away[g], l);
      if (_mm256_movemask_ps(_mm256_cmp_ps(l, _mm256_set1_ps(least), _CMP_LT_OQ))) for (int i = g; i < g + 8; i++) if (q.away[i] < least) { least = q.away[i]; first = i; }
    }
    if (first < 0) return p;
    look(first);
    for (int g = 0; g < q.n; g += 8)
      for (int m = _mm256_movemask_ps(_mm256_cmp_ps(_mm256_loadu_ps(&q.away[g]), _mm256_set1_ps(best), _CMP_LT_OQ)); m; m &= m - 1) {
        int i = g + (int)_tzcnt_u32(m);
        if (i != first && q.away[i] < best) look(i);
      }
    if (hit < 0) return p;
    src.tri = list[lfirst[b] + hit];
    int v[3];
    corners(src.tri, v);
    V3 A = at3(base, v[0]), E = at3(base, v[1]), C = at3(base, v[2]), g = (A + E + C) * (1.0f / 3);
    V3 to = nearest(p, A, E, C, src.w);
    float size = std::sqrt(std::max(len2(A - g), std::max(len2(E - g), len2(C - g))));
    // On faces larger than the new ones, follow the curve that the normals of their corners describe.
    if (size > 0.4f * h && src.tri < nt) {
      V3 add{0, 0, 0};
      for (int i = 0; i < 3; i++)
        if (src.w[i] > 0) {
          V3 N = B.N[v[i]];
          float l = dot(base[v[i]] - to, N) * src.w[i];
          if (std::fabs(l) > 2e-4f * h) add += N * (l * round(v[i]));  // less than that cannot be seen
        }
      add = add * 0.75f;
      float l = len(add);
      if (l < h) to += add;
    }
    return to;
  }

  // ---------------------------------------------------------------- the new mesh
  struct Shape { std::unique_ptr<Session> t; Buf<Src> src; };  // the mesh, and where its vertices came from
  // False when nothing changed since the last time, unless all is set.
  // gap: see bridge(), 0 for not at all. tool: see loadTool().
  bool shape(int res, float gap, Session *tool, const float *m44, Op with, bool all, Shape &out) {
    std::vector<int> stale;
    for (int c = 0; c < (int)B.ch.size(); c++) if (B.draw[c] == 1) stale.push_back(c);
    pfor((int)stale.size(), 1, [&](int i) { B.chunkNormals(stale[i]); });
    listTris();
    if (!nt) throw std::runtime_error("there are no faces to remesh");
    const V3 *P = B.P.p;
    Buf<uint8_t> mv;
    bool idle = false;  // nothing changed, but there may be more to weld than before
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
      idle = !any && !tool;
      if (idle && gap <= old->gap && !all) return false;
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
    d->gap = gap;
    inv = 1 / h;
    touch = h * TOUCH;
    if (!B.closed) closeHoles();
    if (!old) turnParts();
    P = base;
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
    if (!old || tool) measure();  // a remeshed level faces outwards, and has about as many faces as it will get
    if (tooMany(sum)) throw std::runtime_error("this would make about " + std::to_string(sum / 1000000) + " million faces" + (sum > 140000000 ? "" : ", too many for the free memory") + ": choose a lower resolution");
    flip = !old && vol < 0;
    if (tool) loadTool(*tool, m44, with);

    if (old) findMoved(mv.p);
    makeBlocks(old ? mv.p : nullptr);
    if (old) findChanged(mv);
    Buf<uint64_t> F;
    if (!winding(P, F, uni) && cap.empty()) {  // faces that look the wrong way: close the surface around them
      closeHoles();
      P = base;
      makeCapBlocks();
      winding(P, F, uni);
    }
    if (tool) combine(P, F);
    if (old) changedPart(F); else d->S = std::move(F);
    F.clear();
    dropSpecks();
    if (gap > 0 && bridge(gap)) dropSpecks();
    else if (idle && !all) return false;
    makeCells();

    // Vertices, numbered by block and cell.
    d->base.alloc(nb + 1);
    d->first.alloc((size_t)nb * 512, (size_t)nb * 64 + 2097152);
    pfor(nb, 16, [&](int b) {
      const uint8_t *c = cfg.p + (size_t)b * 512;
      uint16_t *f = d->first.p + (size_t)b * 512;
      int k = 0;
      for (int i = 0; i < 512; i += 8) {
        if (even(c + i)) { for (int j = i; j < i + 8; j++) f[j] = (uint16_t)k; continue; }
        for (int j = i; j < i + 8; j++) { f[j] = (uint16_t)k; k += T.n[c[j]]; }
      }
      d->base[b] = k;
    });
    int64_t nv = 0;
    for (int b = 0; b < nb; b++) { int k = d->base[b]; d->base[b] = (int)nv; nv += k; }
    if (nv > 200000000) throw std::runtime_error("the mesh would get too large");
    d->base[nb] = (int)nv;
    // Faces: every lattice edge from a point of this block, where the surface passes.
    Buf<int> nq(nb + 1);
    std::atomic<bool> torn{false};
    auto quads = [&](int b, auto &&f) {
      const uint8_t *cb = cfg.p + (size_t)b * 512;
      for (int c = 0; c < 512; c++) {
        if (!(c & 7) && even(cb + c)) { c += 7; continue; }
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
    X.roomy = true;
    X.nf = t->blF = (int)nf;
    X.nc = t->blC = (int)nf * 4;
    X.fv.alloc(X.nc, X.more(X.nc));
    pfor(nb, 16, [&](int b) {
      int *o = X.fv.p + (size_t)nq[b] * 4;
      int by[8];  // this block, and those before it along x + 2y + 4z
      for (int k = 0; k < 8; k++) { int c; by[k] = cellAt(b, -(k & 1), -(k >> 1 & 1), -(k >> 2), by[k], c) ? by[k] : -1; }
      quads(b, [&](int c, int a, int in) {
        static constexpr int turn[4][2] = {{1, 1}, {0, 1}, {0, 0}, {1, 0}};
        for (int j = 0; j < 4; j++) {
          int u = turn[in ? j : 3 - j][0], v = turn[in ? j : 3 - j][1], p[3] = {c & 7, c >> 3 & 7, c >> 6};
          p[(a + 1) % 3] -= u;
          p[(a + 2) % 3] -= v;
          int i = by[(p[0] < 0) | (p[1] < 0) << 1 | (p[2] < 0) << 2], k = (p[2] & 7) * 64 + (p[1] & 7) * 8 + (p[0] & 7);
          if (i < 0) { torn = true; *o++ = 0; continue; }
          size_t q = (size_t)i * 512 + k;
          *o++ = d->base[i] + d->first[q] + T.of[cfg[q]][a * 4 + u + 2 * v];
        }
      });
    });
    if (torn) throw std::runtime_error("the sculpt could not be remeshed at this resolution");
    d->id = X.renumber((int)nv);
    const Buf<int> &m = d->id;
    t->blV = (int)nv;
    finishBase(*t);

    // Where the new vertices are. Those in cells that did not change are the old ones.
    X.P.alloc(nv, X.more(nv));
    Buf<Src> src(nv);
    std::vector<uint8_t> want(nb, 1);
    Buf<uint8_t> between;  // vertices on a weld: there is no old surface to lay them onto
    if (!weld.empty()) between.zalloc(nv);
    Buf<int> oldAt;
    if (old) {
      oldAt.alloc(nb);
      std::fill(oldAt.p, oldAt.p + nb, -1);
      eachOld([&](int o, size_t p) { oldAt[d->top[p]] = o; });
    }
    pfor(nb, 16, [&](int b) {
      const uint8_t *c = cfg.p + (size_t)b * 512;
      if (d->base[b] == d->base[b + 1]) { want[b] = 0; return; }
      uint8_t ch[512], we[512];
      if (!weld.empty()) gather(weld, b, we, [](size_t) { return false; });
      int o = -1;
      if (old) { gather(Q, b, ch, [](size_t) { return false; }); o = oldAt[b]; want[b] = 0; }
      int p = at[b], n0 = d->n[0], n1 = d->n[1], v = d->base[b];
      V3 org{(float)((p % n0 + d->o[0]) * 8), (float)((p / n0 % n1 + d->o[1]) * 8), (float)((p / n0 / n1 + d->o[2]) * 8)};
      for (int i = 0; i < 512; i++)
        for (int k = 0; k < T.n[c[i]]; k++, v++) {
          int w = m[v];
          src[w] = Src();
          if (!weld.empty() && we[i]) between[w] = 1;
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
      // With an old lattice only the new ones are looked at.
      std::vector<int> act;
      std::vector<V3> to;
      if (old) { for (int v = 0; v < nv; v++) if (src[v].tri >= -1) act.push_back(v); to.resize(act.size()); }
      Buf<V3> tmp;
      if (!old) tmp.alloc(nv, X.more(nv));
      auto pull = [&](int v, float f, bool slide) {
        V3 g{0, 0, 0};
        int n = 0;
        X.eachNb(v, [&](int w) { g += X.P[w]; n++; });
        V3 e = (g * (1.0f / n) - X.P[v]) * f;
        if (slide) e = e - X.N[v] * dot(e, X.N[v]);
        return X.P[v] + e;
      };
      auto relax = [&](float f, bool slide) {
        if (old) {
          pblocks((int64_t)act.size(), 1024, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) to[i] = pull(act[i], f, slide); });
          for (size_t i = 0; i < act.size(); i++) X.P[act[i]] = to[i];
          return;
        }
        pblocks(nv, 16384, [&](int64_t a, int64_t b) {
          for (int64_t v = a; v < b; v++) tmp[v] = pull((int)v, f, slide);
        });
        std::swap(tmp, X.P);
      };
      listNear(want);
      auto lay = [&] {
        if (!old) X.allNormals();
        else {
          if (X.N.empty()) X.N.alloc(nv, X.more(nv));
          pblocks((int64_t)act.size(), 1024, [&](int64_t a, int64_t b) {
            for (int64_t i = a; i < b; i++) {
              V3 n{0, 0, 0};
              for (int k = X.vfo[act[i]]; k < X.ve(act[i]); k++) n += X.faceNormal(X.vf[k]);
              X.N[act[i]] = norm(n);
            }
          });
        }
        pfor(nb, 1, [&](int b) {
          if (!want[b]) return;
          thread_local Near q;
          load(b, q);
          for (int v = d->base[b]; v < d->base[b + 1]; v++) { int w = m[v]; if (src[w].tri >= -1 && (between.empty() || !between[w])) X.P[w] = onto(b, q, X.P[w], X.N[w], src[w]); }
        });
      };
      relax(0.7f, false);
      relax(0.7f, false);
      lay();
      relax(0.5f, true);
      lay();
      if (!between.empty()) smoothWelds(X, src, between);
    }
    list.clear();
    cfg.clear();
    out.t = std::move(t);
    out.src = std::move(src);
    return true;
  }
  // Remember the lattice, and where the surface was that it describes.
  bool kept = false;
  void keep(const Buf<V3> &P) {
    if (kept) return;
    kept = true;
    for (int i = 0; i < d->top.n; i++) if (d->top[i] < 0) d->top[i] = uni[i] ? -2 : -1;
    d->P.alloc(P.n, P.n / 8 + 65536);
    pcopy(d->P.p, P.p, P.bytes());
  }
  float maskOf(const Src &q) const {
    if (q.tri < -1) return B.M[-2 - q.tri];
    if (q.tri < 0 || q.tri >= own()) return 0;
    int c[3];
    corners(q.tri, c);
    float x = B.M[c[0]];  // exactly the old value where all corners have the same
    for (int k = 1; k < 3; k++) if (c[k] < B.nv) x += q.w[k] * (B.M[c[k]] - B.M[c[0]]);
    return std::clamp(x, 0.0f, 1.0f);
  }
  uint32_t histOf(const Src &q) const {
    if (q.tri < -1) return B.histAt(-2 - q.tri);
    int c[3];
    corners(q.tri, c);
    const int k = q.w[0] >= q.w[1] && q.w[0] >= q.w[2] ? 0 : q.w[1] >= q.w[2] ? 1 : 2;
    return c[k] < B.nv ? B.histAt(c[k]) : (uint32_t)s.clock << 8;
  }
  // Smooth the vertices of l. wb, wp: how much of blur and of the polishing each gets.
  static void smooth(Level &X, const std::vector<int> &l, const std::vector<float> &wb, const std::vector<float> &wp, float blur, bool polish) {
    std::vector<V3> to(l.size());
    auto step = [&](const std::vector<float> &w, auto &&move) {
      pblocks((int64_t)l.size(), 4096, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) to[i] = w[i] > 0 ? X.P[l[i]] + move(l[i]) * w[i] : X.P[l[i]]; });
      pblocks((int64_t)l.size(), 16384, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) X.P[l[i]] = to[i]; });
    };
    for (float left = blur * 0.6f; left > 0; left -= 1) {
      float f = 0.5f * std::min(left, 1.0f);
      step(wb, [&](int v) { V3 g{0, 0, 0}; int n = 0; X.eachNb(v, [&](int k) { g += X.P[k]; n++; }); return (g * (1.0f / n) - X.P[v]) * f; });
    }
    if (!polish) return;
    // Even out the directions of faces, each mostly with those that already look about the same way, so that edges
    // stay. Then move the vertices to where the faces have these directions.
    std::vector<int> use, rim;  // the faces of these vertices, and those around them
    auto unique = [](std::vector<int> &a) { std::sort(a.begin(), a.end()); a.erase(std::unique(a.begin(), a.end()), a.end()); };
    for (size_t i = 0; i < l.size(); i++) if (wp[i] > 0) for (int k = X.vfo[l[i]]; k < X.ve(l[i]); k++) use.push_back(X.vf[k]);
    unique(use);
    for (int f : use) for (int c = 0; c < 4; c++) { int v = X.fv[(size_t)f * 4 + c]; for (int k = X.vfo[v]; k < X.ve(v); k++) rim.push_back(X.vf[k]); }
    unique(rim);
    Buf<V3> N(X.nf), M(X.nf);  // only used at these faces
    pblocks((int64_t)rim.size(), 16384, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) N[rim[i]] = M[rim[i]] = norm(X.faceNormal(rim[i])); });
    for (int i = 0; i < 8; i++) {
      pblocks((int64_t)use.size(), 4096, [&](int64_t a, int64_t b) {
        for (int64_t j = a; j < b; j++) {
          const int f = use[j];
          V3 sum{0, 0, 0};
          for (int c = 0; c < 4; c++) {
            int v = X.fv[(size_t)f * 4 + c];
            for (int k = X.vfo[v]; k < X.ve(v); k++) { V3 n = N[X.vf[k]]; sum += n * std::exp(len2(n - N[f]) * -4.0f); }
          }
          M[f] = norm(sum);
        }
      });
      std::swap(N, M);
    }
    for (int i = 0; i < 15; i++)
      step(wp, [&](int v) {
        V3 g{0, 0, 0};
        int n = 0;
        for (int k = X.vfo[v]; k < X.ve(v); k++, n++) {
          const int *y = X.fv.p + (size_t)X.vf[k] * 4;
          V3 u = N[X.vf[k]];
          g += u * dot(u, (X.P[y[0]] + X.P[y[1]] + X.P[y[2]] + X.P[y[3]]) * 0.25f - X.P[v]);
        }
        return g * (1.0f / n);
      });
  }
  // Smooth by their history the vertices for which there is something to do, except where the mask is. The lattice has to fit
  // the surface when the next remesh changes only a part of it, so what moved is remeshed again, like something that was sculpted.
  void soften(Shape &q, const Fade &fade, Buf<uint32_t> &hist) {
    Level &X = *q.t->lv[0];
    std::vector<int> l;
    std::vector<float> wb, wp;
    float most = 0;
    bool any = false;
    for (int v = 0; v < X.nv; v++) if (fade.any(hist[v])) l.push_back(v);
    if (l.empty()) return;
    wb.resize(l.size()); wp.resize(l.size());
    const bool masked = B.hasMask();
    for (size_t i = 0; i < l.size(); i++) {
      float w = masked ? 1 - maskOf(q.src[l[i]]) : 1.0f;
      uint32_t &x = hist[l[i]];
      wb[i] = fade.blurs(x) * w; wp[i] = fade.polishes(x) * w;
      most = std::max(most, wb[i]);
      any = any || wp[i] > 0;
      x = fade.after(x);
    }
    if (!(most > 0) && !any) return;
    if (most > 0) for (float &w : wb) w /= most;
    Buf<V3> before(X.nv);
    pcopy(before.p, X.P.p, X.P.bytes());
    smooth(X, l, wb, wp, most, any);
    X.allNormals();
    keep(before);
    X.dyn = d;
    Remesher again(*q.t, T);
    Shape r;
    if (!again.shape(d->res, 0, nullptr, nullptr, NONE, false, r)) return;
    Buf<uint32_t> h(r.src.n);
    pblocks((int64_t)r.src.n, 16384, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) {
        const Src &k = r.src[v];
        int c[3], e = k.w[0] >= k.w[1] && k.w[0] >= k.w[2] ? 0 : k.w[1] >= k.w[2] ? 1 : 2;
        if (k.tri >= 0) again.corners(k.tri, c);
        h[v] = k.tri < -1 ? hist[-2 - k.tri] : k.tri >= 0 && c[e] < X.nv ? hist[c[e]] : fade.after((uint32_t)fade.clock << 8);
      }
    });
    hist = std::move(h);
    pblocks((int64_t)r.src.n, 16384, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) {
        Src &k = r.src[v];
        if (k.tri < -1) { k = q.src[-2 - k.tri]; continue; }
        if (k.tri < 0) continue;
        int c[3];
        again.corners(k.tri, c);
        k = q.src[c[k.w[0] >= k.w[1] && k.w[0] >= k.w[2] ? 0 : k.w[1] >= k.w[2] ? 1 : 2]];
      }
    });
    again.keep(r.t->lv[0]->P);
    d = again.d;
    q.t = std::move(r.t);
    q.src = std::move(r.src);
  }
  // 0: nothing changed since the last time, 1: all of it is new, 2: only a part.
  // fade: how to smooth. Where there is more to do than the last time, that is done too.
  int make(int res, float gap, const Fade &fade, bool maps, int home, Session *tool = nullptr, const float *m44 = nullptr, Op with = NONE) {
    const int64_t todo = s.nl() == 1 && B.dyn && B.dyn->res == res ? fade.count(B) : 0;
    const bool all = todo > 0;
    Shape made;
    if (!shape(res, gap, tool, m44, with, all, made)) return 0;
    Buf<uint32_t> hist;
    hist.zalloc(made.src.n);
    if (!B.hist.empty() || tool) {
      const uint32_t now = (uint32_t)s.clock << 8;
      const bool one = s.nl() == 1;
      std::vector<int> l;
      std::mutex lm;
      pblocks((int64_t)hist.n, 16384, [&](int64_t a, int64_t b) {
        std::vector<int> mine;
        for (int64_t v = a; v < b; v++) {
          const Src &k = made.src[v];
          if (tool && k.tri >= own()) { hist[v] = now; mine.push_back((int)v); }
          else if (one && k.tri != -1) hist[v] = histOf(k);
        }
        if (!mine.empty()) { std::lock_guard<std::mutex> g(lm); l.insert(l.end(), mine.begin(), mine.end()); }
      });
      // The seam has two sides: some of what is around the tool belongs to it.
      for (int i = 0; i < 4 && !l.empty(); i++) {
        std::vector<int> next;
        for (int v : l) made.t->lv[0]->eachNb(v, [&](int k) { if (hist[k] != now) { hist[k] = now; next.push_back(k); } });
        l = std::move(next);
      }
    }
    if (fade.blur > 0 || fade.polish) soften(made, fade, hist);
    d->gap = gap;
    auto &t = made.t;
    auto &src = made.src;
    Level &X = *t->lv[0];
    const int nv = X.nv, nf = X.nf;
    X.D.alloc(nv, X.more(nv));
    X.M.zalloc(nv, X.more(nv));
    if (B.hasMask()) pblocks(nv, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) X.M[v] = maskOf(src[v]); });
    X.allNormals();
    X.setHist(hist);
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
            for (int k = B.vfo[o[0]]; k < B.ve(o[0]) && !n; k++) {
              const int *y = B.fv.p + (size_t)B.vf[k] * 4;
              if (std::find(y, y + 4, o[2]) != y + 4 && std::find(y, y + 4, o[1]) != y + 4 && std::find(y, y + 4, o[3]) != y + 4) from[n++] = B.vf[k];
            }
          }
          for (int k = 0; k < 4 && !(same && n); k++) {
            int y = src[q[k]].tri;
            if (y >= 0) from[n++] = faceOf(y);
            else if (y < -1 && B.vfo[-2 - y] < B.ve(-2 - y)) from[n++] = B.vf[B.vfo[-2 - y]];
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
      i.first->alloc(i.second, X.more(i.second));
      int *q = i.first->p;
      pblocks(i.second, 1 << 18, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) q[v] = (int)v; });
    }
    keep(X.P);
    X.dyn = d;
    enliven(X);
    t->encodeDirty(0);
    int r = old && todo * 2 < B.verts() ? 2 : 1;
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
  // Takes the steps of the lattice out of the welds, without making them thinner. What the vertices carry comes from
  // the parts on either side.
  void smoothWelds(Level &X, Buf<Src> &src, const Buf<uint8_t> &between) {
    std::vector<int> l;
    for (int v = 0; v < X.nv; v++) if (between[v]) l.push_back(v);
    std::vector<V3> to(l.size());
    for (int k = 0; k < 40; k++) {
      float f = k & 1 ? -0.53f : 0.5f;
      pblocks((int64_t)l.size(), 4096, [&](int64_t a, int64_t b) {
        for (int64_t i = a; i < b; i++) {
          V3 g{0, 0, 0};
          int n = 0;
          X.eachNb(l[i], [&](int w) { g += X.P[w]; n++; });
          to[i] = X.P[l[i]] + (g * (1.0f / n) - X.P[l[i]]) * f;
        }
      });
      pblocks((int64_t)l.size(), 16384, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) X.P[l[i]] = to[i]; });
    }
    std::vector<std::pair<int, Src>> got;
    do {
      got.clear();
      std::vector<int> left;
      for (int v : l) {
        Src q;
        X.eachNb(v, [&](int w) { if (q.tri == -1) q = src[w]; });
        if (q.tri == -1) left.push_back(v); else got.push_back({v, q});
      }
      for (auto &g : got) src[g.first] = g.second;
      l = std::move(left);
    } while (!got.empty() && !l.empty());
  }
  // The caps found later need blocks as well: number all again.
  void makeCapBlocks() { d->top.clear(); at.clear(); makeBlocks(nullptr); }
};

#include "patch.h"

// Smooths in place what there is to smooth, and fits the lattice to it. more: as one step with the record before. Returns
// whether it did something.
static bool smoothHere(Session &s, const Fade &fade, const CellTable &T, bool more) {
  Level &B = s.L();
  if (!fade.count(B)) return false;
  std::vector<int> l, cs;
  std::vector<float> wb, wp;
  float most = 0;
  bool any = false;
  B.hist.resize(B.ch.size());
  for (int c = 0; c < (int)B.ch.size(); c++) {
    const Chunk &k = B.ch[c];
    const bool none = B.hist[c].empty();
    if (none && !fade.any(0)) continue;
    const size_t n = l.size();
    for (int v = k.v0; v < k.v1; v++) {
      const uint32_t h = none ? 0 : B.hist[c][v - k.v0];
      if (B.gone(v) || !fade.any(h)) continue;
      const float w = 1 - B.M[v];
      l.push_back(v);
      wb.push_back(fade.blurs(h) * w); wp.push_back(fade.polishes(h) * w);
      most = std::max(most, wb.back());
      any = any || wp.back() > 0;
    }
    if (l.size() > n) cs.push_back(c);
  }
  if (most > 0) for (float &w : wb) w /= most;
  s.rec = Undo();
  s.rec.level = s.cur;
  s.rec.chain = more;
  s.slot.assign(B.ch.size(), -1);
  s.prepareTouch(cs);
  pfor((int)cs.size(), 1, [&](int i) { s.saveP(cs[i]); s.keepH(s.rec.uc[s.slot[cs[i]]]); });
  { int c = 0; for (int v : l) { if (!B.ch[c].owns(v)) c = B.chunkOf(v); uint32_t &h = B.histOf(c)[v - B.ch[c].v0]; h = fade.after(h); } }
  const bool moves = most > 0 || any;
  if (moves) Remesher::smooth(B, l, wb, wp, most, any);
  s.rec.redraw = cs;
  s.commit(nullptr);
  std::vector<uint8_t> hit(B.ch.size(), 0);
  for (int c : cs) hit[c] = B.draw[c] = 1;
  B.surfaceChanged(hit, false);
  s.push(std::move(s.rec));
  s.rec = Undo();
  s.version++;
  s.freshen();
  static const std::vector<V3> none;
  if (moves && patch(s, B.dyn->res, T, &none) == 2) s.undo.back().chain = true;
  return moves;
}

// gap: how far apart parts may be to be welded, in lattice steps.
// blur: smoothing, 0 to 100. polish: smooths too, but keeps edges. history: see Fade. With levels there is none.
static int remesh(Session &s, int res, float gap, float blur, bool polish, bool maps, Session *tool = nullptr, const float *m = nullptr, int op = -1, int history = 0) {
  static const CellTable T;
  if (s.active) throw std::runtime_error("finish the stroke first");
  if (s.hide) throw std::runtime_error("show everything before remeshing");
  if (!(gap > 0) || op == Remesher::SUBTRACT || op == Remesher::INTERSECT) gap = 0;  // would close the cut again
  if (gap > Remesher::MAXGAP) throw std::runtime_error("the merge distance is too large for this resolution: lower one of them");
  int home = s.cur;
  s.setLevel(s.nl() - 1);  // all detail
  s.freshen();
  Fade fade{s.clock, s.nl() == 1 ? history : 0, blur > 0 ? std::min(blur, 100.0f) : 0.0f, polish};
  const bool here = !(gap > 0) && !maps && (s.nl() > 1 || fade.count(s.L()) * 4 < s.L().verts());
  if (here) {
    if (tool && mostlyEmpty(s.L())) pack(s);
    if (tool) fade.clock = ++s.clock;  // a step like a stroke
    const With with{tool, m, (Remesher::Op)op};
    int r = -1;
    try { r = patch(s, std::clamp(res, 8, 4096), T, nullptr, nullptr, tool ? &with : nullptr); }
    catch (...) { if (tool) s.clock--; if (s.cur != home) s.setLevel(home); throw; }
    if (tool && r <= 0) s.clock--;
    if (r >= 0) return smoothHere(s, fade, T, r == 2) ? 2 : r;
  }
  pack(s);
  if (tool) fade.clock = ++s.clock;
  Remesher r(s, T);
  try { return r.make(std::clamp(res, 8, 4096), gap, fade, maps, home, tool, m, (Remesher::Op)op); }
  catch (...) { if (tool) s.clock--; if (s.cur != home) s.setLevel(home); throw; }
}

bool Session::canCarve() const { return nl() == 1 && lv[0]->dyn && lv[0]->dyn->res > 0 && !mt && !hide && ls.layers.empty(); }
// Only what changed, or nothing at all.
static int carvePatch(Session &s, const Swath *cut) {
  static const CellTable T;
  if (!s.canCarve() || s.active) return -1;
  s.freshen();
  int r = patch(s, s.lv[0]->dyn->res, T, &s.came, cut);
  if (r < 0 && s.lv[0]->loose) {  // mostly empty places by now: tidy up, and once more
    pack(s);
    if (s.canCarve()) r = patch(s, s.lv[0]->dyn->res, T, &s.came, cut);
  }
  return r;
}
