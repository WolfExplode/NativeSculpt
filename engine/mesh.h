// NativeSculpt - GPL-3.0-or-later
// Topology and geometry of one subdivision level.
//
// Faces are ordered so that any aligned contiguous range is spatially compact, and vertices are
// numbered by first use. A chunk is a face range; it owns the contiguous vertex range first used
// by its faces, so strokes, undo, layers and uploads all work on plain sub-arrays.
#pragma once
#include "common.h"

constexpr int CHUNK_FACES = 8192;

struct Edge {
  int v0, v1, f0, f1;  // f1: -1 boundary, -2 non-manifold
};

struct Chunk {
  int f0 = 0, f1 = 0, v0 = 0, v1 = 0;
  int ntri = 0;
  std::vector<int> foreign;  // drawn vertices owned by earlier chunks
  V3 lo{}, hi{};             // bounds of all drawn vertices
  V3 axis{0, 0, 1};          // cone containing all face normals
  float cutoff = 1;          // sine of its half angle, 1 when wider than a hemisphere
  float edge = 0;            // mean face width
};

struct Level {
  int nv = 0, nf = 0, nc = 0;
  bool quads = true;
  Buf<int> fv;    // corner -> vertex
  Buf<int> foff;  // only when !quads
  Buf<int> vfo, vf, vno, vn;
  Buf<int> eo;    // first edge owned by vertex (edges with v == min endpoint)
  Buf<Edge> e;
  Buf<int> bn;    // two boundary neighbours per vertex, or -1 (only when subdivided)
  Buf<uint32_t> src;  // child vertex -> parent entity (2 bit type, 30 bit index)
  Buf<int> cV;        // parent vertex -> this level's vertex
  Buf<int> origF;     // face -> base face in Blender order
  Buf<int> origV;     // level 0: vertex -> Blender vertex
  Buf<int> origC;     // level 0: corner -> Blender corner
  std::vector<int> tri;  // level 0 ngons: triangle corners, by face
  std::vector<int> trio;

  Buf<V3> P, N, FN, D, inj;
  Buf<float> M;
  std::vector<Chunk> ch;
  std::vector<uint8_t> draw;    // needs normals + upload
  std::vector<uint8_t> dirtyD;  // D no longer matches P
  float edgeLen = 0;
  bool closed = false;
  int lods = 1;  // coarser index buffers available: 1, 2 or 3

  bool stale = false;      // P must be rebuilt from the level below
  bool touched = false;    // P changed since it was last in sync with the level below
  bool maskStale = false, maskTouched = false;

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
    return fv.bytes() + foff.bytes() + vfo.bytes() + vf.bytes() + vno.bytes() + vn.bytes() + eo.bytes() + e.bytes() +
           bn.bytes() + src.bytes() + cV.bytes() + P.bytes() + N.bytes() + FN.bytes() + D.bytes() + inj.bytes() + M.bytes();
  }

  void buildVertexFaces() {
    vfo.zalloc(nv + 1);
    for (int c = 0; c < nc; c++) vfo[fv[c] + 1]++;
    for (int v = 0; v < nv; v++) vfo[v + 1] += vfo[v];
    vf.alloc(nc);
    Buf<int> pos(nv);
    std::memcpy(pos.p, vfo.p, nv * sizeof(int));
    for (int f = 0; f < nf; f++)
      for (int c = fbeg(f), e2 = fend(f); c < e2; c++) vf[pos[fv[c]]++] = f;
  }

  // Unique neighbours of v, in face order. Returns count.
  template <class Vec> void ring(int v, Vec &out) const {
    out.clear();
    for (int k = vfo[v]; k < vfo[v + 1]; k++) {
      int f = vf[k], b = fbeg(f), n = fend(f) - b;
      for (int i = 0; i < n; i++)
        if (fv[b + i] == v) {
          int a = fv[b + (i + 1) % n], c = fv[b + (i + n - 1) % n];
          if (std::find(out.begin(), out.end(), a) == out.end()) out.push_back(a);
          if (std::find(out.begin(), out.end(), c) == out.end()) out.push_back(c);
        }
    }
  }

  void buildNeighbours() {
    vno.zalloc(nv + 1);
    pblocks(nv, 65536, [&](int64_t a, int64_t b) {
      std::vector<int> r;
      for (int64_t v = a; v < b; v++) { ring((int)v, r); vno[v + 1] = (int)r.size(); }
    });
    for (int v = 0; v < nv; v++) vno[v + 1] += vno[v];
    vn.alloc(vno[nv]);
    pblocks(nv, 65536, [&](int64_t a, int64_t b) {
      std::vector<int> r;
      for (int64_t v = a; v < b; v++) { ring((int)v, r); std::copy(r.begin(), r.end(), vn.p + vno[v]); }
    });
  }

  void buildEdges() {
    if (!e.empty()) return;
    eo.zalloc(nv + 1);
    pblocks(nv, 65536, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) {
        int n = 0;
        for (int k = vno[v]; k < vno[v + 1]; k++) n += vn[k] > v;
        eo[v + 1] = n;
      }
    });
    for (int v = 0; v < nv; v++) eo[v + 1] += eo[v];
    e.alloc(eo[nv]);
    pblocks(nv, 65536, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) {
        int id = eo[v];
        for (int k = vno[v]; k < vno[v + 1]; k++)
          if (vn[k] > v) {
            int w = vn[k];
            Edge ed{(int)v, w, -1, -1};
            int cnt = 0;
            for (int q = vfo[v]; q < vfo[v + 1]; q++) {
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
          }
      }
    });
  }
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
    Buf<int> m(total);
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
    });
    draw.assign(n, 1);
    std::atomic<bool> open{false};
    pblocks(nv, 65536, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) if (vfo[v + 1] - vfo[v] != vno[v + 1] - vno[v]) { open = true; return; }
    });
    closed = !open;
    dirtyD.assign(n, 0);
  }

  void faceNormals(int a, int b) {
    if (quads) {
      for (int f = a; f < b; f++) {
        const int *q = fv.p + (size_t)f * 4;
        FN[f] = cross(P[q[2]] - P[q[0]], P[q[3]] - P[q[1]]);
      }
    } else {
      for (int f = a; f < b; f++) {
        int s = foff[f], n = foff[f + 1] - s;
        if (n == 3) FN[f] = cross(P[fv[s + 1]] - P[fv[s]], P[fv[s + 2]] - P[fv[s]]);
        else {
          V3 o = P[fv[s]], sum{0, 0, 0};
          for (int i = 1; i + 1 < n; i++) sum += cross(P[fv[s + i]] - o, P[fv[s + i + 1]] - o);
          FN[f] = sum;
        }
      }
    }
  }
  void vertexNormals(int a, int b) {
    for (int v = a; v < b; v++) {
      V3 s{0, 0, 0};
      for (int k = vfo[v]; k < vfo[v + 1]; k++) s += FN[vf[k]];
      N[v] = norm(s);
    }
  }
  void chunkBounds(int i) {
    Chunk &c = ch[i];
    V3 lo{1e30f, 1e30f, 1e30f}, hi{-1e30f, -1e30f, -1e30f};
    auto ext = [&](V3 p) {
      lo.x = std::min(lo.x, p.x); lo.y = std::min(lo.y, p.y); lo.z = std::min(lo.z, p.z);
      hi.x = std::max(hi.x, p.x); hi.y = std::max(hi.y, p.y); hi.z = std::max(hi.z, p.z);
    };
    for (int v = c.v0; v < c.v1; v++) ext(P[v]);
    for (int v : c.foreign) ext(P[v]);
    c.lo = lo;
    c.hi = hi;
  }
  void chunkCone(int i) {
    Chunk &c = ch[i];
    V3 s{0, 0, 0};
    float area = 0, mn = 1;
    for (int f = c.f0; f < c.f1; f++) s += FN[f];
    c.axis = norm(s);
    for (int f = c.f0; f < c.f1; f++) {
      float l = len(FN[f]);
      area += l;
      if (l > 0) mn = std::min(mn, dot(FN[f], c.axis) / l);
    }
    c.cutoff = mn <= 0.05f ? 1.0f : std::sqrt(1 - mn * mn);
    c.edge = std::sqrt(0.5f * area / std::max(1, c.f1 - c.f0));
  }
  void allNormals() {
    if (N.empty()) { N.alloc(nv); FN.alloc(nf); }
    int n = (int)ch.size();
    pfor(n, 1, [&](int i) { faceNormals(ch[i].f0, ch[i].f1); chunkCone(i); });
    pfor(n, 1, [&](int i) { vertexNormals(ch[i].v0, ch[i].v1); chunkBounds(i); });
  }
  void measureEdge() {
    double s = 0;
    int64_t k = 0, step = std::max(1, nf / 20000);
    for (int64_t f = 0; f < nf; f += step) {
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
  int nf = A.vfo[i + 1] - A.vfo[i], nn = A.vno[i + 1] - A.vno[i];
  if (nf < 3 || nf != nn) return P[i];
  V3 F{0, 0, 0}, R{0, 0, 0};
  for (int k = A.vfo[i]; k < A.vfo[i + 1]; k++) F += fc(A.vf[k]);
  for (int k = A.vno[i]; k < A.vno[i + 1]; k++) R += P[A.vn[k]];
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
    t = A.vno[i + 1] > A.vno[i] ? P[A.vn[A.vno[i]]] - P[i] : V3{1, 0, 0};
  }
  Frame f;
  f.n = norm(n);
  V3 b = cross(f.n, t);
  if (!(len2(b) > 1e-12f * len2(t)) || !(len2(b) > 1e-37f)) b = cross(f.n, std::fabs(f.n.x) < 0.7f ? V3{1, 0, 0} : V3{0, 1, 0});
  f.b = norm(b);
  f.t = cross(f.b, f.n);
  return f;
}
