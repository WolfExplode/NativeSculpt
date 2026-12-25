// NativeSculpt - GPL-3.0-or-later
// What a round brush sweeps over on the screen, as a volume that goes all the way through along the view.
#pragma once

struct Swath {
  struct Seg { float ax, ay, ar, bx, by, br; };  // from one place of the pointer to the next, and the radius there. Pixels
  std::vector<Seg> segs;
  M4 vp{}, ivp{};
  float w = 1, h = 1;
  V3 flips[8]{};  // mirrored copies
  int nflip = 1;

  static V3 flip(V3 p, V3 f) { return {p.x * f.x, p.y * f.y, p.z * f.z}; }
  V3 row(int i) const { return {vp.m[i * 4], vp.m[i * 4 + 1], vp.m[i * 4 + 2]}; }
  float depth(V3 p) const { return dot(row(3), p) + vp.m[15]; }
  // About how far p is from the edge, negative inside. out: the way out of the volume.
  float at(V3 p0, V3 *out = nullptr) const { return at(p0, out, segs.data(), segs.size()); }
  float at(V3 p0, V3 *out, const Seg *sg, size_t ns) const {
    float best = 1e30f;
    for (int k = 0; k < nflip; k++) {
      const V3 p = flip(p0, flips[k]);
      const float c = depth(p);
      if (!(c > 1e-6f)) continue;  // behind the camera
      const float x = (dot(row(0), p) + vp.m[3]) / c, y = (dot(row(1), p) + vp.m[7]) / c, X = (x + 1) * 0.5f * w, Y = (y + 1) * 0.5f * h;
      float f = 1e30f, ux = 1, uy = 0;
      for (size_t i = 0; i < ns; i++) {
        const Seg &s = sg[i];
        float dx = s.bx - s.ax, dy = s.by - s.ay, l2 = dx * dx + dy * dy, t = l2 > 0 ? std::clamp(((X - s.ax) * dx + (Y - s.ay) * dy) / l2, 0.0f, 1.0f) : 0.0f;
        float ex = X - s.ax - dx * t, ey = Y - s.ay - dy * t, l = std::sqrt(ex * ex + ey * ey), g = l - s.ar - (s.br - s.ar) * t;
        if (g < f) { f = g; if (l > 0) { ux = ex / l; uy = ey / l; } }
      }
      V3 g = ((row(0) - row(3) * x) * (ux * 0.5f * w) + (row(1) - row(3) * y) * (uy * 0.5f * h)) * (1 / c);
      float gl = len(g);
      if (!(gl > 0)) continue;
      f /= gl;
      if (f < best) { best = f; if (out) *out = flip(g * (1 / gl), flips[k]); }
    }
    return best;
  }
  // As few pieces as show no difference.
  void simplify() {
    constexpr float SAME = 0.15f;  // pixels
    if (segs.size() < 2) return;
    struct P { float x, y, r; };
    std::vector<P> p{{segs[0].ax, segs[0].ay, segs[0].ar}};
    for (auto &s : segs) if (s.bx != s.ax || s.by != s.ay || s.br != s.ar) p.push_back({s.bx, s.by, s.br});
    std::vector<uint8_t> keep(p.size(), 0);
    keep.front() = keep.back() = 1;
    std::vector<std::pair<int, int>> todo{{0, (int)p.size() - 1}};
    while (!todo.empty()) {
      auto [a, b] = todo.back();
      todo.pop_back();
      const float dx = p[b].x - p[a].x, dy = p[b].y - p[a].y, l2 = dx * dx + dy * dy;
      float worst = SAME;
      int at = -1;
      for (int i = a + 1; i < b; i++) {
        float t = l2 > 0 ? std::clamp(((p[i].x - p[a].x) * dx + (p[i].y - p[a].y) * dy) / l2, 0.0f, 1.0f) : 0.0f;
        float e = std::hypot(p[i].x - p[a].x - dx * t, p[i].y - p[a].y - dy * t) + std::fabs(p[i].r - p[a].r - (p[b].r - p[a].r) * t);
        if (e > worst) { worst = e; at = i; }
      }
      if (at >= 0) { keep[at] = 1; todo.push_back({a, at}); todo.push_back({at, b}); }
    }
    segs.clear();
    P last = p[0];
    for (size_t i = 1; i < p.size(); i++) if (keep[i]) { segs.push_back({last.x, last.y, last.r, p[i].x, p[i].y, p[i].r}); last = p[i]; }
    if (segs.empty()) segs.push_back({last.x, last.y, last.r, last.x, last.y, last.r});
  }
  // The pieces that matter within r of p.
  void near(V3 p0, float r, std::vector<Seg> &out) const {
    out.clear();
    if (segs.size() < 3) { out = segs; return; }
    for (const Seg &s : segs) {
      bool use = false;
      for (int k = 0; k < nflip && !use; k++) {
        const V3 p = flip(p0, flips[k]);
        const float turn = len(row(3)), c = depth(p), n = c - r * turn;
        if (c < -r * turn) continue;
        if (!(n > 0.1f * c)) { use = true; break; }
        const float X = ((dot(row(0), p) + vp.m[3]) / c + 1) * 0.5f * w, Y = ((dot(row(1), p) + vp.m[7]) / c + 1) * 0.5f * h;
        const float px = 0.5f * std::max(len(row(0)) * w, len(row(1)) * h) / n * (turn > 0 ? 1.5f : 1.02f) * r;  // r on the screen, or more
        const float dx = s.bx - s.ax, dy = s.by - s.ay, l2 = dx * dx + dy * dy, t = l2 > 0 ? std::clamp(((X - s.ax) * dx + (Y - s.ay) * dy) / l2, 0.0f, 1.0f) : 0.0f;
        use = std::hypot(X - s.ax - dx * t, Y - s.ay - dy * t) <= std::max(s.ar, s.br) + px;
      }
      if (use) out.push_back(s);
    }
  }
  // Which of the 8 points from p on, each step further along x, are inside.
  uint8_t inside8(V3 p0, float step, const std::vector<Seg> &sg) const {
    const __m256 I = _mm256_setr_ps(0, 1, 2, 3, 4, 5, 6, 7), one = _mm256_set1_ps(1), zero = _mm256_setzero_ps();
    __m256 in = zero;
    for (int k = 0; k < nflip; k++) {
      const V3 p = flip(p0, flips[k]);
      const float dx = step * flips[k].x;
      auto line = [&](int r) { return _mm256_fmadd_ps(I, _mm256_set1_ps(vp.m[r * 4] * dx), _mm256_set1_ps(dot(row(r), p) + vp.m[r * 4 + 3])); };
      const __m256 c = line(3), ok = _mm256_cmp_ps(c, _mm256_set1_ps(1e-6f), _CMP_GT_OQ), ic = _mm256_div_ps(one, c);
      const __m256 X = _mm256_mul_ps(_mm256_fmadd_ps(line(0), ic, one), _mm256_set1_ps(0.5f * w)), Y = _mm256_mul_ps(_mm256_fmadd_ps(line(1), ic, one), _mm256_set1_ps(0.5f * h));
      for (const Seg &s : sg) {
        const float ex = s.bx - s.ax, ey = s.by - s.ay, l2 = ex * ex + ey * ey, il = l2 > 0 ? 1 / l2 : 0;
        const __m256 qx = _mm256_sub_ps(X, _mm256_set1_ps(s.ax)), qy = _mm256_sub_ps(Y, _mm256_set1_ps(s.ay)), EX = _mm256_set1_ps(ex), EY = _mm256_set1_ps(ey);
        const __m256 t = _mm256_max_ps(zero, _mm256_min_ps(one, _mm256_mul_ps(_mm256_fmadd_ps(qx, EX, _mm256_mul_ps(qy, EY)), _mm256_set1_ps(il))));
        const __m256 ax = _mm256_fnmadd_ps(EX, t, qx), ay = _mm256_fnmadd_ps(EY, t, qy), R = _mm256_fmadd_ps(t, _mm256_set1_ps(s.br - s.ar), _mm256_set1_ps(s.ar));
        in = _mm256_or_ps(in, _mm256_and_ps(ok, _mm256_cmp_ps(_mm256_fmadd_ps(ax, ax, _mm256_mul_ps(ay, ay)), _mm256_mul_ps(R, R), _CMP_LT_OQ)));
      }
    }
    return (uint8_t)_mm256_movemask_ps(in);
  }
  // How much at() may be off within r of p, as a factor. 0: anything is possible.
  float slack(V3 p0, float r) const {
    const float turn = len(row(3));
    if (turn < 1e-12f) return 1.02f;  // no perspective
    float s = 0;
    for (int k = 0; k < nflip; k++) {
      float c = depth(flip(p0, flips[k])), n = c - r * turn;
      if (c < -r * turn) continue;
      if (!(n > 0.1f * c)) return 0;
      s = std::max(s, 1.5f * c / n);
    }
    return std::max(s, 1.5f);
  }
  // As a mesh, for what cannot be changed in place: one closed prism per piece, through all of lo to hi.
  void mesh(V3 lo, V3 hi, std::vector<float> &co, std::vector<int> &cv, std::vector<int> &off) const {
    constexpr int ARC = 32;
    V3 more = (hi - lo) * 0.05f + V3{1, 1, 1} * (len(hi - lo) * 0.01f);
    lo = lo - more; hi = hi + more;
    off.assign(1, 0);
    for (int k = 0; k < nflip; k++) {
      float z0 = 1e30f, z1 = -1e30f;
      for (int i = 0; i < 8; i++) {
        V3 p = flip({i & 1 ? hi.x : lo.x, i & 2 ? hi.y : lo.y, i & 4 ? hi.z : lo.z}, flips[k]);
        float c;
        V3 q = vp.persp(p, &c);
        if (!(c > 1e-6f) || q.z < -1) { z0 = -1; continue; }
        z0 = std::min(z0, q.z); z1 = std::max(z1, q.z);
      }
      if (!(z1 > z0)) continue;
      for (const Seg &s : segs) {
        const float dir = std::atan2(s.by - s.ay, s.bx - s.ax);
        const int v0 = (int)co.size() / 3, n = 2 * ARC + 2;
        for (float z : {z0, z1})
          for (int i = 0; i < n; i++) {
            const bool a = i > ARC;
            const float t = dir + 1.57079633f * (a ? 1 : -1) + 3.14159265f * (float)(a ? i - ARC - 1 : i) / ARC, r = a ? s.ar : s.br;
            V3 p = flip(ivp.persp({2 * ((a ? s.ax : s.bx) + r * std::cos(t)) / w - 1, 2 * ((a ? s.ay : s.by) + r * std::sin(t)) / h - 1, z}), flips[k]);
            co.insert(co.end(), {p.x, p.y, p.z});
          }
        for (int i = 0; i < n; i++) { int j = (i + 1) % n; for (int v : {i, j, j + n, i + n}) cv.push_back(v0 + v); off.push_back((int)cv.size()); }
        for (int e = 0; e < 2; e++) { for (int i = 0; i < n; i++) cv.push_back(v0 + (e ? n + i : n - 1 - i)); off.push_back((int)cv.size()); }
      }
    }
  }
};
