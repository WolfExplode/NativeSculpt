// NativeSculpt - GPL-3.0-or-later
// Trim, slice and delete hidden: replace a mesh without subdivision levels by a part of it.
//
// Only faces the outline touches are taken apart. Each wall of the outline is a plane, so they are
// split by planes, and every new point lies between two old ones. The open rim is closed with a flat
// cap per wall. Walls meet along lines through the inside of the mesh; both of their caps use the same
// points there. Away from its rim a cap is a grid of quads as dense as the mesh, so it can be sculpted.
//
// With symmetry, space is folded at x = 0: the half where the outline was drawn is cut, and the other
// half as its mirror image. The fold is one more line where caps meet.
#pragma once
#include "cdt.h"

struct Cutter {
  struct New {
    D3 p;
    int id[3];  // old vertices it lies between, -1: none (inside a cap)
    float w[3];
  };
  struct Poly {
    std::vector<int> v;
    int face;
    uint8_t cls;  // 0 outside, 1 inside, 2 flat against a wall
    float x0, y0, x1, y1;
  };
  struct Rim { int a, b, face, wall, side; };
  struct Cap { std::vector<int> quad, tri; int face = 0; };
  enum : uint8_t { OUTSIDE, INSIDE, SPLIT, TOUCHED };

  Session &s;
  Level &B;
  const Shape *q = nullptr;
  bool sym = false;
  double side = 1, eps = 0;
  int nv, FOLD = 0;
  std::vector<New> nw;
  std::vector<Poly> poly;
  std::unordered_map<int, std::vector<int>> on;  // planes a vertex lies on
  std::unordered_map<uint64_t, int> split;       // edge -> vertex on it
  std::unordered_map<int, int> same;             // vertices to merge
  std::unordered_map<int, int> corner;           // node -> where its line meets the fold
  Buf<uint8_t> st;                               // per face, see above
  bool open = false;                             // part of the rim stayed open

  explicit Cutter(Session &x) : s(x), B(x.L()), nv(B.nv) {}

  static uint64_t key(int a, int b) { return (uint64_t)(uint32_t)a << 32 | (uint32_t)b; }
  static uint64_t edgeKey(int a, int b) { return a < b ? key(a, b) : key(b, a); }
  D3 pos(int v) const { return v < nv ? dbl(B.P[v]) : nw[v - nv].p; }
  D3 fold(D3 p) const { if (sym && p.x * side < 0) p.x = -p.x; return p; }
  bool isOn(int v, int plane) const {
    auto i = on.find(v);
    return i != on.end() && std::find(i->second.begin(), i->second.end(), plane) != i->second.end();
  }
  double dist(int v, int plane) {
    if (isOn(v, plane)) return 0;
    double d = plane == FOLD ? pos(v).x : q->dist(plane, fold(pos(v)));
    if (std::fabs(d) >= eps) return d;
    on[v].push_back(plane);
    return 0;
  }
  // Where a point is along a wall, in pixels from its start.
  double along(int wall, D3 p) const {
    auto &w = q->wall[wall];
    auto x = q->project(p);
    return (x.X / x.w - w.p.x) * w.dir.x + (x.Y / x.w - w.p.y) * w.dir.y;
  }
  bool onStrip(int wall, D3 p) const {
    if (q->line) return true;
    double a = along(wall, p);
    return a > -0.02 && a < q->wall[wall].length + 0.02;
  }
  int make(D3 p) {
    if (nv + nw.size() >= 0x3fffffff) throw std::runtime_error("the mesh would get too large");
    nw.push_back({p, {-1, -1, -1}, {0, 0, 0}});
    return nv + (int)nw.size() - 1;
  }
  int between(int a, int b, double t) {
    if (a > b) { std::swap(a, b); t = 1 - t; }
    int v = make(pos(a) * (1 - t) + pos(b) * t);
    std::vector<std::pair<double, int>> k;
    for (int e = 0; e < 2; e++) {
      int x = e ? b : a;
      double f = e ? t : 1 - t;
      for (int i = 0; i < 3; i++) {
        int id = x < nv ? (i ? -1 : x) : nw[x - nv].id[i];
        double w = x < nv ? f : f * nw[x - nv].w[i];
        if (id < 0) continue;
        bool had = false;
        for (auto &y : k) if (y.second == id) { y.first += w; had = true; }
        if (!had) k.push_back({w, id});
      }
    }
    std::sort(k.rbegin(), k.rend());
    if (k.size() > 3) k.resize(3);
    double sum = 0;
    for (auto &y : k) sum += y.first;
    for (size_t i = 0; i < k.size(); i++) { nw[v - nv].id[i] = k[i].second; nw[v - nv].w[i] = (float)(k[i].first / sum); }
    auto i = on.find(a), j = on.find(b);
    if (i != on.end() && j != on.end()) {
      std::vector<int> both;
      for (int x : i->second) if (std::find(j->second.begin(), j->second.end(), x) != j->second.end()) both.push_back(x);
      if (!both.empty()) on[v] = both;
    }
    split[edgeKey(a, b)] = v;
    return v;
  }
  void addEdge(int a, int b, std::vector<int> &out) const {
    auto i = split.find(edgeKey(a, b));
    if (i == split.end()) { out.push_back(a); return; }
    addEdge(a, i->second, out);
    addEdge(i->second, b, out);
  }
  // Would the points on edge a-b bring back the edge c-d?
  bool leadsTo(int a, int b, int c, int d, int depth) const {
    if (edgeKey(a, b) == edgeKey(c, d) || depth > 200) return true;
    auto i = split.find(edgeKey(a, b));
    return i != split.end() && (leadsTo(a, i->second, c, d, depth + 1) || leadsTo(i->second, b, c, d, depth + 1));
  }
  void refine(std::vector<int> &v) const {
    bool any = false;
    for (size_t i = 0; i < v.size() && !any; i++) any = split.count(edgeKey(v[i], v[(i + 1) % v.size()]));
    if (!any) return;
    std::vector<int> r;
    for (size_t i = 0; i < v.size(); i++) addEdge(v[i], v[(i + 1) % v.size()], r);
    v = std::move(r);
  }
  int merged(int v) const { for (auto i = same.find(v); i != same.end(); i = same.find(v)) v = i->second; return v; }

  void splitAt(size_t i, int plane) {
    refine(poly[i].v);
    const std::vector<int> v = poly[i].v;
    size_t n = v.size();
    std::vector<double> d(n);
    bool pos_ = false, neg = false;
    for (size_t k = 0; k < n; k++) { d[k] = dist(v[k], plane); pos_ |= d[k] > 0; neg |= d[k] < 0; }
    if (!pos_ || !neg) return;
    if (plane != FOLD && !q->line) {
      double lo = 1e300, hi = -1e300;
      for (size_t k = 0; k < n; k++) {
        size_t m = (k + 1) % n;
        D3 a = fold(pos(v[k])), b = fold(pos(v[m]));
        if (d[k] == 0) { double x = along(plane, a); lo = std::min(lo, x); hi = std::max(hi, x); }
        if ((d[k] > 0 && d[m] < 0) || (d[k] < 0 && d[m] > 0)) {
          double t = d[k] / (d[k] - d[m]), x = along(plane, a * (1 - t) + b * t);
          lo = std::min(lo, x); hi = std::max(hi, x);
        }
      }
      if (hi < -0.02 || lo > q->wall[plane].length + 0.02) return;
    }
    std::vector<int> a, b;
    for (size_t k = 0; k < n; k++) {
      size_t m = (k + 1) % n;
      if (d[k] >= 0) a.push_back(v[k]);
      if (d[k] <= 0) b.push_back(v[k]);
      if ((d[k] > 0 && d[m] < 0) || (d[k] < 0 && d[m] > 0)) {
        int x = between(v[k], v[m], d[k] / (d[k] - d[m]));
        if (plane == FOLD) nw[x - nv].p.x = 0;
        on[x].push_back(plane);
        a.push_back(x);
        b.push_back(x);
      }
    }
    Poly o = poly[i];
    poly[i].v = std::move(a);
    o.v = std::move(b);
    poly.push_back(std::move(o));
  }
  // Which side of the outline each face is on, and which faces have to be split.
  void sort() {
    st.alloc(B.nf);
    std::atomic<bool> beside{false};
    pblocks(B.nf, 8192, [&](int64_t a, int64_t b) {
      std::vector<D3> p;
      for (int f = (int)a; f < b; f++) {
        p.clear();
        bool l = false, r = false;
        for (int c = B.fbeg(f); c < B.fend(f); c++) {
          D3 x = dbl(B.P[B.fv[c]]);
          l |= x.x <= 0; r |= x.x >= 0;
          p.push_back(fold(x));
        }
        if (sym && l && r) for (size_t i = 0, n = p.size(); i < n; i++) p.push_back({-p[i].x, p[i].y, p[i].z});
        int k = q->touches(p.data(), (int)p.size());
        if (k < 0) beside = true;
        st[f] = k ? SPLIT : q->inside(p[0]) ? INSIDE : OUTSIDE;
      }
    });
    if (beside) throw std::runtime_error("the view is too close: part of the outline passes the camera");
  }
  void splitFaces() {
    for (int f = 0; f < B.nf; f++) {
      if (st[f] != SPLIT) continue;
      Session::forTris(B, f, [&](int a, int b, int c) {
        Poly p{{a, b, c}, f, 0, 1e30f, 1e30f, -1e30f, -1e30f};
        poly.push_back(std::move(p));
      });
    }
    if (sym) for (size_t i = 0, n = poly.size(); i < n; i++) splitAt(i, FOLD);
    for (auto &p : poly) {
      if (q->line) break;
      for (int v : p.v) {
        auto x = q->project(fold(pos(v)));
        float X = (float)(x.X / x.w), Y = (float)(x.Y / x.w);
        p.x0 = std::min(p.x0, X); p.x1 = std::max(p.x1, X); p.y0 = std::min(p.y0, Y); p.y1 = std::max(p.y1, Y);
      }
    }
    for (int w = 0; w < (int)q->wall.size(); w++) {
      auto &W = q->wall[w];
      double ex = W.p.x + W.dir.x * W.length, ey = W.p.y + W.dir.y * W.length;
      float x0 = (float)std::min(W.p.x, ex) - 0.1f, x1 = (float)std::max(W.p.x, ex) + 0.1f;
      float y0 = (float)std::min(W.p.y, ey) - 0.1f, y1 = (float)std::max(W.p.y, ey) + 0.1f;
      for (size_t i = 0, n = poly.size(); i < n; i++) {
        const Poly &p = poly[i];
        if (!q->line && (p.x1 < x0 || p.x0 > x1 || p.y1 < y0 || p.y0 > y1)) continue;
        splitAt(i, w);
      }
    }
    for (auto &p : poly) {
      refine(p.v);
      D3 c{0, 0, 0};
      for (int v : p.v) c = c + fold(pos(v));
      c = c * (1.0 / p.v.size());
      if (q->line) p.cls = q->dist(0, c) > 0;
      else { auto x = q->project(c); p.cls = q->insideExact(x.X / x.w, x.Y / x.w); }
      auto o = on.find(p.v[0]);
      if (o == on.end()) continue;
      for (int w : o->second) {
        bool all = w != FOLD;
        for (int v : p.v) all = all && isOn(v, w);
        if (all && onStrip(w, c)) p.cls = 2;
      }
    }
  }
  // Neighbours that were not split still get the new points on their edges.
  void touch() {
    std::vector<int> f2;
    for (auto &e : split) {
      int a = (int)(e.first >> 32), b = (int)(uint32_t)e.first;
      if (a >= nv || b >= nv) continue;
      for (int k = B.vfo[a]; k < B.ve(a); k++) {
        int f = B.vf[k], s0 = B.fbeg(f), n = B.fend(f) - s0;
        if (st[f] >= SPLIT) continue;
        for (int i = 0; i < n; i++) {
          int x = B.fv[s0 + i], y = B.fv[s0 + (i + 1) % n];
          if ((x == a && y == b) || (x == b && y == a)) { f2.push_back(f); break; }
        }
      }
    }
    std::sort(f2.begin(), f2.end());
    f2.erase(std::unique(f2.begin(), f2.end()), f2.end());
    for (int f : f2) {
      Poly p{{}, f, st[f], 0, 0, 0, 0};
      for (int c = B.fbeg(f); c < B.fend(f); c++) p.v.push_back(B.fv[c]);
      poly.push_back(std::move(p));
      st[f] = TOUCHED;
    }
  }

  // ---------------------------------------------------------------- caps
  // Edges where the kept part ends, in the direction the cap uses them. Points that caps add to them
  // later come in through addEdge().
  std::vector<Rim> rim(int cls) {
    std::unordered_map<uint64_t, int> he;
    he.reserve(poly.size() * 4);
    for (size_t i = 0; i < poly.size(); i++) {
      refine(poly[i].v);
      auto &v = poly[i].v;
      for (size_t k = 0; k < v.size(); k++) he[key(v[k], v[(k + 1) % v.size()])] = (int)i;
    }
    std::vector<Rim> r;
    for (auto &p : poly) {
      if (p.cls != cls) continue;
      for (size_t k = 0; k < p.v.size(); k++) {
        int a = p.v[k], b = p.v[(k + 1) % p.v.size()];
        auto o = he.find(key(b, a));
        if (o == he.end() || poly[o->second].cls == cls) continue;
        Rim e{b, a, p.face, -1, 0};
        D3 m = (pos(a) + pos(b)) * 0.5;
        double x = m.x;
        if (isOn(a, FOLD) && isOn(b, FOLD)) { x = 0; for (int v : p.v) x += pos(v).x; }
        e.side = sym && x * side < 0;
        auto l = on.find(a);
        if (l != on.end()) for (int w : l->second) if (w != FOLD && e.wall < 0 && isOn(b, w) && onStrip(w, fold(m))) e.wall = w;
        r.push_back(e);
      }
    }
    return r;
  }
  struct Dir { int a, b; };
  static void pair(std::vector<std::pair<int, int>> &open, int v, int sign, std::vector<Dir> &out) {
    if (!open.empty() && open.back().second != sign) {
      int o = open.back().first;
      open.pop_back();
      if (sign > 0) out.push_back({v, o}); else out.push_back({o, v});
    } else open.push_back({v, sign});
  }
  // Close the outline of one cap along the lines where its wall meets others. False if it stays open.
  bool closeWall(int wall, std::vector<Dir> &e, const std::vector<std::vector<int>> &at) {
    std::map<int, int> bal;
    for (auto &d : e) { bal[d.a]--; bal[d.b]++; }
    auto &W = q->wall[wall];
    if (!q->line)
      for (int n : {W.a, W.b}) {
        std::vector<std::pair<double, int>> l;
        int other = -1;
        for (int w : at[n]) if (w != wall && dlen(::cross(W.n, q->wall[w].n)) > 1e-9) other = w;
        if (other < 0) continue;
        int i = std::min(wall, other), j = std::max(wall, other);
        D3 dir = ::cross(q->wall[i].n, q->wall[j].n);
        dir = dir * (1 / dlen(dir));
        for (auto &b : bal) {
          if (!b.second) continue;
          bool here = false;
          for (int w : at[n]) here |= w != wall && isOn(b.first, w) && dlen(::cross(W.n, q->wall[w].n)) > 1e-9;
          D3 p = fold(pos(b.first));
          if (here) l.push_back({sym && std::fabs(dir.x) > 1e-9 ? -std::fabs(p.x) : dot(p, dir), b.first});
        }
        std::sort(l.begin(), l.end());
        std::vector<std::pair<int, int>> left;
        for (auto &x : l) { int &b = bal[x.second]; for (; b; b += b > 0 ? -1 : 1) pair(left, x.second, b > 0 ? 1 : -1, e); }
        if (left.empty()) continue;
        if (!sym || std::fabs(dir.x) <= 1e-9) return false;
        auto c = corner.find(n);
        if (c == corner.end()) {
          D3 p = fold(pos(left[0].first));
          p = p + dir * (-p.x / dir.x);
          p.x = 0;
          c = corner.emplace(n, make(p)).first;
          on[c->second] = at[n];
          on[c->second].push_back(FOLD);
        }
        for (auto &x : left) {
          if (x.second > 0) e.push_back({x.first, c->second}); else e.push_back({c->second, x.first});
          bal[c->second] += x.second;
        }
      }
    std::vector<std::pair<double, int>> l;
    D3 dir = ::cross(W.n, {1, 0, 0});
    for (auto &b : bal) {
      if (!b.second) continue;
      if (!sym || !isOn(b.first, FOLD)) return false;
      l.push_back({dot(pos(b.first), dir), b.first});
    }
    std::sort(l.begin(), l.end());
    std::vector<std::pair<int, int>> left;
    for (auto &x : l) { int &b = bal[x.second]; for (; b; b += b > 0 ? -1 : 1) pair(left, x.second, b > 0 ? 1 : -1, e); }
    return left.empty();
  }
  enum Result { DONE, AGAIN, FAILED };
  // Triangles and quads within the edges `e`, which all lie on a wall.
  Result fill(int wall, bool mirrored, bool inside, const std::vector<Dir> &border, Cap &cap) {
    D3 n = q->wall[wall].n * (inside ? -1.0 : 1.0);
    D3 e1 = ::cross(n, std::fabs(n.x) < 0.7 ? D3{1, 0, 0} : D3{0, 1, 0});
    e1 = e1 * (1 / dlen(e1));
    D3 e2 = ::cross(n, e1), o = fold(pos(border[0].a));
    std::vector<Dir> e;
    std::vector<int> r;
    for (auto &d : border) {
      r.clear();
      addEdge(d.a, d.b, r);
      r.push_back(d.b);
      for (size_t i = 0; i + 1 < r.size(); i++) if (merged(r[i]) != merged(r[i + 1])) e.push_back({r[i], r[i + 1]});
    }
    if (e.empty()) return DONE;
    auto flat = [&](int v) { D3 p = fold(pos(v)) - o; return P2{dot(p, e1), dot(p, e2)}; };
    double x0 = 1e300, y0 = 1e300, x1 = -1e300, y1 = -1e300;
    for (auto &d : e) {
      P2 p = flat(d.a);
      x0 = std::min(x0, p.x); x1 = std::max(x1, p.x); y0 = std::min(y0, p.y); y1 = std::max(y1, p.y);
    }
    double ext = std::max({x1 - x0, y1 - y0, 1e-30}), scale = (double)(1 << 26) / ext;
    Cdt c;
    std::unordered_map<int, int> id;  // vertex -> point
    std::vector<int> back(3, -1);
    auto put = [&](int v, P2 p) {
      auto f = id.find(v);
      if (f != id.end()) return f->second;
      int k = c.insert(std::llround((p.x - (x0 + x1) / 2) * scale), std::llround((p.y - (y0 + y1) / 2) * scale));
      if (k == (int)back.size()) back.push_back(v);
      id[v] = k;
      return k;
    };
    size_t oldQuads = cap.quad.size(), oldNew = nw.size();

    // Quads for the part that is at least a step away from the rim.
    std::vector<Dir> hole;
    double h = std::max((double)B.edgeLen, std::sqrt((x1 - x0) * (y1 - y0) / 4e6));
    int gw = (int)std::min(1e6, (x1 - x0) / h) + 3, gh = (int)std::min(1e6, (y1 - y0) / h) + 3;
    if (h > 0 && gw > 6 && gh > 6 && (double)gw * gh < 3e7) {
      double ox = x0 - h, oy = y0 - h;
      std::vector<uint8_t> cell((size_t)gw * gh, 0);  // 2: close to the rim, 1: quad, 3: quad facing back
      std::vector<std::vector<std::pair<double, int>>> row(gh);
      for (auto &d : e) {
        P2 a = flat(d.a), b = flat(d.b);
        int k = (int)(std::hypot(b.x - a.x, b.y - a.y) / h * 2) + 1;
        for (int i = 0; i <= k; i++) {
          double t = (double)i / k;
          int cx = (int)((a.x + (b.x - a.x) * t - ox) / h), cy = (int)((a.y + (b.y - a.y) * t - oy) / h);
          for (int y = std::max(0, cy - 1); y <= std::min(gh - 1, cy + 1); y++)
            for (int x = std::max(0, cx - 1); x <= std::min(gw - 1, cx + 1); x++) cell[(size_t)y * gw + x] = 2;
        }
        double ya = (a.y - oy) / h - 0.5, yb = (b.y - oy) / h - 0.5;
        for (int y = std::max(0, (int)std::ceil(std::min(ya, yb))); y < gh && y < std::max(ya, yb); y++) {
          double t = (y - ya) / (yb - ya);
          row[y].push_back({(a.x + (b.x - a.x) * t - ox) / h - 0.5, (yb > ya) != mirrored ? -1 : 1});
        }
      }
      pfor(gh, 16, [&](int y) {
        std::sort(row[y].begin(), row[y].end());
        int w = 0;
        size_t k = 0;
        for (int x = 0; x < gw; x++) {
          for (; k < row[y].size() && row[y][k].first < x; k++) w += row[y][k].second;
          uint8_t &z = cell[(size_t)y * gw + x];
          if (!z && w) z = w > 0 ? 1 : 3;
        }
      });
      std::vector<int> grid((size_t)(gw + 1) * (gh + 1), -1);
      auto vert = [&](int x, int y) {
        int &g = grid[(size_t)y * (gw + 1) + x];
        if (g < 0) {
          D3 p = o + e1 * (ox + x * h) + e2 * (oy + y * h);
          if (mirrored) p.x = -p.x;
          g = make(p);
        }
        return g;
      };
      auto is = [&](int x, int y) { return x >= 0 && y >= 0 && x < gw && y < gh && (cell[(size_t)y * gw + x] & 1); };
      constexpr int TILE = 64;  // keeps chunks of the new mesh compact
      for (int ty = 0; ty < gh; ty += TILE)
        for (int tx = 0; tx < gw; tx += TILE)
          for (int y = ty; y < std::min(gh, ty + TILE); y++)
            for (int x = tx; x < std::min(gw, tx + TILE); x++) {
              if (!is(x, y)) continue;
              int v[4] = {vert(x, y), vert(x + 1, y), vert(x + 1, y + 1), vert(x, y + 1)};
              for (int i = 0; i < 4; i++) cap.quad.push_back(v[mirrored != (cell[(size_t)y * gw + x] == 3) ? 3 - i : i]);
              if (!is(x, y - 1)) hole.push_back({v[0], v[1]});
              if (!is(x + 1, y)) hole.push_back({v[1], v[2]});
              if (!is(x, y + 1)) hole.push_back({v[2], v[3]});
              if (!is(x - 1, y)) hole.push_back({v[3], v[0]});
            }
    }
    // Points in an order that keeps the search for their triangle short.
    std::vector<std::pair<uint64_t, int>> pts;
    auto morton = [&](P2 p) {
      uint64_t k = 0, x = (uint64_t)((p.x - x0) / ext * 65535), y = (uint64_t)((p.y - y0) / ext * 65535);
      for (int i = 0; i < 16; i++) k |= (x >> i & 1) << (2 * i) | (y >> i & 1) << (2 * i + 1);
      return k;
    };
    for (auto *l : {&e, &hole}) for (auto &d : *l) for (int v : {d.a, d.b}) pts.push_back({morton(flat(v)), v});
    std::sort(pts.begin(), pts.end());
    Result res = DONE;
    for (auto &p : pts) {
      int v = p.second, k = put(v, flat(v)), w = back[k];
      if (w == v || merged(w) == merged(v)) continue;
      // Two points in the same place: make them one.
      int a = merged(v), b = merged(w);
      if (a < b) std::swap(a, b);
      if (a < nv) return FAILED;
      same[a] = b;
      res = AGAIN;
    }
    if (res == DONE) {
      std::vector<Dir> all = e;
      all.insert(all.end(), hole.begin(), hole.end());
      for (size_t i = 0; i < all.size(); i++) {
        bool h2 = i >= e.size();
        c.constrain(id[all[i].a], id[all[i].b], {0, 0, h2 ? 0 : mirrored ? -1 : 1, h2, (int)i}, (int)i);
      }
      for (auto &x : c.clash) {
        // The rim touches or crosses itself, as where the sculpt runs through itself. Add a point there.
        if (x.seg >= (int)e.size() || x.other >= (int)e.size() || (x.other < 0 && x.point < 3)) { res = FAILED; break; }
        res = AGAIN;
        Dir a = all[x.seg];
        if (split.count(edgeKey(a.a, a.b))) continue;
        if (x.other < 0) {
          int v = back[x.point];
          if (v == a.a || v == a.b) continue;
          if (!leadsTo(a.a, v, a.a, a.b, 0) && !leadsTo(v, a.b, a.a, a.b, 0)) { split[edgeKey(a.a, a.b)] = v; continue; }
          // So close to an end that each lies on the other's edge.
          int g = merged(v), t = merged(dlen(pos(v) - pos(a.a)) < dlen(pos(v) - pos(a.b)) ? a.a : a.b);
          if (g < t) std::swap(g, t);
          if (g != t && g < nv) { res = FAILED; break; }
          if (g != t) same[g] = t;
          continue;
        }
        Dir b = all[x.other];
        if (split.count(edgeKey(b.a, b.b))) continue;
        P2 p = flat(a.a), r2 = flat(a.b), u = flat(b.a), v = flat(b.b);
        double d0 = cross2(u, v, p), d1 = cross2(u, v, r2);
        if (d0 == d1) { res = FAILED; break; }
        double t = std::clamp(d0 / (d0 - d1), 0.0, 1.0);
        split[edgeKey(b.a, b.b)] = between(a.a, a.b, t);
      }
    }
    if (res != DONE) {
      cap.quad.resize(oldQuads);
      if (res == AGAIN && !hole.empty()) {  // grid points of this try are not needed; keep those on the rim
        size_t used = oldNew;
        for (auto &x : split) used = std::max(used, (size_t)std::max(0, x.second - nv + 1));
        for (auto &x : same) used = std::max(used, (size_t)std::max(0, std::max(x.first, x.second) - nv + 1));
        if (used == oldNew) nw.resize(oldNew);
      }
      return res;
    }
    c.inside([&](int a, int b, int d) {
      int v[3] = {back[a], back[b], back[d]};
      if (mirrored) std::swap(v[1], v[2]);
      cap.tri.insert(cap.tri.end(), v, v + 3);
    });
    return DONE;
  }
  // Last resort for a rim that cannot be laid out flat: a fan from the middle of each loop.
  void fans(const std::vector<Rim> &r, Cap &cap) {
    std::unordered_map<int, std::vector<int>> next;
    for (auto &e : r) {
      std::vector<int> l;
      addEdge(e.a, e.b, l);
      l.push_back(e.b);
      for (size_t i = 0; i + 1 < l.size(); i++) if (merged(l[i]) != merged(l[i + 1])) next[merged(l[i])].push_back(merged(l[i + 1]));
    }
    for (auto &x : next)
      while (!x.second.empty()) {
        std::vector<int> l{x.first};
        for (int v = x.first;;) {
          auto n = next.find(v);
          if (n == next.end() || n->second.empty()) break;
          v = n->second.back();
          n->second.pop_back();
          l.push_back(v);
          if (v == x.first) break;
        }
        if (l.size() < 4 || l.back() != l[0]) { open = true; continue; }
        l.pop_back();
        if (l.size() == 3) { cap.tri.insert(cap.tri.end(), l.begin(), l.end()); continue; }
        D3 c{0, 0, 0};
        for (int v : l) c = c + pos(v);
        int m = make(c * (1.0 / l.size()));
        for (size_t i = 0; i < l.size(); i++) for (int v : {l[i], l[(i + 1) % l.size()], m}) cap.tri.push_back(v);
      }
  }
  bool close(int cls, const std::vector<Rim> &r, std::vector<Cap> &caps) {
    std::vector<std::vector<int>> at(q->node.size());
    for (int w = 0; w < (int)q->wall.size() && !q->line; w++) { at[q->wall[w].a].push_back(w); at[q->wall[w].b].push_back(w); }
    for (int pass = 0; pass < 24; pass++) {
      caps.clear();
      std::map<std::pair<int, int>, std::vector<Dir>> group;
      std::map<std::pair<int, int>, int> face;
      bool ok = true;
      for (auto &e : r) {
        if (e.wall < 0) { ok = false; break; }
        group[{e.wall, e.side}].push_back({e.a, e.b});
        face.emplace(std::make_pair(e.wall, e.side), e.face);
      }
      std::vector<std::pair<int, int>> bad;
      if (ok) for (auto &g : group) if (!closeWall(g.first.first, g.second, at)) bad.push_back(g.first);
      if (!bad.empty()) {
        if (B.closed) ok = false;
        else {  // an open mesh: only caps that need no other can still be made
          open = true;
          for (auto i = group.begin(); i != group.end();) {
            std::map<int, int> bal;
            for (auto &e : r) if (e.wall == i->first.first && e.side == i->first.second) { bal[e.a]--; bal[e.b]++; }
            bool whole = std::all_of(bal.begin(), bal.end(), [](auto &b) { return !b.second; });
            i = whole ? std::next(i) : group.erase(i);
          }
        }
      }
      if (!ok) break;
      Result res = DONE;
      for (auto &g : group) {
        Cap c;
        c.face = face[g.first];
        Result x = fill(g.first.first, g.first.second != 0, cls == 1, g.second, c);
        if (x > res) res = x;
        if (res == FAILED) break;
        if (x == DONE) caps.push_back(std::move(c));
      }
      if (res == DONE) return true;
      if (res == FAILED) break;
    }
    caps.assign(1, {});
    caps[0].face = r.empty() ? 0 : r[0].face;
    fans(r, caps[0]);
    return false;
  }

  // ---------------------------------------------------------------- the new mesh
  void tidy(std::vector<int> &v) const {
    std::vector<int> r;
    for (int x : v) { x = merged(x); if (r.empty() || r.back() != x) r.push_back(x); }
    while (r.size() > 1 && r.back() == r[0]) r.pop_back();
    v = std::move(r);
  }
  bool convex(const std::vector<int> &v) const {
    size_t n = v.size();
    D3 N{0, 0, 0}, o = pos(v[0]);
    for (size_t i = 1; i + 1 < n; i++) N = N + ::cross(pos(v[i]) - o, pos(v[i + 1]) - o);
    double l = dlen(N);
    if (!(l > 0)) return false;
    for (size_t i = 0; i < n; i++) {
      D3 a = pos(v[i]), b = pos(v[(i + 1) % n]), c = pos(v[(i + 2) % n]);
      if (dot(::cross(b - a, c - b), N) / l < -1e-6 * dlen(b - a) * dlen(c - b)) return false;
    }
    return true;
  }
  struct Loop { int face; std::vector<int> v; };
  // What is left of the split faces, in face order. Parts of one face are joined again where possible.
  std::vector<Loop> loops(int cls) {
    std::vector<int> ix;
    for (size_t i = 0; i < poly.size(); i++) if (poly[i].cls == cls) { refine(poly[i].v); ix.push_back((int)i); }
    std::stable_sort(ix.begin(), ix.end(), [&](int a, int b) { return poly[a].face < poly[b].face; });
    std::vector<Loop> out;
    for (size_t a = 0; a < ix.size();) {
      size_t b = a;
      int f = poly[ix[a]].face;
      std::vector<std::pair<int, int>> e;
      for (; b < ix.size() && poly[ix[b]].face == f; b++) {
        auto &v = poly[ix[b]].v;
        for (size_t k = 0; k < v.size(); k++) {
          std::pair<int, int> x{v[k], v[(k + 1) % v.size()]};
          auto o = std::find(e.begin(), e.end(), std::make_pair(x.second, x.first));
          if (o != e.end()) e.erase(o); else e.push_back(x);
        }
      }
      std::vector<int> l;
      if (b - a > 1 && !e.empty()) {
        size_t n = e.size();
        l.push_back(e[0].first);
        for (int v = e[0].second; l.size() <= n && v != l[0];) {
          l.push_back(v);
          int c = 0, nx = -1;
          for (auto &x : e) if (x.first == v) { nx = x.second; c++; }
          if (c != 1) { l.clear(); break; }
          v = nx;
        }
        if (l.size() != n) l.clear();
        // Start like the old face where that is all that is left of the split.
        if (!l.empty())
          for (int c = B.fbeg(f); c < B.fend(f); c++) {
            auto p = std::find(l.begin(), l.end(), B.fv[c]);
            if (p != l.end()) { std::rotate(l.begin(), p, l.end()); break; }
          }
        if (!l.empty()) tidy(l);
        bool whole = (int)l.size() == B.fend(f) - B.fbeg(f) && std::equal(l.begin(), l.end(), B.fv.p + B.fbeg(f));
        if (l.size() < 3 || !(whole || convex(l))) l.clear();
      }
      if (!l.empty()) out.push_back({f, std::move(l)});
      else for (size_t i = a; i < b; i++) { auto v = poly[ix[i]].v; tidy(v); if (v.size() > 2) out.push_back({f, std::move(v)}); }
      a = b;
    }
    return out;
  }
  struct Part { int cls; std::vector<Loop> loop; std::vector<Cap> cap; };

  // Put the parts together as the new lowest and only level. maps: also tell where everything came from.
  void build(std::vector<Part> &parts, bool maps) {
    int64_t total = nv + (int64_t)nw.size();
    if (total * (int64_t)parts.size() > INT32_MAX) throw std::runtime_error("the mesh would get too large");
    constexpr int BLK = 16384;
    int nb = (B.nf + BLK - 1) / BLK;
    struct Block { int64_t f = 0, c = 0; size_t loop = 0; };
    std::vector<std::vector<Block>> at(parts.size());
    int64_t nf = 0, nc = 0;
    std::vector<std::pair<int64_t, int64_t>> capAt;
    bool quads = true;
    for (size_t p = 0; p < parts.size(); p++) {
      auto &P = parts[p];
      std::vector<Block> n(nb);
      std::atomic<bool> q4{true};
      pfor(nb, 1, [&](int b) {
        int f0 = b * BLK, f1 = std::min(B.nf, f0 + BLK);
        Block &k = n[b];
        for (int f = f0; f < f1; f++) if (st[f] == P.cls) { k.f++; int c = B.fend(f) - B.fbeg(f); k.c += c; if (c != 4 && q4) q4 = false; }
        k.loop = std::lower_bound(P.loop.begin(), P.loop.end(), f0, [](const Loop &l, int f) { return l.face < f; }) - P.loop.begin();
        for (size_t i = k.loop; i < P.loop.size() && P.loop[i].face < f1; i++) { k.f++; k.c += P.loop[i].v.size(); if (P.loop[i].v.size() != 4 && q4) q4 = false; }
      });
      quads = quads && q4;
      for (auto &k : n) { int64_t f = k.f, c = k.c; k.f = nf; k.c = nc; nf += f; nc += c; }
      at[p] = std::move(n);
      capAt.push_back({nf, nc});
      for (auto &c : P.cap) { nf += c.quad.size() / 4 + c.tri.size() / 3; nc += c.quad.size() + c.tri.size(); quads = quads && c.tri.empty(); }
    }
    if (!nf) throw std::runtime_error("that would remove the whole mesh");
    if (nc > 0x7ffffff0) throw std::runtime_error("the mesh would get too large");
    auto t = std::make_unique<Session>();
    t->lv.push_back(std::make_shared<Level>());
    Level &X = *t->lv[0];
    X.quads = quads;
    X.nf = t->blF = (int)nf;
    X.nc = t->blC = (int)nc;
    X.fv.alloc(nc);
    if (!quads) { X.foff.alloc(nf + 1); X.foff[nf] = (int)nc; }
    bool tris = !B.tri.empty();
    Buf<uint16_t> og;  // polygroups of the old mesh
    if (s.grp) og = s.groupsAt(0);
    Buf<int> from(maps || tris || s.grp ? nf : 0);  // old face, or -2 - old face when the shape is new
    std::vector<std::pair<int, int>> fresh;  // corners at new vertices: corner, old face
    for (size_t p = 0; p < parts.size(); p++) {
      auto &P = parts[p];
      int add = (int)(total * (int64_t)p);
      pfor(nb, 1, [&](int b) {
        Block k = at[p][b];
        for (int f = b * BLK; f < std::min(B.nf, (b + 1) * BLK); f++) {
          if (st[f] == P.cls) {
            if (!quads) X.foff[k.f] = (int)k.c;
            if (!from.empty()) from[k.f] = f;
            for (int c = B.fbeg(f); c < B.fend(f); c++) X.fv[k.c++] = B.fv[c] + add;
            k.f++;
          } else if (st[f] >= SPLIT) {
            for (; k.loop < P.loop.size() && P.loop[k.loop].face <= f; k.loop++) {
              if (!quads) X.foff[k.f] = (int)k.c;
              if (!from.empty()) from[k.f] = -2 - f;
              for (int v : P.loop[k.loop].v) X.fv[k.c++] = v + add;
              k.f++;
            }
          }
        }
      });
      int64_t f = capAt[p].first, c = capAt[p].second;
      for (auto &C : P.cap)
        for (int n : {4, 3}) {
          auto &l = n == 4 ? C.quad : C.tri;
          for (size_t i = 0; i < l.size(); i += n, f++) {
            if (!quads) X.foff[f] = (int)c;
            if (!from.empty()) from[f] = -2 - C.face;
            for (int k = 0; k < n; k++) X.fv[c++] = merged(l[i + k]) + add;
          }
        }
    }
    std::vector<std::vector<int>> cs, vs, fs;
    s.recV.clear(); s.recC.clear(); s.recF.clear(); s.mixV.clear(); s.mixC.clear();
    if (maps) {
      s.recF.resize(nf);
      s.recC.assign(nc, -1);
      for (int64_t f = 0; f < nf; f++) {
        int o = from[f] >= 0 ? from[f] : -2 - from[f];
        s.recF[f] = B.origF[o];
        for (int c = X.fbeg((int)f); c < X.fend((int)f); c++) {
          if (from[f] >= 0) { s.recC[c] = B.origC[B.fbeg(o) + c - X.fbeg((int)f)]; continue; }
          int v = (int)(X.fv[c] % total);
          auto find = [&](int id) { for (int k = B.fbeg(o); k < B.fend(o); k++) if (B.fv[k] == id) return B.origC[k]; return -1; };
          if (v < nv) { s.recC[c] = find(v); continue; }
          Session::Mix m{c, {-1, -1, -1}, {0, 0, 0}};
          bool all = nw[v - nv].id[0] >= 0;
          for (int k = 0; k < 3 && nw[v - nv].id[k] >= 0; k++) { m.id[k] = find(nw[v - nv].id[k]); m.w[k] = nw[v - nv].w[k]; all = all && m.id[k] >= 0; }
          if (all) { s.recC[c] = m.id[0]; s.mixC.push_back(m); }
        }
      }
    }
    if (tris) {
      X.trio.assign(nf + 1, 0);
      for (int f = 0; f < nf; f++) {
        if (from[f] >= 0) {
          int d = X.fv[X.fbeg(f)] - (int)(X.fv[X.fbeg(f)] % total);
          for (int k = B.trio[from[f]] * 3; k < B.trio[from[f] + 1] * 3; k++) X.tri.push_back(B.tri[k] + d);
        } else for (int c = X.fbeg(f) + 1; c + 1 < X.fend(f); c++) for (int v : {X.fbeg(f), c, c + 1}) X.tri.push_back(X.fv[v]);
        X.trio[f + 1] = (int)X.tri.size() / 3;
      }
    }
    if (s.grp) {  // the second part of a slice gets groups of its own
      t->grp = std::make_shared<Groups>();
      t->grp->F.alloc(nf);
      int64_t second = parts.size() > 1 ? at[1][0].f : nf;
      int top = parts.size() > 1 ? Session::topGroup(og) : 0;
      pblocks(nf, 65536, [&](int64_t a, int64_t b) {
        for (int64_t f = a; f < b; f++) {
          int g = og[from[f] >= 0 ? from[f] : -2 - from[f]];
          t->grp->F[f] = (uint16_t)(f < second ? g : (g + top - 1) % 65535 + 1);
        }
      });
    }
    from.clear();
    int64_t all = total * (int64_t)parts.size();
    Buf<int> m = X.renumber((int)all);
    for (int &v : X.tri) v = m[v];
    std::atomic<int> top{-1};
    pblocks(nc, 1 << 18, [&](int64_t a, int64_t b) {
      int k = -1;
      for (int64_t c = a; c < b; c++) k = std::max(k, X.fv[c]);
      int o = top.load();
      while (k > o && !top.compare_exchange_weak(o, k)) {}
    });
    X.nv = t->blV = top + 1;
    Buf<int> src(X.nv);
    pblocks(all, 1 << 18, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) if (m[v] < X.nv) src[m[v]] = (int)(v % total); });
    m.clear();
    if (maps) {
      s.recV.resize(X.nv);
      for (int v = 0; v < X.nv; v++) {
        int o = src[v];
        if (o < nv) { s.recV[v] = B.origV[o]; continue; }
        const New &n = nw[o - nv];
        s.recV[v] = n.id[0] < 0 ? -1 : B.origV[n.id[0]];
        if (n.id[0] < 0) continue;
        Session::Mix k{v, {-1, -1, -1}, {n.w[0], n.w[1], n.w[2]}};
        for (int i = 0; i < 3; i++) if (n.id[i] >= 0) k.id[i] = B.origV[n.id[i]];
        s.mixV.push_back(k);
      }
    }
    for (auto i : {std::make_pair(&X.origF, X.nf), std::make_pair(&X.origV, X.nv), std::make_pair(&X.origC, X.nc)}) {
      i.first->alloc(i.second);
      int *d = i.first->p;
      pblocks(i.second, 1 << 18, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) d[v] = (int)v; });
    }
    X.P.alloc(X.nv);
    X.D.alloc(X.nv);
    X.M.alloc(X.nv);
    s.clock++;  // what the cut adds is what was sculpted last
    auto mix = [&](int o, auto &&old, auto zero) {  // value at source vertex o
      if (o < nv) return old(o);
      const New &n = nw[o - nv];
      auto r = zero;
      for (int i = 0; i < 3 && n.id[i] >= 0; i++) r += old(n.id[i]) * n.w[i];
      return r;
    };
    pblocks(X.nv, 65536, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) {
        X.P[v] = src[v] < nv ? B.P[src[v]] : flt(nw[src[v] - nv].p);
        X.M[v] = mix(src[v], [&](int o) { return B.M[o]; }, 0.0f);
      }
    });
    finishBase(*t);
    {
      Buf<uint32_t> h(X.nv);
      pblocks(X.nv, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) h[v] = src[v] < nv ? s.nl() == 1 ? B.histAt(src[v]) : 0u : (uint32_t)s.clock << 8; });
      X.setHist(h);
    }
    X.measureEdge();
    X.allNormals();
    std::fill(X.dirtyD.begin(), X.dirtyD.end(), 1);
    t->ls = s.ls;
    for (size_t y = 0; y < s.ls.layers.size(); y++) {
      const LayerData &od = *s.ls.layers[y].data;
      auto nd = std::make_shared<LayerData>();
      if (od.has(0)) {
        auto &dst = nd->at(0, X.ch.size());
        pfor((int)X.ch.size(), 1, [&](int c) {
          Chunk &k = X.ch[c];
          Buf<V3> out;
          int oc = -1;
          auto old = [&](int o) {
            if (oc < 0 || o < B.ch[oc].v0 || o >= B.ch[oc].v1) oc = B.chunkOf(o);
            return oc < (int)od.lv[0].size() && !od.lv[0][oc].empty() ? od.lv[0][oc][o - B.ch[oc].v0] : V3{0, 0, 0};
          };
          for (int v = k.v0; v < k.v1; v++) {
            V3 d = mix(src[v], old, V3{0, 0, 0});
            if (d.x == 0 && d.y == 0 && d.z == 0) continue;
            if (out.empty()) out.zalloc(k.v1 - k.v0);
            out[v - k.v0] = d;
          }
          dst[c] = std::move(out);
        });
      }
      t->ls.layers[y].data = nd;
    }
    t->encodeDirty(0);
    if (s.mt) {
      t->mt = std::make_shared<MorphTarget>();
      t->mt->P.alloc(X.nv);
      pblocks(X.nv, 65536, [&](int64_t a, int64_t b) {
        for (int64_t v = a; v < b; v++)
          t->mt->P[v] = src[v] >= nv && nw[src[v] - nv].id[0] < 0 ? X.P[v] : mix(src[v], [&](int o) { return s.mt->P[o]; }, V3{0, 0, 0});
      });
    }
    t->id = s.nextStack++;
    Undo u;
    u.kind = Undo::STACK;
    u.stack = std::make_shared<Stack>(std::move(static_cast<Stack &>(*t)));
    std::swap(static_cast<Stack &>(s), *u.stack);
    s.push(std::move(u));
    s.version++;
  }
};

static void checkCut(Session &s) {
  if (s.active) throw std::runtime_error("finish the stroke first");
  if (s.nl() > 1) throw std::runtime_error("cutting needs a mesh without subdivision levels: press Keep Highest Level Only first");
}
// mode 0: keep what is inside the outline, 1: remove it, 2: keep both as separate closed parts.
// Returns 0 when the outline cuts nothing off, 1 when done, 2 when part of the cut stayed open.
static int cut(Session &s, Shape &q, int mode, bool sym, bool maps) {
  checkCut(s);
  if (s.hide) throw std::runtime_error("show everything before cutting: hidden parts would be cut too");
  Level &B = s.L();
  Cutter c(s);
  V3 lo = B.ch[0].lo, hi = B.ch[0].hi;
  for (auto &k : B.ch) {
    lo = {std::min(lo.x, k.lo.x), std::min(lo.y, k.lo.y), std::min(lo.z, k.lo.z)};
    hi = {std::max(hi.x, k.hi.x), std::max(hi.y, k.hi.y), std::max(hi.z, k.hi.z)};
  }
  double size = std::max({(double)len(hi - lo), (double)len(hi), (double)len(lo)});
  c.q = &q;
  c.eps = q.snap = std::max(1e-4 * B.edgeLen, 2e-7 * size);
  c.sym = sym;
  c.FOLD = (int)q.wall.size();
  if (sym) {  // the half the outline is over
    double x = (q.x0 + q.x1) / 2, y = (q.y0 + q.y1) / 2;
    if (q.line) { auto &w = q.wall[0]; x = w.p.x + w.dir.x * w.length / 2; y = w.p.y + w.dir.y * w.length / 2; }
    V3 o, d;
    if (s.rayAt((float)x, (float)y, o, d)) {
      Hit h = s.raycast(o, d);
      V3 p = h.ok ? h.p : o + d * dot((lo + hi) * 0.5f - o, d);
      if (p.x < -1e-5 * size) c.side = -1;
    }
  }
  c.sort();
  c.splitFaces();
  int64_t n[3] = {0, 0, 0};
  for (int f = 0; f < B.nf; f++) if (c.st[f] < Cutter::SPLIT) n[c.st[f]]++;
  for (auto &p : c.poly) n[p.cls]++;
  if (mode < 2 && !n[1 - mode]) throw std::runtime_error("that would remove the whole mesh");
  if (mode < 2 ? !n[mode] : !n[0] || !n[1]) return 0;
  c.touch();
  std::vector<Cutter::Part> parts;
  if (mode != 1) parts.push_back({1, {}, {}});
  if (mode != 0) parts.push_back({0, {}, {}});
  std::vector<std::vector<Cutter::Rim>> rims;
  for (auto &p : parts) rims.push_back(c.rim(p.cls));
  for (size_t before = SIZE_MAX, now = 0; before != now;) {  // both parts of a slice share their rim
    before = now;
    c.open = false;
    for (size_t i = 0; i < parts.size(); i++) c.close(parts[i].cls, rims[i], parts[i].cap);
    now = 1 + c.split.size() + c.same.size();
    if (parts.size() == 1) break;
  }
  for (auto &p : parts)
    for (auto &k : p.cap) {  // points that were merged leave triangles without area
      size_t n = 0;
      for (size_t i = 0; i < k.tri.size(); i += 3) {
        int v[3] = {c.merged(k.tri[i]), c.merged(k.tri[i + 1]), c.merged(k.tri[i + 2])};
        if (v[0] != v[1] && v[1] != v[2] && v[2] != v[0]) for (int x : v) k.tri[n++] = x;
      }
      k.tri.resize(n);
    }
  for (auto &p : parts) p.loop = c.loops(p.cls);  // last, as closing can add points to the rim
  c.build(parts, maps);
  return c.open ? 2 : 1;
}
static bool deleteHidden(Session &s, bool maps) {
  checkCut(s);
  const HideView *H = s.hidden();
  if (!H) return false;
  Cutter c(s);
  c.st.alloc(s.L().nf);
  pblocks(s.L().nf, 65536, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b; f++) c.st[f] = !H->F[f]; });
  std::vector<Cutter::Part> parts(1);
  parts[0].cls = 1;
  c.build(parts, maps);
  return true;
}
