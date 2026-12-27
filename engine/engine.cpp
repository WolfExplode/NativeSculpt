// NativeSculpt - GPL-3.0-or-later
// Sculpt session: levels, strokes, layers, undo, serialization and the C ABI.
#include "mesh.h"
#include "shape.h"
#include "gl.h"
#include <chrono>
#include <cstdio>
#include <deque>
#include <map>
#include <unordered_map>
#include <unordered_set>
#include <unordered_set>

#define API extern "C" __declspec(dllexport)
Pool *g_pool = nullptr;
static thread_local std::string g_err;
static bool g_whole = false;  // tests: recalculate whole levels, never only what changed

enum BrushType { B_DRAW, B_CLAY, B_SMOOTH, B_MOVE, B_INFLATE, B_CREASE, B_MASK, B_MORPH,
                 B_BUILDUP, B_FLATTEN, B_TRIM, B_PINCH, B_HOOK, B_LAYER, B_FACE_SET, B_COUNT };
enum Falloff { F_SMOOTH, F_SPHERE, F_SHARP, F_LINEAR, F_TABLE };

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

// The one stored shape per object, in object space, tied to the level it was stored on.
struct MorphTarget {
  int level = 0;
  Buf<V3> P;
};

struct UChunk {
  int c = 0;
  Buf<V3> P;
  Buf<float> M;
  Buf<V3> L;
  bool hasL = false;
  Buf<uint16_t> G;  // PAINT: polygroups, from g0 on in Groups::F
  size_t g0 = 0;
  Buf<uint32_t> H;  // see Level::hist
  bool hasH = false;
};
// Faces the user has hidden, per face of the level they were hidden on. Never changed once made.
struct Hide {
  int level = 0;
  Buf<uint8_t> F;
};
// Polygroups, numbered like Blender's face sets: a number per face of one level. Finer levels inherit it, coarser
// ones take that of their first part. Faces in no other group have 1, Blender's white default. Only the brush changes
// them once made, and undo takes that back before it gets to any other state.
struct Groups {
  int level = 0;
  Buf<uint16_t> F;
};
// What that means for one level.
struct HideView {
  std::shared_ptr<Hide> src;
  std::shared_ptr<Level> lv;
  Buf<uint8_t> F, V;           // hidden faces, and vertices that only hidden faces use
  std::vector<uint8_t> fs, vs; // the same per chunk. 0: none, 1: some, 2: all
  int64_t faces = 0;           // number of hidden faces
  int serial = 0;
};
// Everything that changes when the lowest level is replaced (Delete Lower, Reconstruct, Trim).
struct Stack {
  std::vector<std::shared_ptr<Level>> lv;
  int cur = 0;
  int blV = 0, blF = 0, blC = 0;
  LayerState ls;
  std::shared_ptr<MorphTarget> mt;
  std::shared_ptr<Hide> hide;  // empty when everything is visible
  std::shared_ptr<Groups> grp;  // empty when there are no polygroups
  int id = 1;  // tells the add-on which base mesh belongs to these levels
};
// What a patch replaced, or what replaced that: the two are swapped by undo and redo. See patch.h.
struct Patch {
  struct Ch {
    int c = 0, r0 = 0, room = 0, deadF = 0, deadV = 0, ntri = 0;
    Buf<int> fv, vfo, vf;
    Buf<uint8_t> vn, vk;
    Buf<V3> P, was;
    Buf<uint32_t> cell;
    Buf<float> M;     // empty: no mask
    Buf<uint16_t> G;  // empty: no polygroups
    Buf<uint32_t> H;  // empty: nothing was sculpted here
    std::vector<int> foreign, owners;
    std::vector<std::pair<int, int>> outer;
  };
  struct Bl {
    int b = 0, start = 0, cnt = 0, room = 0;
    bool whole = false;  // not only S
    uint64_t S[8];
    Buf<uint16_t> first;
    std::vector<int> id;
  };
  struct Top { int p[3], to; };  // place of a block, counted from the origin
  std::vector<Ch> ch;
  std::vector<Bl> bl;
  std::vector<Top> top;
  Buf<int> num;  // Level::origV when that was mixed
  int id = 0;  // of the stack
  size_t bytes() const {
    size_t s = bl.size() * sizeof(Bl) + top.size() * sizeof(Top) + num.bytes();
    for (auto &k : ch) s += k.fv.bytes() + k.vfo.bytes() + k.vf.bytes() + k.vn.bytes() + k.vk.bytes() + k.P.bytes() + k.was.bytes() + k.cell.bytes() + k.M.bytes() + k.G.bytes() + k.H.bytes();
    for (auto &k : bl) s += k.first.bytes() + k.id.size() * 4;
    return s;
  }
};
struct Session;
static void swapPatch(Session &s, Patch &p);
static void fitPlaces(Session &s);
struct Undo {
  // FIT: positions of a coarse level that changed without changing the level above it.
  // SWITCH: surface and morph target traded places; doing it again reverts it.
  // STACK: `stack` holds the other set of levels. Records on the far side of one use its numbering.
  enum Kind { STROKE, LAYERS, LEVEL, FIT, STACK, SWITCH, HIDE, GROUPS, PAINT, PATCH } kind = STROKE;
  int level = 0;
  std::vector<UChunk> uc;
  std::vector<int> redraw;
  std::shared_ptr<LayerData> ld;
  LayerState ls;
  int tag = 0;
  int clock = 0;   // Session::clock before this step, and after it once undone
  int64_t id = 0;  // names the state after this step, for Blender's undo history
  // LAYERS records that leave the surface unchanged (merges). `ld` is data moved into the base
  // detail; `baked` tells whether it currently is.
  bool pure = false, baked = false;
  bool chain = false;  // undone and redone together with the record before it
  int back = -1;       // LEVEL: level to return to when a deleted level comes back
  // LEVEL: `lvl` holds the level when it is not part of the stack.
  std::shared_ptr<Level> lvl;
  std::vector<std::pair<std::shared_ptr<LayerData>, ChunkData>> lvlLayers;
  std::shared_ptr<MorphTarget> mt;  // the other morph target, when hasMt
  bool hasMt = false;
  Buf<V3> fit;
  std::shared_ptr<Stack> stack;
  std::shared_ptr<Hide> hide;  // HIDE: the other state
  std::shared_ptr<Groups> grp;  // GROUPS: the other state
  std::unique_ptr<Patch> patch;
  size_t bytes() const {
    size_t s = 0;
    for (auto &u : uc) s += u.P.bytes() + u.M.bytes() + u.L.bytes() + u.G.bytes() + u.H.bytes();
    if (lvl) s += lvl->bytes();
    if (stack) for (auto &l : stack->lv) s += l->bytes();
    if (mt) s += mt->P.bytes();
    if (hide) s += hide->F.bytes();
    if (grp) s += grp->F.bytes();
    if (patch) s += patch->bytes();
    return s + fit.bytes();
  }
};

struct BrushParams {
  int type;
  int falloff;
  int invert;
  int sym;         // mirrored along: 1 X, 2 Y, 4 Z
  float size;      // radius, pixels
  float strength;  // 0..1
  float spacing;   // fraction of the diameter
  float pressureSize, pressureStrength;  // 0..1 influence
  int carve;       // digging goes through: 1 with holes during the stroke, 2 with holes left to ns_carve(). 3 and 4: the same, but
                   // everything under the brush goes at once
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

#include "swath.h"

// What the last distanceField() found, so that the next one only looks where something moved.
struct Field {
  std::weak_ptr<Level> lv;
  int n = 0;
  V3 o{};
  float h = 0;
  bool flip = false;
  Buf<int8_t> step;
  Buf<uint64_t> best;
  std::vector<Box> box;  // of the chunks then
};

struct Session;
static int carvePatch(Session &s, const Swath *cut = nullptr);  // as patch()

struct Session : Stack {
  int nextUid = 1, nextStack = 2;
  std::deque<Undo> undo, redo;
  size_t undoLimit = (size_t)2 << 30;
  int64_t serial = 0, floor = 0;  // last id given out; state before the oldest step still known
  int64_t state() const { return undo.empty() ? floor : undo.back().id; }
  uint64_t version = 1;  // bumped on each change
  int clock = 0, clockWas = 0;  // number of the last step that sculpted, for Level::hist. And after the last record
  bool ticked = false;          // this stroke has its number
  bool rigid = false;           // it moves whole parts
  std::unique_ptr<Session> shadow;  // a packed copy, only while it is stored
  uint64_t shadowOf = 0;
  Field field;

  // stroke state
  bool active = false;
  BrushParams bp{};
  M4 vp{}, ivp{};
  float w = 1, h = 1;
  float lastX = 0, lastY = 0, lastP = 1, lastR = 0, carry = 0;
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
  V3 hookAt{};                    // snake hook: where the pulled tip is
  std::vector<Buf<float>> layW;   // layer brush, per slot: how much of the height each vertex has
  V3 right{1, 0, 0};              // screen direction, for the alpha
  Buf<float> alpha;               // alphaN x alphaN, rows from the bottom; empty for none
  int alphaN = 0;
  float alphaTurn = 0;            // radians, counterclockwise on the screen
  int paintId = 0;                // polygroup brush: the group it paints, 0 before the first dab
  std::shared_ptr<Groups> paintOld;  // what grp was, when paintNew
  bool paintNew = false;
  std::vector<uint8_t> dabHit;    // per chunk, all 0 between dabs
  // carving, see through()
  struct Dug { int v; V3 was; };
  std::vector<std::vector<Dug>> dug;  // per chunk of the dab: what moved
  std::vector<std::vector<int>> far;  // and what lies in the brush but faces away
  std::vector<Buf<V3>> faced;         // per slot: the normals when the stroke got there. What it turns over itself is not the far side
  std::vector<Buf<uint8_t>> gone;     // per slot, once some are: points that came out and stay there until the hole is made
  std::vector<V3> came;               // where these are, at the end of a piece
  float reach = 0;                    // radius of the last dab
  bool carves = false, crossed = false, stuck = false;  // stuck: some of it was held back
  bool cuts = false;                  // straight through
  Swath path;                         // where, and not done yet
  int pieces = 0;                     // steps this stroke has made already
  double cutCost = 0, cutAt = 0;      // seconds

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
    std::vector<int> part;
    bool some = l && !g_whole && B.stale == Level::PART && changedChildren(l, part);
    auto al = activeLayers(l);
    Buf<V3> FC;
    if (l && !some) FC = centers(*lv[l - 1]);
    pfor(some ? (int)part.size() : (int)B.ch.size(), 1, [&](int i) {
      int c = some ? part[i] : i;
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
    if (some) {
      std::vector<uint8_t> hit(B.ch.size(), 0);
      for (int c : part) hit[c] = B.moved[c] = 1;
      B.surfaceChanged(hit, true);
      pfor((int)part.size(), 1, [&](int i) {
        for (int v = B.ch[part[i]].v0; v < B.ch[part[i]].v1; v++) if (B.src[v] >> 30 == 0) B.inj[B.src[v]] = B.P[v];
      });
    } else {
      B.allNormals();
      std::fill(B.draw.begin(), B.draw.end(), 2);
      if (l) snapshotInj(l);
    }
    if (l) std::fill(lv[l - 1]->moved.begin(), lv[l - 1]->moved.end(), 0);
    B.stale = Level::FRESH;
    B.touched = false;
    outdate(l + 1, some ? Level::PART : Level::ALL);
  }
  void outdate(int l, int how) {
    if (l < nl() && lv[l]->stale != Level::ALL) lv[l]->stale = how;
  }

  // Chunks of level l whose detail is relative to moved vertices of the level below (mv), directly or
  // through the normals around them. Brings those normals up to date.
  std::vector<int> dependents(int l, const Buf<uint8_t> &mv) {
    Level &A = *lv[l - 1], &B = *lv[l];
    Buf<uint8_t> turned, face;  // vertices with new normals; faces around those
    turned.zalloc(A.nv);
    face.zalloc(A.nf);
    std::vector<uint8_t> am(A.ch.size(), 0), bm(B.ch.size(), 0);
    auto faceChunk = [](const Level &X, int f, int c) {
      if (f >= X.ch[c].f0 && f < X.ch[c].f1) return c;
      int a = 0, b = (int)X.ch.size() - 1;
      while (a < b) { int m = (a + b + 1) / 2; if (X.ch[m].f0 <= f) a = m; else b = m - 1; }
      return a;
    };
    pblocks(A.nv, 32768, [&](int64_t a, int64_t b) {
      int fc = 0;
      for (int v = (int)a; v < b; v++) {
        if (!mv[v]) continue;
        if (A.vfo[v] == A.ve(v)) { am[A.chunkOf(v)] = 1; bm[B.chunkOf(B.cV[v])] = 1; }  // loose
        for (int k = A.vfo[v]; k < A.ve(v); k++) {
          int f = A.vf[k];
          am[fc = faceChunk(A, f, fc)] = 1;
          for (int c = A.fbeg(f); c < A.fend(f); c++) turned[A.fv[c]] = 1;
        }
      }
    });
    pfor((int)A.ch.size(), 1, [&](int c) {
      for (int v = A.ch[c].v0; v < A.ch[c].v1; v++) {
        if (!turned[v]) continue;
        am[c] = 1;
        for (int k = A.vfo[v]; k < A.ve(v); k++) face[A.vf[k]] = 1;
      }
    });
    pfor((int)A.ch.size(), 1, [&](int c) { if (am[c]) A.chunkNormals(c); });
    auto users = A.withUsers(am);
    for (size_t c = 0; c < am.size(); c++) if (am[c] || (users[c] && !A.draw[c])) A.draw[c] = 2;
    pblocks(A.nf, 32768, [&](int64_t a, int64_t b) {
      int c = 0;
      for (int f = (int)a; f < b; f++) {
        if (!face[f]) continue;
        for (int g = A.fbeg(f); g < A.fend(f); g++) {  // one child face per corner, same numbering
          c = faceChunk(B, g, c);
          const int *q = B.fv.p + (size_t)g * 4;
          for (int j = 0; j < 4; j++) bm[q[j] >= B.ch[c].v0 ? c : B.chunkOf(q[j])] = 1;
        }
      }
    });
    std::vector<int> r;
    for (int c = 0; c < (int)bm.size(); c++) if (bm[c]) r.push_back(c);
    return r;
  }
  // Same for the chunks marked in `moved`. False when it is so much that doing all is faster.
  bool changedChildren(int l, std::vector<int> &out) {
    Level &A = *lv[l - 1];
    size_t n = 0;
    for (uint8_t m : A.moved) n += m;
    if (n * 3 > A.ch.size()) return false;
    Buf<uint8_t> mv;
    mv.zalloc(A.nv);
    for (size_t c = 0; c < A.ch.size(); c++) if (A.moved[c]) std::memset(mv.p + A.ch[c].v0, 1, A.ch[c].v1 - A.ch[c].v0);
    out = dependents(l, mv);
    return true;
  }
  void snapshotInj(int l) {
    Level &A = *lv[l - 1], &B = *lv[l];
    if (B.inj.empty()) B.inj.alloc(A.nv);
    pblocks(A.nv, 32768, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) B.inj[v] = B.P[B.cV[v]]; });
  }

  // Positions changed in the chunks marked in `moved`.
  void changedAt(int l) {
    lv[l]->touched = true;
    outdate(l + 1, Level::PART);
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
      for (auto it = st->rbegin(); it != st->rend(); ++it) {
        Undo &u = *it;
        if (u.kind == Undo::STACK) break;  // older records belong to other levels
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

  // The surface of level l-1 was replaced (oldP, oldN: before). Express level l relative to the new
  // one, so that its own shape stays as it is.
  // mv: only these vertices moved (null: any).
  void reencode(int l, const Buf<V3> &oldP, const Buf<V3> &oldN, const std::vector<std::vector<V3 *>> &rot, const Buf<uint8_t> *mv = nullptr) {
    Level &B = *lv[l], &A = *lv[l - 1];
    std::vector<int> part;
    Buf<V3> FC;
    if (mv) {
      part = dependents(l, *mv);
      pfor((int)A.ch.size(), 1, [&](int c) {
        if (std::memchr(mv->p + A.ch[c].v0, 1, A.ch[c].v1 - A.ch[c].v0)) A.dirtyD[c] = 1;
      });
    } else {
      A.allNormals();
      std::fill(A.draw.begin(), A.draw.end(), 2);
      std::fill(A.dirtyD.begin(), A.dirtyD.end(), 1);
      FC = centers(A);
    }
    A.touched = true;
    auto al = activeLayers(l);
    pfor(mv ? (int)part.size() : (int)B.ch.size(), 1, [&](int i) {
      int c = mv ? part[i] : i;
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
  }
  // Swap the positions of level l with `p` without changing the level above. Leaves cur at l.
  void swapFit(int l, Buf<V3> &p) {
    setLevel(l + 1);
    down();
    Level &A = L();
    Buf<V3> oldP(A.nv), oldN(A.nv);
    pcopy(oldP.p, A.P.p, A.P.bytes());
    pcopy(oldN.p, A.N.p, A.N.bytes());
    pcopy(A.P.p, p.p, p.bytes());
    reencode(l + 1, oldP, oldN, layerBuffers(l + 1));
    A.measureEdge();
    p = std::move(oldP);
  }
  void pushFit(int l, Buf<V3> &&p, bool chain) {
    Undo u;
    u.kind = Undo::FIT;
    u.level = l;
    u.fit = std::move(p);
    u.chain = chain;
    swapFit(l, u.fit);
    push(std::move(u));
  }
  // Recalculate the levels below the top so that plain subdivision comes as close as possible to
  // the surface above. Undoes the shrinking of lower levels that smooth dividing causes.
  void cage() {
    if (active || cur >= nl() - 1) return;
    int home = cur;
    bool chain = false;
    for (int l = nl() - 2; l >= home; l--) {
      setLevel(l + 1);
      down();
      Level &A = L(), &B = *lv[l + 1];
      Buf<V3> x(A.nv), y(A.nv);
      pcopy(x.p, A.P.p, A.P.bytes());
      V3 lo = A.ch[0].lo, hi = A.ch[0].hi;
      for (auto &c : A.ch) {
        lo = {std::min(lo.x, c.lo.x), std::min(lo.y, c.lo.y), std::min(lo.z, c.lo.z)};
        hi = {std::max(hi.x, c.hi.x), std::max(hi.y, c.hi.y), std::max(hi.z, c.hi.z)};
      }
      float eps = len(hi - lo) * 1e-7f;
      int nb = (A.nv + 16383) / 16384;
      std::vector<float> worst(nb);
      for (int it = 0; it < 120; it++) {
        std::fill(worst.begin(), worst.end(), 0.0f);
        pblocks(A.nv, 16384, [&](int64_t a, int64_t b) {
          float m = 0;
          for (int64_t v = a; v < b; v++) {
            V3 d = B.P[B.cV[v]] - evalS(A, x.p, nullptr, (uint32_t)v);
            m = std::max(m, len2(d));
            y[v] = x[v] + d;
          }
          worst[a / 16384] = m;
        });
        std::swap(x, y);
        if (*std::max_element(worst.begin(), worst.end()) < eps * eps) break;
      }
      pushFit(l, std::move(x), chain);
      chain = true;
    }
    setLevel(home);
    version++;
  }

  void down() {
    freshen();
    Level &B = *lv[cur], &A = *lv[cur - 1];
    int l = cur;
    if (B.maskTouched) {
      pblocks(A.nv, 32768, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) A.M[v] = B.M[B.cV[v]]; });
      B.maskTouched = false;
      A.maskTouched = true;
      A.redrawAll();
    }
    if (B.touched) {
      // Move coarse vertices by what their fine counterparts moved, then re-express the detail
      // (and layer deltas) relative to the new coarse surface. P at this level is unchanged.
      Buf<uint8_t> mv;
      mv.zalloc(A.nv);
      std::atomic<int64_t> moved{0};
      pblocks(A.nv, 32768, [&](int64_t a, int64_t b) {
        int64_t n = 0;
        for (int64_t v = a; v < b; v++) {
          V3 p = B.P[B.cV[v]], q = B.inj[v];
          if (p.x != q.x || p.y != q.y || p.z != q.z) { mv[v] = 1; n++; }
        }
        if (n) moved += n;
      });
      if (moved) {
        auto rot = layerBuffers(l);
        Buf<V3> oldP, oldN;  // only needed to turn layer deltas
        if (std::any_of(rot.begin(), rot.end(), [](auto &r) { return !r.empty(); })) {
          oldP.alloc(A.nv);
          oldN.alloc(A.nv);
          pcopy(oldP.p, A.P.p, A.P.bytes());
          pcopy(oldN.p, A.N.p, A.N.bytes());
        }
        pblocks(A.nv, 32768, [&](int64_t a, int64_t b) {
          for (int64_t v = a; v < b; v++)
            if (mv[v]) { V3 p = B.P[B.cV[v]]; A.P[v] += p - B.inj[v]; B.inj[v] = p; }
        });
        reencode(l, oldP, oldN, rot, g_whole || moved > A.nv / 4 ? nullptr : &mv);
      }
      encodeDirty(l);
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
    interpValues(l, lv[l - 1]->M.p, lv[l]->M.p);
    lv[l]->redrawAll();
    if (l + 1 < nl()) lv[l + 1]->maskStale = true;
  }
  // Values per vertex of level l, from those of the level below.
  void interpValues(int l, const float *from, float *to) const {
    const Level &A = *lv[l - 1], &B = *lv[l];
    pblocks(B.nv, 32768, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) {
        uint32_t s = B.src[v];
        int i = (int)(s & 0x3fffffffu);
        float m = 0;
        if (s >> 30 == 2) {
          int x = A.fbeg(i), n = A.fend(i) - x;
          for (int j = 0; j < n; j++) m += from[A.fv[x + j]];
          m /= n;
        } else if (s >> 30 == 1) m = 0.5f * (from[A.e[i].v0] + from[A.e[i].v1]);
        else m = from[i];
        to[v] = m;
      }
    });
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
    if (childLevel == 1) B.origF.alloc(B.nf);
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
          if (childLevel == 1) B.origF[s + i] = A.origF[f];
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
    B.buildVertexKinds();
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
    B.lods = 1;
    while (B.lods < LODS && B.lods <= childLevel && lv[childLevel - B.lods]->quads) B.lods++;
    for (int d = 4, k = 2; k <= LODS; d *= 4, k++)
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
  void pushLevel(std::shared_ptr<Level> b, bool smooth) {
    lv.push_back(b);
    int l = nl() - 1;
    b->stale = Level::ALL;
    b->maskStale = false;
    interpMask(l);
    encodeDirty(l - 1);
    decode(l);
    cur = l;
    if (smooth) return;
    // Flat division: every new point stays on the old faces.
    Level &A = *lv[l - 1], &B = *b;
    pblocks(B.nv, 32768, [&](int64_t x, int64_t y) {
      for (int64_t v = x; v < y; v++) {
        int i = (int)(B.src[v] & 0x3fffffffu), t = (int)(B.src[v] >> 30);
        B.P[v] = t == 0 ? A.P[i] : t == 1 ? (A.P[A.e[i].v0] + A.P[A.e[i].v1]) * 0.5f : faceCenter(A, A.P.p, i);
      }
    });
    B.allNormals();
    snapshotInj(l);
    std::fill(B.dirtyD.begin(), B.dirtyD.end(), 1);
    encodeDirty(l);
  }
  void divide(bool smooth) {
    if (active) return;
    setLevel(nl() - 1);
    freshen();
    auto b = makeChild(L(), nl());
    pushLevel(b, smooth);
    Undo u;
    u.kind = Undo::LEVEL;
    push(std::move(u));
    if (smooth) {
      // Like ZBrush, the points of a lower level lie on the smoothed surface above it.
      Level &A = *lv[cur - 1];
      Buf<V3> p(A.nv);
      pblocks(A.nv, 32768, [&](int64_t x, int64_t y) { for (int64_t v = x; v < y; v++) p[v] = b->P[b->cV[v]]; });
      pushFit(cur - 1, std::move(p), true);
      setLevel(nl() - 1);
    }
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
    if (mt && mt->level == l) { u.mt = std::move(mt); u.hasMt = true; mt.reset(); }
    if (hide && hide->level >= l) hide = hideAt(l - 1);
    u.lvl = lv[l];
    lv.pop_back();
  }
  void restoreTopLevel(Undo &u) {
    setLevel(nl() - 1);
    L().buildEdges();  // dropped if this was the top level when it was written to Blender
    L().buildBoundary();
    lv.push_back(u.lvl);
    int l = nl() - 1;
    for (auto &p : u.lvlLayers) {
      if ((int)p.first->lv.size() <= l) p.first->lv.resize(l + 1);
      p.first->lv[l] = std::move(p.second);
    }
    u.lvlLayers.clear();
    u.lvl.reset();
    if (u.hasMt) { std::swap(mt, u.mt); u.hasMt = false; }
    lv[l]->stale = Level::ALL;
    setLevel(l);
  }
  void deleteHigher() {
    if (active) return;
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
    u.id = ++serial;
    u.clock = clockWas;
    clockWas = clock;
    undo.push_back(std::move(u));
    // Whole meshes have a limit of their own: on a dense one a single stroke would push out a trim.
    size_t s = 0, big = 0;
    auto count = [&](Undo &x, int k) { (x.stack ? big : s) += k * x.bytes(); };
    for (auto &x : undo) count(x, 1);
    while ((s > undoLimit || big > undoLimit * 4) && undo.size() > 1) { count(undo.front(), -1); floor = undo.front().id; undo.pop_front(); }
    while (undo.size() > 1 && undo.front().chain) { floor = undo.front().id; undo.pop_front(); }  // never keep half a step
  }
  static int steps(const std::deque<Undo> &d) {
    int n = 0;
    for (auto &u : d) n += !u.chain;
    return n;
  }
  void swapUndo(Undo &u) {
    version++;
    std::swap(u.clock, clock);
    clockWas = clock;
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
        if (k.hasH) std::swap(k.H, B.hist[k.c]);
        if (k.hasL) std::swap(k.L, u.ld->lv[cur][k.c]);
        else if (!k.P.empty()) B.dirtyD[k.c] = 1;
        if (!k.P.empty()) B.moved[k.c] = B.since[k.c] = 1;
      });
      for (int c : u.redraw) if (pos) B.draw[c] = 1; else if (!B.draw[c]) B.draw[c] = 2;
      if (pos) {
        std::vector<uint8_t> hit(B.ch.size(), 0);
        for (auto &k : u.uc) if (!k.P.empty()) hit[k.c] = 1;
        B.surfaceChanged(hit, false);
        changedAt(cur);
      }
      else if (!u.uc.empty()) maskChanged();
      if (u.hasMt) std::swap(mt, u.mt);
    } else if (u.kind == Undo::FIT) {
      int home = std::min(cur, nl() - 1);
      swapFit(u.level, u.fit);
      setLevel(home);
    } else if (u.kind == Undo::SWITCH) {
      setLevel(u.level);
      tradeMorph();
    } else if (u.kind == Undo::HIDE) {
      std::swap(hide, u.hide);
      if (hide && hide->level >= nl()) hide = hideAt(nl() - 1);
    } else if (u.kind == Undo::GROUPS) {
      std::swap(grp, u.grp);
    } else if (u.kind == Undo::PAINT) {
      pfor((int)u.uc.size(), 1, [&](int i) { UChunk &k = u.uc[i]; std::swap_ranges(k.G.p, k.G.p + k.G.n, grp->F.p + k.g0); });
      if (gv.src == grp && gv.lv == lv[cur] && u.level == cur && grp->level == cur) for (auto &k : u.uc) gv.repaint(k.c);
      else gv.lv = nullptr;
    } else if (u.kind == Undo::PATCH) {
      swapPatch(*this, *u.patch);
    } else if (u.kind == Undo::STACK) {
      std::swap(static_cast<Stack &>(*this), *u.stack);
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
    fitPlaces(*this);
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
    for (size_t c = 0; c < hit.size(); c++) if (hit[c]) B.moved[c] = B.since[c] = 1;
    B.surfaceChanged(hit, false);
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
      if (lo < nl()) lv[lo]->stale = Level::ALL;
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
      for (auto &p : ds) if (p.first->has(l)) lv[l]->stale = Level::ALL;
    version++;
  }
  void upWithDelta(int l, const LayerState &to) {
    // D is already clean here (down() encoded it), so decoding with the new state is exact.
    ls = to;
    lv[l]->stale = Level::ALL;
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
    const HideView *H = hidden();
    V3 inv{1 / d.x, 1 / d.y, 1 / d.z};
    std::vector<std::pair<float, int>> cand;
    auto enter = [&](const Box &c, float &a) {
      float x0 = (c.lo.x - o.x) * inv.x, x1 = (c.hi.x - o.x) * inv.x;
      float y0 = (c.lo.y - o.y) * inv.y, y1 = (c.hi.y - o.y) * inv.y;
      float z0 = (c.lo.z - o.z) * inv.z, z1 = (c.hi.z - o.z) * inv.z;
      a = std::max({std::min(x0, x1), std::min(y0, y1), std::min(z0, z1), 0.0f});
      float b = std::min({std::max(x0, x1), std::max(y0, y1), std::max(z0, z1)});
      return a <= b * 1.00001f + 1e-6f;
    };
    float at;
    B.eachGroup([&](const Box &b) { return enter(b, at); }, [&](int i0, int i1) {
      for (int i = i0; i < i1; i++) if (!(H && H->fs[i] == 2) && enter(B.box[i], at)) cand.push_back({at, i});
    });
    std::sort(cand.begin(), cand.end());
    std::vector<Hit> hits(cand.size());
    std::atomic<float> best{1e30f};
    // Seen along the ray, only faces around its point can be hit.
    V3 ea = norm(cross(d, std::fabs(d.x) < 0.7f ? V3{1, 0, 0} : V3{0, 1, 0})), eb = cross(d, ea);
    auto look = [&](int q) {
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
      const uint8_t *hf = H && H->fs[cand[q].second] ? H->F.p : nullptr;
      if (B.quads) {
        // A point on the ray next to the chunk keeps the numbers small, and with them the rounding.
        V3 mid = (c.lo + c.hi) * 0.5f, ref = o + d * dot(mid - o, d), r = c.hi - c.lo;
        float eps = 1e-3f * std::max(c.edge, B.edgeLen) +
                    1e-6f * (len(o) + len(mid) + len(r) + len(mid - o));
        __m128 n4 = set3(ref), ax = _mm_set1_ps(ea.x), ay = _mm_set1_ps(ea.y), az = _mm_set1_ps(ea.z);
        __m128 bx = _mm_set1_ps(eb.x), by = _mm_set1_ps(eb.y), bz = _mm_set1_ps(eb.z), hi = _mm_set1_ps(eps), lo = _mm_set1_ps(-eps);
        for (int f = c.f0; f < c.f1; f++) {
          const int *i = B.fv.p + (size_t)f * 4;
          __m128 x = _mm_sub_ps(load3(B.P[i[0]]), n4), y = _mm_sub_ps(load3(B.P[i[1]]), n4);
          __m128 z = _mm_sub_ps(load3(B.P[i[2]]), n4), w = _mm_sub_ps(load3(B.P[i[3]]), n4);
          _MM_TRANSPOSE4_PS(x, y, z, w);
          __m128 u = _mm_add_ps(_mm_add_ps(_mm_mul_ps(x, ax), _mm_mul_ps(y, ay)), _mm_mul_ps(z, az));
          if (_mm_movemask_ps(_mm_cmpgt_ps(u, hi)) == 15 || _mm_movemask_ps(_mm_cmplt_ps(u, lo)) == 15) continue;
          __m128 v = _mm_add_ps(_mm_add_ps(_mm_mul_ps(x, bx), _mm_mul_ps(y, by)), _mm_mul_ps(z, bz));
          if (_mm_movemask_ps(_mm_cmpgt_ps(v, hi)) == 15 || _mm_movemask_ps(_mm_cmplt_ps(v, lo)) == 15) continue;
          if (!hf || !hf[f]) forTris(B, f, [&](int a, int b, int e) { test(f, a, b, e); });
        }
      } else
        for (int f = c.f0; f < c.f1; f++) if (!hf || !hf[f]) forTris(B, f, [&](int a, int b, int e) { test(f, a, b, e); });
      if (h.ok) {
        float cu = best.load();
        while (h.t < cu && !best.compare_exchange_weak(cu, h.t)) {}
        hits[q] = h;
      }
    };
    // The nearest chunks usually have the hit, which rules out the others.
    int first = std::min(3, (int)cand.size()), last = (int)cand.size();
    for (int q = 0; q < first; q++) look(q);
    while (last > first && cand[last - 1].first > best) last--;
    pfor(last - first, 1, [&](int q) { look(first + q); });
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
  static constexpr int FALL_N = 256;
  inline static float fallTab[FALL_N + 1];  // a curve drawn in Blender, from the rim to the centre
  static float fall(int type, float t) {  // t = 1 at centre, 0 at rim
    switch (type) {
      case F_TABLE: {
        float x = std::clamp(t, 0.0f, 1.0f) * (float)FALL_N;
        int i = std::min((int)x, FALL_N - 1);
        return fallTab[i] + (fallTab[i + 1] - fallTab[i]) * (x - i);
      }
      case F_SPHERE: return std::sqrt(std::max(0.0f, 1 - (1 - t) * (1 - t)));
      case F_SHARP: return t * t;
      case F_LINEAR: return t;
      default: return t * t * (3 - 2 * t);
    }
  }
  std::vector<int> chunksIn(const Dab *d, int nd) {
    Level &B = L();
    const HideView *H = hidden();
    std::vector<int> r;
    auto close = [&](const Box &c) {
      for (int k = 0; k < nd; k++) {
        float q = d[k].r + 2 * B.edgeLen;
        float dx = std::max({c.lo.x - d[k].c.x, 0.0f, d[k].c.x - c.hi.x});
        float dy = std::max({c.lo.y - d[k].c.y, 0.0f, d[k].c.y - c.hi.y});
        float dz = std::max({c.lo.z - d[k].c.z, 0.0f, d[k].c.z - c.hi.z});
        if (dx * dx + dy * dy + dz * dz <= q * q) return true;
      }
      return false;
    };
    B.eachGroup(close, [&](int i0, int i1) {
      for (int i = i0; i < i1; i++) if (!(H && H->vs[i] == 2) && close(B.box[i])) r.push_back(i);
    });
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
  // The polygroup brush, with the rule of Blender's: a face changes when enough of the brush reaches its centre.
  void paintDab(const std::vector<int> &cs, const Dab *d, int nd) {
    Level &B = L();
    const uint16_t *now = groups();
    const HideView *H = hidden();
    bool fine = grp->level > cur;
    uint16_t id = (uint16_t)paintId;
    pfor((int)cs.size(), 1, [&](int i) {
      Chunk &k = B.ch[cs[i]];
      UChunk &u = rec.uc[slot[cs[i]]];
      for (int f = k.f0; f < k.f1; f++) {
        if (now[f] == id && !fine) continue;
        if (H && H->F[f]) continue;
        int a = B.fbeg(f), b = B.fend(f);
        V3 c{0, 0, 0};
        float m = 0, best = 0, in = 1.0f / (b - a);
        for (int j = a; j < b; j++) { c += B.P[B.fv[j]]; m += B.M[B.fv[j]]; }
        c = c * in;
        for (int q = 0; q < nd; q++) {
          float l2 = len2(c - d[q].c);
          if (l2 < d[q].r * d[q].r) best = std::max(best, fall(bp.falloff, 1 - std::sqrt(l2) / d[q].r) * d[q].s * d[q].s);
        }
        if (best * (1 - m * in) <= 0.05f) continue;
        auto [x, y] = children(cur, grp->level, f);
        if (std::all_of(grp->F.p + x, grp->F.p + y, [&](uint16_t g) { return g == id; })) continue;
        if (u.G.empty()) {
          u.g0 = (size_t)children(cur, grp->level, k.f0).first;
          u.G.alloc((size_t)children(cur, grp->level, k.f1 - 1).second - u.g0);
          std::memcpy(u.G.p, grp->F.p + u.g0, u.G.bytes());
        }
        std::fill(grp->F.p + x, grp->F.p + y, id);
        if (fine) gv.own[f] = id;
        dabHit[cs[i]] = 1;
      }
    });
    for (int c : cs) if (dabHit[c]) { dabHit[c] = 0; gv.repaint(c); }
  }
  // face: where the stroke begins. A new group, or inverted the one that is there.
  void paintBegin(int face) {
    const uint16_t *g = groups();
    paintId = bp.invert ? (g ? g[face] : 1) : std::min(nextGroup(), 65535);
    if (!grp || grp->level < cur) {  // needs one number per face of this level
      auto r = regrouped([](int) { return -1; });
      paintOld = std::move(grp);
      grp = std::move(r);
      paintNew = true;
    }
    dabHit.assign(L().ch.size(), 0);
  }
  int paintEnd(bool cancel) {
    std::vector<UChunk> keep;
    for (auto &u : rec.uc) if (!u.G.empty()) keep.push_back(std::move(u));
    rec.uc = std::move(keep);
    rec.kind = Undo::PAINT;
    int n = (int)rec.uc.size();
    if (cancel && n) swapUndo(rec);
    if (cancel || !n) { if (paintNew) grp = std::move(paintOld); }
    else {
      if (paintNew) {
        Undo u;
        u.kind = Undo::GROUPS;
        u.grp = std::move(paintOld);
        push(std::move(u));
        rec.chain = true;
      }
      push(std::move(rec));
      version++;
    }
    paintOld = nullptr;
    paintNew = false;
    rec = Undo();
    return cancel ? 0 : n;
  }
  void markDraw(const std::vector<int> &cs) {
    Level &B = L();
    for (int c : cs) {
      strokeDraw[c] = 1;
      if (bp.type != B_MASK) B.draw[c] = 1;
      else if (!B.draw[c]) B.draw[c] = 2;  // the mask does not change normals
    }
    // Later dabs of the same frame need current normals and bounds. 2: only the upload is left.
    if (bp.type != B_MOVE && bp.type != B_MASK) {
      refresh(cs);
      for (int c : cs) B.draw[c] = 2;
    }
  }

  // Flags of hidden vertices for a chunk that has some. Brushes leave those alone.
  const uint8_t *hiddenIn(int c) const { return hide && hv.vs[c] ? hv.V.p : nullptr; }
  void areaSample(const std::vector<int> &cs, const Dab &d, V3 &c, V3 &n) {
    Level &B = L();
    float r = d.r * 0.5f, r2 = r * r;
    std::vector<std::pair<V3, V3>> s(cs.size());
    std::vector<int> cnt(cs.size(), 0);
    pfor((int)cs.size(), 1, [&](int i) {
      Chunk &k = B.ch[cs[i]];
      V3 p{0, 0, 0}, q{0, 0, 0};
      int m = 0;
      const uint8_t *hd = hiddenIn(cs[i]);
      for (int v = k.v0; v < k.v1; v++) {
        if (hd && hd[v]) continue;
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

  static constexpr int MIRRORS = 8;
  // Fills f with the sign flips of every mirrored copy, the stroke itself first.
  int mirrors(V3 *f) const {
    int n = 0;
    for (int i = 0; i < MIRRORS; i++)
      if ((i & bp.sym) == i) f[n++] = {i & 1 ? -1.0f : 1.0f, i & 2 ? -1.0f : 1.0f, i & 4 ? -1.0f : 1.0f};
    return n;
  }
  static V3 flip(V3 p, V3 f) { return {p.x * f.x, p.y * f.y, p.z * f.z}; }
  void applyDab(V3 c, V3 n, float r, float str) {
    Level &B = L();
    Dab d[MIRRORS];
    V3 fl[MIRRORS];
    int nd = mirrors(fl);
    for (int q = 0; q < nd; q++) d[q] = {flip(c, fl[q]), flip(n, fl[q]), r, str, flip(c, fl[q])};
    std::vector<int> cs = chunksIn(d, nd);
    if (cs.empty()) return;
    int type = bp.type;
    reach = r;
    if (type == B_FACE_SET) { prepareTouch(cs); paintDab(cs, d, nd); return; }
    if (type != B_INFLATE && type != B_SMOOTH && type != B_MASK && type != B_MORPH) {
      V3 ac, an;
      areaSample(cs, d[0], ac, an);
      for (int q = 0; q < nd; q++) { d[q].n = flip(an, fl[q]); d[q].aux = flip(ac, fl[q]); }
    }
    prepareTouch(cs);
    float sgn = bp.invert ? -1.0f : 1.0f, r2 = r * r, ir = 1 / r;
    int fo = bp.falloff;
    if (type == B_SMOOTH) { smooth(cs, d, nd); return; }
    float amp = str * r * 0.1f;
    bool useAlpha = !alpha.empty() && (type == B_DRAW || type == B_CLAY || type == B_BUILDUP || type == B_INFLATE || type == B_LAYER);
    V3 tx[MIRRORS], ty[MIRRORS];
    if (useAlpha) {
      tx[0] = norm(right - d[0].n * dot(right, d[0].n), {1, 0, 0});
      ty[0] = cross(d[0].n, tx[0]);
      V3 x0 = tx[0], y0 = ty[0];
      float ct = std::cos(alphaTurn), st = std::sin(alphaTurn);
      tx[0] = x0 * ct + y0 * st;
      ty[0] = y0 * ct - x0 * st;
      for (int q = 1; q < nd; q++) { tx[q] = flip(tx[0], fl[q]); ty[q] = flip(ty[0], fl[q]); }
    }
    if (type == B_LAYER && layW.size() < rec.uc.size()) layW.resize(rec.uc.size());
    if (carves) {
      if (faced.size() < rec.uc.size()) faced.resize(rec.uc.size());
      if (dug.size() < cs.size()) { dug.resize(cs.size()); far.resize(cs.size()); }
      for (size_t i = 0; i < cs.size(); i++) { dug[i].clear(); far[i].clear(); }
    }
    const bool met = crossed || pieces > 0;  // until then nothing is different on the near side
    const Buf<V3> *morph = type == B_MORPH ? &mt->P : nullptr;
    float snap2 = B.edgeLen * B.edgeLen * 1e-8f;  // close enough: restore the stored point exactly
    pfor((int)cs.size(), 1, [&](int i) {
      int ci = cs[i];
      Chunk &k = B.ch[ci];
      bool saved = false;
      const V3 *side = nullptr;
      if (carves) {
        auto &o = faced[slot[ci]];
        if (o.empty()) { o.alloc(k.v1 - k.v0); std::memcpy(o.p, B.N.p + k.v0, o.bytes()); }
        side = o.p;
      }
      const uint8_t *hd = hiddenIn(ci), *out = carves && slot[ci] < (int)gone.size() && !gone[slot[ci]].empty() ? gone[slot[ci]].p : nullptr;
      for (int v = k.v0; v < k.v1; v++) {
        if ((hd && hd[v]) || (out && out[v - k.v0])) continue;
        V3 p = B.P[v], sum{0, 0, 0}, first{0, 0, 0};
        float wt = 0, wm = 0;
        bool away = false;
        for (int q = 0; q < nd; q++) {
          V3 e = p - d[q].c;
          float l2 = len2(e);
          if (l2 >= r2) continue;
          float w1 = fall(fo, 1 - std::sqrt(l2) * ir);
          if (useAlpha && w1 > 0) w1 *= alphaAt(dot(e, tx[q]) * ir, dot(e, ty[q]) * ir);
          if (w1 <= 0) continue;
          V3 o{0, 0, 0};
          V3 dn = d[q].n;
          if (carves) {  // the far side stays: front and back only differ where they come close
            float up = dot(side[v - k.v0], dn);
            if (met) up = std::min(up, dot(B.N[v], dn));  // or it would crumple more and more
            if (up < 0) {
              w1 *= 1 + 4 * up;
              if (w1 <= 0) { away = true; continue; }
            }
          }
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
            case B_BUILDUP: {  // clay with a flat top and a hard edge, which piles up
              float ht = dot(p - d[q].aux, dn), pl = sgn * str * r * 0.3f;
              float g = sgn > 0 ? std::max(0.0f, pl - ht) : std::min(0.0f, pl - ht);
              o = dn * (g * std::min(1.0f, 3 * w1) * 0.5f);
              break;
            }
            case B_FLATTEN: o = dn * (-sgn * dot(p - d[q].aux, dn) * w1 * str * 0.6f); break;
            case B_TRIM: {  // only shaves off what stands out; inverted: only fills
              float ht = dot(p - d[q].aux, dn);
              if (sgn * ht > 0) o = dn * (-ht * w1 * str * 0.8f);
              break;
            }
            case B_PINCH: o = (e - dn * dot(e, dn)) * (-sgn * 0.2f * str * w1); break;
            case B_LAYER: o = dn * w1; break;
            default: break;  // mask, morph: only the weight
          }
          if (q == 0) first = o; else sum += o;
          wt += w1;
          wm = std::max(wm, w1);
        }
        if (away) far[i].push_back(v);
        if (wt <= 0) continue;
        V3 to{0, 0, 0};
        if (type == B_MORPH) {
          float f = wm * str * (1 - B.M[v]);
          to = (*morph)[v];
          V3 g = to - p;
          if (f <= 0 || (g.x == 0 && g.y == 0 && g.z == 0)) continue;
          if (sgn < 0) to = p - g * (f * 0.1f);
          else if (f < 1 && len2(g) > snap2) to = p + g * f;
        }
        if (!saved) {
          if (type == B_MASK) saveM(ci); else saveP(ci);
          saved = true;
        }
        if (type == B_MASK) {
          B.M[v] = std::clamp(B.M[v] + sgn * wm * str, 0.0f, 1.0f);
          continue;
        }
        if (type == B_MORPH) { B.P[v] = to; continue; }
        if (carves) dug[i].push_back({v, p});
        if (type == B_LAYER) {  // never higher than one layer per stroke, however often it is crossed
          auto &b = layW[slot[ci]];
          if (b.empty()) b.zalloc(k.v1 - k.v0);
          float &had = b[v - k.v0], now = wm * str;
          if (now <= had) continue;
          B.P[v] = p + norm(first + sum) * (sgn * r * 0.2f * (now - had) * (1 - B.M[v]));
          had = now;
          continue;
        }
        B.P[v] = p + (first + sum) * ((wm / wt) * (1 - B.M[v]));
      }
    });
    if (carves) through(cs, d, nd);
    markDraw(cs);
  }

  // Can a hole be opened? Only a mesh made by remesh() can be changed in places, and others should not be replaced.
  bool canCarve() const;
  // After a dab: did what it moved come out on the far side? The hole is made by a remesh, since what was pushed
  // through is inside out and so not part of the volume. When that is not possible, the surface stays where it was.
  void through(const std::vector<int> &cs, const Dab *d, int nd) {
    Level &B = L();
    const int n = (int)cs.size();
    size_t behind = 0;
    for (int i = 0; i < n; i++) behind += far[i].size();
    if (!behind) return;
    const bool hold = !canCarve();
    std::vector<int> pts, begin;
    std::vector<float> top(n), low(n);
    if (!hold && gone.size() < rec.uc.size()) gone.resize(rec.uc.size());
    for (int q = 0; q < nd; q++) {
      const V3 c = d[q].c, dn = d[q].n;
      const float r = d[q].r, r2 = r * r, e = B.edgeLen;
      pfor(n, 1, [&](int i) {
        top[i] = -1e30f; low[i] = 1e30f;
        for (int v : far[i]) if (len2(B.P[v] - c) < r2 && dot(B.N[v], dn) < -0.25f) top[i] = std::max(top[i], dot(B.P[v] - c, dn));
        for (Dug &g : dug[i]) if (len2(g.was - c) < r2) low[i] = std::min(low[i], dot(B.P[g.v] - c, dn));
      });
      float hi = *std::max_element(top.begin(), top.end()), lo = *std::min_element(low.begin(), low.end());
      if (lo > hi + 4 * e) continue;  // a thick wall. The back may rise between its points
      // The far points in a grid across the direction of the brush.
      V3 x = norm(std::fabs(dn.x) < 0.8f ? cross(dn, {1, 0, 0}) : cross(dn, {0, 1, 0})), y = cross(dn, x);
      const float cell = std::max(e * 1.5f, r / 256), ic = 1 / cell;
      const int m = (int)(2 * r * ic) + 1;
      auto at = [&](float u) { return std::clamp((int)((u + r) * ic), 0, m - 1); };
      auto place = [&](V3 p) { return at(dot(p, y)) * m + at(dot(p, x)); };
      begin.assign((size_t)m * m + 1, 0);
      auto each = [&](auto &&f) {
        for (int i = 0; i < n; i++) if (top[i] > -1e29f)
          for (int v : far[i]) { V3 p = B.P[v] - c; if (len2(p) < r2 && dot(B.N[v], dn) < -0.25f) f(v, place(p)); }
      };
      each([&](int, int k) { begin[k + 1]++; });
      for (size_t k = 1; k < begin.size(); k++) begin[k] += begin[k - 1];
      pts.resize(begin.back());
      std::vector<int> fill(begin.begin(), begin.end() - 1);
      each([&](int v, int k) { pts[fill[k]++] = v; });
      // First whether they meet at all. Then the skin around that place goes too: what is thinner than a face or two would
      // only be left in shreds.
      std::atomic<bool> any{false};
      for (int pass = !hold && crossed; pass < (hold ? 1 : 2); pass++) {
      const float skin = pass ? 1.5f * e : 0;
      if (pass && !any && !crossed) break;
      pfor(n, 1, [&](int i) {
        if (!pass && !hold && any) return;
        for (Dug &g : dug[i]) {
          V3 a = g.was - c, b = B.P[g.v] - c;
          if (len2(a) >= r2) continue;
          float h0 = dot(a, dn), h1 = dot(b, dn), best = cell * cell, back = 0;
          if (h1 >= h0 || h1 > hi + 4 * e || (!gone.empty() && !gone[slot[cs[i]]].empty() && gone[slot[cs[i]]][g.v - B.ch[cs[i]].v0])) continue;
          int px = at(dot(b, x)), py = at(dot(b, y));
          bool found = false, rim0 = false;
          for (int j = std::max(0, py - 1); j <= std::min(m - 1, py + 1); j++)
            for (int l = std::max(0, px - 1); l <= std::min(m - 1, px + 1); l++)
              for (int k = begin[(size_t)j * m + l]; k < begin[(size_t)j * m + l + 1]; k++) {
                V3 t = b - (B.P[pts[k]] - c), side = t - dn * dot(t, dn);
                float s2 = len2(side);
                if (s2 >= best) continue;
                V3 nn = B.N[pts[k]];
                bool turn = dot(nn, faced[slot[cs[i]]][g.v - B.ch[cs[i]].v0]) >= 0;  // the same surface, where it turns away, or the rim of the hole
                if (turn && !pass) continue;
                float h = dot(B.P[pts[k]] - c, dn) - dot(side, nn) / dot(nn, dn);  // its plane, below or above this point
                if (h0 < h) continue;  // was behind it already: another part of the sculpt, in front of this one
                best = s2; back = h; found = true; rim0 = turn;
              }
          if (!found || h1 >= back + skin) continue;
          if (!pass) any = true;
          if (hold) B.P[g.v] = g.was;
          if (!pass) continue;
          if (rim0) { if (h1 < back) B.P[g.v] = g.was; continue; }  // no burr on the far side
          // One step out is enough for the remesh to see it. What goes on moving would only crumple.
          B.P[g.v] = B.P[g.v] + dn * (back - e - h1);
          auto &o = gone[slot[cs[i]]];
          const Chunk &k = B.ch[cs[i]];
          if (o.empty()) o.zalloc(k.v1 - k.v0);
          o[g.v - k.v0] = 1;
        }
      });
      }
      if (any) { if (hold) stuck = true; else crossed = true; }
    }
  }
  static double seconds() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
  // Opens the hole and goes on with the stroke. All of it stays one step for undo.
  void openHole(bool go) {
    const double t = seconds();
    const bool have = haveLast, held = stuck;
    const int count = dabs;
    const BrushParams b = bp;
    if (active) endPiece(false);
    if (carvePatch(*this) == 2) {
      if (pieces) undo.back().chain = true;
      pieces++;
      crossed = false;
    }
    const bool failed = crossed;
    if (go) { const float x = lastX, y = lastY, p = lastP, c = carry; startPiece(b); haveLast = have; dabs = count; lastX = x; lastY = y; lastP = p; carry = c; }
    stuck = held;
    cutAt = seconds();
    cutCost = failed ? 1e9 : cutAt - t;  // not again before the end of the stroke
  }

  // The path on the screen while the stroke goes on. Mirrored parts are there too when they are cut along the same view.
  Swath shownPath() const {
    Swath r = path;
    r.simplify();
    const size_t n = r.segs.size();
    for (int k = 1; k < r.nflip; k++) {
      // Does the mirror leave the lines of sight where they are? Tried with the corners of the view, near and far.
      auto see = [&](float x, float y, float z, V3 &q) { V3 p = r.ivp.persp({x, y, z}); float c; q = r.vp.persp(Swath::flip(p, r.flips[k]), &c); return c > 1e-6f && std::isfinite(q.x) && std::isfinite(q.y); };
      bool same = true;
      for (int i = 0; i < 4 && same; i++) {
        V3 a, b;
        same = see(i & 1 ? .5f : -.5f, i & 2 ? .5f : -.5f, 0.2f, a) && see(i & 1 ? .5f : -.5f, i & 2 ? .5f : -.5f, 0.99f, b) && std::fabs(a.x - b.x) < 2e-3f && std::fabs(a.y - b.y) < 2e-3f;
      }
      if (!same) continue;
      for (size_t i = 0; i < n; i++) {
        Swath::Seg s = r.segs[i];
        V3 a, b;
        if (!see(2 * s.ax / w - 1, 2 * s.ay / h - 1, 0.9f, a) || !see(2 * s.bx / w - 1, 2 * s.by / h - 1, 0.9f, b)) continue;
        r.segs.push_back({(a.x + 1) * 0.5f * w, (a.y + 1) * 0.5f * h, s.ar, (b.x + 1) * 0.5f * w, (b.y + 1) * 0.5f * h, s.br});
      }
    }
    return r;
  }
  // Takes away what is under the path. The mesh changes in place.
  void cutPath() {
    active = false;
    const int was = clock;
    ticked = false;
    tick();
    int r = -1;
    path.simplify();
    try { r = carvePatch(*this, &path); } catch (...) { active = true; clock = was; throw; }
    active = true;
    if (r == 2) undo.back().chain = pieces++ > 0; else clock = was;
    if (r >= 0) path.segs.clear();
  }
  int cutSample(float x, float y, float pr) {
    if (!canCarve()) { stuck = true; return 0; }
    const float r = std::max(1.0f, bp.size * (1 - bp.pressureSize * (1 - pr)));
    if (!haveLast) { path.segs.push_back({x, y, r, x, y, r}); haveLast = true; }
    else {
      if (std::hypot(x - lastX, y - lastY) < 0.5f) x = lastX, y = lastY, pr = lastP;
      else path.segs.push_back({lastX, lastY, lastR, x, y, r});
    }
    if (lastX != x || lastY != y || path.segs.size() == 1) lastR = r;
    lastX = x; lastY = y; lastP = pr;
    dabs++;
    return 1;
  }

  float alphaAt(float u, float v) const {  // both -1..1
    float x = (u * 0.5f + 0.5f) * alphaN - 0.5f, y = (v * 0.5f + 0.5f) * alphaN - 0.5f;
    int i = (int)std::floor(x), j = (int)std::floor(y), m = alphaN - 1;
    float a = x - i, b = y - j;
    auto at = [&](int s, int t) { return alpha[(size_t)std::clamp(t, 0, m) * alphaN + std::clamp(s, 0, m)]; };
    return (at(i, j) * (1 - a) + at(i + 1, j) * a) * (1 - b) + (at(i, j + 1) * (1 - a) + at(i + 1, j + 1) * a) * b;
  }
  // Snake hook: carry what is around the tip along with it.
  void hookBy(V3 by) {
    Level &B = L();
    Dab d[MIRRORS];
    V3 fl[MIRRORS];
    int nd = mirrors(fl);
    for (int q = 0; q < nd; q++) d[q] = {flip(hookAt, fl[q]), flip(grab.n, fl[q]), grabR, 1, flip(by, fl[q])};
    std::vector<int> cs = chunksIn(d, nd);
    if (cs.empty()) return;
    prepareTouch(cs);
    float r2 = grabR * grabR, k1 = 0.5f + 0.5f * bp.strength;
    pfor((int)cs.size(), 1, [&](int i) {
      Chunk &k = B.ch[cs[i]];
      const uint8_t *hd = hiddenIn(cs[i]);
      bool saved = false;
      for (int v = k.v0; v < k.v1; v++) {
        if (hd && hd[v]) continue;
        V3 sum{0, 0, 0};
        float wt = 0, wm = 0;
        for (int q = 0; q < nd; q++) {
          float l2 = len2(B.P[v] - d[q].c);
          if (l2 >= r2) continue;
          float x = fall(bp.falloff, 1 - std::sqrt(l2) / grabR);
          sum += d[q].aux * x;
          wt += x;
          wm = std::max(wm, x);
        }
        if (wt <= 0 || B.M[v] >= 1) continue;
        if (!saved) { saveP(cs[i]); saved = true; }
        B.P[v] += sum * (wm / wt * k1 * (1 - B.M[v]));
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
        const uint8_t *hd = hiddenIn(cs[i]);
        for (int v = k.v0; v < k.v1; v++) {
          if (hd && hd[v]) continue;
          V3 p = B.P[v];
          float l2 = len2(p - d[0].c);
          for (int q = 1; q < nd; q++) l2 = std::min(l2, len2(p - d[q].c));
          if (l2 >= r2) continue;
          float w1 = fall(bp.falloff, 1 - std::sqrt(l2) * ir) * str * (1 - B.M[v]);
          if (w1 <= 0) continue;
          int cnt = 0;
          bool bnd = B.rim(v);
          V3 s{0, 0, 0};
          B.eachNb(v, [&](int u) {
            if (bnd && !B.rim(u)) return;
            s += B.P[u];
            cnt++;
          });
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
    Dab d[MIRRORS];
    V3 fl[MIRRORS];
    int nd = mirrors(fl);
    for (int q = 0; q < nd; q++) d[q] = {flip(grab.p, fl[q]), grab.n, grabR, 1, {}};
    grabChunks = chunksIn(d, nd);
    prepareTouch(grabChunks);
    grabW.clear();
    grabW.resize(grabChunks.size());
    float r2 = grabR * grabR;
    pfor((int)grabChunks.size(), 1, [&](int i) {
      Chunk &k = B.ch[grabChunks[i]];
      int n = k.v1 - k.v0;
      Buf<float> wb((size_t)n * nd);
      bool any = false;
      const uint8_t *hd = hiddenIn(grabChunks[i]);
      for (int j = 0; j < n; j++) {
        float a[MIRRORS] = {}, s = 0, m = 0;
        for (int q = 0; q < nd && !(hd && hd[k.v0 + j]); q++) {
          float l2 = len2(B.P[k.v0 + j] - d[q].c);
          if (l2 < r2) a[q] = fall(bp.falloff, 1 - std::sqrt(l2) / grabR);
          s += a[q];
          m = std::max(m, a[q]);
        }
        if (s > 0) {
          float f = m / s * (1 - B.M[k.v0 + j]);
          for (int q = 0; q < nd; q++) a[q] *= f;
          any = true;
        }
        for (int q = 0; q < nd; q++) wb[(size_t)nd * j + q] = a[q];
      }
      if (any) { saveP(grabChunks[i]); grabW[i] = std::move(wb); }
    });
  }
  void moveTo(V3 delta) {
    Level &B = L();
    V3 by[MIRRORS];
    int nd = mirrors(by);
    for (int q = 0; q < nd; q++) by[q] = flip(delta, by[q]);
    pfor((int)grabChunks.size(), 1, [&](int i) {
      if (grabW[i].empty()) return;
      int c = grabChunks[i];
      Chunk &k = B.ch[c];
      const V3 *o = rec.uc[slot[c]].P.p;
      const float *g = grabW[i].p;
      for (int j = 0; j < k.v1 - k.v0; j++) {
        const float *a = g + (size_t)nd * j;
        V3 sum = by[0] * a[0];
        float any = a[0];
        for (int q = 1; q < nd; q++) { sum += by[q] * a[q]; any = std::max(any, a[q]); }
        if (any > 0) B.P[k.v0 + j] = o[j] + sum;
      }
    });
    markDraw(grabChunks);
  }

  // ---------------------------------------------------------------- strokes
  bool strokeBegin(const BrushParams &b) {
    if (active) strokeEnd(false);
    pieces = 0;
    ticked = rigid = false;
    crossed = stuck = false;
    cutCost = cutAt = 0;
    if (b.carve) freshen();  // it goes by the normals from the first dab on
    startPiece(b);
    cuts = carves && b.carve >= 3;
    path.segs.clear();
    if (cuts) { path.vp = vp; path.ivp = ivp; path.w = w; path.h = h; path.nflip = mirrors(path.flips); }
    return true;
  }
  bool startPiece(const BrushParams &b) {
    bp = b;
    bp.type = std::clamp(bp.type, 0, (int)B_COUNT - 1);
    if (bp.type == B_MORPH && !morphHere()) throw std::runtime_error("no morph target on this level");
    bp.size = std::max(1.0f, bp.size);
    const bool raises = bp.type == B_DRAW || bp.type == B_CLAY || bp.type == B_BUILDUP || bp.type == B_INFLATE || bp.type == B_LAYER;
    carves = bp.carve && (raises ? bp.invert : bp.type == B_CREASE && !bp.invert);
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
    layW.clear();
    gone.clear();
    faced.clear();
    paintId = 0;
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
    if (dot(hit.n, d) > 0) {
      if (crossed) return false;  // the far side from within: the hole is there, only not made yet
      hit.n = hit.n * -1.0f;
    }
    float sz = bp.size * (1 - bp.pressureSize * (1 - pr));
    float r = radiusAt(hit.p, std::max(1.0f, sz));
    float s = bp.strength * (1 - bp.pressureStrength * (1 - pr));
    if (!(r > 0) || !std::isfinite(r)) return false;
    V3 q = vp.persp(hit.p);
    right = ivp.persp({q.x + 2 * bp.size / w, q.y, q.z}) - hit.p;
    if (bp.type == B_FACE_SET && !paintId) paintBegin(hit.face);
    applyDab(hit.p, hit.n, r, s);
    dabs++;
    // At most a third of the time goes into holes. The layer brush has to know its points until the end.
    if (crossed && bp.carve == 1 && bp.type != B_LAYER && seconds() - cutAt >= 2 * cutCost) openHole(true);
    return true;
  }
  // Returns number of dabs applied by this sample.
  int strokeSample(float x, float y, float pr) {
    if (!active) return 0;
    if (cuts) return cutSample(x, y, pr);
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
    if (bp.type == B_HOOK) {
      if (!grab.ok) {
        V3 o, d;
        if (haveLast || !rayAt(x, y, o, d)) return 0;
        haveLast = true;
        grab = raycast(o, d);
        if (!grab.ok) return 0;
        grabR = radiusAt(grab.p, std::max(1.0f, bp.size * (1 - bp.pressureSize * (1 - pr))));
        grabZ = vp.persp(grab.p).z;
        hookAt = grab.p;
      } else {
        V3 d = ivp.persp({2 * x / w - 1, 2 * y / h - 1, grabZ}) - hookAt;
        float l = len(d);
        if (!(l > 0) || !std::isfinite(l)) return 0;
        int n = std::clamp((int)std::ceil(l / (grabR * 0.2f)), 1, 64);
        d = d * (1.0f / n);
        for (int i = 0; i < n; i++) { hookBy(d); hookAt += d; }
      }
      dabs++;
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
    if (cuts) {
      if (cancel) path.segs.clear();
      else if (!path.segs.empty() && bp.carve == 3) cutPath();
      crossed = !path.segs.empty();
    }
    int n = endPiece(cancel);
    if (cancel) {
      crossed = stuck = false;
      if (pieces) { doUndo(); redo.clear(); }
    } else if (crossed && !cuts && bp.carve == 1 && canCarve()) openHole(false);
    n += pieces;
    carves = false;
    return cancel ? 0 : n;
  }
  int endPiece(bool cancel) {
    if (!active) return 0;
    active = false;
    came.clear();
    for (size_t i = 0; i < gone.size(); i++)
      for (size_t j = 0; j < gone[i].n; j++) if (gone[i][j]) came.push_back(L().P[L().ch[rec.uc[i].c].v0 + j]);
    if (bp.type == B_FACE_SET) return paintEnd(cancel);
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
      rec.clock = clock;
      swapUndo(rec);
      rec = Undo();
      return 0;
    }
    if (bp.type == B_MASK) maskChanged();
    else {
      stamp();
      commit(y);
      // On stretched faces the stroke can turn normals further out than the brush margin.
      std::vector<uint8_t> hit(B.ch.size(), 0);
      for (auto &u : rec.uc) hit[u.c] = 1;
      B.surfaceChanged(hit, false);
    }
    int n = (int)rec.uc.size();
    if (carves) rec.chain = pieces++ > 0;
    push(std::move(rec));
    rec = Undo();
    return n;
  }
  void tick() { if (!ticked) { clock++; ticked = true; } }
  // The points this stroke moved were sculpted last now. Of whole parts that the gizmo moves, only where they are pulled
  // away from the rest: the others look the same. With levels there is no such history.
  void stamp() {
    if (nl() != 1) return;
    Level &B = L();
    tick();
    B.hist.resize(B.ch.size());
    pfor((int)rec.uc.size(), 1, [&](int i) {
      UChunk &u = rec.uc[i];
      if (u.P.empty()) return;
      const Chunk &k = B.ch[u.c];
      for (int v = k.v0; v < k.v1; v++) {
        V3 a = u.P[v - k.v0], b = B.P[v];
        if (a.x == b.x && a.y == b.y && a.z == b.z) continue;
        if (rigid) { bool pulled = false; B.eachNb(v, [&](int n) { pulled = pulled || B.M[n] != B.M[v]; }); if (!pulled) continue; }
        if (!u.hasH) keepH(u);
        B.histOf(u.c)[v - k.v0] = (uint32_t)clock << 8;
      }
    });
  }
  void keepH(UChunk &u) {
    const Buf<uint32_t> &h = L().hist[u.c];
    u.hasH = true;
    if (!h.empty()) { u.H.alloc(h.n); std::memcpy(u.H.p, h.p, h.bytes()); }
  }
  // Book the changes in rec: into the recorded layer y, or into the detail of the level.
  void commit(Layer *y) {
      Level &B = L();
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
      for (auto &u : rec.uc) B.moved[u.c] = B.since[u.c] = 1;
      changedAt(cur);
  }

  // ---------------------------------------------------------------- transform
  // The gizmo: moves what is visible and not masked, as a stroke that ends with strokeEnd. With symmetry, points on
  // the other side of a mirror plane than the pivot get the mirrored transform, and those on the plane stay on it.
  V3 pivot{};
  bool transformBegin(int sym, V3 at) {
    BrushParams b{};
    b.type = B_MOVE;
    b.sym = sym;
    strokeBegin(b);
    rigid = true;
    pivot = at;
    Level &B = L();
    const HideView *H = hidden();
    int n = (int)B.ch.size();
    std::vector<uint8_t> use(n, 0);
    pfor(n, 1, [&](int c) {
      if (H && H->vs[c] == 2) return;
      const uint8_t *hd = hiddenIn(c);
      for (int v = B.ch[c].v0; v < B.ch[c].v1 && !use[c]; v++) use[c] = B.M[v] < 1 && !(hd && hd[v]);
    });
    for (int c = 0; c < n; c++) if (use[c]) grabChunks.push_back(c);
    if (grabChunks.empty()) { strokeEnd(true); return false; }
    prepareTouch(grabChunks);
    pfor((int)grabChunks.size(), 1, [&](int i) { saveP(grabChunks[i]); });
    return true;
  }
  // m: 3 rows of 4, from where the points were at the beginning.
  void transformTo(const float *m) {
    if (!active) return;
    Level &B = L();
    struct Part { V3 x, y, z, t; } part[MIRRORS];
    for (int q = 0; q < MIRRORS; q++) {
      V3 f{q & 1 ? -1.0f : 1.0f, q & 2 ? -1.0f : 1.0f, q & 4 ? -1.0f : 1.0f};
      auto col = [&](int c) { return flip({m[c], m[4 + c], m[8 + c]}, f); };
      part[q] = {col(0) * f.x, col(1) * f.y, col(2) * f.z, col(3)};
    }
    int home = (pivot.x < 0) | (pivot.y < 0) << 1 | (pivot.z < 0) << 2, sym = bp.sym;
    float mid = B.edgeLen * 1e-3f;
    pfor((int)grabChunks.size(), 1, [&](int i) {
      int c = grabChunks[i];
      Chunk &k = B.ch[c];
      const uint8_t *hd = hiddenIn(c);
      const V3 *old = rec.uc[slot[c]].P.p;
      for (int v = k.v0; v < k.v1; v++) {
        float w1 = 1 - B.M[v];
        if (w1 <= 0 || (hd && hd[v])) continue;
        V3 o = old[v - k.v0];
        const Part &p = part[(((o.x < 0) | (o.y < 0) << 1 | (o.z < 0) << 2) ^ home) & sym];
        V3 to = p.x * o.x + p.y * o.y + p.z * o.z + p.t;
        if (w1 < 1) to = o + (to - o) * w1;
        if ((sym & 1) && std::fabs(o.x) < mid) to.x = o.x;
        if ((sym & 2) && std::fabs(o.y) < mid) to.y = o.y;
        if ((sym & 4) && std::fabs(o.z) < mid) to.z = o.z;
        B.P[v] = to;
      }
    });
    markDraw(grabChunks);
  }
  // The middle of the box around what a transform would move.
  bool freeCenter(V3 &out) {
    Level &B = L();
    const HideView *H = hidden();
    int n = (int)B.ch.size();
    const float big = 1e30f;
    std::vector<Box> box(n, Box{{big, big, big}, {-big, -big, -big}});
    pfor(n, 1, [&](int c) {
      if (H && H->vs[c] == 2) return;
      const uint8_t *hd = hiddenIn(c);
      Box b = box[c];
      for (int v = B.ch[c].v0; v < B.ch[c].v1; v++) {
        if (B.M[v] >= 0.5f || (hd && hd[v]) || B.gone(v)) continue;
        V3 p = B.P[v];
        b.lo = {std::min(b.lo.x, p.x), std::min(b.lo.y, p.y), std::min(b.lo.z, p.z)};
        b.hi = {std::max(b.hi.x, p.x), std::max(b.hi.y, p.y), std::max(b.hi.z, p.z)};
      }
      box[c] = b;
    });
    V3 lo{big, big, big}, hi{-big, -big, -big};
    for (auto &b : box) {
      lo = {std::min(lo.x, b.lo.x), std::min(lo.y, b.lo.y), std::min(lo.z, b.lo.z)};
      hi = {std::max(hi.x, b.hi.x), std::max(hi.y, b.hi.y), std::max(hi.z, b.hi.z)};
    }
    if (lo.x > hi.x) return false;
    out = (lo + hi) * 0.5f;
    return true;
  }
  // The nearest visible edge within px pixels that means something: at least `longer` pixels long, at an open or hidden
  // border, sharp, or between polygroups or masked and free parts. Looks only at the faces around the pointer.
  bool edgeAt(float x, float y, float px, float longer, V3 &ea, V3 &eb) {
    Level &B = L();
    const HideView *H = hidden();
    const uint16_t *g = groups();
    V3 o, d;
    std::vector<int> todo;
    std::unordered_set<int> seen;
    for (int i = 0; i < 9; i++) {
      float t = (i - 1) * 0.7853982f, r = i ? px : 0;
      if (!rayAt(x + r * std::cos(t), y + r * std::sin(t), o, d)) continue;
      Hit hit = raycast(o, d);
      if (hit.ok && seen.insert(hit.face).second) todo.push_back(hit.face);
    }
    auto normal = [&](int f) {
      V3 n{0, 0, 0};
      int a = B.fbeg(f), b = B.fend(f);
      for (int i = a + 1; i + 1 < b; i++) n += cross(B.P[B.fv[i]] - B.P[B.fv[a]], B.P[B.fv[i + 1]] - B.P[B.fv[a]]);
      return norm(n);
    };
    struct Found { float far, t; int a, b; };
    std::vector<Found> found;
    for (size_t at = 0; at < todo.size() && todo.size() < 200000; at++) {
      int f = todo[at], s = B.fbeg(f), n = B.fend(f) - s;
      for (int i = 0; i < n; i++) {
        int a = B.fv[s + i], b = B.fv[s + (i + 1) % n];
        float wa, wb;
        V3 p = vp.persp(B.P[a], &wa), q = vp.persp(B.P[b], &wb);
        if (wa <= 0 || wb <= 0) continue;
        float ax = (p.x + 1) * w / 2 - x, ay = (p.y + 1) * h / 2 - y, dx = (q.x - p.x) * w / 2, dy = (q.y - p.y) * h / 2;
        float l2 = dx * dx + dy * dy, t = l2 > 0 ? std::clamp(-(ax * dx + ay * dy) / l2, 0.0f, 1.0f) : 0;
        float far = std::hypot(ax + dx * t, ay + dy * t);
        if (far > px) continue;
        int other = -1;
        for (int k = B.vfo[a]; k < B.ve(a) && other < 0; k++) {
          int e = B.vf[k];
          if (e == f || (H && H->F[e])) continue;
          for (int j = B.fbeg(e); j < B.fend(e); j++) if (B.fv[j] == b) other = e;
        }
        if (other >= 0 && seen.insert(other).second) todo.push_back(other);
        if (l2 >= longer * longer || other < 0 || (g && g[f] != g[other]) || (B.M[a] > 0.5f) != (B.M[b] > 0.5f)
            || dot(normal(f), normal(other)) < 0.766f) found.push_back({far, t, a, b});
      }
    }
    std::sort(found.begin(), found.end(), [](const Found &p, const Found &q) { return p.far < q.far; });
    if (found.size() > 24) found.resize(24);
    for (auto &e : found) {
      V3 c = B.P[e.a] + (B.P[e.b] - B.P[e.a]) * e.t, s = vp.persp(c);
      if (!rayAt((s.x + 1) * w / 2, (s.y + 1) * h / 2, o, d)) continue;
      Hit hit = raycast(o, d);
      if (hit.ok && dot(hit.p - c, d) < -std::max(radiusAt(c, 4), B.edgeLen * 0.01f)) continue;  // something is in front
      ea = B.P[e.a];
      eb = B.P[e.b];
      return true;
    }
    return false;
  }

  // ---------------------------------------------------------------- morph target
  bool morphHere() { return mt && mt->level == cur && mt->P.n == (size_t)L().nv; }
  void morphSet(bool store) {
    if (active || (!store && !mt)) return;
    Undo u;
    u.level = cur;
    u.hasMt = true;
    u.mt = std::move(mt);
    mt.reset();
    if (store) {
      mt = std::make_shared<MorphTarget>();
      mt->level = cur;
      mt->P.alloc(L().nv);
      pcopy(mt->P.p, L().P.p, mt->P.bytes());
    }
    push(std::move(u));
    version++;
  }
  void tradeMorph() {
    if (!morphHere()) return;
    Level &B = L();
    std::vector<uint8_t> hit(B.ch.size(), 0);
    pfor((int)B.ch.size(), 1, [&](int c) {
      Chunk &k = B.ch[c];
      V3 *q = mt->P.p + k.v0, *p = B.P.p + k.v0;
      if (k.v0 == k.v1 || !std::memcmp(q, p, (size_t)(k.v1 - k.v0) * sizeof(V3))) return;
      std::swap_ranges(p, p + (k.v1 - k.v0), q);
      hit[c] = B.dirtyD[c] = B.moved[c] = B.since[c] = 1;
    });
    B.surfaceChanged(hit, false);
    changedAt(cur);
  }
  // Move the whole surface by t towards the target (1: onto it, negative: away from it).
  void morphBy(float t, bool swap, int tag) {
    if (active) return;
    if (!morphHere()) throw std::runtime_error("no morph target on this level");
    if (swap && !recording()) {
      Undo u;
      u.kind = Undo::SWITCH;
      u.level = cur;
      tradeMorph();
      push(std::move(u));
      return;
    }
    if (tag && !undo.empty() && redo.empty() && undo.back().kind == Undo::STROKE && undo.back().tag == tag && undo.back().level == cur) {
      if (t != 0 && !undo.back().ld) {
        // Work from the shape the undo step holds: copying gigabytes per slider step would be slow.
        Undo &u = undo.back();
        Level &B = L();
        std::vector<uint8_t> hit(B.ch.size(), 0);
        pfor((int)u.uc.size(), 1, [&](int i) {
          Chunk &k = B.ch[u.uc[i].c];
          const V3 *q = mt->P.p + k.v0, *o = u.uc[i].P.p;
          for (int j = 0; j < k.v1 - k.v0; j++) B.P[k.v0 + j] = t == 1 ? q[j] : o[j] + (q[j] - o[j]) * t;
          hit[u.uc[i].c] = B.dirtyD[u.uc[i].c] = B.moved[u.uc[i].c] = B.since[u.uc[i].c] = 1;
        });
        B.surfaceChanged(hit, false);
        changedAt(cur);
        return;
      }
      swapUndo(undo.back());  // still the same slider drag: start again from its first shape
      undo.pop_back();
    }
    if (t == 0) return;
    Level &B = L();
    int n = (int)B.ch.size();
    rec = Undo();
    rec.level = cur;
    rec.tag = tag;
    std::vector<UChunk> uc(n);
    std::shared_ptr<MorphTarget> old;
    if (swap) {
      old = std::make_shared<MorphTarget>();
      old->level = cur;
      old->P.alloc(B.nv);
      pcopy(old->P.p, B.P.p, B.P.bytes());
    }
    pfor(n, 1, [&](int c) {
      Chunk &k = B.ch[c];
      size_t m = (size_t)(k.v1 - k.v0);
      const V3 *q = mt->P.p + k.v0;
      if (!m || !std::memcmp(q, B.P.p + k.v0, m * sizeof(V3))) return;
      uc[c].c = c;
      uc[c].P.alloc(m);
      std::memcpy(uc[c].P.p, B.P.p + k.v0, m * sizeof(V3));
      for (size_t i = 0; i < m; i++) {
        V3 &p = B.P[k.v0 + i];
        p = t == 1 ? q[i] : p + (q[i] - p) * t;
      }
    });
    for (auto &u : uc) if (!u.P.empty()) rec.uc.push_back(std::move(u));
    if (rec.uc.empty()) { rec = Undo(); return; }
    std::vector<uint8_t> hit(n, 0);
    for (auto &u : rec.uc) hit[u.c] = 1;
    B.surfaceChanged(hit, false);
    for (int c = 0; c < n; c++) if (B.draw[c]) rec.redraw.push_back(c);
    commit(recording());
    if (swap) { rec.hasMt = true; rec.mt = std::move(mt); mt = std::move(old); }
    push(std::move(rec));
    rec = Undo();
  }
  // Closed shell between the target and the surface, over all faces that moved.
  // Last Reconstruct or cut: old Blender vertex, corner, face per new one, or -1. Mix: those between several.
  struct Mix { int to, id[3]; float w[3]; };
  std::vector<int> recV, recC, recF;
  std::vector<Mix> mixV, mixC;
  std::vector<V3> diffP;
  std::vector<int> diffC, diffF;
  void diffMesh() {
    if (!morphHere()) throw std::runtime_error("no morph target on this level");
    Level &B = L();
    diffP.clear(); diffC.clear(); diffF.clear();
    float e2 = B.edgeLen * B.edgeLen * 1e-8f;
    std::vector<uint8_t> mv(B.nv), sel(B.nf, 0);
    pblocks(B.nv, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) mv[v] = len2(B.P[v] - mt->P[v]) > e2; });
    pblocks(B.nf, 65536, [&](int64_t a, int64_t b) {
      for (int f = (int)a; f < b; f++) for (int c = B.fbeg(f); c < B.fend(f); c++) if (mv[B.fv[c]]) sel[f] = 1;
    });
    std::vector<int> top(B.nv, -1), bot(B.nv, -1);
    for (int f = 0; f < B.nf; f++) {
      if (!sel[f]) continue;
      for (int c = B.fbeg(f); c < B.fend(f); c++) {
        int v = B.fv[c];
        if (top[v] >= 0) continue;
        top[v] = (int)diffP.size();
        diffP.push_back(B.P[v]);
        // Unmoved points on the rim are shared, which closes the shell there.
        bool rim = B.rim(v);
        for (int k = B.vfo[v]; k < B.ve(v); k++) rim |= !sel[B.vf[k]];
        if (rim && !mv[v]) { bot[v] = top[v]; continue; }
        bot[v] = (int)diffP.size();
        diffP.push_back(mt->P[v]);
      }
    }
    B.buildEdges();
    auto face = [&](std::initializer_list<int> q) {
      std::vector<int> o;
      for (int x : q) if (std::find(o.begin(), o.end(), x) == o.end()) o.push_back(x);
      if (o.size() < 3) return;
      diffF.push_back((int)o.size());
      diffC.insert(diffC.end(), o.begin(), o.end());
    };
    for (int f = 0; f < B.nf; f++) {
      if (!sel[f]) continue;
      int b = B.fbeg(f), n = B.fend(f) - b;
      diffF.push_back(n);
      for (int i = 0; i < n; i++) diffC.push_back(top[B.fv[b + i]]);
      diffF.push_back(n);
      for (int i = n - 1; i >= 0; i--) diffC.push_back(bot[B.fv[b + i]]);
      for (int i = 0; i < n; i++) {
        int v = B.fv[b + i], w2 = B.fv[b + (i + 1) % n];
        const Edge &e = B.e[B.findEdge(v, w2)];
        int g = e.f1 < 0 ? -1 : e.f0 == f ? e.f1 : e.f0;
        if (g < 0 || !sel[g]) face({top[w2], top[v], bot[v], bot[w2]});
      }
    }
    if (cur == nl() - 1) B.dropEdges();  // only a level with another one above needs them
  }

  // Recompute normals and bounds of flagged chunks, and list them for upload.
  int updateDraw(int *out) {
    Level &B = L();
    std::vector<int> cs, stale;
    for (int c = 0; c < (int)B.ch.size(); c++)
      if (B.draw[c]) { cs.push_back(c); if (B.draw[c] == 1) stale.push_back(c); }
    refresh(stale);
    for (size_t i = 0; i < cs.size(); i++) { if (out) out[i] = cs[i]; B.draw[cs[i]] = 0; B.up[cs[i]] = B.refield[cs[i]] = 1; }
    return (int)cs.size();
  }
  void refresh(const std::vector<int> &cs) {
    Level &B = L();
    pfor((int)cs.size(), 1, [&](int i) { B.chunkNormals(cs[i]); });
  }

  // ---------------------------------------------------------------- hiding
  HideView hv;
  // Faces of level m that come from face f of level l <= m: [first, second).
  std::pair<int64_t, int64_t> children(int l, int m, int64_t f) const {
    if (l == m) return {f, f + 1};
    int64_t k = 1;
    for (int i = l + 1; i < m; i++) k *= 4;
    if (l || lv[0]->quads) return {f * 4 * k, (f + 1) * 4 * k};
    return {lv[0]->foff[f] * k, lv[0]->foff[f + 1] * k};
  }
  // The hidden faces as faces of level l. A coarse face is hidden when all of its parts are.
  std::shared_ptr<Hide> hideAt(int l) const {
    auto r = std::make_shared<Hide>();
    r->level = l;
    r->F.alloc(lv[l]->nf);
    int m = hide->level;
    std::atomic<bool> any{false};
    pblocks(m < l ? lv[m]->nf : lv[l]->nf, 4096, [&](int64_t a, int64_t b) {
      for (int64_t f = a; f < b; f++) {
        if (m < l) {
          auto [x, y] = children(m, l, f);
          std::memset(r->F.p + x, hide->F[f], y - x);
          if (hide->F[f] && !any) any = true;  // one write: threads would queue for it
          continue;
        }
        auto [x, y] = children(l, m, f);
        uint8_t all = 1;
        for (int64_t i = x; i < y; i++) all &= hide->F[i];
        r->F[f] = all;
        if (all && !any) any = true;
      }
    });
    return any ? r : nullptr;
  }
  const HideView *hidden() {
    if (!hide) {
      if (hv.src) { int s = hv.serial; hv = HideView(); hv.serial = s; }
      return nullptr;
    }
    if (hv.src == hide && hv.lv == lv[cur]) return &hv;
    Level &B = L();
    hv.src = hide;
    hv.lv = lv[cur];
    hv.serial++;
    auto h = hideAt(cur);
    if (h) hv.F = std::move(h->F); else hv.F.zalloc(B.nf);
    hv.V.alloc(B.nv);
    int n = (int)B.ch.size();
    hv.fs.assign(n, 0);
    hv.vs.assign(n, 0);
    std::atomic<int64_t> faces{0};
    pfor(n, 1, [&](int c) {
      Chunk &k = B.ch[c];
      int q = 0;
      for (int f = k.f0; f < k.f1; f++) q += hv.F[f];
      faces += q;
      hv.fs[c] = q == 0 ? 0 : q == k.f1 - k.f0 ? 2 : 1;
    });
    pfor(n, 1, [&](int c) {
      Chunk &k = B.ch[c];
      int q = 0;
      for (int v = k.v0; v < k.v1; v++) {
        uint8_t all = B.vfo[v] < B.ve(v);
        for (int i = B.vfo[v]; i < B.ve(v); i++) all &= hv.F[B.vf[i]];
        hv.V[v] = all;
        q += all;
      }
      hv.vs[c] = q == 0 ? 0 : q == k.v1 - k.v0 ? 2 : 1;
    });
    hv.faces = faces;
    return &hv;
  }
  // Show everything (null) or take over a new state. False when that would change nothing.
  bool setHide(std::shared_ptr<Hide> h) {
    if (h) {
      std::atomic<int64_t> n{0};
      pblocks((int64_t)h->F.n, 65536, [&](int64_t a, int64_t b) { int64_t k = 0; for (int64_t i = a; i < b; i++) k += h->F[i]; n += k; });
      if (n == (int64_t)h->F.n) return false;  // never hide the whole mesh
      if (!n) h.reset();
      else if (hide) {
        const HideView *H = hidden();
        if (hide->level == cur && !std::memcmp(H->F.p, h->F.p, h->F.n)) return false;
      }
    }
    if (!h && !hide) return false;
    Undo u;
    u.kind = Undo::HIDE;
    u.hide = hide;
    hide = std::move(h);
    push(std::move(u));
    return true;
  }
  std::shared_ptr<Hide> hideCopy() {
    auto h = std::make_shared<Hide>();
    h->level = cur;
    h->F.zalloc(L().nf);
    if (auto *H = hidden()) pcopy(h->F.p, H->F.p, H->F.n);
    return h;
  }
  bool invertHide() {
    if (active || !hide) return false;
    auto h = hideCopy();
    pblocks(L().nf, 65536, [&](int64_t a, int64_t b) { for (int64_t i = a; i < b; i++) h->F[i] ^= 1; });
    return setHide(h);
  }
  // Keep only what the outline touches, or hide what lies completely in it. With symmetry the mirrored
  // outline counts as well. Returns 1 when something changed, 0 when not, 2 when the outline missed.
  int hideShape(const Shape &q, bool keep, bool sym) {
    if (active) return 0;
    Level &B = L();
    auto h = hideCopy();
    Buf<uint8_t> in(B.nv);
    pblocks(B.nv, 16384, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) {
        D3 p = dbl(B.P[v]);
        in[v] = q.inside(p) || (sym && q.inside({-p.x, p.y, p.z}));
      }
    });
    std::atomic<bool> hit{false};
    int spot = -1;  // the outline can lie within a single large face
    if (!q.line) {
      V3 o, d;
      if (rayAt((float)(q.x0 + q.x1) / 2, (float)(q.y0 + q.y1) / 2, o, d)) { Hit t = raycast(o, d); if (t.ok) spot = t.face; }
      if (spot >= 0 && !q.insideExact((q.x0 + q.x1) / 2, (q.y0 + q.y1) / 2)) spot = -1;
    }
    pblocks(B.nf, 16384, [&](int64_t a, int64_t b) {
      for (int f = (int)a; f < b; f++) {
        int n = 0, k = B.fend(f) - B.fbeg(f);
        for (int c = B.fbeg(f); c < B.fend(f); c++) n += in[B.fv[c]];
        if (f == spot) n = std::max(n, 1);
        if (n && !h->F[f] && !hit) hit = true;
        if (keep ? !n : n == k) h->F[f] = 1;
      }
    });
    if (!hit) return 2;
    return setHide(h);
  }
  // ---------------------------------------------------------------- polygroups
  struct GroupView {
    std::shared_ptr<Groups> src;
    std::shared_ptr<Level> lv;
    Buf<uint16_t> own;
    const uint16_t *F = nullptr;
    int serial = 0;
    std::vector<int> painted;  // chunks with changed faces that still have their old colors
    void repaint(int c) {
      if (painted.size() > 1000000) { painted.clear(); serial++; }  // not drawn for long: color all again
      painted.push_back(c);
    }
  } gv;
  Buf<uint16_t> groupsAt(int l) const {
    Buf<uint16_t> r((size_t)lv[l]->nf);
    int m = grp->level;
    if (m == l) { pcopy(r.p, grp->F.p, r.bytes()); return r; }
    pblocks(m < l ? lv[m]->nf : lv[l]->nf, 4096, [&](int64_t a, int64_t b) {
      for (int64_t f = a; f < b; f++) {
        if (m < l) { auto [x, y] = children(m, l, f); std::fill(r.p + x, r.p + y, grp->F[f]); }
        else r[f] = grp->F[children(l, m, f).first];
      }
    });
    return r;
  }
  // Per face of the current level, or null.
  const uint16_t *groups() {
    if (!grp) {
      if (gv.src) { int s = gv.serial; gv = GroupView(); gv.serial = s; }
      return nullptr;
    }
    if (gv.src != grp || gv.lv != lv[cur]) {
      gv.src = grp;
      gv.lv = lv[cur];
      gv.serial++;
      gv.painted.clear();
      gv.own.clear();
      if (grp->level != cur) gv.own = groupsAt(cur);
      gv.F = grp->level == cur ? grp->F.p : gv.own.p;
    }
    return gv.F;
  }
  static int topGroup(const Buf<uint16_t> &F) {
    std::atomic<int> top{0};
    pblocks((int64_t)F.n, 1 << 18, [&](int64_t a, int64_t b) {
      int k = 0;
      for (int64_t i = a; i < b; i++) k = std::max<int>(k, F[i]);
      int o = top.load();
      while (k > o && !top.compare_exchange_weak(o, k)) {}
    });
    return top;
  }
  // Number of a new group: after the highest, or when that is the last there is, the first unused one. 65536: none left.
  int nextGroup() const {
    int id = 1 + (grp ? topGroup(grp->F) : 1);
    if (id <= 65535) return id;
    std::vector<uint8_t> used(65537, 0);
    for (size_t i = 0; i < grp->F.n; i++) used[grp->F[i]] = 1;
    for (id = 2; used[id]; id++) {}
    return id;
  }
  void setGroups(std::shared_ptr<Groups> g) {
    Undo u;
    u.kind = Undo::GROUPS;
    u.grp = grp;
    grp = std::move(g);
    push(std::move(u));
    version++;
  }
  // id(face of the current level): its new group, or -1 to keep the old one.
  template <class F> void regroup(F &&id) { setGroups(regrouped(id)); }
  template <class F> std::shared_ptr<Groups> regrouped(F &&id) {
    Level &B = L();
    auto g = std::make_shared<Groups>();
    int m = g->level = std::max(cur, grp ? grp->level : 0);
    g->F.alloc(children(cur, m, B.nf - 1).second);
    const uint16_t *old = groups();
    bool fine = m > cur;
    pblocks(B.nf, 16384, [&](int64_t a, int64_t b) {
      for (int64_t f = a; f < b; f++) {
        auto [x, y] = children(cur, m, f);
        int k = id((int)f);
        if (k < 0 && fine) std::copy(grp->F.p + x, grp->F.p + y, g->F.p + x);
        else std::fill(g->F.p + x, g->F.p + y, (uint16_t)(k >= 0 ? k : old ? old[f] : 1));
      }
    });
    return g;
  }
  // Take over Blender's face sets, one per face of the current level in Blender's order. null: all have the default.
  // Not an undo step. Finer levels keep theirs where nothing differs. Returns the number of faces that did.
  int64_t syncGroups(const int *in, bool apply) {
    Level &B = L();
    int nf = B.nf;
    B.number();
    auto raw = [&](int f) { int64_t x = in && (cur || B.origF[f] >= 0) ? in[cur ? f : B.origF[f]] : 1; return (int)std::min<int64_t>(x < 0 ? -x : x ? x : 1, INT_MAX); };
    std::atomic<bool> big{false}, plain{true};
    pblocks(nf, 65536, [&](int64_t a, int64_t b) {
      for (int64_t f = a; f < b; f++) { int x = raw((int)f); if (x != 1 && plain) plain = false; if (x > 65535 && !big) big = true; }
    });
    // Numbers that do not fit here are replaced, and all others with them.
    std::vector<int> ids;
    if (big) {
      std::mutex m;
      pblocks(nf, 1 << 18, [&](int64_t a, int64_t b) {
        std::vector<int> k;
        for (int64_t f = a; f < b; f++) if (int x = raw((int)f); x != 1 && (k.empty() || k.back() != x)) k.push_back(x);
        std::sort(k.begin(), k.end());
        k.erase(std::unique(k.begin(), k.end()), k.end());
        std::lock_guard<std::mutex> l(m);
        std::vector<int> u;
        std::set_union(ids.begin(), ids.end(), k.begin(), k.end(), std::back_inserter(u));
        ids = std::move(u);
      });
      if (ids.size() > 65534) throw std::runtime_error("too many face sets");
    }
    auto id = [&](int f) { int x = raw(f); return ids.empty() || x == 1 ? x : 2 + (int)(std::lower_bound(ids.begin(), ids.end(), x) - ids.begin()); };
    const uint16_t *old = groups();
    std::atomic<int64_t> n{0};
    pblocks(nf, 65536, [&](int64_t a, int64_t b) {
      int64_t k = 0;
      for (int64_t f = a; f < b; f++) k += id((int)f) != (old ? old[f] : 1);
      n += k;
    });
    if (!n || !apply) return n;
    if (plain && grp->level <= cur) grp = nullptr;
    else grp = regrouped([&](int f) { int x = id(f); return x != (old ? old[f] : 1) ? x : -1; });
    version++;
    return n;
  }
  // A new group from what is masked, which also clears the mask, or without a mask from what is visible. When that
  // is everything, all get the default, as in Blender.
  bool groupNew() {
    if (active) return false;
    Level &B = L();
    int id = nextGroup();
    if (id > 65535) throw std::runtime_error("too many face sets: use Face Sets from Loose Parts to number them again");
    const HideView *H = hidden();
    bool masked = B.hasMask();
    if (!masked && !H) {
      if (!grp) return false;
      setGroups(nullptr);
      return true;
    }
    std::atomic<bool> any{false};
    auto in = [&](int f) {
      if (H && H->F[f]) return false;
      if (!masked) return true;
      float m = 0;
      int s = B.fbeg(f), e = B.fend(f);
      for (int c = s; c < e; c++) m += B.M[B.fv[c]];
      return m > 0.5f * (e - s);
    };
    pblocks(B.nf, 16384, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b && !any; f++) if (in((int)f)) any = true; });
    if (!any) return false;
    regroup([&](int f) { return in(f) ? id : -1; });
    if (masked) {
      size_t n = undo.size();
      auto *last = &undo.back();
      maskOp(0);
      if (undo.size() != n || &undo.back() != last) undo.back().chain = true;
    }
    return true;
  }
  // One group per connected visible part.
  bool groupParts() {
    if (active) return false;
    Level &B = L();
    const HideView *H = hidden();
    const uint8_t *hf = H ? H->F.p : nullptr;
    Buf<int> up = connect(hf), id;
    id.zalloc(B.nv);
    auto root = [&](int f) { int v = B.fv[B.fbeg(f)]; while (up[v] != v) v = up[v]; return v; };
    int base = !hf ? 0 : grp ? topGroup(grp->F) : 1, n = 0;
    for (int f = 0; f < B.nf; f++) {
      if (hf && hf[f]) continue;
      int r = root(f);
      if (!id[r]) id[r] = 1 + (base + n++) % 65535;
    }
    regroup([&](int f) { return hf && hf[f] ? -1 : id[root(f)]; });
    return true;
  }

  // One group per connected visible part that faces about the same way, up to `degrees` from the direction of its
  // group. Neighbouring faces are not compared: on a dense mesh they hardly differ, not even along an edge. The
  // directions are those most of the surface has, so flat sides stay whole and rounded edges are divided between them.
  bool groupNormals(float degrees) {
    if (active) return false;
    Level &B = L();
    const HideView *H = hidden();
    const uint8_t *hf = H ? H->F.p : nullptr;
    const float PI = 3.14159265f, most = std::clamp(degrees, 5.0f, 90.0f) * PI / 180;
    // The area per direction, in the cells of a cube. No normal in a cell is further than CELL from another one.
    constexpr int R = 32, CELLS = 6 * R * R;
    constexpr float CELL = 0.09f;
    auto normal = [&](int f, V3 &n) {
      n = B.faceNormal(f);
      float l = std::sqrt(len2(n));
      if (!(l > 0 && l < 1e30f)) return 0.0f;
      n = n * (1 / l);
      return l;
    };
    auto cell = [&](V3 n) {
      float x = std::fabs(n.x), y = std::fabs(n.y), z = std::fabs(n.z), u, v, m;
      int side;
      if (x >= y && x >= z) { side = n.x < 0; m = x; u = n.y; v = n.z; }
      else if (y >= z) { side = 2 + (n.y < 0); m = y; u = n.x; v = n.z; }
      else { side = 4 + (n.z < 0); m = z; u = n.x; v = n.y; }
      auto at = [&](float a) { return std::clamp((int)((a / m + 1) * (R / 2)), 0, R - 1); };
      return (side * R + at(u)) * R + at(v);
    };
    struct Sum { double x = 0, y = 0, z = 0, a = 0; };
    constexpr int64_t BLOCK = 1 << 20;
    std::vector<std::vector<Sum>> part((B.nf + BLOCK - 1) / BLOCK);
    pblocks(B.nf, BLOCK, [&](int64_t a, int64_t b) {
      auto &s = part[a / BLOCK];
      s.resize(CELLS);
      for (int f = (int)a; f < b; f++) {
        V3 n;
        float l;
        if ((hf && hf[f]) || !(l = normal(f, n))) continue;
        Sum &c = s[cell(n)];
        c.x += (double)n.x * l; c.y += (double)n.y * l; c.z += (double)n.z * l; c.a += l;
      }
    });
    struct Cell { V3 n; Sum s; double score = 0; bool taken = false; };
    std::vector<Cell> cells;
    std::vector<int> cellAt(CELLS, -1);
    for (int i = 0; i < CELLS; i++) {
      Sum t;
      for (auto &s : part) { t.x += s[i].x; t.y += s[i].y; t.z += s[i].z; t.a += s[i].a; }
      double l = std::sqrt(t.x * t.x + t.y * t.y + t.z * t.z);
      if (!(l > 0)) continue;
      cellAt[i] = (int)cells.size();
      cells.push_back({V3{(float)(t.x / l), (float)(t.y / l), (float)(t.z / l)}, t});
    }
    part.clear();
    // Again and again the direction with the most area around it, without what the ones before it cover.
    const float around = std::cos(std::min(most / 2, PI / 18)), cover = std::cos(most);
    pfor((int)cells.size(), 64, [&](int i) { for (auto &o : cells) if (dot(o.n, cells[i].n) >= around) cells[i].score += o.s.a; });
    // Little that is left just outside, as at round corners, gets none of its own. Little: under half of what a ball has.
    double little = 0;
    for (auto &o : cells) little += o.s.a;
    little *= (1 - around) / 4;
    const float nearly = std::cos(most * 1.25f);
    std::vector<V3> dirs;
    while (true) {
      int top = -1;
      for (int i = 0; i < (int)cells.size(); i++) if (!cells[i].taken && (top < 0 || cells[i].score > cells[top].score)) top = i;
      if (top < 0) break;
      if (cells[top].score < little && std::any_of(dirs.begin(), dirs.end(), [&](V3 d) { return dot(cells[top].n, d) >= nearly; })) {
        cells[top].taken = true;
        for (auto &o : cells) if (dot(o.n, cells[top].n) >= around) o.score -= cells[top].s.a;
        continue;
      }
      double x = 0, y = 0, z = 0;
      for (auto &o : cells) if (!o.taken && dot(o.n, cells[top].n) >= around) { x += o.s.x; y += o.s.y; z += o.s.z; }
      double l = std::sqrt(x * x + y * y + z * z);
      V3 d = l > 0 ? V3{(float)(x / l), (float)(y / l), (float)(z / l)} : cells[top].n;
      dirs.push_back(d);
      for (int i = 0; i < (int)cells.size(); i++) {
        Cell &c = cells[i];
        if (c.taken || (i != top && dot(c.n, d) < cover)) continue;
        c.taken = true;
        for (auto &o : cells) if (dot(o.n, c.n) >= around) o.score -= c.s.a;
      }
    }
    if (dirs.empty()) dirs.push_back({0, 0, 1});
    // Each face goes to the nearest one. Per cell, those that can be.
    std::vector<std::vector<int>> can(cells.size());
    pfor((int)cells.size(), 64, [&](int i) {
      auto away = [&](V3 d) { return std::acos(std::clamp(dot(cells[i].n, d), -1.0f, 1.0f)); };
      float best = 10;
      for (V3 d : dirs) best = std::min(best, away(d));
      for (int k = 0; k < (int)dirs.size(); k++) if (away(dirs[k]) <= best + 2 * CELL) can[i].push_back(k);
    });
    Buf<uint16_t> dir(B.nf);  // 0: hidden
    pblocks(B.nf, 16384, [&](int64_t a, int64_t b) {
      for (int f = (int)a; f < b; f++) {
        dir[f] = 0;
        if (hf && hf[f]) continue;
        V3 n;
        int k = 0;
        if (normal(f, n)) {
          float best = -2;
          if (int c = cellAt[cell(n)]; c >= 0) for (int j : can[c]) if (float x = dot(n, dirs[j]); x > best) { best = x; k = j; }
        }
        dir[f] = (uint16_t)(1 + k);
      }
    });

    // The connected parts of those. Faces are neighbours over an edge.
    auto around4 = [&](int f, auto &&fn) {
      int s = B.fbeg(f), n = B.fend(f) - s;
      for (int i = 0; i < n; i++) {
        int v = B.fv[s + i], w = B.fv[s + (i + 1) % n];
        for (int q = B.vfo[v]; q < B.ve(v); q++) {
          int g = B.vf[q];
          if (g >= f) break;  // in order; each pair once
          int t = B.fbeg(g), m = B.fend(g) - t;
          for (int j = 0; j < m; j++) {
            int x = B.fv[t + j], y = B.fv[t + (j + 1) % m];
            if ((x == w && y == v) || (x == v && y == w)) { fn(g); break; }
          }
        }
      }
    };
    Buf<int> up(B.nf);
    pblocks(B.nf, 65536, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b; f++) up[f] = (int)f; });
    auto root = [&](int f) { while (up[f] != f) { up[f] = up[up[f]]; f = up[f]; } return f; };
    auto join = [&](int a, int b) { a = root(a); b = root(b); if (a < b) up[b] = a; else up[a] = b; };
    int nc = (int)B.ch.size();
    std::vector<std::vector<std::pair<int, int>>> across(nc);
    pfor(nc, 1, [&](int c) {
      Chunk &k = B.ch[c];
      for (int f = k.f0; f < k.f1; f++)
        if (dir[f]) around4(f, [&](int g) { if (dir[g] == dir[f]) { if (g >= k.f0) join(f, g); else across[c].push_back({f, g}); } });
    });
    for (auto &l : across) for (auto [f, g] : l) join(f, g);
    std::vector<std::vector<std::pair<int, int>>>().swap(across);
    // Number them: at first at the lowest face of each, as -1 - number, then everywhere.
    std::vector<int> first(nc + 1, 0);
    pfor(nc, 1, [&](int c) { for (int f = B.ch[c].f0; f < B.ch[c].f1; f++) first[c + 1] += dir[f] && up[f] == f; });
    for (int c = 0; c < nc; c++) first[c + 1] += first[c];
    int parts = first[nc];
    if (!parts) return false;
    Buf<int> id(B.nf);
    pfor(nc, 1, [&](int c) { int n = first[c]; for (int f = B.ch[c].f0; f < B.ch[c].f1; f++) if (dir[f] && up[f] == f) id[f] = n++; });
    pfor(nc, 1, [&](int c) {
      for (int f = B.ch[c].f0; f < B.ch[c].f1; f++) {
        if (!dir[f] || up[f] == f) continue;
        int r = f;
        while (up[r] != r) r = up[r];
        id[f] = id[r];
      }
    });
    up.clear();

    // Specks, as fine detail makes them, join the part they share the longest border with.
    std::vector<int64_t> size(parts, 0);
    int64_t all = 0;
    for (int f = 0; f < B.nf; f++) if (dir[f]) { size[id[f]]++; all++; }
    const int64_t least = all / 10000;
    std::vector<int> to(parts);
    for (int i = 0; i < parts; i++) to[i] = i;
    if (std::any_of(size.begin(), size.end(), [&](int64_t n) { return n < least; })) {
      using Border = std::pair<uint64_t, int>;  // both parts, number of edges
      auto pack = [](std::vector<Border> &l) {
        std::sort(l.begin(), l.end());
        size_t n = 0;
        for (auto &x : l) if (n && l[n - 1].first == x.first) l[n - 1].second += x.second; else l[n++] = x;
        l.resize(n);
      };
      std::vector<std::vector<Border>> per(nc);
      pfor(nc, 1, [&](int c) {
        for (int f = B.ch[c].f0; f < B.ch[c].f1; f++) {
          if (!dir[f]) continue;
          around4(f, [&](int g) {
            if (!dir[g] || id[g] == id[f] || (size[id[g]] >= least && size[id[f]] >= least)) return;
            per[c].push_back({(uint64_t)std::min(id[f], id[g]) << 32 | (uint32_t)std::max(id[f], id[g]), 1});
          });
        }
        pack(per[c]);
      });
      std::vector<Border> l;
      for (auto &p : per) { l.insert(l.end(), p.begin(), p.end()); std::vector<Border>().swap(p); }
      pack(l);
      std::sort(l.begin(), l.end(), [](const Border &a, const Border &b) { return a.second != b.second ? a.second > b.second : a.first < b.first; });
      auto end = [&](int i) { while (to[i] != i) { to[i] = to[to[i]]; i = to[i]; } return i; };
      for (auto &x : l) {
        int a = end((int)(x.first >> 32)), b = end((int)(uint32_t)x.first);
        if (a == b || (size[a] >= least && size[b] >= least)) continue;
        if (a > b) std::swap(a, b);
        to[b] = a;
        size[a] += size[b];
      }
    }
    int base = !hf ? 0 : grp ? topGroup(grp->F) : 1, n = 0;
    std::vector<int> number(parts);
    for (int i = 0; i < parts; i++) {
      int r = i;
      while (to[r] != r) r = to[r];
      number[i] = r == i ? 1 + (base + n++) % 65535 : number[r];  // r < i
    }
    regroup([&](int f) { return dir[f] ? number[id[f]] : -1; });
    return true;
  }

  // The polygroup of a face takes the visible faces around it, or leaves those at its border to its neighbours.
  bool groupGrow(int face, bool grow) {
    const uint16_t *g = groups();
    if (active || !g || face < 0) return false;
    Level &B = L();
    const HideView *H = hidden();
    int id = g[face];
    Buf<int> to;  // per vertex 1 + the group that faces around it change to, 0: none
    to.zalloc(B.nv);
    for (int f = 0; f < B.nf; f++)
      if ((g[f] == id) == grow)
        for (int c = B.fbeg(f); c < B.fend(f); c++) to[B.fv[c]] = std::max(to[B.fv[c]], g[f] + 1);
    auto next = [&](int f) {
      if ((g[f] == id) == grow || (H && H->F[f])) return -1;
      int k = 0;
      for (int c = B.fbeg(f); c < B.fend(f); c++) k = std::max(k, to[B.fv[c]]);
      return k - 1;
    };
    std::atomic<bool> any{false};
    pblocks(B.nf, 16384, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b && !any; f++) if (next((int)f) >= 0) any = true; });
    if (!any) return false;
    regroup(next);
    return true;
  }

  // Vertices joined over the visible faces: follow the numbers until one points to itself.
  Buf<int> connect(const uint8_t *hf) {
    Level &B = L();
    // Per chunk first, then across chunks.
    Buf<int> up(B.nv);
    pblocks(B.nv, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) up[v] = (int)v; });
    auto root = [&](int v) { while (up[v] != v) { up[v] = up[up[v]]; v = up[v]; } return v; };
    auto join = [&](int a, int b) { a = root(a); b = root(b); if (a < b) up[b] = a; else up[a] = b; };
    pfor((int)B.ch.size(), 1, [&](int c) {
      Chunk &k = B.ch[c];
      for (int f = k.f0; f < k.f1; f++) {
        if (hf && hf[f]) continue;
        int first = -1;
        for (int i = B.fbeg(f); i < B.fend(f); i++) if (k.owns(B.fv[i])) { if (first >= 0) join(first, B.fv[i]); first = B.fv[i]; }
      }
    });
    for (auto &k : B.ch) {
      if (k.foreign.empty()) continue;
      for (int f = k.f0; f < k.f1; f++) {
        if (hf && hf[f]) continue;
        bool edge = false;
        for (int i = B.fbeg(f); i < B.fend(f); i++) edge |= !k.owns(B.fv[i]);
        if (edge) for (int i = B.fbeg(f) + 1; i < B.fend(f); i++) join(B.fv[i - 1], B.fv[i]);
      }
    }
    return up;
  }

  // Click on the surface: the polygroup there, or the connected part while only one group is visible. With
  // everything visible it stays alone, otherwise it is hidden, and the last visible one changes places with the rest.
  bool hideClick(int face) {
    if (active || face < 0) return false;
    Level &B = L();
    const HideView *H = hidden();
    const uint8_t *hf = H ? H->F.p : nullptr;
    const uint16_t *g = groups();
    if (g) {
      std::atomic<bool> several{false};
      pblocks(B.nf, 65536, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b && !several; f++) if (!(hf && hf[f]) && g[f] != g[face]) several = true; });
      if (!several) g = nullptr;
    }
    Buf<int> up;
    if (!g) up = connect(hf);
    auto of = [&](int f) {
      if (g) return (int)g[f];
      int v = B.fv[B.fbeg(f)];
      while (up[v] != v) v = up[v];
      return v;
    };
    int part = of(face);
    auto h = hideCopy();
    std::atomic<bool> other{false};
    pblocks(B.nf, 16384, [&](int64_t a, int64_t b) {
      for (int f = (int)a; f < b; f++) {
        if (hf && hf[f]) continue;
        int v = of(f);
        if (v != part && !other) other = true;
        if ((v == part) == (hf != nullptr)) h->F[f] = 1;
      }
    });
    if (!other) return invertHide();
    return setHide(h);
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
    const HideView *H = hidden();
    pfor(n, 1, [&](int c) {
      if (H && H->vs[c] == 2) return;
      Chunk &k = B.ch[c];
      const uint8_t *hd = hiddenIn(c);
      bool any = op == 1;
      for (int v = k.v0; v < k.v1 && !any; v++) any = B.M[v] != (op == 2 ? 1.0f : 0.0f) && !(hd && hd[v]);
      if (!any) return;
      ch[c] = 1;
      UChunk &u = rec.uc[c];
      u.c = c;
      u.M.alloc(k.v1 - k.v0);
      std::memcpy(u.M.p, B.M.p + k.v0, u.M.bytes());
      for (int v = k.v0; v < k.v1; v++) if (!hd || !hd[v]) B.M[v] = op == 0 ? 0.0f : op == 2 ? 1.0f : 1 - B.M[v];
    });
    std::vector<UChunk> keep;
    for (int c = 0; c < n; c++)
      if (ch[c]) keep.push_back(std::move(rec.uc[c]));
    if (keep.empty()) { rec = Undo(); return; }
    rec.uc = std::move(keep);
    maskDone();
  }
  // Book the mask values kept in rec as one undo step.
  void maskDone() {
    Level &B = L();
    int n = (int)B.ch.size();
    std::vector<uint8_t> ch(n, 0);
    for (auto &u : rec.uc) ch[u.c] = 1;
    ch = B.withUsers(ch);
    for (int c = 0; c < n; c++) if (ch[c]) { rec.redraw.push_back(c); if (!B.draw[c]) B.draw[c] = 2; }
    maskChanged();
    push(std::move(rec));
    rec = Undo();
  }
  // New mask values for the listed chunks: value(v) sees the old ones everywhere.
  template <class F> void maskStep(const std::vector<int> &cs, F &&value) {
    Level &B = L();
    prepareTouch(cs);
    std::vector<Buf<float>> now(cs.size());
    pfor((int)cs.size(), 1, [&](int i) {
      Chunk &k = B.ch[cs[i]];
      const uint8_t *hd = hiddenIn(cs[i]);
      Buf<float> t(k.v1 - k.v0);
      bool any = false;
      for (int v = k.v0; v < k.v1; v++) { t[v - k.v0] = hd && hd[v] ? B.M[v] : value(v); any |= t[v - k.v0] != B.M[v]; }
      if (any) now[i] = std::move(t);
    });
    pfor((int)cs.size(), 1, [&](int i) {
      if (now[i].empty()) return;
      saveM(cs[i]);
      std::memcpy(B.M.p + B.ch[cs[i]].v0, now[i].p, now[i].bytes());
    });
  }
  void maskBegin() {
    rec = Undo();
    rec.level = cur;
    slot.assign(L().ch.size(), -1);
  }
  bool maskEnd() {
    std::vector<UChunk> keep;
    for (auto &u : rec.uc) if (!u.M.empty()) keep.push_back(std::move(u));
    if (keep.empty()) { rec = Undo(); return false; }
    rec.uc = std::move(keep);
    maskDone();
    return true;
  }
  // Mask (or unmask) everything inside the outline, through the whole mesh. 2 when it missed.
  int maskShape(const Shape &q, bool on, bool sym) {
    if (active) return 0;
    Level &B = L();
    hidden();
    std::atomic<bool> hit{false};
    std::vector<int> cs(B.ch.size());
    for (size_t c = 0; c < cs.size(); c++) cs[c] = (int)c;
    maskBegin();
    maskStep(cs, [&](int v) {
      if (B.gone(v)) return B.M[v];
      D3 p = dbl(B.P[v]);
      if (!q.inside(p) && !(sym && q.inside({-p.x, p.y, p.z}))) return B.M[v];
      if (!hit) hit = true;
      return on ? 1.0f : 0.0f;
    });
    bool any = maskEnd();
    return any ? 1 : hit ? 0 : 2;
  }
  // The mask of the current level at the vertices of the base mesh, in Blender's order.
  void maskToBase(float *out) const {
    Level &A = *lv[0];
    A.number();
    pblocks(A.nv, 32768, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) {
        if (A.origV[v] < 0) continue;
        int64_t x = v;
        for (int l = 1; l <= cur; l++) x = lv[l]->cV[x];
        out[A.origV[v]] = lv[cur]->M[x];
      }
    });
  }
  // The other way round: replaces the mask of what is visible, as one undo step.
  bool maskFromBase(const float *in) {
    if (active) return false;
    Buf<float> w(lv[0]->nv);
    lv[0]->number();
    for (int v = 0; v < lv[0]->nv; v++) {
      w[v] = 0;
      if (lv[0]->origV[v] < 0) continue;
      float x = in[lv[0]->origV[v]];
      w[v] = x > 0 ? std::min(x, 1.0f) : 0.0f;  // also for NaN
    }
    for (int l = 1; l <= cur; l++) {
      Buf<float> t(lv[l]->nv);
      interpValues(l, w.p, t.p);
      w = std::move(t);
    }
    hidden();
    std::vector<int> cs(L().ch.size());
    for (size_t c = 0; c < cs.size(); c++) cs[c] = (int)c;
    maskBegin();
    maskStep(cs, [&](int v) { return w[v]; });
    return maskEnd();
  }
  // 0 grow, 1 shrink, 2 blur, 3 sharpen. Only where the mask is not the same all around.
  bool maskFilter(int op) {
    if (active) return false;
    Level &B = L();
    hidden();
    int n = (int)B.ch.size(), steps = op == 3 ? 1 : std::clamp((int)(std::sqrt((double)B.nv) / 300), 1, 12);
    maskBegin();
    for (int s = 0; s < steps; s++) {
      std::vector<uint8_t> some(n, 0), gap(n, 0);
      pfor(n, 1, [&](int c) {
        for (int v = B.ch[c].v0; v < B.ch[c].v1; v++) { if (B.M[v] > 0) some[c] = 1; if (B.M[v] < 1) gap[c] = 1; }
      });
      auto around = [&](const std::vector<uint8_t> &in) {
        auto r = B.withUsers(in);
        for (int c = 0; c < n; c++) if (in[c]) for (int o : B.ch[c].owners) r[o] = 1;
        return r;
      };
      some = around(some);
      gap = around(gap);
      std::vector<int> cs;
      for (int c = 0; c < n; c++) if (some[c] && gap[c]) cs.push_back(c);
      if (cs.empty()) break;
      maskStep(cs, [&](int v) {
        float m = B.M[v], a = m, sum = 0;
        if (op == 3) return m * m * (3 - 2 * m);
        int k = 0;
        B.eachNb(v, [&](int u) { a = op == 0 ? std::max(a, B.M[u]) : std::min(a, B.M[u]); sum += B.M[u]; k++; });
        return op < 2 ? a : k ? 0.5f * m + 0.5f * sum / k : m;
      });
    }
    return maskEnd();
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
  B.buildVertexKinds();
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

// -------------------------------------------------------------------- replacing the lowest level

// Bring positions and detail of all levels in line with each other, then return to level l.
static void settle(Session &s, int l) {
  s.setLevel(s.nl() - 1);
  s.setLevel(l);
}

// Fill the levels of `t` from those of `s` (new level = old level + shift) and make them current.
// vmap: new vertex -> old vertex per new level, empty when numbered alike. whole: per layer, complete
// object space deltas for the new base, where lower levels took part in it.
static void replaceStack(Session &s, Session &t, int shift, const std::vector<Buf<int>> &vmap,
                         const std::vector<Buf<V3>> &whole, int cur) {
  int first = std::max(0, shift);
  for (int n = first; n < t.nl(); n++) {
    Level &X = *t.lv[n], &O = *s.lv[n - shift];
    const int *m = vmap[n].p;
    pblocks(X.nv, 32768, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) { int o = m ? m[v] : (int)v; X.P[v] = O.P[o]; X.M[v] = O.M[o]; }
    });
    X.maskStale = O.maskStale;
    X.maskTouched = O.maskTouched;
  }
  if (first) for (int v = 0; v < t.lv[0]->nv; v++) t.lv[0]->M[v] = t.lv[1]->M[t.lv[1]->cV[v]];
  for (int n = 0; n < t.nl(); n++) {
    Level &X = *t.lv[n];
    X.stale = Level::FRESH;
    X.touched = false;
    X.measureEdge();
    X.allNormals();
    std::fill(X.draw.begin(), X.draw.end(), 1);
    std::fill(X.dirtyD.begin(), X.dirtyD.end(), 1);
    if (n) t.snapshotInj(n);
  }
  t.ls = s.ls;
  for (size_t y = 0; y < s.ls.layers.size(); y++) {
    const LayerData &od = *s.ls.layers[y].data;
    auto nd = std::make_shared<LayerData>();
    for (int n = first; n < t.nl(); n++) {
      int o = n - shift;
      bool full = n == 0 && y < whole.size() && !whole[y].empty();
      if (!full && !od.has(o)) continue;
      Level &X = *t.lv[n], &O = *s.lv[o];
      auto &dst = nd->at(n, X.ch.size());
      const int *m = vmap[n].p;
      pfor((int)X.ch.size(), 1, [&](int c) {
        Chunk &k = X.ch[c];
        Buf<V3> out;
        int oc = -1;
        for (int v = k.v0; v < k.v1; v++) {
          int ov = m ? m[v] : v;
          V3 d;
          if (full) d = whole[y][ov];
          else {
            if (oc < 0 || ov < O.ch[oc].v0 || ov >= O.ch[oc].v1) oc = O.chunkOf(ov);
            if (oc >= (int)od.lv[o].size() || od.lv[o][oc].empty()) continue;
            d = od.lv[o][oc][ov - O.ch[oc].v0];
          }
          if (d.x == 0 && d.y == 0 && d.z == 0) continue;
          if (!full && o) d = evalFrame(*s.lv[o - 1], s.lv[o - 1]->P.p, s.lv[o - 1]->N.p, O.src[ov]).toWorld(d);
          if (n) d = evalFrame(*t.lv[n - 1], t.lv[n - 1]->P.p, t.lv[n - 1]->N.p, X.src[v]).toLocal(d);
          if (out.empty()) out.zalloc(k.v1 - k.v0);
          out[v - k.v0] = d;
        }
        dst[c] = std::move(out);
      });
    }
    t.ls.layers[y].data = nd;
  }
  for (int n = 0; n < t.nl(); n++) t.encodeDirty(n);
  if (s.mt && s.mt->level + shift >= 0) {
    t.mt = std::make_shared<MorphTarget>();
    int n = t.mt->level = s.mt->level + shift;
    const int *m = vmap[n].p;
    t.mt->P.alloc(t.lv[n]->nv);
    pblocks(t.lv[n]->nv, 32768, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) t.mt->P[v] = s.mt->P[m ? m[v] : v]; });
  }
  t.cur = cur;
  t.id = s.nextStack++;
  Undo u;
  u.kind = Undo::STACK;
  u.stack = std::make_shared<Stack>(std::move(static_cast<Stack &>(t)));
  std::swap(static_cast<Stack &>(s), *u.stack);
  s.push(std::move(u));
  s.version++;
}

// The current level becomes the lowest one.
static void deleteLower(Session &s) {
  int k = s.cur;
  if (s.active || k == 0) return;
  settle(s, k);
  // What a layer did on the levels that go away becomes part of its effect on the new base.
  std::vector<Buf<V3>> whole(s.ls.layers.size());
  LayerState keep = s.ls;
  bool toggled = false;
  for (size_t y = 0; y < whole.size(); y++) {
    bool low = false;
    for (int l = 0; l < k; l++) low |= keep.layers[y].data->has(l);
    if (!low) continue;
    Level &B = s.L();
    float e = keep.layers[y].eff(), g = e != 0 ? 1 / e : -1.0f;
    Buf<V3> d(B.nv);
    pcopy(d.p, B.P.p, B.P.bytes());
    LayerState to = keep;
    to.layers[y].visible = true;
    to.layers[y].strength = e != 0 ? 0.0f : 1.0f;
    s.applyState(to);
    float big = 0;
    for (auto &c : B.ch) big = std::max({big, len(c.lo), len(c.hi)});
    pblocks(B.nv, 32768, [&](int64_t a, int64_t b) {
      for (int64_t v = a; v < b; v++) {
        V3 x = d[v] - B.P[v];
        d[v] = len2(x) > big * big * 4e-12f ? x * g : V3{0, 0, 0};
      }
    });
    whole[y] = std::move(d);
    s.applyState(keep);
    toggled = true;
  }
  if (toggled) settle(s, k);
  auto t = std::make_unique<Session>();
  t->lv.push_back(std::make_shared<Level>());
  Level &O = s.L(), &B = *t->lv[0];
  B.nv = t->blV = O.nv;
  B.nf = t->blF = O.nf;
  B.nc = t->blC = O.nc;
  B.fv.alloc(B.nc);
  pcopy(B.fv.p, O.fv.p, O.fv.bytes());
  for (auto q : {std::make_pair(&B.origF, B.nf), std::make_pair(&B.origV, B.nv), std::make_pair(&B.origC, B.nc)}) {
    q.first->alloc(q.second);
    int *i = q.first->p;
    pblocks(q.second, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) i[v] = (int)v; });
  }
  B.P.alloc(B.nv);
  B.D.alloc(B.nv);
  B.M.zalloc(B.nv);
  finishBase(*t);
  for (int l = k + 1; l < s.nl(); l++) {
    t->lv.push_back(t->makeChild(*t->lv.back(), l - k));
    Level &a = *t->lv.back(), &b = *s.lv[l];
    if (a.nc != b.nc || std::memcmp(a.fv.p, b.fv.p, b.fv.bytes())) throw std::runtime_error("levels do not match");
  }
  std::vector<Buf<int>> vm(t->nl());
  if (s.hide) {  // faces keep their numbers
    auto h = std::make_shared<Hide>();
    auto o = s.hide->level < k ? s.hideAt(k) : s.hide;
    if (o) {
      h->level = o->level - k;
      h->F.alloc(o->F.n);
      pcopy(h->F.p, o->F.p, o->F.n);
      t->hide = h;
    }
  }
  if (s.grp) {
    t->grp = std::make_shared<Groups>();
    if (s.grp->level < k) t->grp->F = s.groupsAt(k);
    else {
      t->grp->level = s.grp->level - k;
      t->grp->F.alloc(s.grp->F.n);
      pcopy(t->grp->F.p, s.grp->F.p, s.grp->F.bytes());
    }
  }
  replaceStack(s, *t, -k, vm, whole, 0);
}

// Find the mesh whose subdivision gives level B. face: parent face corners as (quad, corner of the
// quad that is the parent vertex). Returns the class of each vertex (1 corner, 2 edge, 3 face), or
// nothing when there is no such mesh.
static std::vector<uint8_t> classify(const Level &B) {
  std::vector<uint8_t> best(B.nv, 0), side(B.nv, 0);
  std::vector<int> comp, st;
  for (int v0 = 0; v0 < B.nv; v0++) {
    if (best[v0]) continue;
    if (B.vfo[v0] == B.ve(v0)) { best[v0] = 1; continue; }  // loose
    // Along every edge the classes alternate between edge points and the rest.
    comp.assign(1, v0);
    side[v0] = 1;
    for (size_t i = 0; i < comp.size(); i++) {
      int v = comp[i];
      bool ok = true;
      B.eachNb(v, [&](int w) {
        if (!side[w]) { side[w] = 3 - side[v]; comp.push_back(w); }
        else if (side[w] == side[v]) ok = false;
      });
      if (!ok) return {};
    }
    std::vector<uint8_t> pick;
    int score = INT32_MAX;
    for (int es = 1; es <= 2; es++) {
      bool ok = true;
      for (int v : comp) {
        best[v] = side[v] == es ? 2 : 0;
        if (side[v] != es) continue;
        int nf = B.ve(v) - B.vfo[v], nn = 0;
        B.eachNb(v, [&](int) { nn++; });
        if (!((nf == 4 && nn == 4) || (nf == 2 && nn == 3))) { ok = false; }
      }
      if (!ok) continue;
      // Across every quad, corners and face points are opposite.
      int seed = -1;
      for (int v : comp) if (!best[v]) { seed = v; break; }
      st.assign(1, seed);
      best[seed] = 1;
      while (!st.empty() && ok) {
        int v = st.back();
        st.pop_back();
        for (int k = B.vfo[v]; k < B.ve(v); k++) {
          const int *q = B.fv.p + (size_t)B.vf[k] * 4;
          int j = q[0] == v ? 0 : q[1] == v ? 1 : q[2] == v ? 2 : 3, w = q[(j + 2) & 3];
          if (!best[w]) { best[w] = 4 - best[v]; st.push_back(w); }
          else if (best[w] != 4 - best[v]) { ok = false; break; }
        }
      }
      if (!ok) continue;
      for (int face = 3; face >= 1; face -= 2) {
        int bad = 0;
        bool good = true;
        for (int v : comp) {
          if (!best[v]) { good = false; break; }
          if (best[v] != face) continue;
          int nf = B.ve(v) - B.vfo[v];
          if (nf < 3 || B.rim(v)) { good = false; break; }
          bad += nf != 4;
        }
        if (!good || bad >= score) continue;
        score = bad;
        pick.resize(comp.size());
        for (size_t i = 0; i < comp.size(); i++) { int c = best[comp[i]]; pick[i] = c == 2 ? 2 : c == face ? 3 : 1; }
      }
    }
    if (pick.empty()) return {};
    for (size_t i = 0; i < comp.size(); i++) best[comp[i]] = pick[i];
  }
  return best;
}

static void reconstruct(Session &s) {
  if (s.active) return;
  const char *no = "the lowest level is not the result of a subdivision";
  int home = s.cur;
  Level &O = *s.lv[0];
  if (!O.quads) throw std::runtime_error(no);
  std::vector<uint8_t> cls = classify(O);
  if (cls.empty()) throw std::runtime_error(no);
  std::vector<int> pv(O.nv, -1), pvo, quad, turn, off{0}, cv;
  for (int v = 0; v < O.nv; v++) if (cls[v] == 1) { pv[v] = (int)pvo.size(); pvo.push_back(v); }
  std::vector<uint8_t> done(O.nv, 0);
  for (int f = 0; f < O.nf; f++) {
    int x = -1;
    for (int j = 0; j < 4; j++) if (cls[O.fv[(size_t)f * 4 + j]] == 3) x = O.fv[(size_t)f * 4 + j];
    if (x < 0) throw std::runtime_error(no);
    if (done[x]) continue;
    done[x] = 1;
    int n = O.ve(x) - O.vfo[x], g = f;
    for (int i = 0; i < n; i++) {
      const int *q = O.fv.p + (size_t)g * 4;
      int j = q[0] == x ? 0 : q[1] == x ? 1 : q[2] == x ? 2 : 3;
      quad.push_back(g);
      turn.push_back((j + 2) & 3);
      cv.push_back(pv[q[(j + 2) & 3]]);
      int e = q[(j + 3) & 3], nx = -1;
      for (int k = O.vfo[x]; k < O.ve(x); k++) {
        const int *w = O.fv.p + (size_t)O.vf[k] * 4;
        int a = w[0] == x ? 0 : w[1] == x ? 1 : w[2] == x ? 2 : 3;
        if (w[(a + 1) & 3] == e) nx = O.vf[k];
      }
      if (nx < 0 || (nx == f) != (i == n - 1)) throw std::runtime_error(no);
      g = nx;
    }
    off.push_back((int)cv.size());
  }
  if ((int)cv.size() != O.nf) throw std::runtime_error(no);
  settle(s, 0);
  std::vector<V3> pp(pvo.size());
  for (size_t i = 0; i < pvo.size(); i++) pp[i] = O.P[pvo[i]];
  std::unique_ptr<Session> t(createSession(&pp[0].x, (int)pp.size(), cv.data(), off.data(), (int)off.size() - 1, nullptr, 0, nullptr));
  std::vector<Buf<int>> vm(s.nl() + 1);
  Buf<int> fm(O.nf), rt(O.nf);
  int gl = s.grp ? std::min(s.grp->level, s.nl() - 1) : -1;
  Buf<uint16_t> og;
  if (s.grp) og = s.groupsAt(gl);
  for (int c = 0; c < O.nf; c++) { fm[c] = quad[t->lv[0]->origC[c]]; rt[c] = turn[t->lv[0]->origC[c]]; }
  for (int n = 1; n <= s.nl(); n++) {
    t->lv.push_back(t->makeChild(*t->lv.back(), n));
    Level &X = *t->lv[n], &A = *t->lv[n - 1], &Q = *s.lv[n - 1];
    if (X.nv != Q.nv || X.nf != Q.nf) { s.setLevel(home); throw std::runtime_error(no); }
    vm[n].alloc(X.nv);
    for (int v = 0; v < A.nv; v++) vm[n][X.cV[v]] = n == 1 ? pvo[t->lv[0]->origV[v]] : Q.cV[vm[n - 1][v]];
    for (int f = 0; f < X.nf; f++)
      for (int j = 0; j < 4; j++) vm[n][X.fv[(size_t)f * 4 + j]] = Q.fv[(size_t)fm[f] * 4 + ((rt[f] + j) & 3)];
    if (n == gl + 1) {
      t->grp = std::make_shared<Groups>();
      t->grp->level = n;
      t->grp->F.alloc(X.nf);
      for (int f = 0; f < X.nf; f++) t->grp->F[f] = og[fm[f]];
    }
    if (n == s.nl()) break;
    Buf<int> f2((size_t)X.nf * 4), r2;
    r2.zalloc((size_t)X.nf * 4);
    for (int f = 0; f < X.nf; f++) for (int j = 0; j < 4; j++) f2[(size_t)f * 4 + j] = fm[f] * 4 + ((rt[f] + j) & 3);
    fm = std::move(f2);
    rt = std::move(r2);
  }
  s.recV.resize(pvo.size());
  for (size_t i = 0; i < pvo.size(); i++) s.recV[i] = O.origV[pvo[i]];
  s.recC.resize(cv.size());
  for (size_t i = 0; i < cv.size(); i++) s.recC[i] = O.origC[(size_t)quad[i] * 4 + turn[i]];
  s.recF.resize(off.size() - 1);
  for (size_t i = 0; i + 1 < off.size(); i++) s.recF[i] = O.origF[quad[off[i]]];
  s.setLevel(home);  // where undo returns to
  replaceStack(s, *t, 1, vm, {}, home + 1);
}

#include "cut.h"
#include "remesh.h"
#include "field.h"
#include "exact.h"

// -------------------------------------------------------------------- serialization

constexpr uint32_t MAGIC = 0x4c43534e, FORMAT = 4;  // 2: morph target added at the end. 3: polygroups after it. 4: numbered from 1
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
  w.v(MAGIC); w.v<uint32_t>(s.grp ? FORMAT : 2);  // older versions can still open files without groups
  w.v<uint64_t>(0);
  w.v(s.blV); w.v(s.blF); w.v(s.blC); w.v<int>(B.quads);
  w.buf(B.fv); w.buf(B.foff); w.buf(B.origF); w.buf(B.origV); w.buf(B.origC);
  w.v<uint64_t>(B.tri.size());
  w.raw(B.tri.data(), B.tri.size() * 4);
  w.raw(B.trio.data(), B.trio.size() * 4);
  w.v(s.nl()); w.v(s.cur); w.v(s.ls.recUid); w.v(s.nextUid);
  for (auto &l : s.lv) {
    w.buf(l->D);
    bool any = l->hasMask();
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
  w.v<int>(s.mt ? s.mt->level : -1);
  if (s.mt) w.buf(s.mt->P);
  if (s.grp) { w.v<int>(std::min(s.grp->level, s.nl() - 1)); if (s.grp->level < s.nl()) w.buf(s.grp->F); else w.buf(s.groupsAt(s.nl() - 1)); }
  if (p) { uint64_t n = w.n; std::memcpy(p + 8, &n, 8); }
  return w.n;
}

static Session *deserialize(const uint8_t *p, size_t n) {
  Reader r{p, n};
  if (r.v<uint32_t>() != MAGIC) throw std::runtime_error("not NativeSculpt data");
  uint32_t fmt = r.v<uint32_t>();
  if (fmt < 1 || fmt > FORMAT) throw std::runtime_error("sculpt data was saved by an incompatible version");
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
    x.stale = Level::ALL;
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
  if (fmt >= 2) {
    int l = r.v<int>();
    if (l < -1 || l >= nl) throw std::runtime_error("saved sculpt data is damaged");
    if (l >= 0) {
      s->mt = std::make_shared<MorphTarget>();
      s->mt->level = l;
      r.buf(s->mt->P, s->lv[l]->nv);
    }
  }
  if (fmt >= 3) {
    int l = r.v<int>();
    if (l < 0 || l >= nl) throw std::runtime_error("saved sculpt data is damaged");
    s->grp = std::make_shared<Groups>();
    s->grp->level = l;
    r.buf(s->grp->F, s->lv[l]->nf);
    for (size_t f = 0; f < s->grp->F.n; f++) if (uint16_t &g = s->grp->F[f]; !g || (fmt == 3 && g < 65535)) g++;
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

API int ns_abi() { return 26; }
API int64_t ns_free_memory() { return freeMemory(); }
API const char *ns_error() { return g_err.c_str(); }
API void ns_init() { if (!g_pool) g_pool = new Pool(); }
API void ns_shutdown() { delete g_pool; g_pool = nullptr; }
API void *ns_create(const float *co, int nv, const int *cv, const int *foff, int nf, const int *tri, int ntri, const int *tf) {
  return guard([&]() -> void * { return createSession(co, nv, cv, foff, nf, tri, ntri, tf); }, nullptr);
}
API void ns_free(void *s) {
  delete (Session *)s;
  blocks().trim();
}
API int64_t ns_serialize(void *s, uint8_t *p) {
  return guard([&]() -> int64_t {
    Session &x = S(s);
    if (x.L().loose) {  // stored packed. It is asked for twice: for the size, and then for the data
      if (!x.shadow || x.shadowOf != x.version) { x.shadow = packed(x, false); x.shadowOf = x.version; }
      int64_t n = (int64_t)serialize(*x.shadow, p);
      if (p) x.shadow.reset();
      return n;
    }
    for (int l = 0; l < x.nl(); l++) x.encodeDirty(l);
    return (int64_t)serialize(x, p);
  }, -1);
}
API void *ns_deserialize(const uint8_t *p, int64_t n) {
  return guard([&]() -> void * { return deserialize(p, (size_t)n); }, nullptr);
}
// See Engine.INFO in engine.py.
API void ns_info(void *h, int64_t *o) {
  Session &s = S(h);
  size_t mem = 0;
  for (auto &l : s.lv) mem += l->bytes() + (l->dyn ? l->dyn->bytes() : 0);
  for (auto &y : s.ls.layers) mem += y.data->bytes();
  if (s.grp) mem += s.grp->F.bytes();
  size_t um = 0;
  for (auto &u : s.undo) um += u.bytes();
  int64_t v[] = {s.nl(), s.cur, s.L().verts(), s.L().faces(), (int64_t)s.L().ch.size(), Session::steps(s.undo), Session::steps(s.redo),
                 (int64_t)s.ls.layers.size(), s.ls.recUid, s.active, (int64_t)s.version, (int64_t)mem, (int64_t)um, s.L().loose ? (int64_t)s.L().liveF * 4 : s.L().nc,
                 s.id, s.mt ? s.mt->level : -1, s.hidden() ? s.hv.faces : 0, s.grp ? 1 : 0, s.state()};
  std::memcpy(o, v, sizeof v);
}
// Gives up all steps that could be undone.
API void ns_forget(void *h) { Session &s = S(h); s.floor = s.state(); s.undo.clear(); }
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
static std::vector<uint8_t> sharedVerts(const Level &B) {
  std::vector<uint8_t> shared(B.nv, 0);
  for (auto &c : B.ch) for (int v : c.foreign) shared[v] = 1;
  return shared;
}
static void chunkTris(const Level &B, int i, int lod, const std::vector<uint8_t> &shared, std::vector<int> &o,
                      const uint8_t *hidden = nullptr) {
  const Chunk &c = B.ch[i];
  o.clear();
  o.reserve((size_t)c.ntri * 3 >> (2 * lod));
  int own = c.v1 - c.v0;
  auto loc = [&](int v) {
    if (c.owns(v)) return v - c.v0;
    return own + (int)(std::lower_bound(c.foreign.begin(), c.foreign.end(), v) - c.foreign.begin());
  };
  auto put = [&](int a, int b, int e) { o.push_back(loc(a)); o.push_back(loc(b)); o.push_back(loc(e)); };
  if (!lod) {
    for (int f = c.f0; f < c.f1; f++) if ((!hidden || !hidden[f]) && !B.dead(f)) Session::forTris(B, f, put);
    return;
  }
  int d = 1 << (2 * lod), sub = d / 4;
  thread_local std::vector<int> ring;
  // All fine vertices along side k of the block of n faces at f, without the last one.
  auto side = [&](auto &self, int f, int n, int k) -> void {
    if (n == 1) { ring.push_back(B.fv[(size_t)f * 4 + k]); return; }
    self(self, f + k * (n / 4), n / 4, 0);
    self(self, f + ((k + 1) & 3) * (n / 4), n / 4, 3);
  };
  for (int f = c.f0; f < c.f1; f += d) {
    // Child k of a block has corner k of it as its first corner, and the middle of side k as its second.
    ring.clear();
    bool border = false;
    for (int k = 0; k < 4; k++) {
      const int *q = B.fv.p + (size_t)(f + k * sub) * 4;
      if (!shared[q[1]]) { ring.push_back(q[0]); continue; }
      border = true;
      side(side, f, d, k);
    }
    if (!border) { put(ring[0], ring[1], ring[2]); put(ring[0], ring[2], ring[3]); continue; }
    int mid = sub == 1 ? B.fv[(size_t)f * 4 + 2] : B.fv[(size_t)(f + sub / 2) * 4], n = (int)ring.size();
    for (int k = 0; k < n; k++) put(mid, ring[k], ring[(k + 1) % n]);
  }
}
static std::vector<std::vector<int>> g_lod;
API int ns_lod_build(void *h, int lod, int *counts) {
  return guard([&] {
    Level &B = S(h).L();
    auto shared = sharedVerts(B);
    g_lod.assign(B.ch.size(), {});
    pfor((int)B.ch.size(), 1, [&](int i) {
      chunkTris(B, i, lod, shared, g_lod[i]);
      counts[i] = (int)g_lod[i].size() / 3;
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
// Chunks that can be seen, with the coarsest index buffer whose triangles stay near pixel size.
// m: row-major object-to-clip. cam: camera (w=1) or towards-camera direction (w=0), object space.
// width: mean width of a face in pixels, where the chunk is nearest. scale: pixels per length at a distance of 1.
static int visible(Level &B, const HideView *hide, const float *m, const float *cam, float W, float H, int *out, int *lod, float *width = nullptr, float *scale = nullptr) {
  int n = 0;
  float unit = std::max(len({m[0], m[1], m[2]}) * W, len({m[4], m[5], m[6]}) * H) * 0.5f;
  if (scale) *scale = unit;
  V3 eye{cam[0], cam[1], cam[2]};
  const float *w = m + 12;
  auto inside = [&](const Box &c) {
    bool in = true;
    for (int p = 0; p < 4 && in; p++) {
      const float *r = m + (p >> 1) * 4;
      float s = p & 1 ? -1.0f : 1.0f;
      float a = w[0] + s * r[0], b = w[1] + s * r[1], d = w[2] + s * r[2], e = w[3] + s * r[3];
      float q = a * (a > 0 ? c.hi.x : c.lo.x) + b * (b > 0 ? c.hi.y : c.lo.y) + d * (d > 0 ? c.hi.z : c.lo.z) + e;
      in = q >= 0;
    }
    return in;
  };
  B.eachGroup(inside, [&](int i0, int i1) { for (int i = i0; i < i1; i++) {
    if (hide && hide->fs[i] == 2) continue;
    if (B.loose && B.ch[i].deadF == B.ch[i].f1 - B.ch[i].f0) continue;
    if (!inside(B.box[i])) continue;
    const Chunk &c = B.ch[i];
    V3 ctr = (c.lo + c.hi) * 0.5f;
    float rad = len(c.hi - c.lo) * 0.5f;
    // On a closed surface a chunk facing away is always hidden behind another part.
    if (B.closed && !hide && c.cutoff < 1) {
      if (cam[3] != 0) {
        V3 d = ctr - eye;
        if (dot(d, c.axis) >= c.cutoff * len(d) + rad) continue;
      } else if (dot(eye, c.axis) <= -c.cutoff) continue;
    }
    float wn = w[0] * ctr.x + w[1] * ctr.y + w[2] * ctr.z + w[3] - rad * len({w[0], w[1], w[2]});
    float px = wn > 1e-6f ? c.edge * unit / wn : 1e9f;
    int l = px < 0.175f ? 3 : px < 0.35f ? 2 : px < 0.7f ? 1 : 0;
    if (hide && hide->fs[i]) l = 0;  // only the finest index buffer leaves hidden faces out
    out[n] = i;
    if (width) width[n] = px;
    lod[n++] = std::min(l, B.lods - 1);
  } });
  return n;
}
API int ns_visible(void *h, const float *m, const float *cam, float W, float H, int *out, int *lod) {
  return visible(S(h).L(), S(h).hidden(), m, cam, W, H, out, lod);
}

// ---- wireframe. Only as many lines as the screen has room for: a dense mesh shows the edges of coarser subdivision
// levels, which are edges of the mesh too. The shader fades every level in by the pixels between its lines.
constexpr float WIRE_FAR = 4;  // pixels between lines where a level starts to appear, as in draw.py
constexpr int WIRE_LODS = 7;   // up to the 4096 faces of a level 6 steps coarser
struct WireLines {
  int k = -1;                // steps from the current level to the finest one in here
  std::vector<int> end;      // the coarsest level comes first, then what each finer one adds: where these end in ix
  std::vector<uint32_t> ix;  // vertices of the chunk, two per line
};
// How many steps of coarser levels the face order of the current level has.
static int wireLods(const Session &s) {
  int k = 0;
  while (k + 1 < WIRE_LODS && s.cur - k - 1 >= 0 && s.lv[s.cur - k - 1]->quads) k++;
  return std::max(k, s.lv[s.cur]->lods - 1);
}
static int wireTop(const Chunk &c, int k) {
  while (k && (c.f0 % (1 << 2 * k) || c.f1 % (1 << 2 * k))) k--;
  return k;
}
// The finest level that can be seen with faces of this width in pixels, -1 for none.
static int wireLevel(float px, int top) {
  for (int k = 0; k <= top; k++) if (px * (1 << k) > WIRE_FAR) return k;
  return -1;
}
static void wireLines(const Level &B, int ci, int top, int k, const uint8_t *hidden, WireLines &w) {
  const Chunk &c = B.ch[ci];
  w.k = k;
  w.ix.clear();
  w.end.clear();
  int own = c.v1 - c.v0;
  auto put = [&](int v) {
    w.ix.push_back(c.owns(v) ? v - c.v0 : own + (int)(std::lower_bound(c.foreign.begin(), c.foreign.end(), v) - c.foreign.begin()));
  };
  // Of the faces along an edge, the first one that is not hidden draws it. any: is one of them not hidden?
  auto mine = [&](int f, int a, int b, bool any) {
    if (!hidden || !hidden[f]) { if (any) return true; }
    else if (!any) return false;
    for (int j = B.vfo[a]; j < B.ve(a); j++) {
      int g = B.vf[j];
      if (g >= f && !any) break;
      if (g == f || (hidden && hidden[g])) continue;
      int s = B.fbeg(g), n = B.fend(g) - s;
      for (int i = 0; i < n; i++) {
        int x = B.fv[s + i], y = B.fv[s + (i + 1) % n];
        if ((x == a && y == b) || (x == b && y == a)) return any;
      }
    }
    return !any;
  };
  // Blocks of faces as in chunkTris: corner i of one is the first corner of its child i.
  auto corner = [&](int f, int n, int i) { return n == 1 ? B.fv[(size_t)f * 4 + i] : B.fv[(size_t)(f + i * (n / 4)) * 4]; };
  // The first edge along side i of a block stands for all of it, unless faces are hidden.
  auto draws = [&](int f, int n, int i, bool any) {
    int g = n == 1 ? f : f + i * (n / 4), e = n == 1 ? i : 0;
    return mine(g, B.fv[(size_t)g * 4 + e], B.fv[(size_t)g * 4 + ((e + 1) & 3)], any);
  };
  // Long lines follow the surface in pieces of the next finer level.
  int piece = 1 << 2 * std::max(0, k - 1);
  auto side = [&](auto &self, int f, int n, int i, bool any) -> void {
    if (n > piece) {
      self(self, f + i * (n / 4), n / 4, 0, any);
      self(self, f + ((i + 1) & 3) * (n / 4), n / 4, 3, any);
    } else if (!hidden || draws(f, n, i, any)) { put(corner(f, n, i)); put(corner(f, n, (i + 1) & 3)); }
  };
  int d = 1 << 2 * top;
  if (d == 1) {
    for (int f = c.f0; f < c.f1; f++) {
      if (B.dead(f)) continue;
      int s = B.fbeg(f), n = B.fend(f) - s;
      for (int i = 0; i < n; i++) {
        int a = B.fv[s + i], b = B.fv[s + (i + 1) % n];
        if (mine(f, a, b, false)) { put(a); put(b); }
      }
    }
  } else {
    for (int f = c.f0; f < c.f1; f += d)
      for (int i = 0; i < 4; i++) if (hidden || draws(f, d, i, false)) side(side, f, d, i, false);
  }
  w.end.push_back((int)w.ix.size());
  // Every finer level adds a cross in each block.
  for (int l = top - 1; l >= k; l--) {
    int n = 1 << 2 * l;
    for (int f = c.f0; f < c.f1; f += n) side(side, f, n, 1, true);
    w.end.push_back((int)w.ix.size());
  }
}
// For drawing through Python: the visible chunks, the finest level to draw of each, and the width of its faces in
// pixels at a distance of 1.
API int ns_wire(void *h, const float *m, const float *cam, float W, float H, int *out, int *level, float *width) {
  Session &s = S(h);
  Level &B = s.L();
  float unit = 0;
  int n = visible(B, s.hidden(), m, cam, W, H, out, level, width, &unit), most = wireLods(s), q = 0;
  for (int i = 0; i < n; i++) {
    int k = wireLevel(width[i], wireTop(B.ch[out[i]], most));
    if (k < 0) continue;
    out[q] = out[i]; level[q] = k; width[q++] = B.ch[out[i]].edge * unit;
  }
  return q;
}
// Lines of a chunk. out: null, or room for the number of indices this returns. end: WIRE_LODS numbers, see WireLines;
// -1 after the last.
API int ns_wire_lines(void *h, int c, int level, int *out, int *end) {
  static WireLines w;
  if (out) std::memcpy(out, w.ix.data(), w.ix.size() * 4);
  else {
    Session &s = S(h);
    const HideView *H = s.hidden();
    wireLines(s.L(), c, wireTop(s.L().ch[c], wireLods(s)), level, H && H->fs[c] == 1 ? H->F.p : nullptr, w);
    std::fill(end, end + WIRE_LODS, -1);
    std::copy(w.end.begin(), w.end.end(), end);
  }
  return (int)w.ix.size();
}

// ---- drawing with OpenGL. Buffers belong to a level and are made when it is first drawn.
struct GLLevel {
  std::weak_ptr<Level> lv;
  struct Page { int c0, c1; unsigned vbo, ibo; bool drawn; size_t nv = 0; unsigned tint = 0; int left = 0, used = 0; };  // left: free places of PATCH_V vertices
  std::vector<Page> pages;
  bool wide = false;            // 32 bit indices
  std::vector<int> page, base;  // per chunk: its page, and its first vertex there
  std::vector<int> roomV, roomI;  //   and how many vertices and indices it has room for
  std::vector<uint8_t> have;    // vertices were uploaded at least once
  std::vector<int> count;       // per chunk and lod: number of indices
  std::vector<size_t> start;    //   and offset into the page's index buffer
  std::vector<uint8_t> cut;     // the finest index buffer leaves hidden faces out
  int serial = 0;               // HideView it was made for, 0 for none
  int groups = 0;               // GroupView the colors were made for
  std::vector<uint8_t> tinted;  // chunks that have their colors
  std::vector<WireLines> wire;  // per chunk: the lines last shown
  size_t wired = 0;             // indices in there
  int wireSerial = 0;           // HideView they were made for
};
static GLDevice g_gl;
static std::vector<GLLevel> g_levels;

static void dropGL(GLLevel &g) {
  for (auto &p : g.pages) { g_gl.dead.push_back(p.vbo); g_gl.dead.push_back(p.ibo); if (p.tint) g_gl.dead.push_back(p.tint); }
}
// Blender's hash of a number, 0..1 (BLI_hash_int_01).
static float hash01(uint32_t k) {
  uint32_t a = 0xdeadbeefu + (2 << 2) + 13, b = a, c = a;
  auto mix = [](uint32_t &x, uint32_t y, int r) { x ^= y; x -= y << r | y >> (32 - r); };
  a += k;
  mix(c, b, 14); mix(a, c, 11); mix(b, a, 25); mix(c, b, 16); mix(a, c, 4); mix(b, a, 14); mix(c, b, 24);
  return (float)(c / 4294967295.0);
}
// The palette of Blender's face sets. Blender turns it by a random number in each mesh, which add-ons cannot read.
static uint32_t groupColor(int g) {
  if (g <= 1) return 0xffffffu;
  float h = (float)std::fmod(g * 0.618033988749895, 1.0) * 6, s = 0.6f + 0.25f * hash01(g + 1), v = 1 - 0.35f * hash01(g + 2);
  auto c = [&](float o) {
    float k = std::fmod(o + h, 6.0f), x = std::clamp(std::min(k, 4 - k), 0.0f, 1.0f);
    return (uint32_t)((v - v * s * x) * 255 + 0.5f);
  };
  return c(5) | c(3) << 8 | c(1) << 16;
}
// Colors for the drawn vertices of a chunk. A vertex takes the highest group around it, so borders are even and blend
// over one face.
static void fillTint(const Level &B, const uint16_t *gr, int ci, uint32_t *d) {
  const Chunk &c = B.ch[ci];
  uint32_t color = 0;
  int last = -1;
  auto put = [&](int v) {
    int id = 0;
    for (int j = B.vfo[v]; j < B.ve(v); j++) id = std::max<int>(id, gr[B.vf[j]]);
    if (id != last) color = groupColor(last = id);
    *d++ = color;
  };
  for (int v = c.v0; v < c.v1; v++) put(v);
  for (int v : c.foreign) put(v);
}
// Chunks that draw a vertex of a face the brush has changed.
static std::vector<int> retint(Session &s) {
  std::vector<int> r;
  if (s.gv.painted.empty()) return r;
  Level &B = s.L();
  std::vector<uint8_t> own(B.ch.size(), 0);
  for (int c : s.gv.painted) { own[c] = 1; for (int o : B.ch[c].owners) own[o] = 1; }
  own = B.withUsers(own);
  for (size_t c = 0; c < own.size(); c++) if (own[c]) r.push_back((int)c);
  return r;
}
// For drawing through Python. Returns a number that changes when all colors do (0: no groups) and lists the chunks
// whose colors changed since the last call.
API int ns_tint_state(void *h, int *list, int *n) {
  Session &s = S(h);
  *n = 0;
  if (!s.groups()) return 0;
  for (int c : retint(s)) list[(*n)++] = c;
  s.gv.painted.clear();
  return s.gv.serial;
}
// Whether all vertices of each listed chunk have the same color, and which.
API void ns_solid_tints(void *h, const int *list, int n, uint8_t *solid, uint32_t *color) {
  Session &s = S(h);
  Level &B = s.L();
  const uint16_t *gr = s.groups();
  pfor(n, 4, [&](int i) {
    const Chunk &c = B.ch[list[i]];
    solid[i] = 0;
    color[i] = 0;
    if (!gr) return;
    int id = gr[c.f0];
    for (int f = c.f0; f < c.f1; f++) if (gr[f] != id) return;
    // Its vertices also touch faces of other chunks. The highest number counts, so lower ones do not matter.
    auto same = [&](int v) {
      int k = 0;
      for (int j = B.vfo[v]; j < B.ve(v); j++) k = std::max<int>(k, gr[B.vf[j]]);
      return k == id;
    };
    for (int v = c.v0; v < c.v1; v++) if (!same(v)) return;
    for (int v : c.foreign) if (!same(v)) return;
    solid[i] = 1;
    color[i] = groupColor(id);
  });
}
// Colors of the listed chunks, 4 bytes per vertex in the order of ns_fill_verts. off: start vertex of each in out.
API void ns_fill_tints(void *h, const int *list, int n, const int64_t *off, uint32_t *out) {
  Session &s = S(h);
  const uint16_t *gr = s.groups();
  if (gr) pfor(n, 1, [&](int i) { fillTint(s.L(), gr, list[i], out + off[i]); });
}
static int drawnVerts(const Chunk &c) { return c.v1 - c.v0 + (int)c.foreign.size(); }
static bool buildGL(GLLevel &g, const std::shared_ptr<Level> &sp) {
  constexpr int PAGE = 1024;
  const Level &B = *sp;
  int n = (int)B.ch.size(), nl = B.lods;
  g.lv = sp;
  g.page.resize(n); g.base.resize(n); g.roomV.resize(n); g.roomI.resize(n); g.have.assign(n, 0); g.cut.assign(n, 0);
  g.count.resize((size_t)n * LODS); g.start.resize((size_t)n * LODS);
  for (auto &c : B.ch) g.wide |= drawnVerts(c) >= 65535;
  int w = g.wide ? 4 : 2;
  auto shared = sharedVerts(B);
  std::vector<Buf<uint8_t>> ix(std::min(n, PAGE));
  for (int a = 0; a < n; a += PAGE) {
    int b = std::min(n, a + PAGE);
    size_t nv = 0, ni = 0;
    pfor(b - a, 1, [&](int i) {
      thread_local std::vector<int> t[LODS];
      size_t k = 0;
      for (int l = 0; l < nl; l++) { chunkTris(B, a + i, l, shared, t[l]); k += t[l].size(); }
      ix[i].alloc(k * w);
      k = 0;
      for (int l = 0; l < nl; l++) {
        g.count[(size_t)(a + i) * LODS + l] = (int)t[l].size();
        g.start[(size_t)(a + i) * LODS + l] = k * w;
        for (int x : t[l]) { if (w == 4) ((int *)ix[i].p)[k++] = x; else ((uint16_t *)ix[i].p)[k++] = (uint16_t)x; }
      }
    });
    std::vector<unsigned> ids(b - a);
    std::vector<size_t> at(b - a), bytes(b - a);
    for (int c = a; c < b; c++) {
      g.page[c] = (int)g.pages.size();
      g.base[c] = (int)nv;
      g.roomV[c] = drawnVerts(B.ch[c]) + (B.dyn ? 512 : 0);  // the rim may get longer
      g.roomI[c] = (int)(ix[c - a].n / w);
      nv += g.roomV[c];
      at[c - a] = ni;
      bytes[c - a] = ix[c - a].n;
      for (int l = 0; l < nl; l++) g.start[(size_t)c * LODS + l] += ni;
      ni += ix[c - a].n;
    }
    GLLevel::Page p{a, b, g_gl.buffer(nv * 16), g_gl.buffer(ni), false, nv};
    g.pages.push_back(p);
    if (!p.vbo || !p.ibo) return false;
    std::fill(ids.begin(), ids.end(), p.ibo);
    g_gl.upload(b - a, ids.data(), at.data(), bytes.data(), [&](int i, float *o) { std::memcpy(o, ix[i].p, ix[i].n); });
  }
  return true;
}
// Chunks that got other faces: they keep their place in the buffers while there is room, or get another one. False when
// the buffers have to be made again.
static bool patchGL(GLLevel &g, Level &B) {
  constexpr int PATCH_V = 12288, PATCH_I = CHUNK_FACES * 6, MANY = 16;
  std::vector<int> cs;
  for (int c = 0; c < (int)B.ch.size(); c++) if (B.topo[c]) { cs.push_back(c); B.topo[c] = 0; }
  if (cs.empty()) return true;
  const size_t n = B.ch.size();
  g.page.resize(n, -1); g.base.resize(n, 0); g.roomV.resize(n, 0); g.roomI.resize(n, 0); g.have.resize(n, 0); g.cut.resize(n, 0);
  g.count.resize(n * LODS, 0); g.start.resize(n * LODS, 0);
  if (g.tinted.size() < n) g.tinted.resize(n, 0);
  const int w = g.wide ? 4 : 2;
  std::vector<std::vector<int>> t(cs.size());
  std::vector<uint8_t> none;
  pfor((int)cs.size(), 1, [&](int i) { chunkTris(B, cs[i], 0, none, t[i]); });
  std::vector<unsigned> ids(cs.size());
  std::vector<size_t> at(cs.size()), bytes(cs.size());
  for (size_t i = 0; i < cs.size(); i++) {
    int c = cs[i], nv = drawnVerts(B.ch[c]), ni = (int)t[i].size();
    if (!g.wide && nv >= 65535) return false;
    if (g.page[c] < 0 || nv > g.roomV[c] || ni > g.roomI[c]) {
      bool large = nv > PATCH_V || ni > PATCH_I;
      int p = -1;
      if (!large) for (int k = 0; k < (int)g.pages.size() && p < 0; k++) if (g.pages[k].left) p = k;
      if (p < 0) {
        size_t v = large ? nv + nv / 8 : (size_t)PATCH_V * MANY, x = large ? ni + ni / 8 : (size_t)PATCH_I * MANY;
        GLLevel::Page q{c, c + 1, g_gl.buffer(v * 16), g_gl.buffer(std::max<size_t>(x, 3) * w), false, v};
        q.left = large ? 0 : MANY;
        p = (int)g.pages.size();
        g.pages.push_back(q);
        if (!q.vbo || !q.ibo) return false;
        if (large) { g.roomV[c] = (int)v; g.roomI[c] = (int)x; g.base[c] = 0; g.start[(size_t)c * LODS] = 0; }
      }
      auto &q = g.pages[p];
      if (!large) { g.roomV[c] = PATCH_V; g.roomI[c] = PATCH_I; g.base[c] = q.used * PATCH_V; g.start[(size_t)c * LODS] = (size_t)q.used * PATCH_I * w; q.used++; q.left--; }
      g.page[c] = p;
    }
    g.have[c] = 0;
    g.tinted[c] = 0;
    g.cut[c] = 0;
    g.count[(size_t)c * LODS] = ni;
    ids[i] = g.pages[g.page[c]].ibo;
    at[i] = g.start[(size_t)c * LODS];
    bytes[i] = (size_t)ni * w;
    if (c < (int)g.wire.size()) { g.wired -= g.wire[c].ix.size(); g.wire[c] = WireLines(); }
  }
  g_gl.upload((int)cs.size(), ids.data(), at.data(), bytes.data(), [&](int i, float *o) {
    if (w == 4) std::memcpy(o, t[i].data(), t[i].size() * 4);
    else for (size_t k = 0; k < t[i].size(); k++) ((uint16_t *)o)[k] = (uint16_t)t[i][k];
  });
  return true;
}
// Rewrite the finest index buffer of chunks that are partly hidden, or were.
static void hideGL(GLLevel &g, const Level &B, const HideView *H) {
  int serial = H ? H->serial : 0;
  if (g.serial == serial) return;
  g.serial = serial;
  std::vector<int> cs;
  for (int c = 0; c < (int)B.ch.size(); c++) if (g.cut[c] || (H && H->fs[c] == 1)) cs.push_back(c);
  if (cs.empty()) return;
  size_t n = cs.size();
  int w = g.wide ? 4 : 2;
  std::vector<uint8_t> none;
  std::vector<std::vector<int>> t(n);
  pfor((int)n, 1, [&](int i) { chunkTris(B, cs[i], 0, none, t[i], H && H->fs[cs[i]] == 1 ? H->F.p : nullptr); });
  std::vector<unsigned> ids(n);
  std::vector<size_t> at(n), bytes(n);
  for (size_t i = 0; i < n; i++) {
    int c = cs[i];
    g.cut[c] = H && H->fs[c] == 1;
    g.count[(size_t)c * LODS] = (int)t[i].size();
    ids[i] = g.pages[g.page[c]].ibo;
    at[i] = g.start[(size_t)c * LODS];
    bytes[i] = t[i].size() * w;
  }
  g_gl.upload((int)n, ids.data(), at.data(), bytes.data(), [&](int i, float *o) {
    if (w == 4) std::memcpy(o, t[i].data(), t[i].size() * 4);
    else for (size_t k = 0; k < t[i].size(); k++) ((uint16_t *)o)[k] = (uint16_t)t[i][k];
  });
}
// Draws the current level with the shader that is in use (attribute 0: position + packed normal and
// mask). m, cam: as in visible(). Returns the number of chunks uploaded, or -1 if OpenGL cannot do it.
// spare: how many chunks out of view may be uploaded as well. left: how many still wait after that.
API int ns_gl_draw(void *h, const float *m, const float *cam, float W, float H, int spare, int tint, int *left) {
  return guard([&] {
    if (!g_gl.init()) return -1;
    Session &s = S(h);
    Level &B = s.L();
    for (size_t i = 0; i < g_levels.size();) {
      auto sp = g_levels[i].lv.lock();
      if (sp && std::find(s.lv.begin(), s.lv.end(), sp) != s.lv.end()) { i++; continue; }
      dropGL(g_levels[i]);
      g_levels.erase(g_levels.begin() + i);
    }
    g_gl.bury();
    s.updateDraw(nullptr);
    GLLevel *g = nullptr;
    for (auto &x : g_levels) if (x.lv.lock() == s.lv[s.cur]) g = &x;
    if (g && !patchGL(*g, B)) {
      dropGL(*g);
      g_levels.erase(g_levels.begin() + (g - g_levels.data()));
      g = nullptr;
    }
    const bool fresh = !g;
    if (!g) {
      std::fill(B.topo.begin(), B.topo.end(), 0);
      g_levels.emplace_back();
      g = &g_levels.back();
      if (!buildGL(*g, s.lv[s.cur])) {
        dropGL(*g);
        g_levels.pop_back();
        g_gl.bury();
        throw std::runtime_error("not enough graphics memory");
      }
    }
    const HideView *hide = s.hidden();
    hideGL(*g, B, hide);
    int n = (int)B.ch.size();
    static std::vector<int> vis, lod, need;
    vis.resize(n); lod.resize(n); need.clear();
    int k = visible(B, hide, m, cam, W, H, vis.data(), lod.data());
    for (int i = 0; i < k; i++) if (B.up[vis[i]] || !g->have[vis[i]]) need.push_back(vis[i]);
    *left = 0;
    bool idle = spare > 0;
    static std::vector<uint8_t> seen;
    seen.assign(n, 0);
    for (int i = 0; i < k; i++) seen[vis[i]] = 1;
    for (int c = 0; c < n; c++)
      if (!seen[c] && (B.up[c] || !g->have[c])) { if (spare > 0) { spare--; need.push_back(c); } else ++*left; }
    if (!need.empty()) {
      size_t q = need.size();
      std::vector<unsigned> ids(q);
      std::vector<size_t> at(q), bytes(q);
      for (size_t i = 0; i < q; i++) {
        int c = need[i];
        ids[i] = g->pages[g->page[c]].vbo;
        at[i] = (size_t)g->base[c] * 16;
        bytes[i] = (size_t)drawnVerts(B.ch[c]) * 16;
        B.up[c] = 0;
        g->have[c] = 1;
      }
      g_gl.upload((int)q, ids.data(), at.data(), bytes.data(), [&](int i, float *o) { fillChunk(B, need[i], o); });
    }
    const uint16_t *gr = tint ? s.groups() : nullptr;
    bool dye = false;  // new buffers for colors
    if (gr) {
      for (auto &p : g->pages) if (!p.tint) { p.tint = g_gl.buffer(p.nv * 4); dye = dye || p.tint; }
      if (g->groups != s.gv.serial) { g->groups = s.gv.serial; g->tinted.assign(n, 0); }
      else for (int c : retint(s)) g->tinted[c] = 0;
      s.gv.painted.clear();
      need.clear();
      for (int i = 0; i < k; i++) {
        auto &p = g->pages[g->page[vis[i]]];
        if (p.tint && !g->tinted[vis[i]]) { need.push_back(vis[i]); g->tinted[vis[i]] = 1; }
      }
      size_t q = need.size();
      std::vector<unsigned> ids(q);
      std::vector<size_t> at(q), bytes(q);
      for (size_t i = 0; i < q; i++) {
        ids[i] = g->pages[g->page[need[i]]].tint;
        at[i] = (size_t)g->base[need[i]] * 4;
        bytes[i] = (size_t)drawnVerts(B.ch[need[i]]) * 4;
      }
      if (q) g_gl.upload((int)q, ids.data(), at.data(), bytes.data(), [&](int i, float *o) {
        fillTint(B, gr, need[i], (uint32_t *)o);
      });
    }
    // Visible chunks come in order, so those of one page are next to each other.
    static std::vector<int> count, base;
    static std::vector<const void *> start;
    count.resize(k); base.resize(k); start.resize(k);
    for (int i = 0; i < k; i++) {
      size_t j = (size_t)vis[i] * LODS + lod[i];
      count[i] = g->count[j];
      start[i] = (const void *)g->start[j];
      base[i] = g->base[vis[i]];
    }
    g_gl.beginDraw();
    if (fresh || dye) {
      // The driver may take long over a buffer when it is first drawn from: 30 to 60 ms for a large one. Get that over
      // with now, not while the view is turned. Nothing of it is seen.
      g_gl.enable(0x8C89);  // rasterizer discard
      for (auto &p : g->pages) {
        size_t j = (size_t)p.c0 * LODS;
        int three = std::min(3, g->count[j]);
        const void *at = (const void *)g->start[j];
        if (gr) g_gl.colors(p.tint);
        g_gl.draw(p.vbo, p.ibo, g->wide, 1, &three, &at, &g->base[p.c0]);
      }
      g_gl.disable(0x8C89);
    }
    for (int a = 0; a < k;) {
      int b = a, p = g->page[vis[a]];
      while (b < k && g->page[vis[b]] == p) b++;
      if (gr) g_gl.colors(g->pages[p].tint);
      g_gl.draw(g->pages[p].vbo, g->pages[p].ibo, g->wide, b - a, &count[a], &start[a], &base[a]);
      g->pages[p].drawn = true;
      a = b;
    }
    // The driver may move a buffer when it is first drawn from, which takes long. Get that over with
    // for pages out of view: one of their triangles, behind the rest of the surface.
    if (idle)
      for (auto &p : g->pages) {
        if (p.drawn || !g->have[p.c0]) continue;
        size_t j = (size_t)p.c0 * LODS;
        int three = std::min(3, g->count[j]);
        const void *at = (const void *)g->start[j];
        g_gl.draw(p.vbo, p.ibo, g->wide, 1, &three, &at, &g->base[p.c0]);
        p.drawn = true;
        ++*left;
        break;
      }
    g_gl.endDraw();
    return (int)need.size();
  }, -1);
}
// Draws the wireframe over what ns_gl_draw has drawn. Attribute 1 of the shader: pixels between the lines at a distance of 1.
// Returns the number of lines.
API int ns_gl_wire(void *h, const float *m, const float *cam, float W, float H) {
  return guard([&] {
    Session &s = S(h);
    Level &B = s.L();
    GLLevel *g = nullptr;
    for (auto &x : g_levels) if (x.lv.lock() == s.lv[s.cur]) g = &x;
    if (!g || !g_gl.ok) return 0;
    const HideView *hide = s.hidden();
    int n = (int)B.ch.size(), serial = hide ? hide->serial : 0, most = wireLods(s);
    if ((int)g->wire.size() < n && !g->wire.empty()) g->wire.resize(n);
    if (g->wireSerial != serial || (int)g->wire.size() != n || g->wired > ((size_t)64 << 20)) {
      g->wire.clear();
      g->wire.resize(n);
      g->wireSerial = serial;
      g->wired = 0;
    }
    static std::vector<int> vis, lod, level, need;
    static std::vector<float> px;
    float unit = 0;
    vis.resize(n); lod.resize(n); px.resize(n); need.clear();
    int k = visible(B, hide, m, cam, W, H, vis.data(), lod.data(), px.data(), &unit);
    level.assign(k, -1);
    for (int i = 0; i < k; i++) {
      int c = vis[i];
      if (!g->have[c]) continue;
      level[i] = wireLevel(px[i], wireTop(B.ch[c], most));
      if (level[i] >= 0 && g->wire[c].k != level[i]) { need.push_back(i); g->wired -= g->wire[c].ix.size(); }
    }
    pfor((int)need.size(), 1, [&](int j) {
      int i = need[j], c = vis[i];
      wireLines(B, c, wireTop(B.ch[c], most), level[i], hide && hide->fs[c] == 1 ? hide->F.p : nullptr, g->wire[c]);
    });
    for (int i : need) g->wired += g->wire[vis[i]].ix.size();
    // One draw call per page and spacing, in steps of an eighth of a level.
    struct Item { int page, step, chunk, from, count; };
    static std::vector<Item> items;
    items.clear();
    for (int i = 0; i < k; i++) {
      if (level[i] < 0) continue;
      const WireLines &w = g->wire[vis[i]];
      int from = 0, l = w.k + (int)w.end.size() - 1;
      for (int to : w.end) {
        float gap = B.ch[vis[i]].edge * unit * (1 << l--);
        if (to > from) items.push_back({g->page[vis[i]], (int)std::lround(std::log2(gap) * 8), vis[i], from, to - from});
        from = to;
      }
    }
    if (items.empty()) return 0;
    std::sort(items.begin(), items.end(), [](const Item &a, const Item &b) {
      return std::tie(a.page, a.step, a.chunk) < std::tie(b.page, b.step, b.chunk);
    });
    static std::vector<int> count, base;
    static std::vector<const void *> start;
    int64_t total = 0;
    g_gl.beginDraw();
    g_gl.enable(0x0B20);  // smooth lines
    for (size_t a = 0; a < items.size();) {
      size_t b = a, bytes = 0;
      while (b < items.size() && items[b].page == items[a].page && items[b].step == items[a].step &&
             bytes + items[b].count * 4ull <= GLDevice::SEG) bytes += items[b++].count * 4ull;
      if (b == a) { a++; continue; }  // more lines in one chunk than there is room for: only a pile of loose faces
      size_t at = g_gl.room(bytes);
      count.clear(); base.clear(); start.clear();
      for (size_t i = a; i < b; i++) {
        const Item &t = items[i];
        std::memcpy(g_gl.map + at, g->wire[t.chunk].ix.data() + t.from, t.count * 4ull);
        count.push_back(t.count);
        base.push_back(g->base[t.chunk]);
        start.push_back((const void *)at);
        at += t.count * 4ull;
        total += t.count / 2;
      }
      g_gl.lines(g->pages[items[a].page].vbo, std::exp2(items[a].step / 8.0f), (int)(b - a), count.data(), start.data(), base.data());
      a = b;
    }
    g_gl.disable(0x0B20);
    g_gl.attrib4(1, 0, 0, 0, 1);
    g_gl.endDraw();
    return (int)std::min<int64_t>(total, INT32_MAX);
  }, -1);
}
// Free all graphics memory. Without a current context the buffers go at the next draw.
API void ns_gl_free() {
  for (auto &g : g_levels) dropGL(g);
  g_levels.clear();
  g_gl.bury();
}
API void ns_gl_release() { ns_gl_free(); g_gl.release(); }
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
API void ns_falloff(const float *t) { std::copy(t, t + Session::FALL_N + 1, Session::fallTab); }
API float ns_radius_at(void *h, float x, float y, float z, float px) { return S(h).radiusAt({x, y, z}, px); }
API int ns_stroke_begin(void *h, const BrushParams *b) { return guard([&] { return (int)S(h).strokeBegin(*b); }, -1); }
API int ns_stroke_sample(void *h, float x, float y, float p) { return guard([&] { return S(h).strokeSample(x, y, p); }, -1); }
API int ns_stroke_end(void *h, int cancel) { return guard([&] { return S(h).strokeEnd(cancel != 0); }, -1); }
API int ns_transform_begin(void *h, int sym, const float *at) { return guard([&] { return (int)S(h).transformBegin(sym, {at[0], at[1], at[2]}); }, -1); }
API int ns_transform_to(void *h, const float *m) { return guard([&] { S(h).transformTo(m); return 1; }, -1); }
API int ns_free_center(void *h, float *o) { return guard([&] { V3 c{}; bool r = S(h).freeCenter(c); o[0] = c.x; o[1] = c.y; o[2] = c.z; return (int)r; }, -1); }
API int ns_edge_at(void *h, float x, float y, float px, float longer, float *o) {
  return guard([&] {
    V3 a{}, b{};
    bool r = S(h).edgeAt(x, y, px, longer, a, b);
    o[0] = a.x; o[1] = a.y; o[2] = a.z; o[3] = b.x; o[4] = b.y; o[5] = b.z;
    return (int)r;
  }, -1);
}
// The path of a stroke that cuts straight through: x, y, radius of both ends of each piece, in pixels. Returns their number.
API int ns_swath(void *h, float *o, int most) {
  return guard([&] {
    Session &s = S(h);
    if (!s.active || !s.cuts || s.path.segs.empty()) return 0;
    Swath p = s.shownPath();
    int n = std::min(most, (int)p.segs.size());
    std::memcpy(o, p.segs.data(), n * sizeof(Swath::Seg));
    return n;
  }, -1);
}
// How the last stroke with carve ended: 0 all done, 1 a hole is left to ns_carve(), 2 the surface was held back, since
// this sculpt was not remeshed or has levels, layers, a morph target or hidden parts.
API int ns_carved(void *h) { return guard([&] { return S(h).crossed ? 1 : S(h).stuck ? 2 : 0; }, -1); }
// Opens the hole by remeshing in the way that carries data over. One step together with the stroke. maps: see ns_remesh().
API int ns_carve(void *h, int maps) {
  return guard([&] {
    Session &s = S(h);
    if (!s.crossed || s.active || !s.canCarve()) return 0;
    s.crossed = false;
    const int64_t was = s.serial;
    int r;
    const int res = s.lv[0]->dyn->res;
    if (s.path.segs.empty()) r = remesh(s, res, 0, 0, false, maps != 0);
    else {
      std::vector<float> co;
      std::vector<int> cv, off;
      V3 lo{1e30f, 1e30f, 1e30f}, hi = lo * -1.0f;
      for (auto &k : s.lv[0]->ch) {
        if (k.deadV == k.v1 - k.v0) continue;
        lo = {std::min(lo.x, k.lo.x), std::min(lo.y, k.lo.y), std::min(lo.z, k.lo.z)};
        hi = {std::max(hi.x, k.hi.x), std::max(hi.y, k.hi.y), std::max(hi.z, k.hi.z)};
      }
      s.path.simplify();
      s.path.mesh(lo, hi, co, cv, off);
      s.path.segs.clear();
      if (cv.empty()) return 0;
      std::unique_ptr<Session> tool(createSession(co.data(), (int)co.size() / 3, cv.data(), off.data(), (int)off.size() - 1, nullptr, 0, nullptr));
      const float one[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1};
      r = remesh(s, res, 0, 0, false, maps != 0, tool.get(), one, Remesher::SUBTRACT);
    }
    if (r && s.pieces) for (size_t i = s.undo.size(); i-- > 0 && s.undo[i].id > was;) s.undo[i].chain = true;
    return r;
  }, -1);
}
API int ns_undo(void *h) { return guard([&] { return (int)S(h).doUndo(); }, -1); }
API int ns_redo(void *h) { return guard([&] { return (int)S(h).doRedo(); }, -1); }
API int ns_divide(void *h, int smooth) { return guard([&] { pack(S(h)); S(h).divide(smooth != 0); return 1; }, -1); }
API int ns_cage(void *h) { return guard([&] { S(h).cage(); return 1; }, -1); }
API int ns_delete_lower(void *h) { return guard([&] { deleteLower(S(h)); return 1; }, -1); }
API int ns_reconstruct(void *h) { return guard([&] { pack(S(h)); reconstruct(S(h)); return 1; }, -1); }
API void ns_reconstruct_map(void *h, int *v, int *c, int *f) {
  Session &s = S(h);
  std::copy(s.recV.begin(), s.recV.end(), v);
  std::copy(s.recC.begin(), s.recC.end(), c);
  std::copy(s.recF.begin(), s.recF.end(), f);
}
// Values between old ones: kind 0 vertices, 1 corners. Returns their number; out may be null.
API int ns_cut_mix(void *h, int kind, int *out) {
  auto &m = kind ? S(h).mixC : S(h).mixV;
  if (out && !m.empty()) std::memcpy(out, m.data(), m.size() * sizeof m[0]);
  return (int)m.size();
}
// See cut() and deleteHidden(). maps: fill ns_reconstruct_map and ns_cut_mix.
API int ns_cut(void *h, const float *pts, int n, int mode, int sym, int maps) {
  return guard([&]() -> int {
    Session &s = S(h);
    pack(s);
    Shape q(s.vp.m, s.w, s.h, pts, n);
    return cut(s, q, mode, sym != 0, maps != 0);
  }, -1);
}
// DynaMesh. res: lattice steps along the longest side. gap: weld separate parts up to so many steps apart.
// blur: smoothing, 0 to 100. polish: smoothing that keeps edges. Returns 0: nothing to do, 1: all new, 2: only where it changed.
API int ns_remesh(void *h, int res, float gap, float blur, int polish, int history, int maps) { return guard([&] { return remesh(S(h), res, gap, blur, polish != 0, maps != 0, nullptr, nullptr, -1, history); }, -1); }
// The same with another sculpt added (op 0), subtracted (1) or intersected (2).
// m: from its space to that of h, three rows of four. gap: only used when adding.
API int ns_boolean(void *h, void *tool, const float *m, int op, int res, float gap, float blur, int polish, int history, int maps) {
  return guard([&] {
    if (op < 0 || op > 2 || !tool || tool == h) throw std::runtime_error("bad argument");
    pack(S(tool));
    return remesh(S(h), res, gap, blur, polish != 0, maps != 0, &S(tool), m, op, history);
  }, -1);
}
// The same without a remesh: both surfaces stay as they are, and faces are split only where they meet. See exact.h.
API int ns_exact(void *h, void *tool, const float *m, int op, int maps) {
  return guard([&] {
    if (op < 0 || op > 2 || !tool || tool == h) throw std::runtime_error("bad argument");
    return exact(S(h), S(tool), m, op, maps != 0);
  }, -1);
}
// Edges of the lowest level that are to look sharp, as pairs of Blender's vertices.
API void ns_set_sharp(void *h, const int *e, int n) {
  Level &B = *S(h).lv[0];
  Buf<int> to(B.nv);
  for (int v = 0; v < B.nv; v++) to[B.origV[v]] = v;
  B.sharp.clear();
  for (int i = 0; i < n; i++) { int a = to[e[2 * i]], b = to[e[2 * i + 1]]; B.sharp.push_back({std::min(a, b), std::max(a, b)}); }
}
// One value per edge as numbered by ns_get_base. Returns how many are sharp, also without out.
API int ns_get_sharp(void *h, uint8_t *out) {
  Level &B = *S(h).lv[0];
  if (!out || B.sharp.empty()) return (int)B.sharp.size();
  if (B.eo.empty()) B.buildEdgeOffsets();
  std::sort(B.sharp.begin(), B.sharp.end());
  pblocks(B.nv, 65536, [&](int64_t a, int64_t b) {
    auto x = std::lower_bound(B.sharp.begin(), B.sharp.end(), std::make_pair((int)a, 0));
    for (int v = (int)a; v < b; v++) {
      auto y = x;
      while (y != B.sharp.end() && y->first == v) ++y;
      size_t i = B.eo[v];
      B.eachNb(v, [&](int w) { if (w > v) out[i++] = std::binary_search(x, y, std::make_pair(v, w)); });
      x = y;
    }
  });
  if (S(h).nl() == 1) B.dropEdges();
  return (int)B.sharp.size();
}
// See distanceField(). It is that of the level that is shown.
API int ns_field(void *h, int n, const float *box, float *out, float *at) { return guard([&] { distanceField(S(h), n, box, out, at); return 1; }, -1); }
API int ns_delete_hidden(void *h, int maps) { return guard([&] { pack(S(h)); checkCut(S(h)); return (int)(deletePieces(S(h), maps != 0) || deleteHidden(S(h), maps != 0)); }, -1); }
// op: 0 store, 1 delete, 2 switch
API int ns_morph(void *h, int op) {
  return guard([&] { if (!op) pack(S(h)); if (op == 2) S(h).morphBy(1, true, 0); else S(h).morphSet(op == 0); return 1; }, -1);
}
API int ns_morph_by(void *h, float t, int tag) { return guard([&] { S(h).morphBy(t, false, tag); return 1; }, -1); }
API int ns_diff_build(void *h, int *n) {
  return guard([&] {
    Session &s = S(h);
    s.diffMesh();
    n[0] = (int)s.diffP.size(); n[1] = (int)s.diffC.size(); n[2] = (int)s.diffF.size();
    return 1;
  }, -1);
}
API void ns_diff_copy(void *h, float *co, int *corner, int *size) {
  Session &s = S(h);
  std::memcpy(co, s.diffP.data(), s.diffP.size() * sizeof(V3));
  std::copy(s.diffC.begin(), s.diffC.end(), corner);
  std::copy(s.diffF.begin(), s.diffF.end(), size);
  s.diffP = {}; s.diffC = {}; s.diffF = {};
}
API int ns_set_level(void *h, int l) { return guard([&] {
    int was = S(h).cur;
    S(h).setLevel(l);
    if (S(h).cur != was) S(h).version++;
    return S(h).cur;
  }, -1); }
API int ns_delete_higher(void *h) { return guard([&] { S(h).deleteHigher(); return 1; }, -1); }
// op: 0 keep what the outline touches, 1 hide what is in it, 2 show all, 3 invert, 4 click at the first point.
// Returns 1 when something changed, 0 when not, and 2 when the outline or click missed the surface.
API int ns_hide(void *h, int op, const float *pts, int n, int sym) {
  return guard([&]() -> int {
    Session &s = S(h);
    if (s.active) return 0;
    if (op == 2) return s.setHide(nullptr);
    pack(s);
    if (op == 3) return s.invertHide();
    if (op < 2) return s.hideShape(Shape(s.vp.m, s.w, s.h, pts, n), op == 0, sym != 0);
    V3 o, d;
    if (!s.rayAt(pts[0], pts[1], o, d)) return 2;
    Hit t = s.raycast(o, d);
    return t.ok ? s.hideClick(t.face) : 2;
  }, -1);
}
// Per chunk 0 visible, 1 partly hidden, 2 hidden. Returns a number that changes with the state, 0: all visible.
API int ns_hide_state(void *h, uint8_t *o) {
  const HideView *H = S(h).hidden();
  if (!H) return 0;
  std::copy(H->fs.begin(), H->fs.end(), o);
  return H->serial;
}
// Visible triangles of a partly hidden chunk. Returns their number; out may be null.
API int ns_hide_tris(void *h, int c, int *out) {
  static std::vector<int> t;
  const HideView *H = S(h).hidden();
  chunkTris(S(h).L(), c, 0, {}, t, H ? H->F.p : nullptr);
  if (out) std::copy(t.begin(), t.end(), out);
  return (int)t.size() / 3;
}
// op: 0 clear, 1 invert, 2 fill, 3 grow, 4 shrink, 5 blur, 6 sharpen
API int ns_mask_op(void *h, int op) { return guard([&] { if (op < 3) S(h).maskOp(op); else S(h).maskFilter(op - 3); return 1; }, -1); }
// Returns like ns_hide.
// One value per vertex of the base mesh, in Blender's order. set: returns whether the mask changed.
API void ns_mask_base(void *h, float *out) { S(h).maskToBase(out); }
API int ns_mask_set_base(void *h, const float *in) { return guard([&] { return S(h).maskFromBase(in) ? 1 : 0; }, -1); }
API int ns_mask_shape(void *h, const float *pts, int n, int on, int sym) {
  return guard([&] { Session &s = S(h); return s.maskShape(Shape(s.vp.m, s.w, s.h, pts, n), on != 0, sym != 0); }, -1);
}
// op: 0 new group from the mask or what is visible, 1 one per connected part, 2 forget all. Returns whether it did.
API int ns_group(void *h, int op) {
  return guard([&]() -> int {
    Session &s = S(h);
    if (op < 2) pack(s);
    if (op == 0) return s.groupNew();
    if (op == 1) return s.groupParts();
    if (s.active || !s.grp) return 0;
    s.setGroups(nullptr);
    return 1;
  }, -1);
}
// One per connected part that faces the same way, up to that many degrees. Returns whether it did.
API int ns_group_normals(void *h, float degrees) { return guard([&] { pack(S(h)); return S(h).groupNormals(degrees) ? 1 : 0; }, -1); }
// Grow or shrink the polygroup under a pixel. Returns 2 when there is no surface, otherwise whether it did.
API int ns_group_grow(void *h, float x, float y, int grow) {
  return guard([&]() -> int {
    Session &s = S(h);
    pack(s);
    V3 o, d;
    if (!s.rayAt(x, y, o, d)) return 2;
    Hit t = s.raycast(o, d);
    return t.ok ? s.groupGrow(t.face, grow != 0) : 2;
  }, -1);
}
// Polygroup per face of the current level. False when there are none.
API int ns_groups(void *h, uint16_t *o) {
  const uint16_t *g = S(h).groups();
  Level &B = S(h).L();
  if (g && B.loose) { B.number(); for (int f = 0; f < B.nf; f++) if (B.origF[f] >= 0) o[B.origF[f]] = g[f]; }
  else if (g) pcopy(o, g, (size_t)B.nf * 2);
  return g != nullptr;
}
// The same as Blender's face sets, in its order.
API int ns_get_face_sets(void *h, int *o) {
  Session &s = S(h);
  const uint16_t *g = s.groups();
  if (!g) return 0;
  Level &B = s.L();
  B.number();
  pblocks(B.nf, 65536, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b; f++) if (s.cur || B.origF[f] >= 0) o[s.cur ? f : B.origF[f]] = g[f]; });
  return 1;
}
API int64_t ns_sync_face_sets(void *h, const int *in, int apply) {
  return guard([&]() -> int64_t { if (apply) pack(S(h)); return S(h).syncGroups(in, apply != 0); }, -1);
}
API void ns_alpha_angle(void *h, float a) { S(h).alphaTurn = a; }
// Alpha for the brushes that build up, n x n values 0..1, rows from the bottom. n = 0: none.
API int ns_alpha(void *h, const float *p, int n) {
  return guard([&] {
    Session &s = S(h);
    s.alpha.alloc((size_t)n * n);
    s.alphaN = n;
    if (n) std::memcpy(s.alpha.p, p, s.alpha.bytes());
    return 1;
  }, -1);
}

API int ns_layer_add(void *h, const char *name) {
  return guard([&] {
    Session &s = S(h);
    pack(s);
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
  B.number();
  if (s.cur) pcopy(o, B.P.p, B.P.bytes());
  else pblocks(B.nv, 65536, [&](int64_t a, int64_t b) { for (int64_t v = a; v < b; v++) if (B.origV[v] >= 0) o[B.origV[v]] = B.P[v]; });
}
// Adopt outside edits of the same topology as an edit of the current level. Returns changed vertices.
API int64_t ns_sync_positions(void *h, const float *in, float eps) {
  Session &s = S(h);
  Level &B = s.L();
  const V3 *q = (const V3 *)in;
  B.number();
  std::vector<int64_t> n(B.ch.size(), 0);
  pfor((int)B.ch.size(), 1, [&](int c) {
    for (int v = B.ch[c].v0; v < B.ch[c].v1; v++) {
      if (!s.cur && B.origV[v] < 0) continue;
      V3 p = q[s.cur ? v : B.origV[v]], d = p - B.P[v];
      if (std::fabs(d.x) > eps || std::fabs(d.y) > eps || std::fabs(d.z) > eps) { B.P[v] = p; n[c]++; }
    }
  });
  int64_t t = 0;
  for (size_t c = 0; c < n.size(); c++) { t += n[c]; if (n[c]) B.dirtyD[c] = B.moved[c] = B.since[c] = 1; }
  if (t) {
    B.allNormals();
    std::fill(B.draw.begin(), B.draw.end(), 2);
    s.changedAt(s.cur);
  }
  return t;
}
// Base mesh topology in Blender's original order.
// Corner vertices and face starts of the base mesh, in Blender's order. With ce and ev also its edges: the edge of each
// corner, and the vertices of each edge. Call ns_base_edges first for those.
API void ns_get_base(void *h, int *cv, int *foff, int *ce, int *ev) {
  Session &s = S(h);
  Level &B = *s.lv[0];
  B.number();
  pblocks(B.nf, 65536, [&](int64_t a, int64_t b) { for (int f = (int)a; f < b; f++) if (B.origF[f] >= 0) foff[B.origF[f] + 1] = B.fend(f) - B.fbeg(f); });
  foff[0] = 0;
  for (int f = 0; f < s.blF; f++) foff[f + 1] += foff[f];
  pblocks(B.nc, 65536, [&](int64_t a, int64_t b) { for (int64_t c = a; c < b; c++) if (B.origC[c] >= 0) cv[B.origC[c]] = B.origV[B.fv[c]]; });
  if (!ce || !ev) return;
  Buf<int> to(B.eo[B.nv]);  // the higher end of each edge, in our numbers
  pblocks(B.nv, 65536, [&](int64_t a, int64_t b) {
    for (int v = (int)a; v < b; v++) {
      size_t i = B.eo[v];
      B.eachNb(v, [&](int w) { if (w > v) { to[i] = w; ev[2 * i] = B.origV[v]; ev[2 * i + 1] = B.origV[w]; i++; } });
    }
  });
  pblocks(B.nf, 16384, [&](int64_t a, int64_t b) {
    for (int f = (int)a; f < b; f++) {
      if (B.origF[f] < 0) continue;
      int s0 = B.fbeg(f), n = B.fend(f) - s0;
      for (int k = 0; k < n; k++) {
        int v = B.fv[s0 + k], w = B.fv[s0 + (k + 1) % n];
        if (v > w) std::swap(v, w);
        int e = B.eo[v];
        while (to[e] != w) e++;
        ce[B.origC[s0 + k]] = e;
      }
    }
  });
  if (s.nl() == 1) B.dropEdges();
}
API int64_t ns_base_edges(void *h) {
  return guard([&]() -> int64_t { Level &B = *S(h).lv[0]; B.buildEdgeOffsets(); return (int64_t)B.eo[B.nv]; }, -1);
}
API void ns_base_sizes(void *h, int *o) { o[0] = S(h).blV; o[1] = S(h).blF; o[2] = S(h).blC; }
API int ns_has_mask(void *h) {
  for (auto &l : S(h).lv) if (l->hasMask()) return 1;
  return 0;
}
API int64_t ns_edge_count(void *h) {
  return guard([&]() -> int64_t { S(h).L().buildEdgeOffsets(); return (int64_t)S(h).L().eo[S(h).L().nv]; }, -1);
}
// Topology of a level > 0 (all quads): corner vertices, corner edges, edge vertices, and the base
// face per face unless `of` is null. Call ns_edge_count first.
API void ns_get_topology(void *h, int *cv, int *ce, int *ev, int *of) {
  Session &s = S(h);
  Level &B = s.L();
  pcopy(cv, B.fv.p, B.fv.bytes());
  if (of) {
    int up = 2 * (s.cur - 1);
    const int *o = s.lv[1]->origF.p;
    pblocks(B.nf, 65536, [&](int64_t a, int64_t b) { for (int64_t f = a; f < b; f++) of[f] = o[f >> up]; });
  }
  pblocks(B.nv, 65536, [&](int64_t a, int64_t b) {
    for (int v = (int)a; v < b; v++) {
      size_t i = B.eo[v];
      B.eachNb(v, [&](int w) { if (w > v) { ev[2 * i] = v; ev[2 * i + 1] = w; i++; } });
    }
  });
  pblocks(B.nf, 65536, [&](int64_t a, int64_t b) {
    for (int64_t c = a * 4; c < b * 4; c++) {
      int v = B.fv[c], w = B.fv[(c & 3) == 3 ? c - 3 : c + 1];
      if (v > w) std::swap(v, w);
      int k = B.eo[v];
      while (ev[2 * (size_t)k + 1] != w) k++;
      ce[c] = k;
    }
  });
  if (s.cur == s.nl() - 1) B.dropEdges();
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
      bool last = l == s.cur - 1;  // straight into the caller's array, it can be gigabytes
      Buf<float> b(last ? 0 : (size_t)A.nc * 4 * dim);
      float *dst = last ? out : b.p;
      pblocks(A.nf, 16384, [&](int64_t x, int64_t y) {
        for (int f = (int)x; f < y; f++) {
          int st = A.fbeg(f), n = A.fend(f) - st;
          for (int k = 0; k < dim; k++) {
            auto at = [&](int i) { return a[(size_t)(st + (i + n) % n) * dim + k]; };
            float m = 0;
            for (int i = 0; i < n; i++) m += at(i);
            m /= n;
            for (int i = 0; i < n; i++) {
              float *o = dst + (size_t)(st + i) * 4 * dim + k;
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
    if (!s.cur) pcopy(out, a.p, a.bytes());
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
API void ns_test_whole(int on) { g_whole = on != 0; }
API const float *ns_ptr_positions(void *h) { return &S(h).L().P[0].x; }
API const float *ns_ptr_normals(void *h) { return &S(h).L().N[0].x; }
API float *ns_ptr_mask(void *h) { return &S(h).L().M[0]; }
// The same as a copy without empty places, in Blender's order. what: 0 positions, 1 normals, 2 mask. Returns 0 when the level is
// packed and those above can be used.
API int ns_dense(void *h, int what, float *o) {
  Level &B = S(h).L();
  if (!B.loose) return 0;
  B.number();
  if (o) for (int v = 0; v < B.nv; v++) if (int i = B.origV[v]; i >= 0) { if (what == 2) o[i] = B.M[v]; else ((V3 *)o)[i] = what ? B.N[v] : B.P[v]; }
  return 1;
}
// For tests: throws when anything a loose level keeps does not fit together.
API int ns_check(void *h) { return guard([&] { checkLoose(S(h)); return 1; }, -1); }
