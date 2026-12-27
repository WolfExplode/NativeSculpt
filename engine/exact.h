// NativeSculpt - GPL-3.0-or-later
// Boolean that keeps both surfaces as they are: faces are split only where the two meet.
//
// What crosses what is decided with exact arithmetic, on the tool as if it was larger by nothing: every vertex of it is moved
// along its normal, and all of them to one side, by amounts smaller than any number. That way nothing ever just touches: walls
// that lie flat on each other are cut through, and the crossings of an edge with the triangles always fit together. The new
// faces come from those crossings alone, so the result is closed however short or flat they are. Only then come the places,
// which are rounded.
#pragma once
#include "remesh.h"
#include <set>

// ---------------------------------------------------------------- exact signs
// An exact sum of doubles.
struct Sum {
  double e[256];
  int n = 0;
  void add(double b) {
    int k = 0;
    for (int i = 0; i < n; i++) {
      double a = e[i], s = a + b, t = s - a, r = (a - (s - t)) + (b - t);
      if (r != 0) e[k++] = r;
      b = s;
    }
    if (b != 0) e[k++] = b;
    n = k;
  }
  double value() const { double s = 0; for (int i = 0; i < n; i++) s += e[i]; return s; }
  int sign() const { return n ? e[n - 1] > 0 ? 1 : -1 : 0; }
};
struct Side { int sign; int order; double value; };  // order: how small the value is, 0 when it is a real number

struct ExactPoint { V3 p; const int16_t *m; };  // m: which way it moves, null for a point of the sculpt

// Which side of the triangle a, b, c the point d is on. 1: that its normal points to. 0 only when the triangle has no area.
struct Orient {
  static double det(const double r[4][4], const int o[3]) {
    const double *a = r[o[0]], *b = r[o[1]], *c = r[o[2]];
    return a[0] * (b[1] * c[2] - b[2] * c[1]) + a[1] * (b[2] * c[0] - b[0] * c[2]) + a[2] * (b[0] * c[1] - b[1] * c[0]);
  }
  static void add(Sum &s, const double r[4][4]) {
    static constexpr int o[4][3] = {{1, 2, 3}, {0, 2, 3}, {0, 1, 3}, {0, 1, 2}}, pm[6][3] = {{0, 1, 2}, {1, 2, 0}, {2, 0, 1}, {0, 2, 1}, {1, 0, 2}, {2, 1, 0}};
    for (int k = 0; k < 4; k++) {
      if (r[k][3] == 0) continue;
      const double *q[3] = {r[o[k][0]], r[o[k][1]], r[o[k][2]]};
      for (int i = 0; i < 6; i++) {
        double x = q[0][pm[i][0]] * q[1][pm[i][1]], z = q[2][pm[i][2]];  // both have few digits: x is exact
        if (x == 0 || z == 0) continue;
        if ((k & 1) != (i >= 3)) x = -x;
        double h = x * z, l = std::fma(x, z, -h);
        if (l != 0) s.add(l);
        s.add(h);
      }
    }
  }
  static Side side(const ExactPoint *q) {
    {
      D3 o = dbl(q[3].p), a = dbl(q[0].p) - o, b = dbl(q[1].p) - o, c = dbl(q[2].p) - o;
      double x = b.y * c.z, y = b.z * c.y, u = b.z * c.x, v = b.x * c.z, s = b.x * c.y, t = b.y * c.x;
      double d = -(a.x * (x - y) + a.y * (u - v) + a.z * (s - t));
      double e = std::fabs(a.x) * (std::fabs(x) + std::fabs(y)) + std::fabs(a.y) * (std::fabs(u) + std::fabs(v)) + std::fabs(a.z) * (std::fabs(s) + std::fabs(t));
      if (std::fabs(d) > e * 1e-15) return {d > 0 ? 1 : -1, 0, d};
    }
    // The first part that is not zero of a sum over ever smaller steps: first along the normals, then along x, y and z.
    int own = 0;
    for (int i = 0; i < 4; i++) own |= (q[i].m != nullptr) << i;
    for (int way = 0; way < 4; way++)
      for (int k = 0; k < 4; k++) {
        Sum s;
        for (int set = 0; set < 16; set++) {
          if ((set & own) != set || __popcnt(set) != (unsigned)k) continue;
          for (int one = 0; one < (way ? 4 : 1); one++) {
            if (way && (!(own >> one & 1) || (set >> one & 1))) continue;
            double r[4][4];
            for (int i = 0; i < 4; i++) {
              if (set >> i & 1) { for (int j = 0; j < 3; j++) r[i][j] = q[i].m[j]; r[i][3] = 0; }
              else if (way && i == one) { for (int j = 0; j < 4; j++) r[i][j] = j == way - 1; }
              else { r[i][0] = q[i].p.x; r[i][1] = q[i].p.y; r[i][2] = q[i].p.z; r[i][3] = 1; }
            }
            add(s, r);
          }
        }
        if (int x = s.sign()) return {x, way * 4 + k, s.value()};
      }
    return {0, 99, 0};
  }
};

template <class T, class C> static void psort(std::vector<T> &v, C &&less) {
  constexpr int N = 32;
  const int64_t n = (int64_t)v.size();
  if (n < 20000) { std::sort(v.begin(), v.end(), less); return; }
  auto at = [&](int i) { return v.begin() + n * std::min(i, N) / N; };
  pfor(N, 1, [&](int i) { std::sort(at(i), at(i + 1), less); });
  for (int w = 1; w < N; w *= 2) pfor(N / (2 * w), 1, [&](int i) { std::inplace_merge(at(i * 2 * w), at(i * 2 * w + w), at(i * 2 * w + 2 * w), less); });
}

struct Exact {
  using Op = Remesher::Op;
  // ---------------------------------------------------------------- one of the two objects
  struct Solid {
    Remesher r;
    Level &B;
    bool other;                 // the tool
    bool flip = false;          // all of it is inside out
    int n = 0;                  // vertices, with the middles of caps
    std::vector<V3> Q;          // of the tool: places in the space of the sculpt
    std::vector<int16_t> m;     //              which way they move
    Buf<int> ft;                // face -> its first triangle, when not all are quads
    V3 lo, hi;
    Solid(Session &s, const CellTable &T, bool o) : r(s, T), B(s.L()), other(o) {}
    V3 at(int v) const { return other ? Q[v] : v < B.nv ? B.P[v] : r.capP[v - B.nv]; }
    ExactPoint point(int v) const { return {at(v), other ? &m[(size_t)v * 3] : nullptr}; }
    void tri(int t, int v[3]) const { r.corners(B.P.p, t, v); if (flip) std::swap(v[1], v[2]); }
    int tris() const { return r.own(); }
    int first(int f) const { return B.quads ? f * 2 : ft[f]; }
    bool turned(int f) const { return (!r.turned.empty() && r.turned[B.fv[B.fbeg(f)]]) != flip; }
    void prepare(const float *mat) {
      r.listTris();
      if (!r.nt) throw std::runtime_error("one of the objects has no faces");
      if (!B.quads) { ft.alloc(B.nf + 1); int k = 0; for (int f = 0; f < B.nf; f++) { ft[f] = k; while (k < r.nt && r.tface[k] == f) k++; } ft[B.nf] = k; }
      lo = {1e30f, 1e30f, 1e30f}; hi = lo * -1.0f;
      for (auto &k : B.ch) { lo = {std::min(lo.x, k.lo.x), std::min(lo.y, k.lo.y), std::min(lo.z, k.lo.z)}; hi = {std::max(hi.x, k.hi.x), std::max(hi.y, k.hi.y), std::max(hi.z, k.hi.z)}; }
      V3 d = hi - lo;
      r.h = std::max(d.x, std::max(d.y, d.z)) / 1000;
      if (!B.closed) r.closeHoles();
      if (!B.dyn) r.turnParts();  // what was remeshed looks outwards
      n = B.nv + (int)r.capP.size();
      if (mat) {
        Q.resize(n);
        std::atomic<bool> bad{false};
        pblocks(n, 65536, [&](int64_t a, int64_t b) {
          for (int64_t v = a; v < b; v++) {
            V3 p = v < B.nv ? B.P[v] : r.capP[v - B.nv];
            Q[v] = {mat[0] * p.x + mat[1] * p.y + mat[2] * p.z + mat[3], mat[4] * p.x + mat[5] * p.y + mat[6] * p.z + mat[7], mat[8] * p.x + mat[9] * p.y + mat[10] * p.z + mat[11]};
            if (!(std::fabs(Q[v].x) < 1e12f && std::fabs(Q[v].y) < 1e12f && std::fabs(Q[v].z) < 1e12f)) bad = true;
          }
        });
        if (bad) throw std::runtime_error("the other object is too large or too far away");
        lo = {1e30f, 1e30f, 1e30f}; hi = lo * -1.0f;
        for (V3 p : Q) { lo = {std::min(lo.x, p.x), std::min(lo.y, p.y), std::min(lo.z, p.z)}; hi = {std::max(hi.x, p.x), std::max(hi.y, p.y), std::max(hi.z, p.z)}; }
      }
      double vol = volume(0, tris());
      d = hi - lo;
      double size = std::max(d.x, std::max(d.y, d.z));
      if (!(std::fabs(vol) > size * size * size * 1e-12)) throw std::runtime_error(other ? "the other object has no volume" : "the sculpt has no volume");
      flip = vol < 0;
      if (!mat) return;
      std::vector<D3> N(n, D3{0, 0, 0});
      for (int t = 0; t < tris(); t++) { int v[3]; tri(t, v); D3 k = cross(dbl(Q[v[1]]) - dbl(Q[v[0]]), dbl(Q[v[2]]) - dbl(Q[v[0]])); double l = dlen(k); if (l > 0) for (int x : v) N[x] = N[x] + k * (1 / l); }
      m.resize((size_t)n * 3);
      pblocks(n, 65536, [&](int64_t a, int64_t b) {
        for (int64_t v = a; v < b; v++) { double l = std::max({std::fabs(N[v].x), std::fabs(N[v].y), std::fabs(N[v].z), 1e-300}); for (int k = 0; k < 3; k++) m[v * 3 + k] = (int16_t)std::lround((&N[v].x)[k] / l * 512); }
      });
    }
    double volume(int first, int end) const {
      std::vector<double> part((end - first) / 65536 + 1, 0);
      V3 o = at(0);
      pblocks(end - first, 65536, [&](int64_t a, int64_t b) {
        double w = 0;
        for (int64_t t = a + first; t < b + first; t++) { int v[3]; tri((int)t, v); w += dot(dbl(at(v[0])) - dbl(o), cross(dbl(at(v[1])) - dbl(o), dbl(at(v[2])) - dbl(o))) / 6; }
        part[a / 65536] = w;
      });
      double w = 0;
      for (double x : part) w += x;
      return w;
    }

    // ---- found by the crossings
    std::vector<int> cutT;                                  // triangles that are cut, in order
    std::vector<std::pair<int, int>> cutE;                  //   where the pairs of each start and end, in the list for this object
    std::vector<int8_t> w;                                  // per vertex: 1 inside of the other
    bool keep(int v, int want) const { return w[v] == want; }
    int cutOf(int t) const { auto i = std::lower_bound(cutT.begin(), cutT.end(), t); return i != cutT.end() && *i == t ? (int)(i - cutT.begin()) : -1; }
  };
  Solid A, T;
  Op op;
  V3 lo, hi;                      // where both are
  Exact(Session &s, Session &tool, const CellTable &c, Op o) : A(s, c, false), T(tool, c, true), op(o) {}
  static Side side(const Solid &X, const int t[3], const Solid &Y, int v) { ExactPoint q[4] = {X.point(t[0]), X.point(t[1]), X.point(t[2]), Y.point(v)}; return Orient::side(q); }
  static int past(const Solid &X, int u, int v, const Solid &Y, int a, int b) { ExactPoint q[4] = {X.point(u), X.point(v), Y.point(a), Y.point(b)}; return Orient::side(q).sign; }

  // ---------------------------------------------------------------- crossings
  struct Cross {                  // an edge of one passes a triangle of the other
    int kind, a, b, tri;          // kind 0: edge of the sculpt. a < b
    int8_t sign;                  // 1: in, from a to b
    double t;
    auto key() const { return std::tie(kind, a, b, tri); }
  };
  struct Pair { int ta, tb; Cross c[2]; int id[2]; };  // the line in which two triangles cross: start and end, along the cross product of the normals
  std::vector<Pair> pair;
  std::vector<int> byTool;        // pairs in the order of the triangles of the tool
  std::vector<Cross> cross_;
  static void grow(V3 &l, V3 &g, V3 p) { l = {std::min(l.x, p.x), std::min(l.y, p.y), std::min(l.z, p.z)}; g = {std::max(g.x, p.x), std::max(g.y, p.y), std::max(g.z, p.z)}; }
  static bool apart(V3 a, V3 b, V3 c, V3 d) { return b.x < c.x || b.y < c.y || b.z < c.z || d.x < a.x || d.y < a.y || d.z < a.z; }
  static void triBox(const Solid &X, int t, V3 &l, V3 &g) { int v[3]; X.tri(t, v); l = {1e30f, 1e30f, 1e30f}; g = l * -1.0f; for (int x : v) grow(l, g, X.at(x)); }
  // The triangles of X in the box, in order.
  static std::vector<int> within(const Solid &X, V3 l, V3 g) {
    std::vector<std::vector<int>> part((X.tris() + 16383) / 16384);
    std::vector<uint8_t> use(X.B.nf / 256 + 1, X.other);  // faces of the sculpt whose chunk is away are not looked at
    if (!X.other) for (auto &k : X.B.ch) if (!apart(k.lo, k.hi, l, g)) std::fill(use.begin() + k.f0 / 256, use.begin() + (k.f1 - 1) / 256 + 1, (uint8_t)1);
    pblocks(X.tris(), 16384, [&](int64_t a, int64_t b) {
      auto &o = part[a / 16384];
      for (int64_t t = a; t < b; t++) {
        if (!use[X.r.faceOf((int)t) / 256]) { if (X.B.quads && t < X.r.nt) t |= 511; continue; }
        V3 p, q;
        triBox(X, (int)t, p, q);
        if (!apart(p, q, l, g)) o.push_back((int)t);
      }
    });
    std::vector<int> r;
    for (auto &p : part) r.insert(r.end(), p.begin(), p.end());
    return r;
  }
  struct Tree {  // boxes of 8 triangles that follow each other, of 8 of those, and so on
    std::vector<std::vector<Box>> lev;
    void build(std::vector<Box> &&first) {
      lev.clear();
      lev.push_back(std::move(first));
      while (lev.back().size() > 8) {
        auto &a = lev.back();
        std::vector<Box> b((a.size() + 7) / 8);
        pblocks((int64_t)b.size(), 1024, [&](int64_t x, int64_t y) { for (int64_t i = x; i < y; i++) { b[i] = a[i * 8]; for (size_t k = i * 8 + 1; k < std::min<size_t>(a.size(), i * 8 + 8); k++) b[i].add(a[k]); } });
        lev.push_back(std::move(b));
      }
    }
    template <class F> void each(V3 l, V3 g, F &&f) const {
      if (lev[0].empty()) return;
      int st[256], n = 0;
      auto put = [&](int k, size_t a) { for (size_t i = std::min(a + 8, lev[k].size()); i-- > a;) if (!apart(l, g, lev[k][i].lo, lev[k][i].hi)) st[n++] = k << 28 | (int)i; };
      put((int)lev.size() - 1, 0);
      while (n) { int x = st[--n], k = x >> 28 & 15, i = x & 0xfffffff; if (k) put(k - 1, (size_t)i * 8); else f(i); }
    }
  };
  bool meet(int ta, int tb, Pair &o) const {
    int a[3], b[3], n = 0;
    A.tri(ta, a); T.tri(tb, b);
    Side sa[3], sb[3];
    for (int k = 0; k < 3; k++) sa[k] = side(T, b, A, a[k]);
    // One without area has nothing on either side of it, but its edges can cross the other: twice, there and back.
    if (sa[0].sign && sa[0].sign == sa[1].sign && sa[1].sign == sa[2].sign) return false;
    for (int k = 0; k < 3; k++) sb[k] = side(A, a, T, b[k]);
    if (sb[0].sign && sb[0].sign == sb[1].sign && sb[1].sign == sb[2].sign) return false;
    o.ta = ta; o.tb = tb;
    int have = 0;
    auto edges = [&](const Solid &X, const int *x, const Side *s, const Solid &Y, const int *y, int tri) {
      for (int k = 0; k < 3; k++) {
        int j = (k + 1) % 3;
        if (s[k].sign == s[j].sign) continue;
        int p = past(X, x[k], x[j], Y, y[0], y[1]);
        if (!p || past(X, x[k], x[j], Y, y[1], y[2]) != p || past(X, x[k], x[j], Y, y[2], y[0]) != p) continue;
        n++;
        Cross c{X.other, x[k], x[j], tri, (int8_t)(s[k].sign > 0 ? 1 : -1), 0};
        const Side &u = s[k], &v = s[j];
        c.t = u.order < v.order ? 1 : u.order > v.order ? 0 : std::clamp(u.value / (u.value - v.value), 0.0, 1.0);
        const int end = (c.sign > 0) == X.other ? 0 : 1;
        if (c.a > c.b) { std::swap(c.a, c.b); c.sign = -c.sign; c.t = 1 - c.t; }
        have |= 1 << end;
        o.c[end] = c;
      }
    };
    edges(A, a, sa, T, b, tb);
    edges(T, b, sb, A, a, ta);
    if (!n) return false;
    if (n != 2 || have != 3) throw std::runtime_error("the exact cut lost its way: use Remeshed instead");
    return true;
  }
  void findCrossings() {
    lo = {std::max(A.lo.x, T.lo.x), std::max(A.lo.y, T.lo.y), std::max(A.lo.z, T.lo.z)};
    hi = {std::min(A.hi.x, T.hi.x), std::min(A.hi.y, T.hi.y), std::min(A.hi.z, T.hi.z)};
    if (lo.x > hi.x || lo.y > hi.y || lo.z > hi.z) return;
    if (op != Op::UNION && (lo.x == hi.x || lo.y == hi.y || lo.z == hi.z)) throw std::runtime_error("the two objects do not overlap");  // they only touch
    std::vector<int> tb = within(T, lo, hi), ta = within(A, lo, hi);
    std::vector<Box> box(tb.size());
    pblocks((int64_t)tb.size(), 16384, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) triBox(T, tb[i], box[i].lo, box[i].hi); });
    Tree tree;
    tree.build(std::move(box));
    std::vector<std::vector<Pair>> part((ta.size() + 2047) / 2048);
    std::mutex mx;
    std::string why;
    pblocks((int64_t)ta.size(), 2048, [&](int64_t a, int64_t b) {
      try {
        for (int64_t i = a; i < b; i++) { V3 l, g; triBox(A, ta[i], l, g); tree.each(l, g, [&](int k) { Pair p; if (meet(ta[i], tb[k], p)) part[a / 2048].push_back(p); }); }
      } catch (std::exception &e) { std::lock_guard<std::mutex> g(mx); why = e.what(); }
    });
    if (!why.empty()) throw std::runtime_error(why);
    size_t n = 0;
    for (auto &p : part) n += p.size();
    if (n > 100000000) throw std::runtime_error("the two surfaces meet in too many places");
    pair.reserve(n);
    for (auto &p : part) pair.insert(pair.end(), p.begin(), p.end());
    part.clear();
    // Each crossing was found from all triangles around the edge.
    struct Ref { const Cross *c; int i; };
    std::vector<Ref> ref(n * 2);
    pblocks((int64_t)n * 2, 65536, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) ref[i] = {&pair[i / 2].c[i & 1], (int)i}; });
    psort(ref, [](const Ref &a, const Ref &b) { return a.c->key() < b.c->key(); });
    for (size_t i = 0; i < ref.size(); i++) {
      if (!i || ref[i - 1].c->key() != ref[i].c->key()) cross_.push_back(*ref[i].c);
      pair[ref[i].i / 2].id[ref[i].i & 1] = (int)cross_.size() - 1;
    }
    byTool.resize(n);
    for (size_t i = 0; i < n; i++) byTool[i] = (int)i;
    psort(byTool, [&](int a, int b) { return pair[a].tb != pair[b].tb ? pair[a].tb < pair[b].tb : a < b; });
    for (size_t i = 0; i < n; i++) {
      int a = pair[i].ta, b = pair[byTool[i]].tb;
      if (A.cutT.empty() || A.cutT.back() != a) { A.cutT.push_back(a); A.cutE.push_back({(int)i, (int)i}); }
      if (T.cutT.empty() || T.cutT.back() != b) { T.cutT.push_back(b); T.cutE.push_back({(int)i, (int)i}); }
      A.cutE.back().second = T.cutE.back().second = (int)i + 1;
    }
  }
  // The crossings of an edge, a < b.
  std::pair<int, int> on(int kind, int a, int b) const {
    auto k = std::make_tuple(kind, a, b);
    auto l = std::lower_bound(cross_.begin(), cross_.end(), k, [](const Cross &c, auto &k) { return std::tie(c.kind, c.a, c.b) < k; });
    auto e = l;
    while (e != cross_.end() && e->kind == kind && e->a == a && e->b == b) ++e;
    return {(int)(l - cross_.begin()), (int)(e - cross_.begin())};
  }

  // ---------------------------------------------------------------- inside or outside
  static constexpr const char *TWICE = "one of the two surfaces crosses itself where they meet: use Remeshed instead";
  void classify(Solid &X, const Solid &Y) {
    X.w.assign(X.n, 0);
    auto out = [&](int v) { V3 p = X.at(v); return apart(p, p, Y.lo, Y.hi); };
    std::vector<int> ts = within(X, Y.lo, Y.hi);
    if (ts.empty()) return;
    const int FAR = 0;  // stands for everything outside of the box
    Remesher::Sets set((size_t)X.n + 1);
    std::vector<uint8_t> isOut(X.n, 2);
    auto node = [&](int v) { uint8_t &o = isOut[v]; if (o == 2) o = out(v); return o ? FAR : v + 1; };
    pblocks((int64_t)ts.size(), 4096, [&](int64_t a, int64_t b) {
      for (int64_t i = a; i < b; i++) {
        int v[3], c = X.cutOf(ts[i]);
        X.tri(ts[i], v);
        for (int k = 0; k < 3; k++) {
          int x = v[k], y = v[(k + 1) % 3];
          if (c >= 0) { auto r = on(X.other, std::min(x, y), std::max(x, y)); if (r.first != r.second) continue; }
          set.join(node(x), node(y));
        }
      }
    });
    std::unordered_map<int, int> val;     // set -> winding
    std::unordered_map<int, std::vector<std::pair<int, int>>> to;
    std::vector<int> st{set.root(FAR)};
    val[st[0]] = 0;
    for (size_t i = 0; i < cross_.size();) {
      const Cross &c = cross_[i];
      int sum = 0;
      size_t j = i;
      for (; j < cross_.size() && cross_[j].kind == c.kind && cross_[j].a == c.a && cross_[j].b == c.b; j++) sum += cross_[j].sign;
      i = j;
      if (c.kind != (int)X.other) continue;
      int a = set.root(node(c.a)), b = set.root(node(c.b));
      auto put = [&](int a, int b, int d) { auto &l = to[a]; if (std::find(l.begin(), l.end(), std::make_pair(b, d)) == l.end()) l.push_back({b, d}); };
      put(a, b, sum); put(b, a, -sum);
    }
    auto spread = [&] {
      while (!st.empty()) {
        int a = st.back();
        st.pop_back();
        auto l = to.find(a);
        if (l == to.end()) continue;
        for (auto &[b, d] : l->second) { auto [i, is] = val.try_emplace(b, val[a] + d); if (is) st.push_back(b); else if (i->second != val[a] + d) throw std::runtime_error("the faces of one of the objects look in different directions: use Remeshed instead"); }
      }
    };
    spread();
    std::unordered_set<int> seen;
    for (int t : ts) {  // parts that do not lead outside
      int v[3];
      X.tri(t, v);
      for (int x : v) {
        int r = set.root(node(x));
        if (!seen.insert(r).second || val.count(r)) continue;
        val[r] = ray(X, x, Y);
        st.push_back(r);
        spread();
      }
    }
    for (auto &l : to) { int k = val.at(l.first); if (k < 0 || k > 1) throw std::runtime_error(TWICE); }
    pblocks((int64_t)ts.size(), 4096, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) { int v[3]; X.tri(ts[i], v); for (int x : v) { int k = val.at(set.root(node(x))); X.w[x] = (int8_t)(k > 0); } } });
  }
  // How often Y goes around a vertex of X.
  static int ray(const Solid &X, int v, const Solid &Y) {
    V3 p = X.at(v), d = Y.hi - Y.lo;
    float size = std::max(d.x, std::max(d.y, d.z));
    V3 q = {Y.hi.x + size, p.y + size * 0.0137f, p.z + size * 0.0071f};
    int16_t none[3] = {0, 0, 0};
    const ExactPoint a = X.point(v), b = {q, X.other ? none : nullptr};
    V3 l{1e30f, 1e30f, 1e30f}, g = l * -1.0f;
    grow(l, g, p); grow(l, g, q);
    std::vector<int> ts = within(Y, l, g);
    std::atomic<int> sum{0};
    pblocks((int64_t)ts.size(), 4096, [&](int64_t x, int64_t y) {
      int n = 0;
      for (int64_t i = x; i < y; i++) {
        int t[3];
        Y.tri(ts[i], t);
        ExactPoint c[3] = {Y.point(t[0]), Y.point(t[1]), Y.point(t[2])}, u[4] = {c[0], c[1], c[2], a};
        int s0 = Orient::side(u).sign;
        u[3] = b;
        if (s0 == Orient::side(u).sign) continue;
        int o[3];
        for (int k = 0; k < 3; k++) { ExactPoint e[4] = {a, b, c[k], c[(k + 1) % 3]}; o[k] = Orient::side(e).sign; }
        if (o[0] && o[0] == o[1] && o[1] == o[2]) n += s0 > 0 ? 1 : -1;
      }
      sum += n;
    });
    return -sum;
  }

  // ---------------------------------------------------------------- the new faces
  // Vertices: those of the sculpt, those of the tool, then the crossings.
  int toolV() const { return A.n; }
  int newV() const { return A.n + T.n; }
  D3 pos(int v) const {
    if (v < toolV()) return dbl(A.at(v));
    if (v < newV()) return dbl(T.at(v - toolV()));
    return at[v - newV()];
  }
  std::vector<D3> at;
  struct Piece { int v[3]; int face, tri; };  // the face and triangle of the sculpt or the tool it is a part of
  using Edges = std::vector<std::pair<int, int>>;
  void places() {
    at.resize(cross_.size());
    pblocks((int64_t)at.size(), 8192, [&](int64_t a, int64_t b) {
      for (int64_t i = a; i < b; i++) { const Cross &c = cross_[i]; const Solid &X = c.kind ? T : A; D3 p = dbl(X.at(c.a)), q = dbl(X.at(c.b)); at[i] = dbl(flt(c.t <= 0 ? p : c.t >= 1 ? q : p + (q - p) * c.t)); }
    });
  }
  // The parts of an edge that stay, from a to b.
  void parts(const Solid &X, int want, int a, int b, Edges &out) const {
    const int add = X.other ? toolV() : 0, l = std::min(a, b), g = std::max(a, b);
    auto r = on(X.other, l, g);
    if (r.first == r.second) { if (X.keep(a, want)) out.push_back({a + add, b + add}); return; }
    std::vector<std::pair<double, int>> s, e;  // where they start and end, from the lower number on
    double t0 = -1;
    int w = X.w[l];
    std::vector<std::pair<double, int>> o;
    for (int i = r.first; i < r.second; i++) o.push_back({cross_[i].t, i});
    std::sort(o.begin(), o.end());
    if (X.keep(l, want)) s.push_back({-1, l + add});
    for (auto &[t, i] : o) {
      const int d = cross_[i].sign;
      if ((w < 0 || w > 1) && t - t0 > 1e-4) throw std::runtime_error(TWICE);
      w += d; t0 = t;
      ((d > 0) == (want == 1) ? s : e).push_back({t, newV() + i});
    }
    if (X.keep(g, want)) e.push_back({2, g + add});
    if (s.size() != e.size()) throw std::runtime_error(TWICE);
    for (size_t i = 0; i < s.size(); i++) out.push_back(a < b ? std::make_pair(s[i].second, e[i].second) : std::make_pair(e[i].second, s[i].second));
  }
  struct Flat {  // looks at a triangle along its normal
    D3 o, x, y;
    Flat(D3 a, D3 b, D3 c) : o(a) {
      D3 n = cross(b - a, c - a);
      double l = dlen(n);
      n = l > 0 ? n * (1 / l) : D3{0, 0, 1};
      x = b - a;
      if (!(dlen(x) > 0)) x = std::fabs(n.x) < 0.9 ? cross(n, D3{1, 0, 0}) : cross(n, D3{0, 1, 0});
      x = x * (1 / dlen(x));
      y = cross(n, x);
    }
    P2 at(D3 p) const { p = p - o; return {dot(p, x), dot(p, y)}; }
  };
  static double area(P2 a, P2 b, P2 c) { return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x); }
  // Triangles that have exactly the given border, whatever it looks like.
  void force(const Edges &e, const Flat &F, std::vector<std::array<int, 3>> &out) const {
    std::unordered_map<int, std::vector<int>> from;
    for (size_t i = 0; i < e.size(); i++) from[e[i].first].push_back((int)i);
    std::vector<uint8_t> used(e.size(), 0);
    std::vector<std::vector<int>> loop;
    for (size_t i = 0; i < e.size(); i++) {
      if (used[i]) continue;
      std::vector<int> l;
      std::unordered_map<int, size_t> seen;
      int k = (int)i;
      for (;;) {
        used[k] = 1;
        const int v = e[k].first, to = e[k].second;
        seen[v] = l.size();
        l.push_back(v);
        auto s = seen.find(to);
        if (s != seen.end()) {  // a loop is closed. What led to it goes on
          const size_t j0 = s->second;
          loop.emplace_back(l.begin() + j0, l.end());
          for (size_t j = j0; j < l.size(); j++) seen.erase(l[j]);
          l.resize(j0);
          if (l.empty()) break;
        }
        k = -1;
        for (int j : from[to]) if (!used[j]) { k = j; break; }
        if (k < 0) throw std::runtime_error("the exact cut lost its way: use Remeshed instead");
      }
    }
    std::vector<P2> q;
    std::unordered_map<int, int> num;
    auto p = [&](int v) { auto [i, is] = num.try_emplace(v, (int)q.size()); if (is) q.push_back(F.at(pos(v))); return q[i->second]; };
    auto size = [&](const std::vector<int> &l) { double s = 0; P2 o = p(l[0]); for (size_t i = 1; i + 1 < l.size(); i++) s += area(o, p(l[i]), p(l[i + 1])); return s; };
    std::vector<std::vector<int>> outer, hole;
    for (auto &l : loop) (l.size() > 2 && size(l) >= 0 ? outer : hole).push_back(std::move(l));
    auto in = [&](const std::vector<int> &l, P2 x) { bool r = false; for (size_t i = 0, j = l.size() - 1; i < l.size(); j = i++) { P2 a = p(l[i]), b = p(l[j]); if ((a.y > x.y) != (b.y > x.y) && x.x < (b.x - a.x) * (x.y - a.y) / (b.y - a.y) + a.x) r = !r; } return r; };
    for (auto &h : hole) {  // joined to the loop around it by a line to a close point
      int best = -1;
      for (size_t i = 0; i < outer.size() && best < 0; i++) if (in(outer[i], p(h[0]))) best = (int)i;
      if (best < 0) { if (h.size() > 2 || outer.empty()) { outer.push_back(std::move(h)); continue; } best = 0; }
      auto &o = outer[best];
      size_t x = 0, y = 0;
      double least = 1e300;
      for (size_t i = 0; i < h.size(); i++) for (size_t j = 0; j < o.size(); j++) { P2 a = p(h[i]), b = p(o[j]); double d = (a.x - b.x) * (a.x - b.x) + (a.y - b.y) * (a.y - b.y); if (d < least) { least = d; x = i; y = j; } }
      std::vector<int> n(o.begin(), o.begin() + y + 1);
      for (size_t i = 0; i <= h.size(); i++) n.push_back(h[(x + i) % h.size()]);
      n.insert(n.end(), o.begin() + y, o.end());
      o = std::move(n);
    }
    for (auto &l : outer) {
      size_t tries = 0, i = 0;
      while (l.size() > 3) {
        const size_t n = l.size(), a = (i + n - 1) % n, b = i % n, c = (i + 1) % n;
        P2 u = p(l[a]), v = p(l[b]), w = p(l[c]);
        bool ear = l[a] != l[c] && area(u, v, w) >= 0;
        for (size_t k = 0; k < n && ear; k++) if (l[k] != l[a] && l[k] != l[b] && l[k] != l[c]) { P2 x = p(l[k]); ear = !(area(u, v, x) > 0 && area(v, w, x) > 0 && area(w, u, x) > 0); }
        if (!ear && tries++ < n) { i = (i + 1) % n; continue; }
        out.push_back({l[a], l[b], l[c]});
        l.erase(l.begin() + b);
        tries = 0;
        i = b % l.size();
      }
      if (l.size() == 3) out.push_back({l[0], l[1], l[2]});
      else if (l.size() == 2) continue;  // two faces without area on each other: nothing
    }
  }
  bool fits(const Edges &e, const std::vector<std::array<int, 3>> &t) const {
    std::vector<std::pair<int, int>> a, b;
    for (auto &x : t) for (int k = 0; k < 3; k++) { if (x[k] == x[(k + 1) % 3]) return false; a.push_back({x[k], x[(k + 1) % 3]}); }
    std::sort(a.begin(), a.end());
    if (std::adjacent_find(a.begin(), a.end()) != a.end()) return false;
    for (auto &x : a) if (!std::binary_search(a.begin(), a.end(), std::make_pair(x.second, x.first))) b.push_back(x);
    Edges c = e;
    std::sort(c.begin(), c.end());
    return b == c;
  }
  void fill(const Edges &e, const D3 *c, std::vector<std::array<int, 3>> &out) const {
    if (e.empty()) return;
    if (e.size() == 3 && e[0].second != e[1].second && e[0].second != e[0].first) {
      const int k = e[1].first == e[0].second ? 1 : 2;
      if (e[k].first == e[0].second && e[k].second == e[3 - k].first && e[3 - k].second == e[0].first) { out.push_back({e[0].first, e[0].second, e[k].second}); return; }
    }
    Flat F(c[0], c[1], c[2]);
    // With whole numbers first. That fails only where points nearly coincide.
    P2 lo{1e300, 1e300}, hi{-1e300, -1e300};
    std::unordered_map<int, int> id;
    std::vector<int> back;
    std::vector<P2> q;
    for (auto &x : e) if (id.try_emplace(x.first, 0).second) { P2 p = F.at(pos(x.first)); back.push_back(x.first); q.push_back(p); lo = {std::min(lo.x, p.x), std::min(lo.y, p.y)}; hi = {std::max(hi.x, p.x), std::max(hi.y, p.y)}; }
    const double size = std::max(hi.x - lo.x, hi.y - lo.y);
    const size_t n0 = out.size();
    if (size > 0) {
      Cdt d;
      const double k = 67000000 / size;
      std::vector<int> of(3, -1);
      bool ok = true;
      for (size_t i = 0; i < q.size() && ok; i++) {
        const size_t j = q.size() < 64 ? i : (size_t)((uint64_t)i * 7919 % q.size());  // not one after the other along a line
        int p = d.insert(std::llround((q[j].x - (lo.x + hi.x) / 2) * k), std::llround((q[j].y - (lo.y + hi.y) / 2) * k));
        ok = p == (int)of.size();
        of.push_back(back[j]);
        id[back[j]] = p;
      }
      ok = ok && (q.size() < 64 || q.size() % 7919);
      for (size_t i = 0; i < e.size() && ok; i++) d.constrain(id[e[i].first], id[e[i].second], {id[e[i].first], id[e[i].second], 1, 0, (int)i}, (int)i);
      if (ok && d.clash.empty()) {
        std::vector<std::array<int, 3>> t;
        d.inside([&](int a, int b, int c) { if (a < 3 || b < 3 || c < 3) ok = false; else t.push_back({of[a], of[b], of[c]}); });
        if (ok && fits(e, t)) { out.insert(out.end(), t.begin(), t.end()); return; }
      }
    }
    out.resize(n0);
    force(e, F, out);
  }
  // The faces of X that are cut, or that are caps: what stays of them. face: -1 - triangle for a cap
  struct Part { std::vector<Piece> piece; std::vector<int> faces; };  // faces: those of the mesh that are cut
  Part cutFaces(const Solid &X, int want) const {
    std::vector<int> fs;
    for (int t : X.cutT) if (t < X.r.nt) { int f = X.r.faceOf(t); if (fs.empty() || fs.back() != f) fs.push_back(f); }
    const size_t nf = fs.size(), all = nf + X.r.cap.size();
    std::vector<std::vector<Piece>> part((all + 255) / 256);
    std::mutex mx;
    std::string why;
    const int add = X.other ? toolV() : 0;
    const bool back = X.other && op == Op::SUBTRACT;
    pblocks((int64_t)all, 256, [&](int64_t a, int64_t b) {
      try {
        auto &o = part[a / 256];
        Edges e;
        std::vector<std::array<int, 3>> l;
        std::vector<int> lt;  // the triangle of each
        for (int64_t i = a; i < b; i++) {
          const bool cap = i >= (int64_t)nf;
          const int f = cap ? X.r.cap[i - nf].face : fs[i], t0 = cap ? X.r.nt + (int)(i - nf) : X.first(f), t1 = cap ? t0 + 1 : X.first(f + 1);
          l.clear(); lt.clear();
          for (int t = t0; t < t1; t++) {
            lt.resize(l.size(), t - 1);
            int v[3], c = X.cutOf(t);
            X.tri(t, v);
            if (c < 0) { if (X.keep(v[0], want)) l.push_back({v[0] + add, v[1] + add, v[2] + add}); continue; }
            e.clear();
            for (int k = 0; k < 3; k++) parts(X, want, v[k], v[(k + 1) % 3], e);
            for (int k = X.cutE[c].first; k < X.cutE[c].second; k++) {
              const Pair &p = pair[X.other ? byTool[k] : k];
              const bool along = (want == 1) != X.other;
              e.push_back({newV() + p.id[!along], newV() + p.id[along]});
            }
            D3 q[3] = {dbl(X.at(v[0])), dbl(X.at(v[1])), dbl(X.at(v[2]))};
            fill(e, q, l);
          }
          lt.resize(l.size(), t1 - 1);
          for (size_t k = 0; k < l.size(); k++) { auto &t = l[k]; o.push_back(back ? Piece{{t[0], t[2], t[1]}, f, lt[k]} : Piece{{t[0], t[1], t[2]}, f, lt[k]}); }
        }
      } catch (std::exception &x) { std::lock_guard<std::mutex> g(mx); why = x.what(); }
    });
    if (!why.empty()) throw std::runtime_error(why);
    Part r;
    // Caps come last, also when their face has a lower number.
    for (auto &p : part) r.piece.insert(r.piece.end(), p.begin(), p.end());
    r.faces = std::move(fs);
    return r;
  }

  // Points of the seam that nearly coincide with a neighbor become one with it, where that leaves no other mark.
  std::unordered_map<int, int> same;
  int final(int v) const { for (auto i = same.find(v); i != same.end(); i = same.find(v)) v = i->second; return v; }
  void tidy(std::vector<Piece> *l[2]) {
    V3 d = A.hi - A.lo;
    const double near = 4e-7 * std::max({(double)std::max(d.x, std::max(d.y, d.z)), (double)len(A.hi), (double)len(A.lo)});
    std::vector<std::pair<int, int>> todo;
    std::unordered_map<int, std::vector<std::pair<int, int>>> of;  // vertex -> pieces
    for (int k = 0; k < 2; k++) for (auto &p : *l[k]) for (int i = 0; i < 3; i++) {
      int a = p.v[i], b = p.v[(i + 1) % 3];
      if (std::max(a, b) >= newV() && dlen(pos(a) - pos(b)) < near) todo.push_back({std::max(a, b), std::min(a, b)});
    }
    if (todo.empty()) return;
    std::sort(todo.begin(), todo.end());
    todo.erase(std::unique(todo.begin(), todo.end()), todo.end());
    std::unordered_set<int> want;
    for (auto &t : todo) { want.insert(t.first); want.insert(t.second); }
    for (int k = 0; k < 2; k++) for (size_t i = 0; i < l[k]->size(); i++) for (int v : (*l[k])[i].v) if (want.count(v)) of[v].push_back({k, (int)i});
    auto around = [&](int v, std::vector<int> &o) {
      o.clear();
      for (auto &[k, i] : of[v]) { auto &p = (*l[k])[i]; if (p.v[0] == p.v[1]) continue; for (int x : p.v) if (x != v) o.push_back(x); }
      if (v < newV()) {
        const Solid &X = v < toolV() ? A : T;
        const int u = v < toolV() ? v : v - toolV();
        if (u < X.B.nv) for (int k = X.B.vfo[u]; k < X.B.ve(u); k++) for (int c = X.B.fbeg(X.B.vf[k]); c < X.B.fend(X.B.vf[k]); c++) if (X.B.fv[c] != u) o.push_back(X.B.fv[c] + (v - u));
      }
      std::sort(o.begin(), o.end());
      o.erase(std::unique(o.begin(), o.end()), o.end());
    };
    std::vector<int> a, b, both;
    for (auto &t : todo) {
      int u = final(t.first), v = final(t.second);
      if (u == v) continue;
      if (u < v) std::swap(u, v);
      if (u < newV() || dlen(pos(u) - pos(v)) > near) continue;
      int share = 0;
      for (auto &[k, i] : of[u]) { auto &p = (*l[k])[i]; if (p.v[0] != p.v[1]) for (int x : p.v) share += x == v; }
      around(u, a); around(v, b);
      both.clear();
      std::set_intersection(a.begin(), a.end(), b.begin(), b.end(), std::back_inserter(both));
      if (share != 2 || both.size() != 2 || a.size() + b.size() < 8) continue;
      bool turns = false;  // would a face turn over?
      for (auto &[k, i] : of[u]) {
        auto &p = (*l[k])[i];
        if (p.v[0] == p.v[1] || p.v[0] == v || p.v[1] == v || p.v[2] == v) continue;
        D3 q[3], r[3];
        for (int j = 0; j < 3; j++) { q[j] = pos(p.v[j]); r[j] = pos(p.v[j] == u ? v : p.v[j]); }
        D3 n = cross(q[1] - q[0], q[2] - q[0]), m = cross(r[1] - r[0], r[2] - r[0]);
        turns = turns || dot(n, m) < -1e-3 * dlen(n) * dlen(m);
      }
      if (turns) continue;
      same[u] = v;
      auto mine = of[u];
      for (auto &[k, i] : mine) {
        auto &p = (*l[k])[i];
        if (p.v[0] == p.v[1]) continue;
        bool had = false;
        for (int x : p.v) had = had || x == v;
        if (had) { p.v[0] = p.v[1] = p.v[2] = -1; continue; }
        for (int &x : p.v) if (x == u) x = v;
        of[v].push_back({k, i});
      }
    }
  }

  // Where points lie on one line, two triangles next to each other may both have used the same shortcut. One of them takes
  // the other diagonal, so that no edge has more than two faces.
  void unshare(std::vector<Piece> *l[2], std::vector<std::vector<std::array<int, 3>>> &was) const {
    struct Edge2 { int a, b, k, i; };
    std::vector<Edge2> e;
    for (int k = 0; k < 2; k++) for (size_t i = 0; i < l[k]->size(); i++) {
      auto &p = (*l[k])[i];
      if (p.v[0] >= 0) for (int j = 0; j < 3; j++) { int a = p.v[j], b = p.v[(j + 1) % 3]; if (a > b) std::swap(a, b); if (b >= newV()) e.push_back({a, b, k, (int)i}); }
    }
    auto less = [](const Edge2 &x, const Edge2 &y) { return std::tie(x.a, x.b, x.k, x.i) < std::tie(y.a, y.b, y.k, y.i); };
    psort(e, less);
    auto has = [&](int a, int b) { if (a > b) std::swap(a, b); auto x = std::lower_bound(e.begin(), e.end(), Edge2{a, b, 0, -1}, less); return x != e.end() && x->a == a && x->b == b; };
    std::set<std::pair<int, int>> made;
    for (size_t i = 0, j; i < e.size(); i = j) {
      for (j = i + 1; j < e.size() && e[j].a == e[i].a && e[j].b == e[i].b; j++) {}
      if (j - i <= 2) continue;
      int left = (int)(j - i);
      const int a = e[i].a, b = e[i].b;
      for (size_t x = i; x < j && left > 2; x++) for (size_t y = x + 1; y < j && left > 2; y++) {
        if (e[x].k != e[y].k) continue;
        Piece &p = (*l[e[x].k])[e[x].i], &q = (*l[e[y].k])[e[y].i];
        if (p.tri != q.tri || p.face != q.face) continue;
        int m = 0, n = 0;  // the corners away from the edge
        while (m < 3 && (p.v[m] == a || p.v[m] == b)) m++;
        while (n < 3 && (q.v[n] == a || q.v[n] == b)) n++;
        if (m == 3 || n == 3) continue;
        const int c = p.v[m], d = q.v[n], u = p.v[(m + 1) % 3], w = p.v[(m + 2) % 3];
        if (c == d || q.v[(n + 1) % 3] != w || q.v[(n + 2) % 3] != u || has(c, d) || !made.insert({std::min(c, d), std::max(c, d)}).second) continue;
        auto normal = [&](int f, int g, int h) { D3 o = pos(f); return cross(pos(g) - o, pos(h) - o); };
        const D3 r = normal(c, u, w) + normal(d, w, u), s = normal(c, u, d), t = normal(d, w, c);
        const double z = -1e-6 * dot(r, r);
        if (dot(r, s) < z || dot(r, t) < z) continue;
        if (auto &o = was[e[x].k]; !o.empty()) {
          const std::array<int, 3> g = o[e[x].i], h = o[e[y].i];
          o[e[x].i] = {g[m], g[(m + 1) % 3], h[n]};
          o[e[y].i] = {h[n], h[(n + 1) % 3], g[m]};
        }
        p.v[0] = c; p.v[1] = u; p.v[2] = d;
        q.v[0] = d; q.v[1] = w; q.v[2] = c;
        left -= 2;
      }
    }
  }

  // Two faces with the same corners that look in opposite directions hold nothing between them.
  static void cancel(std::vector<Piece> *l[2]) {
    struct Tri3 { int v[3], k, i; bool odd; };
    std::vector<Tri3> t;
    for (int k = 0; k < 2; k++) for (size_t i = 0; i < l[k]->size(); i++) {
      auto &p = (*l[k])[i];
      if (p.v[0] < 0) continue;
      Tri3 x{{p.v[0], p.v[1], p.v[2]}, k, (int)i, false};
      for (int a : {0, 1, 0}) if (x.v[a] > x.v[a + 1]) { std::swap(x.v[a], x.v[a + 1]); x.odd = !x.odd; }
      t.push_back(x);
    }
    psort(t, [](const Tri3 &x, const Tri3 &y) { return std::tie(x.v[0], x.v[1], x.v[2], x.k, x.i) < std::tie(y.v[0], y.v[1], y.v[2], y.k, y.i); });
    for (size_t i = 0; i + 1 < t.size(); i++) {
      auto &x = t[i], &y = t[i + 1];
      if (x.v[0] != y.v[0] || x.v[1] != y.v[1] || x.v[2] != y.v[2] || x.odd == y.odd) continue;
      for (auto *z : {&x, &y}) { auto &p = (*l[z->k])[z->i]; p.v[0] = p.v[1] = p.v[2] = -1; }
      i++;
    }
  }

  // ---------------------------------------------------------------- putting it together
  struct From { int id[3]; float w[3]; };  // old vertices of the sculpt that a new one lies between
  From mix(int v) const {
    const Cross &c = cross_[v - newV()];
    if (!c.kind) return {{c.a, c.b, -1}, {(float)(1 - c.t), (float)c.t, 0}};
    int t[3];
    A.tri(c.tri, t);
    D3 p = at[v - newV()], a = dbl(A.at(t[0])), b = dbl(A.at(t[1])), d = dbl(A.at(t[2])), n = cross(b - a, d - a);
    double l = dot(n, n), x = l > 0 ? dot(n, cross(b - p, d - p)) / l : 1, y = l > 0 ? dot(n, cross(d - p, a - p)) / l : 0;
    x = std::clamp(x, 0.0, 1.0); y = std::clamp(y, 0.0, 1 - x);
    return {{t[0], t[1], t[2]}, {(float)x, (float)y, (float)(1 - x - y)}};
  }
  // Null when nothing changes.
  std::unique_ptr<Session> run(const float *mat, bool maps, Session *into) {
    A.prepare(nullptr);
    T.prepare(mat);
    findCrossings();
    if (cross_.size() + (size_t)newV() > 0x7ffffff0) throw std::runtime_error("the mesh would get too large");
    classify(A, T);
    classify(T, A);
    places();
    const int wa = op == Op::INTERSECT ? 1 : 0, wt = op == Op::UNION ? 0 : 1;
    Part part[2] = {cutFaces(A, wa), cutFaces(T, wt)};
    std::vector<Piece> *pl[2] = {&part[0].piece, &part[1].piece};
    std::vector<std::vector<std::array<int, 3>>> made(2);  // as they were before points became one, for what corners carry
    for (int k = 0; k < (maps ? 1 : 0); k++) for (auto &p : *pl[k]) made[k].push_back({p.v[0], p.v[1], p.v[2]});
    tidy(pl);
    unshare(pl, made);
    cancel(pl);

    constexpr int BLK = 16384;
    const Solid *S[2] = {&A, &T};
    const int want[2] = {wa, wt};
    struct Block { int64_t f = 0, c = 0; };
    std::vector<Block> bl[2];
    int64_t nf = 0, nc = 0, kept[2] = {0, 0};
    std::atomic<bool> quads{true};
    std::vector<uint8_t> cutF[2];
    auto stays = [&](int k, int f) { return !cutF[k][f] && S[k]->keep(S[k]->B.fv[S[k]->B.fbeg(f)], want[k]); };
    int64_t pieceAt[2];
    for (int k = 0; k < 2; k++) {
      Level &B = S[k]->B;
      cutF[k].assign(B.nf, 0);
      for (int f : part[k].faces) cutF[k][f] = 1;
      bl[k].resize((B.nf + BLK - 1) / BLK);
      pblocks(B.nf, BLK, [&](int64_t a, int64_t b) { Block o; for (int64_t f = a; f < b; f++) if (stays(k, (int)f)) { int n = B.fend((int)f) - B.fbeg((int)f); o.f++; o.c += n; if (n != 4 && quads) quads = false; } bl[k][a / BLK] = o; });
      for (auto &o : bl[k]) { kept[k] += o.f; Block x = o; o.f = nf; o.c = nc; nf += x.f; nc += x.c; }
      size_t n = 0;
      for (size_t i = 0; i < pl[k]->size(); i++) if ((*pl[k])[i].v[0] >= 0) { if (k < (int)made.size() && !made[k].empty()) made[k][n] = made[k][i]; (*pl[k])[n++] = (*pl[k])[i]; }
      pl[k]->resize(n);
      pieceAt[k] = nf;
      nf += n; nc += 3 * n;
      kept[k] += n;
      if (n) quads = false;
    }
    const bool whole = cross_.empty() && A.r.cap.empty() && kept[0] == A.B.nf;
    if (whole && !kept[1]) { if (op != Op::SUBTRACT) return nullptr; throw std::runtime_error("the two objects do not overlap"); }
    if (op == Op::INTERSECT && cross_.empty() && !nf) throw std::runtime_error("the two objects do not overlap");
    if (op == Op::SUBTRACT && !kept[0]) nf = 0;
    if (!nf) throw std::runtime_error("nothing would be left of the sculpt");
    if (nc > 0x7ffffff0 || nf > 200000000) throw std::runtime_error("the mesh would get too large");

    Session &s = A.r.s;
    Level &B = A.B;
    auto t = std::make_unique<Session>();
    t->lv.push_back(std::make_shared<Level>());
    Level &X = *t->lv[0];
    X.quads = quads;
    X.nf = t->blF = (int)nf;
    X.nc = t->blC = (int)nc;
    X.fv.alloc(nc);
    if (!X.quads) { X.foff.alloc(nf + 1); X.foff[nf] = (int)nc; }
    const bool tris = !A.B.tri.empty() || !T.B.tri.empty();
    Buf<int> from(nf);  // old face of the sculpt, -1 for one of the tool, -2 - old face for a piece
    Buf<int> tool(tris ? nf : 0);
    for (int k = 0; k < 2; k++) {
      Level &O = S[k]->B;
      const int add = k ? toolV() : 0;
      pblocks(O.nf, BLK, [&](int64_t a, int64_t b) {
        Block o = bl[k][a / BLK];
        for (int f = (int)a; f < b; f++) {
          if (!stays(k, f)) continue;
          const int f0 = O.fbeg(f), n = O.fend(f) - f0;
          const bool back = S[k]->turned(f) != (k && op == Op::SUBTRACT);
          if (!X.quads) X.foff[o.f] = (int)o.c;
          from[o.f] = k ? -1 : f;
          if (tris) tool[o.f] = k ? f : -1;
          for (int i = 0; i < n; i++) X.fv[o.c + i] = O.fv[f0 + (back ? (n - i) % n : i)] + add;
          o.f++; o.c += n;
        }
      });
    }
    // The corners of the pieces follow those of the whole faces of the same object.
    {
      int64_t c[2];
      c[1] = nc - 3 * (int64_t)pl[1]->size();
      c[0] = (bl[1].empty() ? c[1] : bl[1][0].c) - 3 * (int64_t)pl[0]->size();
      for (int k = 0; k < 2; k++) for (size_t i = 0; i < pl[k]->size(); i++) {
        const Piece &p = (*pl[k])[i];
        const int64_t f = pieceAt[k] + i;
        X.foff[f] = (int)(c[k] + 3 * i);
        from[f] = k ? -1 : -2 - p.face;
        if (tris) tool[f] = -1;
        for (int j = 0; j < 3; j++) X.fv[c[k] + 3 * i + j] = p.v[j];
      }
    }
    if (tris) {
      X.trio.assign(nf + 1, 0);
      for (int f = 0; f < nf; f++) {
        const int k = tool[f] >= 0, o = k ? tool[f] : from[f];
        if (o >= 0) for (int i = S[k]->first(o); i < S[k]->first(o + 1); i++) { int v[3]; S[k]->tri(i, v); if (k && op == Op::SUBTRACT) std::swap(v[1], v[2]); for (int x : v) X.tri.push_back(x + (k ? toolV() : 0)); }
        else for (int j = 0; j < 3; j++) X.tri.push_back(X.fv[X.foff[f] + j]);
        X.trio[f + 1] = (int)X.tri.size() / 3;
      }
    }
    const int up = s.cur ? 2 * (s.cur - 1) : 0;
    const Buf<int> &of = s.cur ? s.lv[1]->origF : B.origF;
    if (into) { into->recV.clear(); into->recC.clear(); into->recF.clear(); into->mixV.clear(); into->mixC.clear(); }
    if (maps) {
      s.recF.resize(nf);
      s.recC.assign(nc, -1);
      size_t piece = 0;
      for (int64_t f = 0; f < nf; f++) {
        const int o = from[f] >= 0 ? from[f] : from[f] < -1 ? -2 - from[f] : -1;
        s.recF[f] = o < 0 ? -1 : of[o >> up];
        if (o < 0) continue;
        const bool part = from[f] < -1;
        const std::array<int, 3> *q = part ? &made[0][piece++] : nullptr;
        if (s.cur) continue;
        auto find = [&](int id) { for (int k = B.fbeg(o); k < B.fend(o); k++) if (B.fv[k] == id) return B.origC[k]; return -1; };
        for (int c = X.fbeg((int)f), j = 0; c < X.fend((int)f); c++, j++) {
          int v = part ? (*q)[j] : X.fv[c];
          if (v < toolV()) { s.recC[c] = find(v); continue; }
          if (v < newV()) continue;
          From g = mix(v);
          Session::Mix m{c, {-1, -1, -1}, {g.w[0], g.w[1], g.w[2]}};
          bool all = true;
          for (int k = 0; k < 3; k++) if (g.id[k] >= 0) all = (m.id[k] = find(g.id[k])) >= 0 && all;
          if (all) { s.recC[c] = m.id[0]; s.mixC.push_back(m); }
        }
      }
    }
    if (s.grp) {
      const Buf<uint16_t> g = s.groupsAt(s.cur);
      const int own = std::min(Session::topGroup(g) + 1, 65535);
      t->grp = std::make_shared<Groups>();
      t->grp->F.alloc(nf);
      pblocks(nf, 65536, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b; f++) t->grp->F[f] = from[f] == -1 ? (uint16_t)own : g[from[f] >= 0 ? from[f] : -2 - from[f]]; });
    }
    from.clear();
    const int all = newV() + (int)cross_.size();
    Buf<int> m = X.renumber(all);
    for (int &v : X.tri) v = m[v];
    std::atomic<int> top{-1};
    pblocks(nc, 1 << 18, [&](int64_t a, int64_t b) { int k = -1; for (int64_t c = a; c < b; c++) k = std::max(k, X.fv[c]); int o = top.load(); while (k > o && !top.compare_exchange_weak(o, k)) {} });
    X.nv = t->blV = top + 1;
    Buf<int> src(X.nv);
    pblocks(all, 1 << 18, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) if (m[v] < X.nv) src[m[v]] = (int)v; });
    // The seam, and the sharp edges of both.
    std::vector<std::pair<int, int>> sharp;
    auto edge = [&](int a, int b) { a = m[final(a)]; b = m[final(b)]; if (a != b && a < X.nv && b < X.nv) sharp.push_back({std::min(a, b), std::max(a, b)}); };
    for (auto &p : pair) edge(newV() + p.id[0], newV() + p.id[1]);
    for (int k = 0; k < 2; k++) if (!(S[k]->other ? T.r.s : A.r.s).cur) {
      Edges e;
      for (auto &x : S[k]->B.sharp) { e.clear(); parts(*S[k], want[k], x.first, x.second, e); for (auto &y : e) edge(y.first, y.second); }
    }
    std::sort(sharp.begin(), sharp.end());
    sharp.erase(std::unique(sharp.begin(), sharp.end()), sharp.end());
    X.sharp = std::move(sharp);
    m.clear();
    if (maps) {
      s.recV.assign(X.nv, -1);
      if (!s.cur) for (int v = 0; v < X.nv; v++) {
        const int o = src[v];
        if (o < B.nv) { s.recV[v] = B.origV[o]; continue; }
        if (o < newV()) continue;
        From g = mix(o);
        Session::Mix k{v, {-1, -1, -1}, {g.w[0], g.w[1], g.w[2]}};
        for (int i = 0; i < 3; i++) if (g.id[i] >= 0 && g.id[i] < B.nv) k.id[i] = B.origV[g.id[i]];
        s.recV[v] = k.id[0];
        s.mixV.push_back(k);
      }
    }
    for (auto i : {std::make_pair(&X.origF, X.nf), std::make_pair(&X.origV, X.nv), std::make_pair(&X.origC, X.nc)}) {
      i.first->alloc(i.second);
      int *d = i.first->p;
      pblocks(i.second, 1 << 18, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) d[v] = (int)v; });
    }
    X.P.alloc(X.nv); X.D.alloc(X.nv); X.M.zalloc(X.nv);
    const bool masked = B.hasMask();
    pblocks(X.nv, 65536, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) {
        const int o = src[v];
        X.P[v] = flt(pos(o));
        if (!masked) continue;
        if (o < B.nv) X.M[v] = B.M[o];
        else if (o >= newV()) { From g = mix(o); for (int i = 0; i < 3; i++) if (g.id[i] >= 0 && g.id[i] < B.nv) X.M[v] += B.M[g.id[i]] * g.w[i]; }
      }
    });
    finishBase(*t);
    {
      Buf<uint32_t> h(X.nv);
      pblocks(X.nv, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) h[v] = src[v] < B.nv ? s.nl() == 1 ? B.histAt(src[v]) : 0u : (uint32_t)(s.clock + 1) << 8; });
      X.setHist(h);
    }
    X.measureEdge();
    X.allNormals();
    std::fill(X.dirtyD.begin(), X.dirtyD.end(), 1);
    t->encodeDirty(0);
    return t;
  }
};

// Parts of the tool that reach into each other, like the eyes of a head, first become one. Null when there are none.
static std::unique_ptr<Session> untangle(Session &tool, const CellTable &T) {
  Exact::Solid S(tool, T, false);
  S.prepare(nullptr);
  Level &B = S.B;
  Remesher::Sets set(S.n);
  for (int t = 0; t < S.tris(); t++) { int v[3]; S.tri(t, v); set.join(v[0], v[1]); set.join(v[1], v[2]); }
  struct Part { V3 lo{1e30f, 1e30f, 1e30f}, hi{-1e30f, -1e30f, -1e30f}; double vol = 0; int layer = -1; };
  std::unordered_map<int, int> num;
  std::vector<Part> p;
  for (int t = 0; t < S.tris(); t++) {
    int v[3];
    S.tri(t, v);
    auto [i, is] = num.try_emplace(set.root(v[0]), (int)p.size());
    if (is) p.emplace_back();
    Part &q = p[i->second];
    for (int x : v) Exact::grow(q.lo, q.hi, S.at(x));
    q.vol += dot(dbl(S.at(v[0])), cross(dbl(S.at(v[1])), dbl(S.at(v[2]))));
  }
  if (p.size() < 2) return nullptr;
  std::vector<int> o(p.size());
  for (size_t i = 0; i < o.size(); i++) o[i] = (int)i;
  std::sort(o.begin(), o.end(), [&](int a, int b) { return std::make_tuple(-std::fabs(p[a].vol), a) < std::make_tuple(-std::fabs(p[b].vol), b); });
  if (p.size() > 20000) throw std::runtime_error("the other object has too many separate parts: use Remeshed instead");
  std::vector<std::vector<int>> layer;
  for (int i : o) {
    if (p[i].vol < 0) {  // a hollow goes with the smallest part around it
      for (int j : o) if (p[j].vol > 0 && p[j].layer >= 0 && p[j].lo.x <= p[i].lo.x && p[j].lo.y <= p[i].lo.y && p[j].lo.z <= p[i].lo.z && p[j].hi.x >= p[i].hi.x && p[j].hi.y >= p[i].hi.y && p[j].hi.z >= p[i].hi.z) p[i].layer = p[j].layer;
      if (p[i].layer < 0) p[i].layer = 0;
      continue;
    }
    for (size_t k = 0; k < layer.size() && p[i].layer < 0; k++) {
      bool free = true;
      for (int j : layer[k]) free = free && Exact::apart(p[i].lo, p[i].hi, p[j].lo, p[j].hi);
      if (free) p[i].layer = (int)k;
    }
    if (p[i].layer < 0) { p[i].layer = (int)layer.size(); layer.emplace_back(); }
    layer[p[i].layer].push_back(i);
  }
  if (layer.size() < 2) return nullptr;
  if (layer.size() > 64) throw std::runtime_error("the other object has too many parts that reach into each other: use Remeshed instead");
  std::unique_ptr<Session> all;
  const float one[12] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0};
  for (int k = 0; k < (int)layer.size(); k++) {
    std::vector<int> cv, off{0}, tri, tf, back(S.n, -1);
    std::vector<V3> co;
    auto id = [&](int v) { int &x = back[v]; if (x < 0) { x = (int)co.size(); co.push_back(S.at(v)); } return x; };
    auto mine = [&](int v) { return p[num.at(set.root(v))].layer == k; };
    for (int f = 0; f < B.nf; f++) {
      const int f0 = B.fbeg(f), n = B.fend(f) - f0;
      if (!mine(B.fv[f0])) continue;
      for (int i = 0; i < n; i++) cv.push_back(id(B.fv[f0 + (S.turned(f) ? (n - i) % n : i)]));
      for (int t = S.first(f); t < S.first(f + 1); t++) { int v[3]; S.tri(t, v); for (int x : v) tri.push_back(id(x)); tf.push_back((int)off.size() - 1); }
      off.push_back((int)cv.size());
    }
    for (int t = S.r.nt; t < S.tris(); t++) { int v[3]; S.tri(t, v); if (!mine(v[0])) continue; for (int x : v) { cv.push_back(id(x)); tri.push_back(id(x)); } tf.push_back((int)off.size() - 1); off.push_back((int)cv.size()); }
    std::unique_ptr<Session> l(createSession(&co[0].x, (int)co.size(), cv.data(), off.data(), (int)off.size() - 1, tri.data(), (int)tf.size(), tf.data()));
    {
      Level &L = *l->lv[0];
      std::vector<int> to(co.size());
      for (int v = 0; v < L.nv; v++) to[L.origV[v]] = v;
      for (auto &e : B.sharp) if (back[e.first] >= 0 && back[e.second] >= 0) { int a = to[back[e.first]], b = to[back[e.second]]; L.sharp.push_back({std::min(a, b), std::max(a, b)}); }
    }
    if (!all) { all = std::move(l); continue; }
    Exact e(*all, *l, T, Remesher::UNION);
    if (auto t = e.run(one, false, nullptr)) all = std::move(t);
  }
  return all;
}

// Returns 0 when nothing changes. maps: see remesh().
static int exact(Session &s, Session &tool, const float *m, int op, bool maps) {
  static const CellTable T;
  if (s.active) throw std::runtime_error("finish the stroke first");
  if (s.hide) throw std::runtime_error("show everything before cutting: hidden parts would be cut too");
  pack(s);
  pack(tool);
  const int home = s.cur;
  s.setLevel(s.nl() - 1);  // all detail
  s.freshen();
  tool.freshen();
  std::unique_ptr<Session> t;
  try {
    auto clean = untangle(tool, T);
    Exact e(s, clean ? *clean : tool, T, (Remesher::Op)op);
    t = e.run(m, maps, &s);
  } catch (...) { if (s.cur != home) s.setLevel(home); throw; }
  if (s.cur != home) s.setLevel(home);  // where undo returns to
  if (!t) return 0;
  s.clock++;
  t->id = s.nextStack++;
  Undo u;
  u.kind = Undo::STACK;
  u.stack = std::make_shared<Stack>(std::move(static_cast<Stack &>(*t)));
  std::swap(static_cast<Stack &>(s), *u.stack);
  s.push(std::move(u));
  s.version++;
  return 1;
}
