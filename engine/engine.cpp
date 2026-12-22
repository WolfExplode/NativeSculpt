// NativeSculpt - GPL-3.0-or-later
// Sculpt session: levels, strokes, layers, undo, serialization and the C ABI.
#include "mesh.h"
#include "gl.h"
#include <cstdio>
#include <deque>
#include <unordered_map>

#define API extern "C" __declspec(dllexport)
Pool *g_pool = nullptr;
static thread_local std::string g_err;

enum BrushType { B_DRAW, B_CLAY, B_SMOOTH, B_MOVE, B_INFLATE, B_CREASE, B_MASK, B_COUNT };
enum Falloff { F_SMOOTH, F_SPHERE, F_SHARP, F_LINEAR };

using ChunkData = std::vector<Buf<V3>>;  // per chunk, empty when untouched

struct LayerData {
  std::vector<ChunkData> lv;  // per level, tangent space deltas
  bool has(int l) const {
    if (l >= (int)lv.size()) return false;
    for (auto &b : lv[l]) if (!b.empty()) return true;
    return false;
  }
  ChunkData &at(int l, size_t nch) {
    if ((int)lv.size() <= l) lv.resize(l + 1);
    if (lv[l].size() < nch) lv[l].resize(nch);
    return lv[l];
  }
  size_t bytes() const {
    size_t s = 0;
    for (auto &l : lv) for (auto &b : l) s += b.bytes();
    return s;
  }
};
struct Layer {
  std::string name;
  float strength = 1;
  bool visible = true;
  int uid = 0;
  std::shared_ptr<LayerData> data;
  float eff() const { return visible ? strength : 0.0f; }
};
struct LayerState {
  std::vector<Layer> layers;
  int recUid = 0;
};

struct UChunk {
  int c = 0;
  Buf<V3> P;
  Buf<float> M;
  Buf<V3> L;
  bool hasL = false;
};
struct Undo {
  enum Kind { STROKE, LAYERS, LEVEL } kind = STROKE;
  int level = 0;
  std::vector<UChunk> uc;
  std::vector<int> redraw;
  std::shared_ptr<LayerData> ld;
  LayerState ls;
  int tag = 0;
  // LAYERS records that leave the surface unchanged (merges). `ld` is data moved into the base
  // detail; `baked` tells whether it currently is.
  bool pure = false, baked = false;
  bool chain = false;  // undone and redone together with the record before it
  int back = -1;       // LEVEL: level to return to when a deleted level comes back
  // LEVEL: `lvl` holds the level when it is not part of the stack.
  std::shared_ptr<Level> lvl;
  std::vector<std::pair<std::shared_ptr<LayerData>, ChunkData>> lvlLayers;
  size_t bytes() const {
    size_t s = 0;
    for (auto &u : uc) s += u.P.bytes() + u.M.bytes() + u.L.bytes();
    if (lvl) s += lvl->bytes();
    return s;
  }
};

struct BrushParams {
  int type;
  int falloff;
  int invert;
  int symX;
  float size;      // radius, pixels
  float strength;  // 0..1
  float spacing;   // fraction of the diameter
  float pressureSize, pressureStrength;  // 0..1 influence
};

struct M4 {
  float m[16];  // row major
  void mul(const float in[4], float out[4]) const {
    for (int r = 0; r < 4; r++) out[r] = m[r * 4] * in[0] + m[r * 4 + 1] * in[1] + m[r * 4 + 2] * in[2] + m[r * 4 + 3] * in[3];
  }
  V3 persp(V3 p, float *w = nullptr) const {
    float a[4] = {p.x, p.y, p.z, 1}, o[4];
    mul(a, o);
    if (w) *w = o[3];
    float i = 1.0f / o[3];
    return {o[0] * i, o[1] * i, o[2] * i};
  }
};

struct Hit {
  bool ok = false;
  float t = 1e30f;
  V3 p{}, n{};
  int face = -1;
};

struct Dab {
  V3 c, n;
  float r, s;
  V3 aux;  // clay plane point / move delta
};

struct Session {
  std::vector<std::shared_ptr<Level>> lv;
  int cur = 0;
  int blV = 0, blF = 0, blC = 0;
  LayerState ls;
  int nextUid = 1;
  std::deque<Undo> undo, redo;
  size_t undoLimit = (size_t)2 << 30;
  uint64_t version = 1;  // bumped on each change

  // stroke state
  bool active = false;
  BrushParams bp{};
  M4 vp{}, ivp{};
  float w = 1, h = 1;
  float lastX = 0, lastY = 0, lastP = 1, carry = 0;
  bool haveLast = false;
  int dabs = 0;
  Undo rec;
  std::vector<int> slot;  // chunk -> index into rec.uc, or -1
  std::vector<uint8_t> strokeDraw;
  // move brush
  Hit grab;
  float grabR = 0, grabZ = 0;
  std::vector<int> grabChunks;
  std::vector<Buf<float>> grabW;  // per grabChunks: weights for both sides
  Buf<V3> scratch;
  std::vector<Buf<std::pair<int, V3>>> smoothTmp;
  std::vector<int> smoothN;

  Level &L() { return *lv[cur]; }
  int nl() const { return (int)lv.size(); }

  // ---------------------------------------------------------------- layers
  std::vector<std::pair<LayerData *, float>> activeLayers(int l) {
    std::vector<std::pair<LayerData *, float>> r;
    for (auto &y : ls.layers)
      if (y.eff() != 0 && y.data->has(l)) r.push_back({y.data.get(), y.eff()});
    return r;
  }
  Layer *recording() {
    for (auto &y : ls.layers) if (y.uid == ls.recUid) return &y;
    return nullptr;
  }

  // ---------------------------------------------------------------- encode/decode
  // D = F^T (P - S) - sum(strength * layer)
  void encodeChunk(int l, int c, const V3 *FC, const std::vector<std::pair<LayerData *, float>> &al) {
    Level &B = *lv[l];
    Chunk &k = B.ch[c];
    if (l == 0) std::memcpy(B.D.p + k.v0, B.P.p + k.v0, sizeof(V3) * (k.v1 - k.v0));
    else {
      Level &A = *lv[l - 1];
      for (int v = k.v0; v < k.v1; v++) {
        Frame f = evalFrame(A, A.P.p, A.N.p, B.src[v]);
        B.D[v] = f.toLocal(B.P[v] - evalS(A, A.P.p, FC, B.src[v]));
      }
    }
    for (auto &a : al) {
      auto &d = a.first->lv[l];
      if ((int)d.size() > c && !d[c].empty())
        for (int v = k.v0; v < k.v1; v++) B.D[v] += d[c][v - k.v0] * -a.second;
    }
    B.dirtyD[c] = 0;
  }
  void encodeDirty(int l) {
    Level &B = *lv[l];
    if (B.stale) return;
    auto al = activeLayers(l);
    pfor((int)B.ch.size(), 1, [&](int c) { if (B.dirtyD[c]) encodeChunk(l, c, nullptr, al); });
  }
  static Buf<V3> centers(const Level &A) {
    Buf<V3> FC(A.nf);
    pblocks(A.nf, 16384, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b; f++) FC[f] = faceCenter(A, A.P.p, (int)f); });
    return FC;
  }
  void decode(int l) {
    Level &B = *lv[l];
    auto al = activeLayers(l);
    Buf<V3> FC;
    if (l) FC = centers(*lv[l - 1]);
    pfor((int)B.ch.size(), 1, [&](int c) {
      Chunk &k = B.ch[c];
      thread_local std::vector<V3> tmp;
      tmp.assign(B.D.p + k.v0, B.D.p + k.v1);
      for (auto &a : al) {
        auto &d = a.first->lv[l];
        if ((int)d.size() > c && !d[c].empty())
          for (int i = 0; i < k.v1 - k.v0; i++) tmp[i] += d[c][i] * a.second;
      }
      if (l == 0) std::copy(tmp.begin(), tmp.end(), B.P.p + k.v0);
      else {
        Level &A = *lv[l - 1];
        for (int v = k.v0; v < k.v1; v++) {
          V3 d = tmp[v - k.v0], s = evalS(A, A.P.p, FC.p, B.src[v]);
          if (d.x != 0 || d.y != 0 || d.z != 0) s += evalFrame(A, A.P.p, A.N.p, B.src[v]).toWorld(d);
          B.P[v] = s;
        }
      }
    });
    B.measureEdge();
    B.allNormals();
    std::fill(B.draw.begin(), B.draw.end(), 1);
    if (l) snapshotInj(l);
    B.stale = false;
    B.touched = false;
    if (l + 1 < nl()) lv[l + 1]->stale = true;
  }
  void snapshotInj(int l) {
    Level &A = *lv[l - 1], &B = *lv[l];
    if (B.inj.empty()) B.inj.alloc(A.nv);
    pblocks(A.nv, 32768, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) B.inj[v] = B.P[B.cV[v]]; });
  }

  void changedAt(int l) {
    lv[l]->touched = true;
    if (l + 1 < nl()) lv[l + 1]->stale = true;
    version++;
  }

  // Every live layer buffer of a level by chunk, including those only undo records still hold:
  // all of them are relative to the coarse surface and must turn with it.
  std::vector<std::vector<V3 *>> layerBuffers(int l) {
    std::vector<std::vector<V3 *>> r(lv[l]->ch.size());
    std::vector<LayerData *> all;
    auto add = [&](const std::shared_ptr<LayerData> &d) {
      if (d && std::find(all.begin(), all.end(), d.get()) == all.end()) all.push_back(d.get());
    };
    for (auto &y : ls.layers) add(y.data);
    for (auto *st : {&undo, &redo})
      for (auto &u : *st) {
        add(u.ld);
        for (auto &y : u.ls.layers) add(y.data);
        if (u.kind == Undo::STROKE && u.level == l)
          for (auto &k : u.uc) if (!k.L.empty()) r[k.c].push_back(k.L.p);
      }
    for (LayerData *d : all)
      if (l < (int)d->lv.size())
        for (size_t c = 0; c < d->lv[l].size(); c++) if (!d->lv[l][c].empty()) r[c].push_back(d->lv[l][c].p);
    return r;
  }

  // Frames of the next level come from this level's normals, which are otherwise only
  // brought up to date when drawing.
  void freshen() {
    Level &B = L();
    std::vector<int> cs;
    for (int c = 0; c < (int)B.ch.size(); c++) if (B.draw[c] == 1 && !B.N.empty()) cs.push_back(c);
    refresh(cs);
    for (int c : cs) B.draw[c] = 2;
  }

  void down() {
    freshen();
    Level &B = *lv[cur], &A = *lv[cur - 1];
    int l = cur;
    if (B.maskTouched) {
      pblocks(A.nv, 32768, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) A.M[v] = B.M[B.cV[v]]; });
      B.maskTouched = false;
      A.maskTouched = true;
      std::fill(A.draw.begin(), A.draw.end(), 1);
    }
    if (B.touched) {
      // Move coarse vertices by what their fine counterparts moved, then re-express the detail
      // (and layer deltas) relative to the new coarse surface. P at this level is unchanged.
      std::atomic<bool> moved{false};
      Buf<V3> oldP(A.nv), oldN(A.nv);
      pblocks(A.nv, 32768, [&](int64_t a, int64_t b) {
        bool m = false;
        std::memcpy(oldP.p + a, A.P.p + a, (b - a) * sizeof(V3));
        std::memcpy(oldN.p + a, A.N.p + a, (b - a) * sizeof(V3));
        for (int64_t v = a; v < b; v++) {
          V3 p = B.P[B.cV[v]], d = p - B.inj[v];
          if (d.x != 0 || d.y != 0 || d.z != 0) { A.P[v] += d; m = true; }
          B.inj[v] = p;
        }
        if (m) moved = true;
      });
      if (moved) {
        A.allNormals();
        std::fill(A.draw.begin(), A.draw.end(), 1);
        std::fill(A.dirtyD.begin(), A.dirtyD.end(), 1);
        A.touched = true;
        Buf<V3> FC = centers(A);
        auto al = activeLayers(l);
        auto rot = layerBuffers(l);
        pfor((int)B.ch.size(), 1, [&](int c) {
          Chunk &k = B.ch[c];
          if (!rot[c].empty())
            for (int v = k.v0; v < k.v1; v++) {
              bool any = false;
              for (V3 *q : rot[c]) { V3 x = q[v - k.v0]; any |= x.x != 0 || x.y != 0 || x.z != 0; }
              if (!any) continue;
              Frame fo = evalFrame(A, oldP.p, oldN.p, B.src[v]), fn = evalFrame(A, A.P.p, A.N.p, B.src[v]);
              for (V3 *q : rot[c]) q[v - k.v0] = fn.toLocal(fo.toWorld(q[v - k.v0]));
            }
          encodeChunk(l, c, FC.p, al);
        });
      } else encodeDirty(l);
      B.touched = false;
    } else encodeDirty(l);
    cur--;
  }
  void up() {
    freshen();
    int l = cur + 1;
    Level &B = *lv[l];
    encodeDirty(cur);
    if (B.stale) decode(l);
    if (B.maskStale) interpMask(l);
    B.maskStale = false;
    cur = l;
  }
  void interpMask(int l) {
    Level &A = *lv[l - 1], &B = *lv[l];
    pblocks(B.nv, 32768, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) {
        uint32_t s = B.src[v];
        int i = (int)(s & 0x3fffffffu);
        float m = 0;
        if (s >> 30 == 2) {
          int x = A.fbeg(i), n = A.fend(i) - x;
          for (int j = 0; j < n; j++) m += A.M[A.fv[x + j]];
          m /= n;
        } else if (s >> 30 == 1) m = 0.5f * (A.M[A.e[i].v0] + A.M[A.e[i].v1]);
        else m = A.M[i];
        B.M[v] = m;
      }
    });
    std::fill(B.draw.begin(), B.draw.end(), 1);
    if (l + 1 < nl()) lv[l + 1]->maskStale = true;
  }
  void setLevel(int l) {
    l = std::clamp(l, 0, nl() - 1);
    while (cur > l) down();
    while (cur < l) up();
  }

  // ---------------------------------------------------------------- subdivision
  static void splitRange(int a, int b, int64_t mul, std::vector<int> &out) {
    int64_t n = (int64_t)(b - a) * mul;
    if (n <= CHUNK_FACES) { out.push_back((int)(b * mul)); return; }
    if (b - a > 1) {
      int m = a + (b - a) / 2;
      splitRange(a, m, mul, out);
      splitRange(m, b, mul, out);
    } else {
      int64_t q = mul / 4;
      for (int i = 0; i < 4; i++) splitRange((int)(a * 4 + i), (int)(a * 4 + i + 1), q, out);
    }
  }
  std::shared_ptr<Level> makeChild(Level &A, int childLevel) {
    A.buildEdges();
    A.buildBoundary();
    int64_t nf = A.nc, nv = (int64_t)A.nv + (int64_t)A.e.size() + A.nf;
    if (nf * 4 > 0x3fffffff || nv > 0x3fffffff) throw std::runtime_error("mesh too large to subdivide");
    auto sp = std::make_shared<Level>();
    Level &B = *sp;
    B.nf = (int)nf;
    B.nc = (int)nf * 4;
    B.fv.alloc(B.nc);
    B.origF.alloc(B.nf);
    int e0 = A.nv, f0 = A.nv + (int)A.e.size();
    pblocks(A.nf, 16384, [&](int64_t a, int64_t b) {
      for (int f = (int)a; f < b; f++) {
        int s = A.fbeg(f), n = A.fend(f) - s;
        for (int i = 0; i < n; i++) {
          int v = A.fv[s + i], nx = A.fv[s + (i + 1) % n], pv = A.fv[s + (i + n - 1) % n];
          int *q = B.fv.p + (size_t)(s + i) * 4;
          q[0] = v;
          q[1] = e0 + A.findEdge(v, nx);
          q[2] = f0 + f;
          q[3] = e0 + A.findEdge(pv, v);
          B.origF[s + i] = A.origF[f];
        }
      }
    });
    Buf<int> m = B.renumber((int)nv);
    B.src.alloc(nv);
    B.cV.alloc(A.nv);
    pblocks(nv, 65536, [&](int64_t a, int64_t b) {
      for (int64_t o = a; o < b; o++) {
        uint32_t s = o < e0 ? (uint32_t)o : o < f0 ? (1u << 30) | (uint32_t)(o - e0) : (2u << 30) | (uint32_t)(o - f0);
        B.src[m[o]] = s;
        if (o < e0) B.cV[o] = m[o];
      }
    });
    B.buildVertexFaces();
    B.buildNeighbours();
    std::vector<int> bounds{0};
    // Quads multiply by 4 per level; the first level of an ngon base only by its corner count,
    // so chunk from that level's own faces there.
    if (lv[0]->quads) splitRange2(lv[0]->nf, childLevel, bounds);
    else {
      int64_t mul = 1;
      for (int i = 1; i < childLevel; i++) mul *= 4;
      splitAll(0, lv[0]->nc, mul, bounds);
    }
    B.buildChunks(bounds);
    // Faces come in sibling groups of 4 (and 16), so groups can be drawn as their parent quad.
    if (A.quads) B.lods = childLevel >= 2 && lv[childLevel - 2]->quads ? 3 : 2;
    for (int d = 4, k = 2; k <= 3; d *= 4, k++)
      for (auto &c : B.ch) if (c.f0 % d || c.f1 % d) B.lods = std::min(B.lods, k - 1);
    B.P.alloc(nv);
    B.D.zalloc(nv);
    B.M.zalloc(nv);
    return sp;
  }
  static void splitAll(int a, int b, int64_t mul, std::vector<int> &out) { splitRange(a, b, mul, out); }
  static void splitRange2(int nf, int level, std::vector<int> &out) {
    int64_t mul = 1;
    for (int i = 0; i < level; i++) mul *= 4;
    splitRange(0, nf, mul, out);
  }
  void pushLevel(std::shared_ptr<Level> b) {
    lv.push_back(b);
    int l = nl() - 1;
    b->stale = true;
    b->maskStale = false;
    interpMask(l);
    encodeDirty(l - 1);
    decode(l);
    cur = l;
  }
  void divide() {
    setLevel(nl() - 1);
    freshen();
    auto b = makeChild(L(), nl());
    pushLevel(b);
    Undo u;
    u.kind = Undo::LEVEL;
    push(std::move(u));
    version++;
  }
  void takeTopLevel(Undo &u) {
    int l = nl() - 1;
    setLevel(l - 1);
    if (lv[l]->stale) { /* detail is in D; decoded again when the level returns */ }
    for (auto &y : ls.layers)
      if ((int)y.data->lv.size() > l) {
        u.lvlLayers.push_back({y.data, std::move(y.data->lv[l])});
        y.data->lv.resize(l);
      }
    u.lvl = lv[l];
    lv.pop_back();
  }
  void restoreTopLevel(Undo &u) {
    setLevel(nl() - 1);
    lv.push_back(u.lvl);
    int l = nl() - 1;
    for (auto &p : u.lvlLayers) {
      if ((int)p.first->lv.size() <= l) p.first->lv.resize(l + 1);
      p.first->lv[l] = std::move(p.second);
    }
    u.lvlLayers.clear();
    u.lvl.reset();
    lv[l]->stale = true;
    setLevel(l);
  }
  void deleteHigher() {
    bool chain = false;
    while (nl() - 1 > cur) {
      int keep = cur;
      Undo u;
      u.kind = Undo::LEVEL;
      u.back = keep;
      u.chain = chain;
      chain = true;
      setLevel(nl() - 1);
      takeTopLevel(u);
      push(std::move(u));
      setLevel(keep);
    }
    version++;
  }

  // ---------------------------------------------------------------- undo
  void push(Undo &&u) {
    redo.clear();
    undo.push_back(std::move(u));
    size_t s = 0;
    for (auto &x : undo) s += x.bytes();
    while (s > undoLimit && undo.size() > 1) { s -= undo.front().bytes(); undo.pop_front(); }
  }
  void swapUndo(Undo &u) {
    version++;
    if (u.kind == Undo::STROKE) {
      setLevel(u.level);
      Level &B = L();
      if (u.ld) u.ld->at(cur, B.ch.size());
      bool pos = false;
      for (auto &k : u.uc) pos |= !k.P.empty();
      pfor((int)u.uc.size(), 1, [&](int i) {
        UChunk &k = u.uc[i];
        Chunk &c = B.ch[k.c];
        if (!k.P.empty()) std::swap_ranges(k.P.p, k.P.p + k.P.n, B.P.p + c.v0);
        if (!k.M.empty()) std::swap_ranges(k.M.p, k.M.p + k.M.n, B.M.p + c.v0);
        if (k.hasL) std::swap(k.L, u.ld->lv[cur][k.c]);
        else if (!k.P.empty()) B.dirtyD[k.c] = 1;
      });
      for (int c : u.redraw) B.draw[c] = 1;
      if (pos) changedAt(cur);
      else maskChanged();
    } else if (u.kind == Undo::LAYERS) {
      // Same level as the original change, so coarse levels follow it back the same way.
      setLevel(std::min(u.level, nl() - 1));
      if (u.pure) {
        for (int l = 0; l < nl(); l++) encodeDirty(l);
        if (u.ld) { bake(*u.ld, u.baked ? -1.0f : 1.0f); u.baked = !u.baked; }
        std::swap(ls, u.ls);
      } else {
        LayerState now = ls;
        applyState(u.ls);
        u.ls = std::move(now);
      }
    } else {
      if (u.lvl) {
        restoreTopLevel(u);
        if (u.back >= 0) setLevel(u.back);
      }
      else takeTopLevel(u);
    }
  }
  bool doUndo() {
    if (undo.empty() || active) return false;
    for (bool more = true; more && !undo.empty();) {
      more = undo.back().chain;
      swapUndo(undo.back());
      redo.push_back(std::move(undo.back()));
      undo.pop_back();
    }
    return true;
  }
  bool doRedo() {
    if (redo.empty() || active) return false;
    do {
      swapUndo(redo.back());
      undo.push_back(std::move(redo.back()));
      redo.pop_back();
    } while (!redo.empty() && redo.back().chain);
    return true;
  }
  void maskChanged() {
    L().maskTouched = true;
    if (cur + 1 < nl()) lv[cur + 1]->maskStale = true;
    version++;
  }

  // ---------------------------------------------------------------- layer operations
  // P += ds * F * layer on allocated chunks of the current level.
  void addLayer(const std::vector<std::pair<LayerData *, float>> &ds) {
    Level &B = L();
    int l = cur;
    std::vector<uint8_t> hit(B.ch.size(), 0);
    pfor((int)B.ch.size(), 1, [&](int c) {
      Chunk &k = B.ch[c];
      thread_local std::vector<V3> sum;
      bool any = false;
      for (auto &d : ds) {
        if ((int)d.first->lv.size() <= l || (int)d.first->lv[l].size() <= c || d.first->lv[l][c].empty()) continue;
        const V3 *q = d.first->lv[l][c].p;
        int n = k.v1 - k.v0;
        if (!any) { sum.assign(n, V3{0, 0, 0}); any = true; }
        for (int i = 0; i < n; i++) sum[i] += q[i] * d.second;
      }
      if (!any) return;
      hit[c] = 1;
      if (l == 0) for (int v = k.v0; v < k.v1; v++) B.P[v] += sum[v - k.v0];
      else {
        Level &A = *lv[l - 1];
        for (int v = k.v0; v < k.v1; v++) {
          V3 d = sum[v - k.v0];
          if (d.x != 0 || d.y != 0 || d.z != 0) B.P[v] += evalFrame(A, A.P.p, A.N.p, B.src[v]).toWorld(d);
        }
      }
    });
    for (size_t c = 0; c < hit.size(); c++)
      if (hit[c]) B.draw[c] = 1;
    // A chunk also redraws when a chunk owning its border vertices moved.
    pfor((int)B.ch.size(), 1, [&](int c) {
      if (hit[c]) return;
      int prev = -1, pc = -1;
      for (int v : B.ch[c].foreign) {
        if (pc < 0 || v >= B.ch[pc].v1 || v < B.ch[pc].v0) pc = B.chunkOf(v);
        if (pc != prev && hit[pc]) { B.draw[c] = 1; return; }
        prev = pc;
      }
    });
    changedAt(cur);
  }
  void applyState(const LayerState &to) {
    std::unordered_map<LayerData *, float> d;
    for (auto &y : ls.layers) d[y.data.get()] -= y.eff();
    for (auto &y : to.layers) d[y.data.get()] += y.eff();
    std::vector<std::pair<LayerData *, float>> ds;
    for (auto &p : d) if (std::fabs(p.second) > 0) ds.push_back(p);
    LayerState keep = ls;  // keep data alive
    int lo = nl(), home = cur;
    for (auto &p : ds)
      for (int l = 0; l < nl(); l++) if (p.first->has(l)) { lo = std::min(lo, l); break; }
    if (lo > home) {
      for (int l = home; l < nl(); l++) encodeDirty(l);
      ls = to;
      if (lo < nl()) lv[lo]->stale = true;
      version++;
      return;
    }
    setLevel(lo);
    for (int l = lo; l <= home; l++) {
      if (l > lo) { ls = keep; upWithDelta(l, to); }
      else { encodeDirty(l); ls = to; addLayer(ds); }
    }
    ls = to;
    for (int l = home + 1; l < nl(); l++)
      for (auto &p : ds) if (p.first->has(l)) lv[l]->stale = true;
    version++;
  }
  void upWithDelta(int l, const LayerState &to) {
    // D is already clean here (down() encoded it), so decoding with the new state is exact.
    ls = to;
    lv[l]->stale = true;
    up();
  }
  void layerOp(int tag, const std::function<void(LayerState &)> &f) {
    LayerState to = ls;
    f(to);
    bool merge = tag && !undo.empty() && redo.empty() && undo.back().kind == Undo::LAYERS && undo.back().tag == tag && undo.back().level == cur;
    if (!merge) {
      Undo u;
      u.kind = Undo::LAYERS;
      u.level = cur;
      u.ls = ls;
      u.tag = tag;
      push(std::move(u));
    }
    applyState(to);
  }
  int findLayer(int uid) {
    for (size_t i = 0; i < ls.layers.size(); i++) if (ls.layers[i].uid == uid) return (int)i;
    return -1;
  }
  void mergeDown(int uid) {
    int i = findLayer(uid);
    if (i < 0) return;
    for (int l = 0; l < nl(); l++) encodeDirty(l);
    Undo u;
    u.kind = Undo::LAYERS;
    u.level = cur;
    u.ls = ls;
    Layer top = ls.layers[i];
    auto combine = [&](LayerData &out, const LayerData &in, float s) {
      if (s == 0) return;
      for (int l = 0; l < (int)in.lv.size() && l < nl(); l++) {
        auto &o = out.at(l, lv[l]->ch.size());
        pfor((int)in.lv[l].size(), 1, [&](int c) {
          auto &b = in.lv[l][c];
          if (b.empty()) return;
          if (o[c].empty()) o[c].zalloc(b.n);
          for (size_t k = 0; k < b.n; k++) o[c][k] += b[k] * s;
        });
      }
    };
    auto nd = std::make_shared<LayerData>();
    combine(*nd, *top.data, top.eff());
    if (i > 0) {
      Layer &b = ls.layers[i - 1];
      combine(*nd, *b.data, b.eff());
      b.data = nd;
      b.strength = 1;
      b.visible = true;
    }
    else { bake(*nd, 1); u.ld = nd; u.baked = true; }  // nothing below: fold into the base detail
    u.pure = true;
    ls.layers.erase(ls.layers.begin() + i);
    if (ls.recUid == uid) ls.recUid = 0;
    push(std::move(u));
    version++;
  }
  void bake(const LayerData &d, float s) {
    for (int l = 0; l < nl() && l < (int)d.lv.size(); l++) {
      Level &B = *lv[l];
      pfor((int)d.lv[l].size(), 1, [&](int c) {
        auto &b = d.lv[l][c];
        for (size_t k = 0; k < b.n; k++) B.D[B.ch[c].v0 + k] += b[k] * s;
      });
    }
  }

  // ---------------------------------------------------------------- raycast
  Hit raycast(V3 o, V3 d) {
    Level &B = L();
    V3 inv{1 / d.x, 1 / d.y, 1 / d.z};
    std::vector<std::pair<float, int>> cand;
    for (int i = 0; i < (int)B.ch.size(); i++) {
      auto &c = B.ch[i];
      float x0 = (c.lo.x - o.x) * inv.x, x1 = (c.hi.x - o.x) * inv.x;
      float y0 = (c.lo.y - o.y) * inv.y, y1 = (c.hi.y - o.y) * inv.y;
      float z0 = (c.lo.z - o.z) * inv.z, z1 = (c.hi.z - o.z) * inv.z;
      float a = std::max({std::min(x0, x1), std::min(y0, y1), std::min(z0, z1), 0.0f});
      float b = std::min({std::max(x0, x1), std::max(y0, y1), std::max(z0, z1)});
      if (a <= b * 1.00001f + 1e-6f) cand.push_back({a, i});
    }
    std::sort(cand.begin(), cand.end());
    std::vector<Hit> hits(cand.size());
    std::atomic<float> best{1e30f};
    pfor((int)cand.size(), 1, [&](int q) {
      if (cand[q].first > best.load(std::memory_order_relaxed)) return;
      Chunk &c = B.ch[cand[q].second];
      Hit h;
      auto test = [&](int f, int i0, int i1, int i2) {
        V3 a = B.P[i0], e1 = B.P[i1] - a, e2 = B.P[i2] - a, p = cross(d, e2);
        float det = dot(e1, p);
        if (det == 0) return;
        float id = 1 / det;
        V3 s = o - a;
        float u = dot(s, p) * id;
        if (u < -1e-5f || u > 1.00001f) return;
        V3 qv = cross(s, e1);
        float v = dot(d, qv) * id;
        if (v < -1e-5f || u + v > 1.00001f) return;
        float t = dot(e2, qv) * id;
        if (t > 0 && t < h.t) {
          h.t = t;
          h.ok = true;
          h.face = f;
          h.n = B.N[i0] * (1 - u - v) + B.N[i1] * u + B.N[i2] * v;
        }
      };
      for (int f = c.f0; f < c.f1; f++) forTris(B, f, [&](int a, int b, int e) { test(f, a, b, e); });
      if (h.ok) {
        float cu = best.load();
        while (h.t < cu && !best.compare_exchange_weak(cu, h.t)) {}
        hits[q] = h;
      }
    });
    Hit r;
    for (auto &h : hits) if (h.ok && h.t < r.t) r = h;
    if (r.ok) {
      r.p = o + d * r.t;
      r.n = norm(r.n);
    }
    return r;
  }
  template <class F> static void forTris(const Level &B, int f, F &&fn) {
    if (!B.tri.empty()) {
      for (int t = B.trio[f]; t < B.trio[f + 1]; t++) fn(B.tri[t * 3], B.tri[t * 3 + 1], B.tri[t * 3 + 2]);
      return;
    }
    int s = B.fbeg(f), n = B.fend(f) - s;
    for (int i = 1; i + 1 < n; i++) fn(B.fv[s], B.fv[s + i], B.fv[s + i + 1]);
  }
  bool rayAt(float x, float y, V3 &o, V3 &d) {
    V3 a = ivp.persp({2 * x / w - 1, 2 * y / h - 1, -1});
    V3 b = ivp.persp({2 * x / w - 1, 2 * y / h - 1, 0.99f});
    o = a;
    d = norm(b - a);
    return std::isfinite(o.x) && std::isfinite(d.x);
  }
  float radiusAt(V3 p, float px) {
    V3 q = vp.persp(p);
    V3 e = ivp.persp({q.x + 2 * px / w, q.y, q.z});
    return len(e - p);
  }

  // ---------------------------------------------------------------- brushes
  static float fall(int type, float t) {  // t = 1 at centre, 0 at rim
    switch (type) {
      case F_SPHERE: return std::sqrt(std::max(0.0f, 1 - (1 - t) * (1 - t)));
      case F_SHARP: return t * t;
      case F_LINEAR: return t;
      default: return t * t * (3 - 2 * t);
    }
  }
  std::vector<int> chunksIn(const Dab *d, int nd) {
    Level &B = L();
    std::vector<int> r;
    for (int i = 0; i < (int)B.ch.size(); i++) {
      auto &c = B.ch[i];
      for (int k = 0; k < nd; k++) {
        float q = d[k].r + 2 * B.edgeLen;
        float dx = std::max({c.lo.x - d[k].c.x, 0.0f, d[k].c.x - c.hi.x});
        float dy = std::max({c.lo.y - d[k].c.y, 0.0f, d[k].c.y - c.hi.y});
        float dz = std::max({c.lo.z - d[k].c.z, 0.0f, d[k].c.z - c.hi.z});
        if (dx * dx + dy * dy + dz * dz <= q * q) { r.push_back(i); break; }
      }
    }
    return r;
  }
  // Slots are assigned serially, the copies are made inside the parallel tasks.
  void prepareTouch(const std::vector<int> &cs) {
    for (int c : cs)
      if (slot[c] < 0) {
        slot[c] = (int)rec.uc.size();
        rec.uc.emplace_back();
        rec.uc.back().c = c;
      }
  }
  void saveP(int c) {
    UChunk &u = rec.uc[slot[c]];
    if (!u.P.empty()) return;
    Chunk &k = L().ch[c];
    u.P.alloc(k.v1 - k.v0);
    std::memcpy(u.P.p, L().P.p + k.v0, u.P.bytes());
  }
  void saveM(int c) {
    UChunk &u = rec.uc[slot[c]];
    if (!u.M.empty()) return;
    Chunk &k = L().ch[c];
    u.M.alloc(k.v1 - k.v0);
    std::memcpy(u.M.p, L().M.p + k.v0, u.M.bytes());
  }
  void markDraw(const std::vector<int> &cs) {
    Level &B = L();
    for (int c : cs) { B.draw[c] = 1; strokeDraw[c] = 1; }
    // Later dabs of the same frame need current normals and bounds. 2: only the upload is left.
    if (bp.type != B_MOVE && bp.type != B_MASK) {
      refresh(cs);
      for (int c : cs) B.draw[c] = 2;
    }
  }

  void areaSample(const std::vector<int> &cs, const Dab &d, V3 &c, V3 &n) {
    Level &B = L();
    float r = d.r * 0.5f, r2 = r * r;
    std::vector<std::pair<V3, V3>> s(cs.size());
    std::vector<int> cnt(cs.size(), 0);
    pfor((int)cs.size(), 1, [&](int i) {
      Chunk &k = B.ch[cs[i]];
      V3 p{0, 0, 0}, q{0, 0, 0};
      int m = 0;
      for (int v = k.v0; v < k.v1; v++) {
        V3 e = B.P[v] - d.c;
        if (len2(e) < r2 && dot(B.N[v], d.n) > 0) { p += e; q += B.N[v]; m++; }
      }
      s[i] = {p, q};
      cnt[i] = m;
    });
    V3 p{0, 0, 0}, q{0, 0, 0};
    int m = 0;
    for (size_t i = 0; i < cs.size(); i++) { p += s[i].first; q += s[i].second; m += cnt[i]; }
    c = m ? d.c + p * (1.0f / m) : d.c;
    n = norm(q, d.n);
  }

  void applyDab(V3 c, V3 n, float r, float str) {
    Level &B = L();
    Dab d[2];
    d[0] = {c, n, r, str, c};
    int nd = 1;
    auto mirror = [](V3 p) { return V3{-p.x, p.y, p.z}; };
    if (bp.symX) nd = 2;
    d[1] = {mirror(c), mirror(n), r, str, mirror(c)};
    std::vector<int> cs = chunksIn(d, nd);
    if (cs.empty()) return;
    int type = bp.type;
    if (type == B_DRAW || type == B_CLAY || type == B_CREASE) {
      V3 ac, an;
      areaSample(cs, d[0], ac, an);
      d[0].n = an;
      d[0].aux = ac;
      d[1].n = mirror(an);
      d[1].aux = mirror(ac);
    }
    prepareTouch(cs);
    float sgn = bp.invert ? -1.0f : 1.0f, r2 = r * r, ir = 1 / r;
    int fo = bp.falloff;
    if (type == B_SMOOTH) { smooth(cs, d, nd); return; }
    float amp = str * r * 0.1f;
    pfor((int)cs.size(), 1, [&](int i) {
      int ci = cs[i];
      Chunk &k = B.ch[ci];
      bool saved = false;
      for (int v = k.v0; v < k.v1; v++) {
        V3 p = B.P[v], sum{0, 0, 0}, first{0, 0, 0};
        float wt = 0, wm = 0;
        for (int q = 0; q < nd; q++) {
          V3 e = p - d[q].c;
          float l2 = len2(e);
          if (l2 >= r2) continue;
          float w1 = fall(fo, 1 - std::sqrt(l2) * ir);
          if (w1 <= 0) continue;
          V3 o{0, 0, 0};
          V3 dn = d[q].n;
          switch (type) {
            case B_DRAW: o = dn * (sgn * amp * w1); break;
            case B_INFLATE: o = B.N[v] * (sgn * amp * w1); break;
            case B_CLAY: {
              // Fill towards a plane raised above the local average surface.
              float ht = dot(p - d[q].aux, dn), pl = sgn * str * r * 0.25f;
              float g = sgn > 0 ? std::max(0.0f, pl - ht) : std::min(0.0f, pl - ht);
              o = dn * (g * w1 * 0.4f);
              break;
            }
            case B_CREASE: {
              float al = dot(e, dn);
              V3 side = e - dn * al;
              o = side * (-0.25f * str * w1 * w1) + dn * (-sgn * amp * w1 * w1);
              break;
            }
            default: break;
          }
          if (q == 0) first = o; else sum = o;
          wt += w1;
          wm = std::max(wm, w1);
        }
        if (wt <= 0) continue;
        if (!saved) {
          if (type == B_MASK) saveM(ci); else saveP(ci);
          saved = true;
        }
        if (type == B_MASK) {
          B.M[v] = std::clamp(B.M[v] + sgn * wm * str, 0.0f, 1.0f);
          continue;
        }
        B.P[v] = p + (first + sum) * ((wm / wt) * (1 - B.M[v]));
      }
    });
    markDraw(cs);
  }

  void smooth(const std::vector<int> &cs, const Dab *d, int nd) {
    Level &B = L();
    float r = d[0].r, r2 = r * r, ir = 1 / r, str = d[0].s;
    int iters = 1 + (int)(str * 3);
    if (smoothTmp.size() < cs.size()) smoothTmp.resize(cs.size());
    smoothN.assign(cs.size(), 0);
    for (int it = 0; it < iters; it++) {
      pfor((int)cs.size(), 1, [&](int i) {
        Chunk &k = B.ch[cs[i]];
        auto &tmp = smoothTmp[i];
        if ((int)tmp.n < k.v1 - k.v0) tmp.alloc(k.v1 - k.v0);
        int m = 0;
        for (int v = k.v0; v < k.v1; v++) {
          V3 p = B.P[v];
          float l2 = len2(p - d[0].c);
          if (nd > 1) l2 = std::min(l2, len2(p - d[1].c));
          if (l2 >= r2) continue;
          float w1 = fall(bp.falloff, 1 - std::sqrt(l2) * ir) * str * (1 - B.M[v]);
          if (w1 <= 0) continue;
          int a = B.vno[v], b = B.vno[v + 1], cnt = 0;
          bool bnd = B.vfo[v + 1] - B.vfo[v] != b - a;
          V3 s{0, 0, 0};
          for (int q = a; q < b; q++) {
            int u = B.vn[q];
            if (bnd && B.vfo[u + 1] - B.vfo[u] == B.vno[u + 1] - B.vno[u]) continue;
            s += B.P[u];
            cnt++;
          }
          if (!cnt) continue;
          tmp[m++] = {v, p + (s * (1.0f / cnt) - p) * w1};
        }
        smoothN[i] = m;
      });
      pfor((int)cs.size(), 1, [&](int i) {
        if (!smoothN[i]) return;
        saveP(cs[i]);
        for (int m = 0; m < smoothN[i]; m++) B.P[smoothTmp[i][m].first] = smoothTmp[i][m].second;
      });
    }
    markDraw(cs);
  }

  void moveBegin() {
    Level &B = L();
    Dab d[2];
    d[0] = {grab.p, grab.n, grabR, 1, {}};
    d[1] = {{-grab.p.x, grab.p.y, grab.p.z}, grab.n, grabR, 1, {}};
    int nd = bp.symX ? 2 : 1;
    grabChunks = chunksIn(d, nd);
    prepareTouch(grabChunks);
    grabW.clear();
    grabW.resize(grabChunks.size());
    float r2 = grabR * grabR;
    pfor((int)grabChunks.size(), 1, [&](int i) {
      Chunk &k = B.ch[grabChunks[i]];
      int n = k.v1 - k.v0;
      Buf<float> wb((size_t)n * 2);
      bool any = false;
      for (int j = 0; j < n; j++) {
        float a[2] = {0, 0};
        for (int q = 0; q < nd; q++) {
          float l2 = len2(B.P[k.v0 + j] - d[q].c);
          if (l2 < r2) a[q] = fall(bp.falloff, 1 - std::sqrt(l2) / grabR);
        }
        float s = a[0] + a[1];
        if (s > 0) {
          float f = std::max(a[0], a[1]) / s * (1 - B.M[k.v0 + j]);
          a[0] *= f;
          a[1] *= f;
          any = true;
        }
        wb[2 * j] = a[0];
        wb[2 * j + 1] = a[1];
      }
      if (any) { saveP(grabChunks[i]); grabW[i] = std::move(wb); }
    });
  }
  void moveTo(V3 delta) {
    Level &B = L();
    V3 m{-delta.x, delta.y, delta.z};
    pfor((int)grabChunks.size(), 1, [&](int i) {
      if (grabW[i].empty()) return;
      int c = grabChunks[i];
      Chunk &k = B.ch[c];
      const V3 *o = rec.uc[slot[c]].P.p;
      const float *g = grabW[i].p;
      for (int j = 0; j < k.v1 - k.v0; j++) {
        float a = g[2 * j], b = g[2 * j + 1];
        if (a > 0 || b > 0) B.P[k.v0 + j] = o[j] + (delta * a + m * b);
      }
    });
    markDraw(grabChunks);
  }

  // ---------------------------------------------------------------- strokes
  bool strokeBegin(const BrushParams &b) {
    if (active) strokeEnd(false);
    bp = b;
    bp.type = std::clamp(bp.type, 0, (int)B_COUNT - 1);
    bp.size = std::max(1.0f, bp.size);
    active = true;
    haveLast = false;
    carry = 0;
    dabs = 0;
    rec = Undo();
    rec.level = cur;
    slot.assign(L().ch.size(), -1);
    strokeDraw.assign(L().ch.size(), 0);
    grab = Hit();
    grabChunks.clear();
    return true;
  }
  void setView(const float *m, const float *inv, float W, float H) {
    std::memcpy(vp.m, m, 64);
    std::memcpy(ivp.m, inv, 64);
    w = W;
    h = H;
  }
  bool dabAt(float x, float y, float pr) {
    V3 o, d;
    if (!rayAt(x, y, o, d)) return false;
    Hit hit = raycast(o, d);
    if (!hit.ok) return false;
    if (dot(hit.n, d) > 0) hit.n = hit.n * -1.0f;
    float sz = bp.size * (1 - bp.pressureSize * (1 - pr));
    float r = radiusAt(hit.p, std::max(1.0f, sz));
    float s = bp.strength * (1 - bp.pressureStrength * (1 - pr));
    if (!(r > 0) || !std::isfinite(r)) return false;
    applyDab(hit.p, hit.n, r, s);
    dabs++;
    return true;
  }
  // Returns number of dabs applied by this sample.
  int strokeSample(float x, float y, float pr) {
    if (!active) return 0;
    int before = dabs;
    if (bp.type == B_MOVE) {
      if (!grab.ok) {
        if (haveLast) return 0;
        haveLast = true;
        V3 o, d;
        if (!rayAt(x, y, o, d)) return 0;
        grab = raycast(o, d);
        if (!grab.ok) return 0;
        grabR = radiusAt(grab.p, bp.size);
        grabZ = vp.persp(grab.p).z;
        moveBegin();
        dabs++;
      } else {
        V3 q = ivp.persp({2 * x / w - 1, 2 * y / h - 1, grabZ});
        moveTo((q - grab.p) * bp.strength);
        dabs++;
      }
      return dabs - before;
    }
    if (!haveLast) {
      haveLast = true;
      lastX = x; lastY = y; lastP = pr;
      dabAt(x, y, pr);
      return dabs - before;
    }
    float dx = x - lastX, dy = y - lastY, dist = std::sqrt(dx * dx + dy * dy);
    float step = std::max(1.0f, bp.spacing * 2 * bp.size);
    float at = step - carry;
    while (at <= dist) {
      float t = at / dist;
      dabAt(lastX + dx * t, lastY + dy * t, lastP + (pr - lastP) * t);
      at += step;
    }
    carry = dist - (at - step);
    lastX = x; lastY = y; lastP = pr;
    return dabs - before;
  }
  int strokeEnd(bool cancel) {
    if (!active) return 0;
    active = false;
    Level &B = L();
    Layer *y = bp.type == B_MASK ? nullptr : recording();
    // Drop chunks that were only tested.
    std::vector<UChunk> keep;
    for (auto &u : rec.uc) if (!u.P.empty() || !u.M.empty()) keep.push_back(std::move(u));
    rec.uc = std::move(keep);
    for (int c = 0; c < (int)strokeDraw.size(); c++) if (strokeDraw[c]) rec.redraw.push_back(c);
    grabW.clear();
    if (rec.uc.empty()) { rec = Undo(); return 0; }
    if (cancel) {
      swapUndo(rec);
      rec = Undo();
      return 0;
    }
    if (bp.type == B_MASK) maskChanged();
    else {
      if (y) {
        rec.ld = y->data;
        auto &cd = y->data->at(cur, B.ch.size());
        float inv = 1.0f / (y->eff() != 0 ? y->eff() : 1.0f);
        pfor((int)rec.uc.size(), 1, [&](int i) {
          UChunk &u = rec.uc[i];
          Chunk &k = B.ch[u.c];
          int n = k.v1 - k.v0;
          u.hasL = true;
          Buf<V3> nw(n);
          bool had = !cd[u.c].empty();
          for (int j = 0; j < n; j++) {
            V3 d = B.P[k.v0 + j] - u.P[j];
            if (d.x != 0 || d.y != 0 || d.z != 0) {
              if (cur) d = evalFrame(*lv[cur - 1], lv[cur - 1]->P.p, lv[cur - 1]->N.p, B.src[k.v0 + j]).toLocal(d);
              d = d * inv;
            }
            nw[j] = had ? cd[u.c][j] + d : d;
          }
          u.L = std::move(cd[u.c]);
          cd[u.c] = std::move(nw);
        });
      } else
        for (auto &u : rec.uc) B.dirtyD[u.c] = 1;
      changedAt(cur);
    }
    int n = (int)rec.uc.size();
    push(std::move(rec));
    rec = Undo();
    return n;
  }

  // Recompute normals and bounds of flagged chunks, and list them for upload.
  int updateDraw(int *out) {
    Level &B = L();
    std::vector<int> cs, stale;
    for (int c = 0; c < (int)B.ch.size(); c++)
      if (B.draw[c]) { cs.push_back(c); if (B.draw[c] == 1) stale.push_back(c); }
    refresh(stale);
    for (size_t i = 0; i < cs.size(); i++) { out[i] = cs[i]; B.draw[cs[i]] = 0; }
    return (int)cs.size();
  }
  void refresh(const std::vector<int> &cs) {
    Level &B = L();
    pfor((int)cs.size(), 1, [&](int i) { B.faceNormals(B.ch[cs[i]].f0, B.ch[cs[i]].f1); B.chunkCone(cs[i]); });
    pfor((int)cs.size(), 1, [&](int i) { B.vertexNormals(B.ch[cs[i]].v0, B.ch[cs[i]].v1); B.chunkBounds(cs[i]); });
  }

  // ---------------------------------------------------------------- mask operations
  void maskOp(int op) {  // 0 clear, 1 invert, 2 fill
    if (active) return;
    Level &B = L();
    rec = Undo();
    rec.level = cur;
    int n = (int)B.ch.size();
    std::vector<uint8_t> ch(n, 0);
    rec.uc.resize(n);
    pfor(n, 1, [&](int c) {
      Chunk &k = B.ch[c];
      bool any = op == 1;
      for (int v = k.v0; v < k.v1 && !any; v++) any = B.M[v] != (op == 2 ? 1.0f : 0.0f);
      if (!any) return;
      ch[c] = 1;
      UChunk &u = rec.uc[c];
      u.c = c;
      u.M.alloc(k.v1 - k.v0);
      std::memcpy(u.M.p, B.M.p + k.v0, u.M.bytes());
      for (int v = k.v0; v < k.v1; v++) B.M[v] = op == 0 ? 0.0f : op == 2 ? 1.0f : 1 - B.M[v];
    });
    std::vector<UChunk> keep;
    for (int c = 0; c < n; c++)
      if (ch[c]) keep.push_back(std::move(rec.uc[c]));
    if (keep.empty()) { rec = Undo(); return; }
    rec.uc = std::move(keep);
    for (int c = 0; c < n; c++) { rec.redraw.push_back(c); B.draw[c] = 1; }
    maskChanged();
    push(std::move(rec));
    rec = Undo();
  }
};

// -------------------------------------------------------------------- creation

static void orderFaces(const V3 *cen, int nf, Buf<int> &ord, int leaf) {
  ord.alloc(nf);
  for (int i = 0; i < nf; i++) ord[i] = i;
  std::vector<std::pair<int, int>> cur{{0, nf}};
  auto axisOf = [&](int a, int b) {
    V3 lo{1e30f, 1e30f, 1e30f}, hi{-1e30f, -1e30f, -1e30f};
    for (int i = a; i < b; i++) {
      V3 p = cen[ord[i]];
      lo = {std::min(lo.x, p.x), std::min(lo.y, p.y), std::min(lo.z, p.z)};
      hi = {std::max(hi.x, p.x), std::max(hi.y, p.y), std::max(hi.z, p.z)};
    }
    V3 e = hi - lo;
    return e.x >= e.y && e.x >= e.z ? 0 : e.y >= e.z ? 1 : 2;
  };
  auto split = [&](int a, int b) {
    int ax = axisOf(a, b), m = a + (b - a) / 2;
    std::nth_element(ord.p + a, ord.p + m, ord.p + b, [&](int i, int j) {
      float x = (&cen[i].x)[ax], y = (&cen[j].x)[ax];
      return x < y || (x == y && i < j);
    });
    return m;
  };
  while (cur.size() < 256) {
    std::vector<std::pair<int, int>> nx(cur.size() * 2);
    bool any = false;
    pfor((int)cur.size(), 1, [&](int i) {
      auto [a, b] = cur[i];
      if (b - a > leaf) { int m = split(a, b); nx[2 * i] = {a, m}; nx[2 * i + 1] = {m, b}; }
      else { nx[2 * i] = {a, b}; nx[2 * i + 1] = {b, b}; }
    });
    for (auto &r : nx) any |= r.second - r.first > leaf;
    cur = std::move(nx);
    if (!any) break;
  }
  pfor((int)cur.size(), 1, [&](int i) {
    std::vector<std::pair<int, int>> st{cur[i]};
    while (!st.empty()) {
      auto [a, b] = st.back();
      st.pop_back();
      if (b - a <= leaf) continue;
      int m = split(a, b);
      st.push_back({a, m});
      st.push_back({m, b});
    }
  });
}

static void finishBase(Session &s) {
  Level &B = *s.lv[0];
  B.buildVertexFaces();
  B.buildNeighbours();
  std::vector<int> bounds{0};
  Session::splitRange(0, B.nf, 1, bounds);
  B.buildChunks(bounds);
}

static Session *createSession(const float *co, int nv, const int *cv, const int *foff, int nf, const int *tri, int ntri, const int *triFace) {
  auto s = std::make_unique<Session>();
  s->lv.push_back(std::make_shared<Level>());
  Level &B = *s->lv[0];
  int nc = foff[nf];
  s->blV = nv; s->blF = nf; s->blC = nc;
  B.nv = nv; B.nf = nf; B.nc = nc;
  std::atomic<bool> q{true}, bad{false};
  pblocks(nf, 65536, [&](int64_t a, int64_t b) {
    for (int64_t f = a; f < b; f++) {
      int n = foff[f + 1] - foff[f];
      if (n != 4) q = false;
      if (n < 3) bad = true;
    }
  });
  pblocks(nc, 65536, [&](int64_t a, int64_t b) { for (int64_t c = a; c < b; c++) if (cv[c] < 0 || cv[c] >= nv) bad = true; });
  if (bad) throw std::runtime_error("mesh has invalid faces");
  B.quads = q;
  const V3 *P = (const V3 *)co;
  Buf<V3> cen(nf);
  pblocks(nf, 65536, [&](int64_t a, int64_t b) {
    for (int64_t f = a; f < b; f++) {
      V3 t{0, 0, 0};
      int n = foff[f + 1] - foff[f];
      for (int c = foff[f]; c < foff[f + 1]; c++) t += P[cv[c]];
      cen[f] = t * (1.0f / n);
    }
  });
  orderFaces(cen.p, nf, B.origF, nf > 200000 ? 256 : 1);
  B.fv.alloc(nc);
  B.origC.alloc(nc);
  if (!B.quads) {
    B.foff.alloc(nf + 1);
    B.foff[0] = 0;
    for (int f = 0; f < nf; f++) B.foff[f + 1] = B.foff[f] + foff[B.origF[f] + 1] - foff[B.origF[f]];
  }
  pblocks(nf, 65536, [&](int64_t a, int64_t b) {
    for (int64_t f = a; f < b; f++) {
      int o = foff[B.origF[f]], d = B.fbeg((int)f), n = B.fend((int)f) - d;
      for (int i = 0; i < n; i++) { B.fv[d + i] = cv[o + i]; B.origC[d + i] = o + i; }
    }
  });
  Buf<int> m = B.renumber(nv);
  B.origV.alloc(nv);
  for (int o = 0; o < nv; o++) B.origV[m[o]] = o;
  if (tri && ntri) {
    // Blender's own triangulation, needed for concave ngons.
    std::vector<int> first(nf + 1, 0);
    for (int t = 0; t < ntri; t++) first[triFace[t] + 1]++;
    for (int f = 0; f < nf; f++) first[f + 1] += first[f];
    std::vector<int> list(ntri), pos(first.begin(), first.end() - 1);
    for (int t = 0; t < ntri; t++) list[pos[triFace[t]]++] = t;
    B.trio.assign(nf + 1, 0);
    B.tri.reserve((size_t)ntri * 3);
    for (int f = 0; f < nf; f++) {
      int o = B.origF[f];
      for (int k = first[o]; k < first[o + 1]; k++)
        for (int j = 0; j < 3; j++) B.tri.push_back(m[tri[list[k] * 3 + j]]);
      B.trio[f + 1] = (int)B.tri.size() / 3;
    }
  }
  B.P.alloc(nv);
  B.D.alloc(nv);
  B.M.zalloc(nv);
  pblocks(nv, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) B.P[v] = P[B.origV[v]]; });
  finishBase(*s);
  B.measureEdge();
  B.allNormals();
  std::fill(B.dirtyD.begin(), B.dirtyD.end(), 1);
  return s.release();
}

// -------------------------------------------------------------------- serialization

constexpr uint32_t MAGIC = 0x4c43534e, FORMAT = 1;
struct Writer {
  uint8_t *p;
  size_t n = 0;
  void raw(const void *d, size_t b) {
    if (p) { if (b > (1 << 22)) pcopy(p + n, d, b); else std::memcpy(p + n, d, b); }
    n += b;
  }
  template <class T> void v(T x) { raw(&x, sizeof x); }
  template <class T> void buf(const Buf<T> &b) { v<uint64_t>(b.n); raw(b.p, b.bytes()); }
};
struct Reader {
  const uint8_t *p;
  size_t n, at = 0;
  void raw(void *d, size_t b) {
    if (b > n - at) throw std::runtime_error("saved sculpt data is truncated");
    if (b > (1 << 22)) pcopy(d, p + at, b); else std::memcpy(d, p + at, b);
    at += b;
  }
  template <class T> T v() { T x; raw(&x, sizeof x); return x; }
  template <class T> void buf(Buf<T> &b, size_t expect) {
    uint64_t c = v<uint64_t>();
    if (c != expect) throw std::runtime_error("saved sculpt data does not match");
    b.alloc(c);
    raw(b.p, b.bytes());
  }
};

static size_t serialize(Session &s, uint8_t *p) {
  Writer w{p};
  Level &B = *s.lv[0];
  w.v(MAGIC); w.v(FORMAT); w.v<uint64_t>(0);
  w.v(s.blV); w.v(s.blF); w.v(s.blC); w.v<int>(B.quads);
  w.buf(B.fv); w.buf(B.foff); w.buf(B.origF); w.buf(B.origV); w.buf(B.origC);
  w.v<uint64_t>(B.tri.size());
  w.raw(B.tri.data(), B.tri.size() * 4);
  w.raw(B.trio.data(), B.trio.size() * 4);
  w.v(s.nl()); w.v(s.cur); w.v(s.ls.recUid); w.v(s.nextUid);
  for (auto &l : s.lv) {
    w.buf(l->D);
    bool any = false;
    for (size_t i = 0; i < l->M.n && !any; i++) any = l->M[i] != 0;
    w.v<int>(any);
    w.v<int>(l->maskStale);
    w.v<int>(l->maskTouched);
    if (any) w.buf(l->M);
  }
  w.v<int>((int)s.ls.layers.size());
  for (auto &y : s.ls.layers) {
    w.v<int>((int)y.name.size());
    w.raw(y.name.data(), y.name.size());
    w.v(y.strength); w.v<int>(y.visible); w.v(y.uid);
    int nl = std::min((int)y.data->lv.size(), s.nl());
    w.v(nl);
    for (int l = 0; l < nl; l++) {
      auto &d = y.data->lv[l];
      int k = 0;
      for (auto &b : d) k += !b.empty();
      w.v(k);
      for (int c = 0; c < (int)d.size(); c++) if (!d[c].empty()) { w.v(c); w.buf(d[c]); }
    }
  }
  if (p) { uint64_t n = w.n; std::memcpy(p + 8, &n, 8); }
  return w.n;
}

static Session *deserialize(const uint8_t *p, size_t n) {
  Reader r{p, n};
  if (r.v<uint32_t>() != MAGIC) throw std::runtime_error("not NativeSculpt data");
  if (r.v<uint32_t>() != FORMAT) throw std::runtime_error("sculpt data was saved by an incompatible version");
  if (r.v<uint64_t>() > n) throw std::runtime_error("saved sculpt data is truncated");
  auto s = std::make_unique<Session>();
  s->blV = r.v<int>(); s->blF = r.v<int>(); s->blC = r.v<int>();
  s->lv.push_back(std::make_shared<Level>());
  Level &B = *s->lv[0];
  B.quads = r.v<int>() != 0;
  B.nv = s->blV; B.nf = s->blF; B.nc = s->blC;
  if (B.nv <= 0 || B.nf <= 0 || B.nc <= 0) throw std::runtime_error("saved sculpt data is damaged");
  r.buf(B.fv, B.nc);
  r.buf(B.foff, B.quads ? 0 : B.nf + 1);
  r.buf(B.origF, B.nf); r.buf(B.origV, B.nv); r.buf(B.origC, B.nc);
  for (int i = 0; i < B.nc; i++) if (B.fv[i] < 0 || B.fv[i] >= B.nv) throw std::runtime_error("saved sculpt data is damaged");
  uint64_t nt = r.v<uint64_t>();
  if (nt) {
    if (nt * 4 > n) throw std::runtime_error("saved sculpt data is damaged");
    B.tri.resize(nt);
    r.raw(B.tri.data(), nt * 4);
    B.trio.resize(B.nf + 1);
    r.raw(B.trio.data(), B.trio.size() * 4);
  }
  int nl = r.v<int>(), cur = r.v<int>(), rec = r.v<int>();
  s->nextUid = r.v<int>();
  if (nl < 1 || nl > 16 || cur < 0 || cur >= nl) throw std::runtime_error("saved sculpt data is damaged");
  finishBase(*s);
  B.P.alloc(B.nv);
  std::vector<std::pair<int, int>> mf;
  for (int l = 0; l < nl; l++) {
    if (l) s->lv.push_back(s->makeChild(*s->lv[l - 1], l));
    Level &x = *s->lv[l];
    r.buf(x.D, x.nv);
    int any = r.v<int>(), a = r.v<int>(), b = r.v<int>();
    mf.push_back({a, b});
    if (any) r.buf(x.M, x.nv);
    else if (x.M.empty()) x.M.zalloc(x.nv);
    x.stale = true;
  }
  int ny = r.v<int>();
  if (ny < 0 || ny > 100000) throw std::runtime_error("saved sculpt data is damaged");
  for (int i = 0; i < ny; i++) {
    Layer y;
    int k = r.v<int>();
    if (k < 0 || (size_t)k > n) throw std::runtime_error("saved sculpt data is damaged");
    y.name.resize(k);
    r.raw(y.name.data(), k);
    y.strength = r.v<float>(); y.visible = r.v<int>() != 0; y.uid = r.v<int>();
    y.data = std::make_shared<LayerData>();
    int yl = r.v<int>();
    if (yl < 0 || yl > nl) throw std::runtime_error("saved sculpt data is damaged");
    for (int l = 0; l < yl; l++) {
      auto &ch = s->lv[l]->ch;
      auto &d = y.data->at(l, ch.size());
      int m = r.v<int>();
      while (m-- > 0) {
        int c = r.v<int>();
        if (c < 0 || c >= (int)ch.size()) throw std::runtime_error("saved sculpt data is damaged");
        r.buf(d[c], ch[c].v1 - ch[c].v0);
      }
    }
    s->ls.layers.push_back(std::move(y));
  }
  s->ls.recUid = rec;
  s->decode(0);
  s->cur = 0;
  while (s->cur < cur) s->up();
  for (int l = 0; l < nl; l++) { s->lv[l]->maskStale = mf[l].first; s->lv[l]->maskTouched = mf[l].second; }
  return s.release();
}

// -------------------------------------------------------------------- C ABI

template <class F> static auto guard(F &&f, decltype(f()) bad) -> decltype(f()) {
  try { return f(); }
  catch (const std::bad_alloc &) { g_err = "out of memory"; }
  catch (const std::exception &e) { g_err = e.what(); }
  catch (...) { g_err = "unknown error"; }
  return bad;
}
#define S(x) (*(Session *)(x))

API int ns_abi() { return 1; }
API const char *ns_error() { return g_err.c_str(); }
API void ns_init() { if (!g_pool) g_pool = new Pool(); }
API void ns_shutdown() { delete g_pool; g_pool = nullptr; }
API void *ns_create(const float *co, int nv, const int *cv, const int *foff, int nf, const int *tri, int ntri, const int *tf) {
  return guard([&]() -> void * { return createSession(co, nv, cv, foff, nf, tri, ntri, tf); }, nullptr);
}
API void ns_free(void *s) { delete (Session *)s; }
API int64_t ns_serialize(void *s, uint8_t *p) {
  return guard([&]() -> int64_t {
    for (int l = 0; l < S(s).nl(); l++) S(s).encodeDirty(l);
    return (int64_t)serialize(S(s), p);
  }, -1);
}
API void *ns_deserialize(const uint8_t *p, int64_t n) {
  return guard([&]() -> void * { return deserialize(p, (size_t)n); }, nullptr);
}
// nlevels, cur, nv, nf, nchunks, nundo, nredo, nlayers, recUid, active
API void ns_info(void *h, int64_t *o) {
  Session &s = S(h);
  size_t mem = 0;
  for (auto &l : s.lv) mem += l->bytes();
  for (auto &y : s.ls.layers) mem += y.data->bytes();
  size_t um = 0;
  for (auto &u : s.undo) um += u.bytes();
  int64_t v[] = {s.nl(), s.cur, s.L().nv, s.L().nf, (int64_t)s.L().ch.size(), (int64_t)s.undo.size(), (int64_t)s.redo.size(),
                 (int64_t)s.ls.layers.size(), s.ls.recUid, s.active, (int64_t)s.version, (int64_t)mem, (int64_t)um, s.L().nc};
  std::memcpy(o, v, sizeof v);
}
API void ns_set_undo_limit(void *h, int64_t b) { S(h).undoLimit = (size_t)b; }
API void ns_chunk_sizes(void *h, int *nvert) {
  Level &B = S(h).L();
  for (size_t i = 0; i < B.ch.size(); i++) nvert[i] = B.ch[i].v1 - B.ch[i].v0 + (int)B.ch[i].foreign.size();
}
API int ns_lods(void *h) { return S(h).L().lods; }
// Index buffers of all chunks. Each lod step draws groups of 4 sibling faces as their parent quad,
// using the same vertex buffer. Along chunk borders all fine vertices are kept, so neighbouring
// chunks meet without pinholes whatever their lods are. ns_lod_build returns the triangle counts,
// ns_lod_copy the triangles concatenated in chunk order.
static std::vector<std::vector<int>> g_lod;
API int ns_lod_build(void *h, int lod, int *counts) {
  return guard([&] {
    Level &B = S(h).L();
    int nch = (int)B.ch.size();
    std::vector<uint8_t> shared(B.nv, 0);
    for (auto &c : B.ch) for (int v : c.foreign) shared[v] = 1;
    g_lod.assign(nch, {});
    pfor(nch, 1, [&](int i) {
      Chunk &c = B.ch[i];
      auto &o = g_lod[i];
      o.reserve((size_t)c.ntri * 3 >> (2 * lod));
      int own = c.v1 - c.v0;
      auto loc = [&](int v) {
        if (v >= c.v0) return v - c.v0;
        return own + (int)(std::lower_bound(c.foreign.begin(), c.foreign.end(), v) - c.foreign.begin());
      };
      auto put = [&](int a, int b, int e) { o.push_back(loc(a)); o.push_back(loc(b)); o.push_back(loc(e)); };
      if (!lod) for (int f = c.f0; f < c.f1; f++) Session::forTris(B, f, put);
      else {
        int d = 1 << (2 * lod), sub = d / 4;
        for (int f = c.f0; f < c.f1; f += d) {
          // First fine face at corner k: {corner, next fine vertex, inside, previous fine vertex}.
          const int *q[5];
          for (int k = 0; k < 5; k++) q[k] = B.fv.p + (size_t)(f + (k & 3) * sub) * 4;
          int ring[16], n = 0;
          bool border = false;
          for (int k = 0; k < 4; k++) {
            ring[n++] = q[k][0];
            if (!shared[q[k][1]]) continue;
            border = true;
            ring[n++] = q[k][1];
            if (lod == 2) {
              ring[n++] = B.fv[(size_t)(f + k * sub + 1) * 4];  // middle of the side
              ring[n++] = q[k + 1][3];
            }
          }
          if (!border) { put(ring[0], ring[1], ring[2]); put(ring[0], ring[2], ring[3]); continue; }
          int mid = lod == 1 ? q[0][2] : B.fv[(size_t)(f + 2) * 4];
          for (int k = 0; k < n; k++) put(mid, ring[k], ring[(k + 1) % n]);
        }
      }
      counts[i] = (int)o.size() / 3;
    });
    return 1;
  }, -1);
}
API void ns_lod_copy(int *out) {
  std::vector<size_t> off(g_lod.size() + 1, 0);
  for (size_t i = 0; i < g_lod.size(); i++) off[i + 1] = off[i] + g_lod[i].size();
  pfor((int)g_lod.size(), 1, [&](int i) { std::copy(g_lod[i].begin(), g_lod[i].end(), out + off[i]); });
  g_lod.clear();
}
API int ns_update_draw(void *h, int *out) { return S(h).updateDraw(out); }
static inline float packAttr(V3 n, float m) {
  // sign+mantissa: octahedral normal 12+12 bits; exponent field: mask 1..254, so never NaN or denormal.
  float s = 1.0f / (std::fabs(n.x) + std::fabs(n.y) + std::fabs(n.z) + 1e-20f);
  float u = n.x * s, v = n.y * s;
  if (n.z < 0) {
    float a = (1 - std::fabs(v)) * (u >= 0 ? 1.0f : -1.0f), b = (1 - std::fabs(u)) * (v >= 0 ? 1.0f : -1.0f);
    u = a; v = b;
  }
  uint32_t iu = (uint32_t)(std::clamp(u * 0.5f + 0.5f, 0.0f, 1.0f) * 4095 + 0.5f);
  uint32_t iv = (uint32_t)(std::clamp(v * 0.5f + 0.5f, 0.0f, 1.0f) * 4095 + 0.5f);
  uint32_t im = 1 + (uint32_t)(std::clamp(m, 0.0f, 1.0f) * 253 + 0.5f);
  uint32_t oct = (iu << 12) | iv;
  uint32_t bits = ((oct >> 23) << 31) | (im << 23) | (oct & 0x7fffff);
  float f;
  std::memcpy(&f, &bits, 4);
  return f;
}
static void fillChunk(const Level &B, int ci, float *o) {
  const Chunk &c = B.ch[ci];
  // Written strictly in order: the target may be write-combined memory.
  auto put = [&](int v) {
    V3 p = B.P[v];
    _mm_storeu_ps(o, _mm_set_ps(packAttr(B.N[v], B.M[v]), p.z, p.y, p.x));
    o += 4;
  };
  for (int v = c.v0; v < c.v1; v++) put(v);
  for (int v : c.foreign) put(v);
}
// Vertex data (xyz + packed normal/mask) of the listed chunks. off: start vertex of each in out.
API void ns_fill_verts(void *h, const int *list, int n, const int64_t *off, float *out) {
  Level &B = S(h).L();
  pfor(n, 1, [&](int i) { fillChunk(B, list[i], out + off[i] * 4); });
}
static GLUpload g_gl;
API unsigned ns_gl_current_vbo(int bytes) { return g_gl.currentVbo(bytes); }
API void ns_gl_release() { g_gl.release(); }
API void ns_gl_upload(void *h, const int *list, const unsigned *ids, int n) {
  Level &B = S(h).L();
  std::vector<int> bytes(n);
  for (int i = 0; i < n; i++) bytes[i] = (B.ch[list[i]].v1 - B.ch[list[i]].v0 + (int)B.ch[list[i]].foreign.size()) * 16;
  g_gl.upload(n, ids, bytes.data(), [&](int i, float *o) { fillChunk(B, list[i], o); });
}
// Chunks that can be seen, with the coarsest index buffer whose triangles stay near pixel size.
// m: row-major object-to-clip. cam: camera (w=1) or towards-camera direction (w=0), object space.
API int ns_visible(void *h, const float *m, const float *cam, float W, float H, int *out, int *lod) {
  Level &B = S(h).L();
  int n = 0;
  float unit = std::max(len({m[0], m[1], m[2]}) * W, len({m[4], m[5], m[6]}) * H) * 0.5f;
  V3 eye{cam[0], cam[1], cam[2]};
  for (int i = 0; i < (int)B.ch.size(); i++) {
    Chunk &c = B.ch[i];
    bool in = true;
    const float *w = m + 12;
    for (int p = 0; p < 4 && in; p++) {
      const float *r = m + (p >> 1) * 4;
      float s = p & 1 ? -1.0f : 1.0f;
      float a = w[0] + s * r[0], b = w[1] + s * r[1], d = w[2] + s * r[2], e = w[3] + s * r[3];
      float q = a * (a > 0 ? c.hi.x : c.lo.x) + b * (b > 0 ? c.hi.y : c.lo.y) + d * (d > 0 ? c.hi.z : c.lo.z) + e;
      in = q >= 0;
    }
    if (!in) continue;
    V3 ctr = (c.lo + c.hi) * 0.5f;
    float rad = len(c.hi - c.lo) * 0.5f;
    // On a closed surface a chunk facing away is always hidden behind another part.
    if (B.closed && c.cutoff < 1) {
      if (cam[3] != 0) {
        V3 d = ctr - eye;
        if (dot(d, c.axis) >= c.cutoff * len(d) + rad) continue;
      } else if (dot(eye, c.axis) <= -c.cutoff) continue;
    }
    float wn = w[0] * ctr.x + w[1] * ctr.y + w[2] * ctr.z + w[3] - rad * len({w[0], w[1], w[2]});
    float px = wn > 1e-6f ? c.edge * unit / wn : 1e9f;
    int l = px < 0.35f ? 2 : px < 0.7f ? 1 : 0;
    out[n] = i;
    lod[n++] = std::min(l, B.lods - 1);
  }
  return n;
}
API void ns_bounds(void *h, float *o) {
  Level &B = S(h).L();
  V3 lo = B.ch[0].lo, hi = B.ch[0].hi;
  for (auto &c : B.ch) {
    lo = {std::min(lo.x, c.lo.x), std::min(lo.y, c.lo.y), std::min(lo.z, c.lo.z)};
    hi = {std::max(hi.x, c.hi.x), std::max(hi.y, c.hi.y), std::max(hi.z, c.hi.z)};
  }
  o[0] = lo.x; o[1] = lo.y; o[2] = lo.z; o[3] = hi.x; o[4] = hi.y; o[5] = hi.z;
}
API void ns_view(void *h, const float *m, const float *inv, float w, float hh) { S(h).setView(m, inv, w, hh); }
API int ns_raycast(void *h, float x, float y, float *o) {
  Session &s = S(h);
  V3 a, d;
  if (!s.rayAt(x, y, a, d)) return 0;
  Hit t = s.raycast(a, d);
  if (!t.ok) return 0;
  o[0] = t.p.x; o[1] = t.p.y; o[2] = t.p.z; o[3] = t.n.x; o[4] = t.n.y; o[5] = t.n.z;
  return 1;
}
API float ns_radius_at(void *h, float x, float y, float z, float px) { return S(h).radiusAt({x, y, z}, px); }
API int ns_stroke_begin(void *h, const BrushParams *b) { return guard([&] { return (int)S(h).strokeBegin(*b); }, -1); }
API int ns_stroke_sample(void *h, float x, float y, float p) { return guard([&] { return S(h).strokeSample(x, y, p); }, -1); }
API int ns_stroke_end(void *h, int cancel) { return guard([&] { return S(h).strokeEnd(cancel != 0); }, -1); }
API int ns_undo(void *h) { return guard([&] { return (int)S(h).doUndo(); }, -1); }
API int ns_redo(void *h) { return guard([&] { return (int)S(h).doRedo(); }, -1); }
API int ns_divide(void *h) { return guard([&] { S(h).divide(); return 1; }, -1); }
API int ns_set_level(void *h, int l) { return guard([&] {
    int was = S(h).cur;
    S(h).setLevel(l);
    if (S(h).cur != was) S(h).version++;
    return S(h).cur;
  }, -1); }
API int ns_delete_higher(void *h) { return guard([&] { S(h).deleteHigher(); return 1; }, -1); }
API int ns_mask_op(void *h, int op) { return guard([&] { S(h).maskOp(op); return 1; }, -1); }

API int ns_layer_add(void *h, const char *name) {
  return guard([&] {
    Session &s = S(h);
    int uid = s.nextUid++;
    s.layerOp(0, [&](LayerState &t) {
      Layer y;
      y.name = name;
      y.uid = uid;
      y.data = std::make_shared<LayerData>();
      t.layers.push_back(y);
      t.recUid = uid;
    });
    return uid;
  }, -1);
}
// op: 0 strength, 1 visible, 2 record (v=0/1), 3 move (v=+1/-1), 4 delete, 5 merge down
API int ns_layer_op(void *h, int uid, int op, float v) {
  return guard([&] {
    Session &s = S(h);
    int i = s.findLayer(uid);
    if (i < 0 || s.active) return 0;
    if (op == 5) { s.mergeDown(uid); return 1; }
    s.layerOp(op == 0 ? uid : 0, [&](LayerState &t) {
      Layer &y = t.layers[i];
      if (op == 0) { y.strength = v; if (t.recUid == uid && v != 1) t.recUid = 0; }
      else if (op == 1) { y.visible = v != 0; if (t.recUid == uid && v == 0) t.recUid = 0; }
      else if (op == 2) {
        if (v != 0) { t.recUid = uid; y.strength = 1; y.visible = true; }
        else if (t.recUid == uid) t.recUid = 0;
      } else if (op == 3) {
        int j = i + (v > 0 ? 1 : -1);
        if (j >= 0 && j < (int)t.layers.size()) std::swap(t.layers[i], t.layers[j]);
      } else if (op == 4) {
        t.layers.erase(t.layers.begin() + i);
        if (t.recUid == uid) t.recUid = 0;
      }
    });
    return 1;
  }, -1);
}
API int ns_layer_rename(void *h, int uid, const char *name) {
  Session &s = S(h);
  int i = s.findLayer(uid);
  if (i < 0) return 0;
  s.ls.layers[i].name = name;
  s.version++;
  return 1;
}
API int ns_layer_get(void *h, int i, float *strength, int *visible, char *name, int cap) {
  Session &s = S(h);
  if (i < 0 || i >= (int)s.ls.layers.size()) return -1;
  Layer &y = s.ls.layers[i];
  *strength = y.strength;
  *visible = y.visible;
  std::snprintf(name, cap, "%s", y.name.c_str());
  return y.uid;
}

// ---- exchange with Blender (current level). Level 0 uses Blender's original order.
API void ns_get_positions(void *h, float *out) {
  Session &s = S(h);
  Level &B = s.L();
  V3 *o = (V3 *)out;
  if (s.cur) pcopy(o, B.P.p, B.P.bytes());
  else pblocks(B.nv, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) o[B.origV[v]] = B.P[v]; });
}
// Adopt outside edits of the same topology as an edit of the current level. Returns changed vertices.
API int64_t ns_sync_positions(void *h, const float *in, float eps) {
  Session &s = S(h);
  Level &B = s.L();
  const V3 *q = (const V3 *)in;
  std::vector<int64_t> n(B.ch.size(), 0);
  pfor((int)B.ch.size(), 1, [&](int c) {
    for (int v = B.ch[c].v0; v < B.ch[c].v1; v++) {
      V3 p = q[s.cur ? v : B.origV[v]], d = p - B.P[v];
      if (std::fabs(d.x) > eps || std::fabs(d.y) > eps || std::fabs(d.z) > eps) { B.P[v] = p; n[c]++; }
    }
  });
  int64_t t = 0;
  for (size_t c = 0; c < n.size(); c++) { t += n[c]; if (n[c]) B.dirtyD[c] = 1; }
  if (t) {
    B.allNormals();
    std::fill(B.draw.begin(), B.draw.end(), 1);
    s.changedAt(s.cur);
  }
  return t;
}
// Base mesh topology in Blender's original order.
API void ns_get_base(void *h, int *cv, int *foff) {
  Level &B = *S(h).lv[0];
  for (int f = 0; f < B.nf; f++) foff[B.origF[f] + 1] = B.fend(f) - B.fbeg(f);
  foff[0] = 0;
  for (int f = 0; f < B.nf; f++) foff[f + 1] += foff[f];
  for (int c = 0; c < B.nc; c++) cv[B.origC[c]] = B.origV[B.fv[c]];
}
API void ns_base_sizes(void *h, int *o) { o[0] = S(h).blV; o[1] = S(h).blF; o[2] = S(h).blC; }
API int ns_has_mask(void *h) {
  for (auto &l : S(h).lv) for (size_t i = 0; i < l->M.n; i++) if (l->M[i] != 0) return 1;
  return 0;
}
API int64_t ns_edge_count(void *h) { return guard([&]() -> int64_t { S(h).L().buildEdges(); return (int64_t)S(h).L().e.size(); }, -1); }
// Topology of a level > 0 (all quads): corner vertices, corner edges, edge vertices, base face per face.
API void ns_get_topology(void *h, int *cv, int *ce, int *ev, int *of) {
  Level &B = S(h).L();
  pcopy(cv, B.fv.p, B.fv.bytes());
  pcopy(of, B.origF.p, B.origF.bytes());
  pblocks((int64_t)B.e.size(), 65536, [&](int64_t a, int64_t b) {
    for (int64_t i = a; i < b; i++) { ev[2 * i] = B.e[i].v0; ev[2 * i + 1] = B.e[i].v1; }
  });
  pblocks(B.nf, 65536, [&](int64_t a, int64_t b) {
    for (int64_t f = a; f < b; f++)
      for (int i = 0; i < 4; i++) ce[f * 4 + i] = B.findEdge(B.fv[f * 4 + i], B.fv[f * 4 + (i + 1) % 4]);
  });
}
// Interpolate a per-corner attribute (dim floats) from the base mesh to the current level.
API int ns_corner_attr(void *h, const float *in, int dim, float *out) {
  return guard([&] {
    Session &s = S(h);
    Level &A0 = *s.lv[0];
    Buf<float> a((size_t)A0.nc * dim);
    for (int c = 0; c < A0.nc; c++) for (int k = 0; k < dim; k++) a[(size_t)c * dim + k] = in[(size_t)A0.origC[c] * dim + k];
    for (int l = 0; l < s.cur; l++) {
      Level &A = *s.lv[l];
      Buf<float> b((size_t)A.nc * 4 * dim);
      pblocks(A.nf, 16384, [&](int64_t x, int64_t y) {
        for (int f = (int)x; f < y; f++) {
          int st = A.fbeg(f), n = A.fend(f) - st;
          for (int k = 0; k < dim; k++) {
            auto at = [&](int i) { return a[(size_t)(st + (i + n) % n) * dim + k]; };
            float m = 0;
            for (int i = 0; i < n; i++) m += at(i);
            m /= n;
            for (int i = 0; i < n; i++) {
              float *o = b.p + (size_t)(st + i) * 4 * dim + k;
              o[0] = at(i);
              o[dim] = 0.5f * (at(i) + at(i + 1));
              o[2 * dim] = m;
              o[3 * dim] = 0.5f * (at(i) + at(i - 1));
            }
          }
        }
      });
      a = std::move(b);
    }
    pcopy(out, a.p, a.bytes());
    return 1;
  }, -1);
}
API void ns_copy(void *d, const void *s, int64_t n) { pcopy(d, s, (size_t)n); }
API uint64_t ns_hash(const void *d, int64_t n) {
  int64_t blk = 1 << 20, nb = (n + blk - 1) / blk;
  std::vector<uint64_t> hs(nb);
  pblocks(n, blk, [&](int64_t a, int64_t b) {
    uint64_t x = 1469598103934665603ull;
    const uint8_t *p = (const uint8_t *)d;
    int64_t i = a;
    for (; i + 8 <= b; i += 8) { uint64_t q; std::memcpy(&q, p + i, 8); x = (x ^ q) * 0x9E3779B97F4A7C15ull; x ^= x >> 29; }
    for (; i < b; i++) x = (x ^ p[i]) * 1099511628211ull;
    hs[a / blk] = x;
  });
  uint64_t r = (uint64_t)n;
  for (uint64_t x : hs) { r = (r ^ x) * 0x9E3779B97F4A7C15ull; r ^= r >> 31; }
  return r;
}
// Test access to engine-order data of the current level.
API const float *ns_ptr_positions(void *h) { return &S(h).L().P[0].x; }
API const float *ns_ptr_normals(void *h) { return &S(h).L().N[0].x; }
API float *ns_ptr_mask(void *h) { return &S(h).L().M[0]; }
