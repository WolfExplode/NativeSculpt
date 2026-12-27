// NativeSculpt - GPL-3.0-or-later
// How far every point of a coarse lattice is from the surface of a mesh, negative inside. The preview of booleans asks
// these on the graphics card which parts of a surface lie inside another mesh.
#pragma once

// n: points along each side of the cube-shaped lattice. box: lowest and highest corner of the mesh. out: n * n * n
// distances in lattice steps. at: place of the first point, and the length of a step.
// After the first time only the surroundings of chunks that changed are done again, on the same lattice while the mesh fits.
// From: Remesher, which lists the triangles, closes holes and turns parts that are inside out.
static void distanceField(Session &s, int n, const float *box, float *out, float *at) {
  static const CellTable T;
  constexpr float BAND = 1.8f, FAR2 = 1e12f;
  constexpr float SMALL = 1 / 16.0f;  // triangles below this size are only looked at now and then
  Remesher c(s, T);
  Level &B = c.B;
  if (n < 8 || n > 512) throw std::runtime_error("bad argument");
  float side = std::max(box[3] - box[0], std::max(box[4] - box[1], box[5] - box[2]));
  if (!(side > 0) || !std::isfinite(side)) throw std::runtime_error("the object has no size");
  const int nc = (int)B.ch.size();
  Field &F = s.field;
  // It grew out of the last lattice: leave more room this time, as it may well go on.
  const bool again = F.n == n && F.lv.lock() == s.lv[s.cur];
  float h = side / (n - 6);
  std::vector<int> fresh;  // chunks that changed
  for (int c = 0; c < nc; c++) if (B.refield[c] || B.draw[c]) fresh.push_back(c);
  bool fits = again && h > F.h * 0.8f;
  for (int k = 0; k < 3 && fits; k++) fits = box[k] > (&F.o.x)[k] + F.h && box[k + 3] < (&F.o.x)[k] + F.h * (n - 2);
  const bool part = fits && B.quads && B.closed && fresh.size() * 3 < (size_t)nc;
  V3 o = F.o;
  if (fits) h = F.h;
  else {
    if (again && B.closed && n >= 64) h = side / (n - n / 12);
    // Off the middle by odd amounts, so that rays rarely meet an edge that runs along an axis.
    o = {(box[0] + box[3]) / 2 - h * (n - 1) / 2 + h * 0.0137f, (box[1] + box[4]) / 2 - h * (n - 1) / 2 + h * 0.0071f, (box[2] + box[5]) / 2 - h * (n - 1) / 2};
  }
  if (!part) F = Field();
  F.n = 0;  // until it is done
  const float inv = 1 / h;
  at[0] = o.x; at[1] = o.y; at[2] = o.z; at[3] = h;
  c.h = h;
  c.touch = side * 1e-5f;
  c.listTris();
  if (!B.closed) c.closeHoles();
  if (!part && c.nt && !B.dyn && B.nf < 4000000) c.turnParts();
  const int nt = c.tris();
  auto grid = [&](V3 p) { return (p - o) * inv; };
  pfor((int)fresh.size(), 1, [&](int i) { if (B.draw[fresh[i]] == 1) B.chunkBounds(fresh[i]); });

  // What to do again, in blocks of 8 lattice points a side: those near the surface, and whole columns for the rays.
  const int m = (n + 7) / 8;
  std::vector<uint8_t> cube((size_t)m * m * m, !part), column((size_t)m * m, !part);
  auto blocks = [&](const Box &b, auto &&f) {  // of the lattice points that a chunk can reach
    if (!(b.lo.x <= b.hi.x)) return;  // empty
    V3 p = grid(b.lo), q = grid(b.hi);
    int lo[3], hi[3];
    for (int k = 0; k < 3; k++) {
      lo[k] = std::clamp((int)std::floor((&p.x)[k] - 2), 0, n - 1) / 8;
      hi[k] = std::clamp((int)std::ceil((&q.x)[k] + 2), 0, n - 1) / 8;
    }
    for (int z = lo[2]; z <= hi[2]; z++) for (int y = lo[1]; y <= hi[1]; y++) for (int x = lo[0]; x <= hi[0]; x++)
      f(((size_t)z * m + y) * m + x, (size_t)y * m + x);
  };
  using Pieces = std::vector<std::pair<int64_t, int64_t>>;  // triangles
  Pieces around, below;  // for the distances, for the rays
  if (part) {
    auto mark = [&](size_t i, size_t j) { cube[i] = column[j] = 1; };
    for (int i : fresh) {
      blocks(B.box[i], mark);
      if (i < (int)F.box.size()) blocks(F.box[i], mark);
    }
    for (int i = 0; i < nc; i++) {
      bool a = false, b = false;
      blocks(B.box[i], [&](size_t x, size_t y) { a |= cube[x] != 0; b |= column[y] != 0; });
      const std::pair<int64_t, int64_t> p{(int64_t)B.ch[i].f0 * 2, (int64_t)B.ch[i].f1 * 2};
      if (a) around.push_back(p);
      if (b) below.push_back(p);
    }
  } else {
    for (int64_t t = 0; t < nt; t += 8192) around.push_back({t, std::min<int64_t>(nt, t + 8192)});
    below = around;
  }
  auto each = [&](auto &&f) {
    pfor((int)around.size(), 1, [&](int i) {
      for (int64_t t = around[i].first; t < around[i].second; t++) {
        if (B.loose && t < c.nt && B.dead(c.faceOf((int)t))) continue;
        int v[3];
        c.corners((int)t, v);
        f((int)t, grid(c.at3(c.base, v[0])), grid(c.at3(c.base, v[1])), grid(c.at3(c.base, v[2])));
      }
    });
  };

  // Inside: rays along z count how often they pass in and out.
  const size_t row = (size_t)n * n, all = row * n;
  Buf<int8_t> &step = F.step;
  if (part) pfor(n, 1, [&](int z) {
    for (int y = 0; y < n; y++) for (int x = 0; x < n; x += 8)
      if (column[(size_t)(y / 8) * m + x / 8]) std::memset(step.p + (size_t)z * row + (size_t)y * n + x, 0, std::min(8, n - x));
  });
  else step.zalloc(all);
  std::atomic<double> vol{0};
  pfor((int)below.size(), 1, [&](int i) {
    double sum = 0;
    for (int64_t t = below[i].first; t < below[i].second; t++) {
      if (B.loose && t < c.nt && B.dead(c.faceOf((int)t))) continue;
      int v[3];
      c.corners((int)t, v);
      V3 a = grid(c.at3(c.base, v[0])), b = grid(c.at3(c.base, v[1])), d = grid(c.at3(c.base, v[2]));
      sum += (double)dot(a, cross(b, d));
      auto fix = [](float x) { return (int64_t)std::floor((double)x * 4096) * 2 + 1; };
      constexpr int64_t ONE = 8192;
      int64_t ax = fix(a.x), ay = fix(a.y), bx = fix(b.x), by = fix(b.y), cx = fix(d.x), cy = fix(d.y);
      int x0 = std::max(0, (int)(std::min(ax, std::min(bx, cx)) / ONE) + 1), x1 = std::min(n - 1, (int)(std::max(ax, std::max(bx, cx)) / ONE));
      int y0 = std::max(0, (int)(std::min(ay, std::min(by, cy)) / ONE) + 1), y1 = std::min(n - 1, (int)(std::max(ay, std::max(by, cy)) / ONE));
      if (x0 > x1 || y0 > y1) continue;
      int64_t A = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
      if (!A) continue;
      int8_t w = A > 0 ? -1 : 1;
      if (A < 0) { std::swap(bx, cx); std::swap(by, cy); std::swap(b.z, d.z); A = -A; }
      auto on = [](int64_t px, int64_t py, int64_t qx, int64_t qy, int64_t x, int64_t y, int64_t &e) {
        int64_t dx = qx - px, dy = qy - py;
        e = dx * (y - py) - dy * (x - px);
        return e > 0 || (e == 0 && (dy > 0 || (dy == 0 && dx < 0)));
      };
      for (int y = y0; y <= y1; y++)
        for (int x = x0; x <= x1; x++) {
          if (!column[(size_t)(y / 8) * m + x / 8]) continue;
          int64_t i, j, k;
          if (!on(bx, by, cx, cy, x * ONE, y * ONE, i) || !on(cx, cy, ax, ay, x * ONE, y * ONE, j) || !on(ax, ay, bx, by, x * ONE, y * ONE, k)) continue;
          double z = ((double)i * a.z + (double)j * b.z + (double)k * d.z) / (double)A;
          int q = std::clamp((int)std::ceil(z), 0, n - 1);
          _InterlockedExchangeAdd8((char *)&step[(size_t)q * row + (size_t)y * n + x], w);
        }
    }
    vol.fetch_add(sum);
  });
  if (!part) F.flip = vol < 0;
  const bool flip = F.flip;

  // Near the surface: the nearest triangle. High half: distance to it squared, low half: distance to the surface there.
  Buf<uint64_t> &best = F.best;
  if (part) pfor(n, 1, [&](int z) {
    for (int y = 0; y < n; y++) for (int x = 0; x < n; x += 8)
      if (cube[((size_t)(z / 8) * m + y / 8) * m + x / 8]) std::fill_n(best.p + (size_t)z * row + (size_t)y * n + x, std::min(8, n - x), ~0ull);
  });
  else best.alloc(all);
  if (!part) pblocks((int64_t)all, 1 << 18, [&](int64_t a, int64_t b) { std::fill(best.p + a, best.p + b, ~0ull); });
  auto bits = [](float x) { uint32_t u; std::memcpy(&u, &x, 4); return u; };
  each([&](int t, V3 a, V3 b, V3 d) {
    V3 ab = b - a, ac = d - a, N = cross(ab, ac);
    float l = len(N);
    if (!(l > 1e-12f)) return;
    const bool small = l * 0.5f < SMALL;
    if (small && (float)((uint32_t)t * 2654435761u >> 8) * (1.0f / 16777216) > l * 0.5f / SMALL) return;
    N = N * (1 / l);
    const float D = dot(N, a);
    int lo[3], hi[3];
    for (int k = 0; k < 3; k++) {
      float x = (&a.x)[k], y = (&b.x)[k], z = (&d.x)[k];
      lo[k] = std::max(0, (int)std::ceil(std::min(x, std::min(y, z)) - BAND));
      hi[k] = std::min(n - 1, (int)std::floor(std::max(x, std::max(y, z)) + BAND));
    }
    for (int z = lo[2]; z <= hi[2]; z++)
      for (int y = lo[1]; y <= hi[1]; y++) {
        int x0 = lo[0], x1 = hi[0];
        float r = D - N.y * y - N.z * z;
        if (std::fabs(N.x) > 1e-3f) {  // only near its plane
          float u = (r - BAND) / N.x, v = (r + BAND) / N.x;
          if (u > v) std::swap(u, v);
          x0 = std::max(x0, (int)std::ceil(std::max(u, -1.0f)));
          x1 = std::min(x1, (int)std::floor(std::min(v, (float)n)));
        } else if (std::fabs(r) > BAND + n * 1e-3f) continue;
        for (int x = x0; x <= x1; x++) {
          V3 p{(float)x, (float)y, (float)z}, ap = p - a, q;
          // The nearest point of the triangle
          float d1 = dot(ab, ap), d2 = dot(ac, ap);
          V3 bp = p - b, cp = p - d;
          float d3 = dot(ab, bp), d4 = dot(ac, bp), d5 = dot(ab, cp), d6 = dot(ac, cp);
          float vc = d1 * d4 - d3 * d2, vb = d5 * d2 - d1 * d6, va = d3 * d6 - d5 * d4;
          if (d1 <= 0 && d2 <= 0) q = a;
          else if (d3 >= 0 && d4 <= d3) q = b;
          else if (d6 >= 0 && d5 <= d6) q = d;
          else if (vc <= 0 && d1 >= 0 && d3 <= 0) q = a + ab * (d1 / (d1 - d3));
          else if (vb <= 0 && d2 >= 0 && d6 <= 0) q = a + ac * (d2 / (d2 - d6));
          else if (va <= 0 && d4 - d3 >= 0 && d5 - d6 >= 0) q = b + (d - b) * ((d4 - d3) / ((d4 - d3) + (d5 - d6)));
          else q = p - N * (dot(N, p) - D);
          float e = len2(p - q);
          if (!(e <= BAND * BAND)) continue;
          // Between small triangles that were looked at lie others, which go on in the same plane more or less.
          uint64_t k = (uint64_t)bits(e) << 32 | bits(small ? std::fabs(dot(N, p) - D) : std::sqrt(e));
          std::atomic_ref<uint64_t> o(best[(size_t)z * row + (size_t)y * n + x]);
          uint64_t was = o.load(std::memory_order_relaxed);
          while (k < was && !o.compare_exchange_weak(was, k, std::memory_order_relaxed)) {}
        }
      }
  });

  // Further away: from the nearest point that lies close to the surface, one axis after the other.
  auto near = [&](size_t i) { uint32_t u = (uint32_t)best[i]; float x; std::memcpy(&x, &u, 4); return x; };
  Buf<float> far2;
  far2.alloc(all);
  pblocks((int64_t)all, 1 << 18, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) { float x = best[i] == ~0ull ? 1 : near(i); far2[i] = x < 0.87f ? x * x : FAR2; } });
  for (int k = 0; k < 3; k++) {
    const size_t go = k == 0 ? 1 : k == 1 ? n : row, u = k == 0 ? n : 1, v = k == 2 ? n : row;
    pfor(n, 1, [&](int i) {
      std::vector<float> f(n), z(n + 1);
      std::vector<int> low(n);
      for (int j = 0; j < n; j++) {
        float *p = far2.p + (size_t)i * v + (size_t)j * u;
        for (int q = 0; q < n; q++) f[q] = p[q * go];
        int m = -1;
        for (int q = 0; q < n; q++) {  // the lowest of the parabolas above each point
          if (f[q] >= FAR2) continue;
          float x = -1e20f;
          while (m >= 0 && (x = ((f[q] + (float)q * q) - (f[low[m]] + (float)low[m] * low[m])) / (2.0f * (q - low[m]))) <= z[m]) m--;
          low[++m] = q;
          z[m] = m ? x : -1e20f;
          z[m + 1] = 1e20f;
        }
        if (m < 0) continue;
        for (int q = 0, i2 = 0; q < n; q++) {
          while (i2 < m && z[i2 + 1] < q) i2++;
          p[q * go] = (float)(q - low[i2]) * (q - low[i2]) + f[low[i2]];
        }
      }
    });
  }
  pfor(n, 1, [&](int y) {
    std::vector<int> in(n, 0);
    for (int z = 0; z < n; z++)
      for (int x = 0; x < n; x++) {
        size_t i = (size_t)z * row + (size_t)y * n + x;
        in[x] += flip ? -step[i] : step[i];
        float d = best[i] == ~0ull ? std::sqrt(far2[i]) : near(i);
        out[i] = in[x] > 0 ? -d : d;
      }
  });
  if (!B.quads || !B.closed || !c.turned.empty()) { F = Field(); return; }  // that takes all of it each time
  F.lv = s.lv[s.cur];
  F.n = n; F.o = o; F.h = h;
  F.box = B.box;
  std::fill(B.refield.begin(), B.refield.end(), 0);
}
