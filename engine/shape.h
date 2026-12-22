// NativeSculpt - GPL-3.0-or-later
// A line, rectangle or lasso drawn on the screen, as a region of space seen through the view.
#pragma once
#include <stdexcept>
#include "common.h"

struct D3 {
  double x, y, z;
};
inline D3 operator+(D3 a, D3 b) { return {a.x + b.x, a.y + b.y, a.z + b.z}; }
inline D3 operator-(D3 a, D3 b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }
inline D3 operator*(D3 a, double s) { return {a.x * s, a.y * s, a.z * s}; }
inline double dot(D3 a, D3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
inline D3 cross(D3 a, D3 b) { return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x}; }
inline double dlen(D3 a) { return std::sqrt(dot(a, a)); }
inline D3 dbl(V3 a) { return {a.x, a.y, a.z}; }
inline V3 flt(D3 a) { return {(float)a.x, (float)a.y, (float)a.z}; }

struct P2 {
  double x, y;
};
inline double cross2(P2 a, P2 b, P2 c) { return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x); }

struct Shape {
  // Plane through the eye and one side of the outline. Positive distances are inside.
  struct Wall {
    D3 n;
    double d;
    int a, b;  // nodes at its ends, -1 for the endless line
    P2 p, dir;
    double length;
  };
  bool line = false;
  std::vector<P2> node;
  std::vector<Wall> wall;
  double R[3][4];  // object space to pixel x*w, pixel y*w, w
  double x0 = 0, y0 = 0, x1 = 0, y1 = 0, wmin = 0;
  // Coarse picture of the outline: 0 outside, 1 inside, 2 close to the outline.
  int gw = 0, gh = 0;
  double inv = 1;
  std::vector<uint8_t> cell;
  std::vector<int> sum;  // summed area table of the cells close to the outline

  struct Px {
    double X, Y, w;
  };
  Px project(D3 p) const {
    auto r = [&](int i) { return R[i][0] * p.x + R[i][1] * p.y + R[i][2] * p.z + R[i][3]; };
    return {r(0), r(1), r(2)};
  }
  double dist(int i, D3 p) const { return dot(wall[i].n, p) + wall[i].d; }

  // m: row major object to clip. Points in pixels, y up. Two points make a line; inside is left of it.
  Shape(const float *m, double W, double H, const float *pts, int n) {
    for (int c = 0; c < 4; c++) {
      R[0][c] = 0.5 * W * ((double)m[c] + m[12 + c]);
      R[1][c] = 0.5 * H * ((double)m[4 + c] + m[12 + c]);
      R[2][c] = m[12 + c];
    }
    wmin = 1e-9 * (std::fabs(R[2][0]) + std::fabs(R[2][1]) + std::fabs(R[2][2]) + std::fabs(R[2][3]));
    std::vector<P2> q;
    for (int i = 0; i < n; i++) {
      if (!std::isfinite(pts[2 * i]) || !std::isfinite(pts[2 * i + 1])) throw std::runtime_error("bad outline");
      q.push_back({pts[2 * i], pts[2 * i + 1]});
    }
    if (n == 2) {
      line = true;
      if (std::hypot(q[1].x - q[0].x, q[1].y - q[0].y) < 1) throw std::runtime_error("the line is too short");
      addWall(q[0], q[1], -1, -1);
      return;
    }
    outline(q);
    raster();
  }

  bool insideExact(double x, double y) const {
    bool in = false;
    for (auto &w : wall) {
      P2 a = node[w.a], b = node[w.b];
      if ((a.y > y) != (b.y > y) && x < a.x + (y - a.y) / (b.y - a.y) * (b.x - a.x)) in = !in;
    }
    return in;
  }
  bool inside(D3 p) const {
    if (line) return dist(0, p) > 0;
    Px q = project(p);
    if (q.w <= wmin) return false;
    double x = q.X / q.w, y = q.Y / q.w;
    if (!(x > x0 && x < x1 && y > y0 && y < y1)) return false;
    int c = cell[(size_t)((y - y0) * inv) * gw + (size_t)((x - x0) * inv)];
    return c == 2 ? insideExact(x, y) : c == 1;
  }
  // Can the hull of these points meet the outline? 0: no, 1: maybe, -1: cannot tell, it is beside the eye.
  int touches(const D3 *p, int n) const {
    if (line) {
      double lo = 1e300, hi = -1e300;
      for (int i = 0; i < n; i++) { double d = dist(0, p[i]); lo = std::min(lo, d); hi = std::max(hi, d); }
      return lo <= snap && hi >= -snap;
    }
    double ax = 1e300, ay = 1e300, bx = -1e300, by = -1e300;
    int behind = 0, out[4] = {0, 0, 0, 0};
    for (int i = 0; i < n; i++) {
      Px q = project(p[i]);
      out[0] += q.X < x0 * q.w; out[1] += q.X > x1 * q.w; out[2] += q.Y < y0 * q.w; out[3] += q.Y > y1 * q.w;
      if (q.w <= wmin) { behind++; continue; }
      double x = q.X / q.w, y = q.Y / q.w;
      ax = std::min(ax, x); bx = std::max(bx, x); ay = std::min(ay, y); by = std::max(by, y);
    }
    if (behind == n) return 0;
    for (int o : out) if (o == n) return 0;
    if (behind) return -1;
    if (bx <= x0 || ax >= x1 || by <= y0 || ay >= y1) return 0;
    int i0 = std::clamp((int)((ax - x0) * inv), 0, gw - 1), i1 = std::clamp((int)((bx - x0) * inv), 0, gw - 1) + 1;
    int j0 = std::clamp((int)((ay - y0) * inv), 0, gh - 1), j1 = std::clamp((int)((by - y0) * inv), 0, gh - 1) + 1;
    auto s = [&](int j, int i) { return sum[(size_t)j * (gw + 1) + i]; };
    return s(j1, i1) - s(j0, i1) - s(j1, i0) + s(j0, i0) > 0;
  }
  double snap = 0;  // points closer than this to a wall count as on it

private:
  void addWall(P2 a, P2 b, int na, int nb) {
    double l[3] = {a.y - b.y, b.x - a.x, a.x * b.y - a.y * b.x}, c[4];
    for (int k = 0; k < 4; k++) c[k] = l[0] * R[0][k] + l[1] * R[1][k] + l[2] * R[2][k];
    double s = std::sqrt(c[0] * c[0] + c[1] * c[1] + c[2] * c[2]);
    if (!(s > 0)) throw std::runtime_error("bad view");
    double L = std::hypot(b.x - a.x, b.y - a.y);
    wall.push_back({{c[0] / s, c[1] / s, c[2] / s}, c[3] / s, na, nb, a, {(b.x - a.x) / L, (b.y - a.y) / L}, L});
  }
  static void simplify(const std::vector<P2> &q, int a, int b, std::vector<uint8_t> &keep) {
    double best = 0.5;
    int at = -1;
    double L = std::hypot(q[b].x - q[a].x, q[b].y - q[a].y);
    for (int i = a + 1; i < b; i++) {
      double d = L > 1e-9 ? std::fabs(cross2(q[a], q[b], q[i])) / L : std::hypot(q[i].x - q[a].x, q[i].y - q[a].y);
      if (d > best) { best = d; at = i; }
    }
    if (at < 0) return;
    keep[at] = 1;
    simplify(q, a, at, keep);
    simplify(q, at, b, keep);
  }
  // Outer and inner borders of everything the path goes around, also where it crosses itself.
  void outline(std::vector<P2> q) {
    const char *small = "the outline is too small";
    if (q.size() > 4) {
      q.push_back(q[0]);
      std::vector<uint8_t> keep(q.size(), 0);
      int far = 0;
      for (int i = 1; i < (int)q.size(); i++)
        if (std::hypot(q[i].x - q[0].x, q[i].y - q[0].y) > std::hypot(q[far].x - q[0].x, q[far].y - q[0].y)) far = i;
      keep[0] = keep[far] = 1;
      simplify(q, 0, far, keep);
      simplify(q, far, (int)q.size() - 1, keep);
      std::vector<P2> r;
      for (int i = 0; i + 1 < (int)q.size(); i++)
        // Whole pixels make paths touch themselves exactly; move the points a little apart.
        if (keep[i]) r.push_back({q[i].x + 0.003 * std::sin(i * 12.9898 + 1), q[i].y + 0.003 * std::sin(i * 78.233 + 2)});
      q = std::move(r);
    }
    int n = (int)q.size();
    if (n < 3) throw std::runtime_error(small);
    node = q;
    std::vector<std::vector<std::pair<double, int>>> cut(n);
    for (int i = 0; i < n; i++) {
      cut[i].push_back({0, i});
      for (int j = i + 1; j < n; j++) {
        if (j == i + 1 || (i == 0 && j == n - 1)) continue;
        P2 a = q[i], b = q[(i + 1) % n], c = q[j], d = q[(j + 1) % n];
        double s0 = cross2(c, d, a), s1 = cross2(c, d, b), t0 = cross2(a, b, c), t1 = cross2(a, b, d);
        if ((s0 > 0) == (s1 > 0) || (t0 > 0) == (t1 > 0)) continue;
        double s = s0 / (s0 - s1), t = t0 / (t0 - t1);
        cut[i].push_back({s, (int)node.size()});
        cut[j].push_back({t, (int)node.size()});
        node.push_back({a.x + (b.x - a.x) * s, a.y + (b.y - a.y) * s});
      }
    }
    auto winding = [&](double x, double y) {
      int k = 0;
      for (int i = 0; i < n; i++) {
        P2 a = q[i], b = q[(i + 1) % n];
        if ((a.y > y) == (b.y > y)) continue;
        if (x < a.x + (y - a.y) / (b.y - a.y) * (b.x - a.x)) k += b.y > a.y ? 1 : -1;
      }
      return k != 0;
    };
    double area = 0;
    std::vector<std::pair<int, int>> seg;
    for (int i = 0; i < n; i++) {
      std::sort(cut[i].begin(), cut[i].end());
      cut[i].push_back({1, (i + 1) % n});
      for (size_t k = 0; k + 1 < cut[i].size(); k++) {
        int a = cut[i][k].second, b = cut[i][k + 1].second;
        P2 p = node[a], r = node[b];
        double L = std::hypot(r.x - p.x, r.y - p.y);
        if (!(L > 0)) continue;
        double mx = (p.x + r.x) / 2, my = (p.y + r.y) / 2, ox = -(r.y - p.y) / L * 1e-5, oy = (r.x - p.x) / L * 1e-5;
        bool left = winding(mx + ox, my + oy), right = winding(mx - ox, my - oy);
        if (left == right) continue;
        if (!left) { std::swap(a, b); std::swap(p, r); }
        seg.push_back({a, b});
        area += (p.x * r.y - p.y * r.x) / 2;
      }
    }
    if (area < 4) throw std::runtime_error(small);
    // Where parts of the region only touch in a point, move them apart: solids cannot share an edge.
    std::vector<std::vector<int>> in(node.size()), out(node.size());
    for (int i = 0; i < (int)seg.size(); i++) { out[seg[i].first].push_back(i); in[seg[i].second].push_back(i); }
    for (int v = 0, k = (int)node.size(); v < k; v++) {
      if (in[v].size() < 2) continue;
      P2 c = node[v];
      auto dir = [&](int to) { P2 d{node[to].x - c.x, node[to].y - c.y}; double L = std::hypot(d.x, d.y); return P2{d.x / L, d.y / L}; };
      std::vector<P2> corner;
      std::vector<std::pair<int, int>> turn;
      for (int i : in[v]) {
        P2 a = dir(seg[i].first);
        double best = 10;
        int at = -1;
        P2 to{0, 0};
        for (int o : out[v]) {  // the inside lies between leaving along b and turning left to a
          if (std::any_of(turn.begin(), turn.end(), [&](auto &t) { return t.second == o; })) continue;
          P2 b = dir(seg[o].second);
          double w = std::atan2(b.x * a.y - b.y * a.x, b.x * a.x + b.y * a.y);
          if (w <= 0) w += 6.283185307179586;
          if (w < best) { best = w; at = o; double m = std::atan2(b.y, b.x) + w / 2; to = {std::cos(m), std::sin(m)}; }
        }
        if (at < 0) throw std::runtime_error("the outline is too tangled");
        corner.push_back({c.x + 0.25 * to.x, c.y + 0.25 * to.y});
        turn.push_back({i, at});
      }
      for (size_t i = 0; i < turn.size(); i++) {
        seg[turn[i].first].second = seg[turn[i].second].first = (int)node.size();
        node.push_back(corner[i]);
      }
    }
    for (auto &g : seg) addWall(node[g.first], node[g.second], g.first, g.second);
  }
  void raster() {
    x0 = y0 = 1e300; x1 = y1 = -1e300;
    for (auto &w : wall) {
      P2 p = node[w.a];
      x0 = std::min(x0, p.x); x1 = std::max(x1, p.x); y0 = std::min(y0, p.y); y1 = std::max(y1, p.y);
    }
    double size = std::max(x1 - x0, y1 - y0) / 1000, pad = 2 * size;
    x0 -= pad; y0 -= pad; x1 += pad; y1 += pad;
    inv = 1 / size;
    gw = (int)((x1 - x0) * inv) + 1;
    gh = (int)((y1 - y0) * inv) + 1;
    cell.assign((size_t)gw * gh, 0);
    for (auto &w : wall) {
      int k = (int)(w.length * inv * 2) + 1;
      for (int i = 0; i <= k; i++) {
        double t = w.length * i / k;
        int cx = (int)((w.p.x + w.dir.x * t - x0) * inv), cy = (int)((w.p.y + w.dir.y * t - y0) * inv);
        for (int y = std::max(0, cy - 1); y <= std::min(gh - 1, cy + 1); y++)
          for (int x = std::max(0, cx - 1); x <= std::min(gw - 1, cx + 1); x++) cell[(size_t)y * gw + x] = 2;
      }
    }
    pfor(gh, 8, [&](int y) {
      int last = -1;  // between two cells of the outline all cells are alike
      for (int x = 0; x < gw; x++) {
        uint8_t &c = cell[(size_t)y * gw + x];
        if (c == 2) { last = -1; continue; }
        if (last < 0) last = insideExact(x0 + (x + 0.5) * size, y0 + (y + 0.5) * size);
        c = (uint8_t)last;
      }
    });
    sum.assign((size_t)(gw + 1) * (gh + 1), 0);
    for (int y = 0; y < gh; y++)
      for (int x = 0, r = 0; x < gw; x++) {
        r += cell[(size_t)y * gw + x] == 2;
        sum[(size_t)(y + 1) * (gw + 1) + x + 1] = sum[(size_t)y * (gw + 1) + x + 1] + r;
      }
  }
};
