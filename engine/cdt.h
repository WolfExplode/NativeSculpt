// NativeSculpt - GPL-3.0-or-later
// Constrained Delaunay triangulation in the plane. Coordinates are integers up to 2^26, which makes
// the orientation test exact; the circle test only affects how good the triangles look.
#pragma once
#include "common.h"

struct Cdt {
  struct Tri {
    int v[3];  // counter-clockwise
    int n[3];  // neighbour across the edge opposite v[k]
    int s[3];  // segment on that edge, or -1
  };
  struct Seg {
    int a, b;    // left of a -> b the winding is higher by w
    int w, hole; // hole: the edge also borders a region that is filled already
    int user;
  };
  struct Clash {
    int seg, other;  // other: crossed segment, or -1 when the segment runs through `point`
    int point;
  };
  std::vector<int64_t> X, Y;
  std::vector<Tri> t;
  std::vector<int> at;  // one triangle of each point
  std::vector<Seg> seg;
  std::vector<Clash> clash;
  int last = 0;

  Cdt() {
    int64_t B = (int64_t)1 << 28;
    X = {-B, B, 0};
    Y = {-B, -B, B};
    t.push_back({{0, 1, 2}, {-1, -1, -1}, {-1, -1, -1}});
    at = {0, 0, 0};
  }
  int64_t orient(int a, int b, int c) const { return (X[b] - X[a]) * (Y[c] - Y[a]) - (Y[b] - Y[a]) * (X[c] - X[a]); }
  bool inCircle(int a, int b, int c, int d) const {
    double ax = (double)(X[a] - X[d]), ay = (double)(Y[a] - Y[d]), bx = (double)(X[b] - X[d]), by = (double)(Y[b] - Y[d]);
    double cx = (double)(X[c] - X[d]), cy = (double)(Y[c] - Y[d]);
    double A = ax * ax + ay * ay, B = bx * bx + by * by, C = cx * cx + cy * cy;
    double p = A * (bx * cy - by * cx), q = B * (cx * ay - cy * ax), r = C * (ax * by - ay * bx);
    return p + q + r > 1e-11 * (std::fabs(p) + std::fabs(q) + std::fabs(r));
  }
  void link(int a, int b, int was) {
    if (a >= 0) for (int k = 0; k < 3; k++) if (t[a].n[k] == was) { t[a].n[k] = b; return; }
  }
  // Swap the edge opposite corner k of triangle i for the other diagonal.
  void flip(int i, int k) {
    int j = t[i].n[k];
    Tri a = t[i], b = t[j];
    int m = b.n[0] == i ? 0 : b.n[1] == i ? 1 : 2;
    int k1 = (k + 1) % 3, k2 = (k + 2) % 3, m1 = (m + 1) % 3, m2 = (m + 2) % 3;
    int p = a.v[k], u = a.v[k1], w = a.v[k2], d = b.v[m];
    t[i] = {{p, u, d}, {b.n[m1], j, a.n[k2]}, {b.s[m1], -1, a.s[k2]}};
    t[j] = {{p, d, w}, {b.n[m2], a.n[k1], i}, {b.s[m2], a.s[k1], -1}};
    link(b.n[m1], i, j);
    link(a.n[k1], j, i);
    at[p] = i; at[u] = i; at[d] = i; at[w] = j;
  }
  // Adds a point, or returns the one that is there already.
  int insert(int64_t x, int64_t y) {
    int p = (int)X.size();
    X.push_back(x);
    Y.push_back(y);
    int i = last;
    size_t steps = 0;
    for (bool go = true; go;) {
      if (++steps > t.size() + 64) {  // going in circles: look at all of them
        for (i = 0; i < (int)t.size(); i++) if (orient(t[i].v[0], t[i].v[1], p) >= 0 && orient(t[i].v[1], t[i].v[2], p) >= 0 && orient(t[i].v[2], t[i].v[0], p) >= 0) break;
        if (i == (int)t.size() || steps > t.size() + 66) throw std::runtime_error("the cut could not be filled");
      }
      go = false;
      int zeros = 0;
      for (int k = 0; k < 3; k++) {
        int64_t o = orient(t[i].v[(k + 1) % 3], t[i].v[(k + 2) % 3], p);
        if (o < 0) { i = t[i].n[k]; go = true; break; }
        if (!o) zeros++;
      }
      if (go || zeros < 2) continue;
      for (int k = 0; k < 3; k++)
        if (X[t[i].v[k]] == x && Y[t[i].v[k]] == y) { X.pop_back(); Y.pop_back(); last = i; return t[i].v[k]; }
    }
    Tri o = t[i];
    int j = (int)t.size(), l = j + 1;
    t[i] = {{o.v[0], o.v[1], p}, {j, l, o.n[2]}, {-1, -1, -1}};
    t.push_back({{o.v[1], o.v[2], p}, {l, i, o.n[0]}, {-1, -1, -1}});
    t.push_back({{o.v[2], o.v[0], p}, {i, j, o.n[1]}, {-1, -1, -1}});
    link(o.n[0], j, i);
    link(o.n[1], l, i);
    at.push_back(i);
    at[o.v[0]] = at[o.v[1]] = i;
    at[o.v[2]] = j;
    std::vector<int> st{i, j, l};
    while (!st.empty()) {
      int c = st.back();
      st.pop_back();
      int k = t[c].v[0] == p ? 0 : t[c].v[1] == p ? 1 : 2, u = t[c].n[k];
      if (u < 0) continue;
      int m = t[u].n[0] == c ? 0 : t[u].n[1] == c ? 1 : 2;
      int a = t[c].v[(k + 1) % 3], b = t[c].v[(k + 2) % 3];
      // A point on an edge leaves a flat triangle there, which has to go.
      if (orient(a, b, p) && !inCircle(a, b, p, t[u].v[m])) continue;
      // Rounding can ask for a swap that would turn a triangle over.
      if (orient(p, a, t[u].v[m]) <= 0 || orient(p, t[u].v[m], b) <= 0) continue;
      flip(c, k);
      st.push_back(c);
      st.push_back(u);
    }
    last = at[p];
    return p;
  }
  // Triangle with the edge a -> b, and the corner opposite to it. {-1, 0} if there is none.
  std::pair<int, int> edge(int a, int b) const {
    int i = at[a], first = i;
    do {
      int k = t[i].v[0] == a ? 0 : t[i].v[1] == a ? 1 : 2;
      if (t[i].v[(k + 1) % 3] == b) return {i, (k + 2) % 3};
      i = t[i].n[(k + 1) % 3];  // the next one around a
    } while (i >= 0 && i != first);
    // The outermost corners have no full circle of triangles: look the other way around as well.
    for (i = i < 0 ? first : -1; i >= 0;) {
      int k = t[i].v[0] == a ? 0 : t[i].v[1] == a ? 1 : 2;
      if (t[i].v[(k + 1) % 3] == b) return {i, (k + 2) % 3};
      i = t[i].n[(k + 2) % 3];
    }
    return {-1, 0};
  }
  void mark(int i, int k, int a, int b, const Seg &q) {
    int u = t[i].n[k], id = t[i].s[k];
    if (id < 0) {
      id = (int)seg.size();
      seg.push_back({a, b, 0, 0, q.user});
      t[i].s[k] = id;
      for (int m = 0; m < 3; m++) if (t[u].n[m] == i) t[u].s[m] = id;
    }
    seg[id].w += seg[id].a == a ? q.w : -q.w;
    seg[id].hole ^= q.hole;
  }
  // Force the edge a -> b. What makes that impossible goes to `clash`.
  void constrain(int a, int b, const Seg &q, int index) {
    while (a != b) {
      auto [e, ek] = edge(a, b);
      if (e >= 0) { mark(e, ek, a, b, q); return; }
      // The triangle at a that the segment starts into.
      int i = at[a], first = i, k = 0, p = -1, r = -1;
      do {
        k = t[i].v[0] == a ? 0 : t[i].v[1] == a ? 1 : 2;
        p = t[i].v[(k + 1) % 3];
        r = t[i].v[(k + 2) % 3];
        int64_t op = orient(a, b, p), oq = orient(a, b, r);
        if (!op && (X[p] - X[a]) * (X[b] - X[a]) + (Y[p] - Y[a]) * (Y[b] - Y[a]) > 0) { r = -1; break; }
        if (op < 0 && oq > 0) break;
        i = t[i].n[(k + 1) % 3];
        p = -1;
      } while (i >= 0 && i != first);
      if (p < 0) { clash.push_back({index, -1, -1}); return; }
      if (r < 0) {  // runs through p
        clash.push_back({index, -1, p});
        auto [e2, k2] = edge(a, p);
        if (e2 >= 0) mark(e2, k2, a, p, q);
        a = p;
        continue;
      }
      std::vector<std::pair<int, int>> cross;
      int end = -1;
      bool bad = false;
      for (;;) {
        if (t[i].s[k] >= 0) { clash.push_back({index, seg[t[i].s[k]].user, -1}); bad = true; }
        cross.push_back({p, r});
        int u = t[i].n[k], m = t[u].n[0] == i ? 0 : t[u].n[1] == i ? 1 : 2, d = t[u].v[m];
        if (d == b) { end = b; break; }
        int64_t o = orient(a, b, d);
        if (!o) { end = d; clash.push_back({index, -1, d}); break; }
        // Leave through the edge that still has one end on either side.
        if (o > 0) { r = d; } else { p = d; }
        for (k = 0; k < 3; k++) if (t[u].v[k] != p && t[u].v[k] != r) break;
        i = u;
      }
      if (bad) { a = end; continue; }
      size_t head = 0, idle = 0;
      std::vector<std::pair<int, int>> made;
      while (head < cross.size()) {
        auto [x, y] = cross[head++];
        auto [c, ck] = edge(x, y);
        if (c < 0) { clash.push_back({index, -1, -1}); return; }
        int u = t[c].n[ck], m = t[u].n[0] == c ? 0 : t[u].n[1] == c ? 1 : 2, g = t[c].v[ck], d = t[u].v[m];
        int64_t ox = orient(g, d, x), oy = orient(g, d, y);
        if (!((ox < 0 && oy > 0) || (ox > 0 && oy < 0))) {
          cross.push_back({x, y});
          if (++idle > cross.size() - head + 1) { clash.push_back({index, -1, -1}); return; }
          continue;
        }
        idle = 0;
        flip(c, ck);
        int64_t og = orient(a, end, g), od = orient(a, end, d);
        if (g != a && g != end && d != a && d != end && ((og < 0 && od > 0) || (og > 0 && od < 0))) {
          if (og > 0) std::swap(g, d);
          cross.push_back({g, d});
        } else made.push_back({g, d});
      }
      auto [f, fk] = edge(a, end);
      if (f < 0) { clash.push_back({index, -1, -1}); return; }
      mark(f, fk, a, end, q);
      for (int pass = 0, again = 1; again && pass < 8; pass++) {
        again = 0;
        for (auto &g : made) {
          auto [c, ck] = edge(g.first, g.second);
          if (c < 0 || t[c].s[ck] >= 0) continue;
          int u = t[c].n[ck];
          if (u < 0) continue;
          int m = t[u].n[0] == c ? 0 : t[u].n[1] == c ? 1 : 2, x = t[c].v[ck], d = t[u].v[m];
          int64_t o1 = orient(x, d, g.first), o2 = orient(x, d, g.second);
          if (!((o1 < 0 && o2 > 0) || (o1 > 0 && o2 < 0)) || !inCircle(t[c].v[0], t[c].v[1], t[c].v[2], d)) continue;
          flip(c, ck);
          g = {x, d};
          again = 1;
        }
      }
      a = end;
    }
  }
  // Calls f(a, b, c) for every triangle inside the segments and outside the filled region, clockwise
  // where the segments go around it the wrong way.
  template <class F> void inside(F &&f) const {
    std::vector<int> w(t.size(), INT32_MAX), st{at[0]};
    std::vector<uint8_t> hole(t.size(), 0);
    w[at[0]] = 0;
    while (!st.empty()) {
      int i = st.back();
      st.pop_back();
      if (w[i] > 0 && !hole[i]) f(t[i].v[0], t[i].v[1], t[i].v[2]);
      if (w[i] < 0 && !hole[i]) f(t[i].v[0], t[i].v[2], t[i].v[1]);
      for (int k = 0; k < 3; k++) {
        int u = t[i].n[k];
        if (u < 0 || w[u] != INT32_MAX) continue;
        w[u] = w[i];
        hole[u] = hole[i];
        if (t[i].s[k] >= 0) {
          const Seg &q = seg[t[i].s[k]];
          w[u] -= q.a == t[i].v[(k + 1) % 3] ? q.w : -q.w;
          hole[u] ^= (uint8_t)q.hole;
        }
        st.push_back(u);
      }
    }
  }
};
